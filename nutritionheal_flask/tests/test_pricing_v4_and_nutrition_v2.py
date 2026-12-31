"""Integration tests for V4 Pricing (dish_prices.csv) and V2 Safe Nutritional Lookup."""
import sys
from pathlib import Path

FLASK_DIR = Path(__file__).resolve().parents[1]
if str(FLASK_DIR) not in sys.path:
    sys.path.insert(0, str(FLASK_DIR))

import gap_pricing as gp  # noqa: E402
import nutrition_data as nd  # noqa: E402
import nutrition_v2_lookup as nv2  # noqa: E402


def test_v4_pricing_loads_all_6274_rows_and_handles_3_duplicates():
    cache = gp.ensure_loaded()
    assert cache["available"] is True
    assert cache["total_rows"] == 6274
    assert len(cache["all_rows"]) == 6274
    assert len(cache["by_row_number"]) == 6274
    assert cache["unique_rows"] == 6271
    assert cache["duplicates_dropped"] == 3

    expected_dups = {
        "rajasthan|bajra_raab|220_g",
        "rajasthan|moong_dal_tadka|200_g",
        "rajasthan|bhindi_masala|120_g",
    }
    assert set(cache["duplicate_keys"]) == expected_dups
    for dk in expected_dups:
        # Both rows retained in by_key_all; deterministic first kept in by_key
        assert len(cache["by_key_all"][dk]) == 2
        assert cache["by_key"][dk] == cache["by_key_all"][dk][0]


def test_v2_nutrition_loads_all_6274_rows_synchronized_with_v4():
    p_cache = gp.ensure_loaded()
    n_cache = nv2.ensure_loaded()
    assert n_cache["available"] is True
    assert n_cache["total_rows"] == 6274
    assert n_cache["overlay_eligible_count"] == 36
    assert n_cache["retain_existing_count"] == 6238
    assert len(n_cache["by_row_number"]) == 6274

    # 1:1 row alignment with V4 pricing
    for row_num in (1, 305, 2281, 4625, 6171, 6274):
        pr = p_cache["by_row_number"][row_num]
        nr = n_cache["by_row_number"][row_num]
        assert pr["dish_key"] == nr["dish_key"]
        assert pr["group_id"] == nr["group_id"]


def test_regular_vada_pav_uses_updated_v4_price_25_and_scales_with_qty():
    vp = nd.FOODS_BY_ID["st_mu_001"]
    assert vp["name"] == "Vada pav"
    pr = gp.lookup_price_row(vp)
    assert pr is not None
    assert pr["dish_key"] == "pan_india_street_food|vada_pav|150_g"
    assert pr["price_median"] == 25.0
    assert pr["price_maharashtra"] == 25.0

    p_med = gp.get_food_price(vp, qty=1.0)
    p_mh = gp.get_food_price(vp, price_region="Maharashtra", qty=1.0)
    p_qty2 = gp.get_food_price(vp, price_region="Maharashtra", qty=2.0)
    assert p_med["price"] == 25
    assert p_mh["price"] == 25
    assert p_qty2["price"] == 50


def test_v2_overlay_applies_nonblank_reference_values_and_preserves_blanks():
    # mh_mh_138: Banana (100g) — vitamin_b12 is blank in V2, must stay None (not 0)
    banana = nd.FOODS_BY_ID["mh_mh_138"]
    assert banana["nutrition_lookup_action"] == nv2.OVERLAY_ACTION
    assert banana["kcal"] == 89.0
    assert banana["protein"] == 1.09
    assert banana["carbs"] == 22.84
    assert banana["fats"] == 0.33
    assert banana["fiber"] == 2.6
    assert banana["sugar"] == 12.23
    assert banana["added_sugar"] == 0.0
    assert banana["vitamin_a"] == 3.0
    assert banana["sodium"] == 1.0
    assert banana["vitamin_b12"] is None  # Blank in V2 -> NEVER 0

    # mh_mh_143: Orange (santra) (120g) — scaled 1.2x from per-100g; sugar & added_sugar filled from V2
    orange = nd.FOODS_BY_ID["mh_mh_143"]
    assert orange["nutrition_lookup_action"] == nv2.OVERLAY_ACTION
    assert orange["kcal"] == 56.4
    assert orange["sugar"] == 11.22
    assert orange["added_sugar"] == 0.0
    assert orange["vitamin_a"] == 13.2
    assert orange["vitamin_b12"] == 0.0  # Explicit 0 in V2
    assert orange["sodium"] == 0.0

    # go_91: Carrot (70g) — scaled 0.7x; vitamin_a & vitamin_b12 blank -> None
    carrot = nd.FOODS_BY_ID["go_91"]
    assert carrot["nutrition_lookup_action"] == nv2.OVERLAY_ACTION
    assert carrot["kcal"] == 28.7
    assert carrot["sugar"] == 3.29
    assert carrot["added_sugar"] == 0.0
    assert carrot["sodium"] == 48.3
    assert carrot["vitamin_a"] is None
    assert carrot["vitamin_b12"] is None


def test_retain_existing_lookup_foods_preserve_original_nutrition_and_sugar_invariants():
    # Every food retains positive calories & valid macros; sugar <= carbs; added_sugar <= sugar
    assert nd.V2_OVERLAY_STATS["foods_overlaid"] == 23
    assert nd.V2_OVERLAY_STATS["foods_retained"] == 4084
    assert nd.V2_OVERLAY_STATS["skipped_basis"] == 0

    # Sample retain_existing_lookup dish (Vada pav) untouched
    vp = nd.FOODS_BY_ID["st_mu_001"]
    assert vp["nutrition_lookup_action"] == nv2.RETAIN_ACTION
    assert vp["kcal"] > 0

    for f in nd.FOODS:
        assert f["kcal"] > 0
        if f.get("sugar") is not None and f.get("carbs") is not None:
            assert f["sugar"] <= f["carbs"] + 0.5
        if f.get("added_sugar") is not None and f.get("sugar") is not None:
            assert f["added_sugar"] <= f["sugar"] + 0.5


def test_budget_combo_recommendations_respect_budget_with_v4_pricing():
    import app as nh_app

    nh_app.app.config["TESTING"] = True
    client = nh_app.app.test_client()
    client.get("/login")
    with client.session_transaction() as sess:
        csrf = sess.get("csrf", "")
    r_guest = client.post("/api/auth/guest", json={}, headers={"X-CSRF-Token": csrf})
    assert r_guest.status_code == 200
    res = client.get("/api/gap/combos?cuisine=Maharashtrian&budget=budget&page=1")
    assert res.status_code == 200
    data = res.get_json()
    assert data["budget_capped"] is True
    assert data["budget_max"] == 100
    combos = data.get("combos") or []
    assert len(combos) > 0
    for c in combos:
        assert c.get("total_price") is not None
        assert c["total_price"] <= 100
