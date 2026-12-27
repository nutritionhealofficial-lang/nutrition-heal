import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import ai_providers as ap
import app as nh_app
import db as nh_db
import nutrition_data as nd


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_file = str(tmp_path / "test_sugar.db")
    monkeypatch.setattr(nh_app, "DB_PATH", db_file)
    nh_db.init(db_file)
    nh_app.app.config["TESTING"] = True
    nh_app.app.config["SECRET_KEY"] = "test-sugar-secret"
    with nh_app.app.test_client() as c:
        c.get("/demo")
        with c.session_transaction() as sess:
            sess["csrf"] = "test-csrf"
            sess["lang"] = "en"
        yield c


def test_dataset_sugar_enrichment_integrity():
    assert len(nd.FOODS) >= 4400
    matched = [f for f in nd.FOODS if f.get("sugar") is not None]
    unmatched = [f for f in nd.FOODS if f.get("sugar") is None]
    assert len(matched) >= 2000, f"Expected >=2000 sugar-enriched dishes, got {len(matched)}"
    assert len(unmatched) > 0, "Unmatched dishes must stay None (N/A), never coerced to 0"

    for f in matched:
        s = f["sugar"]
        a = f.get("added_sugar")
        c = f.get("carbs")
        assert s >= 0.0
        if a is not None:
            assert 0.0 <= a <= s + 0.15
        if c is not None:
            assert s <= c + 1.5, f"Conflict in {f['id']} ({f['name']}): sugar={s} > carbs={c}"


def test_sugar_totals_completeness_and_nulls():
    # 1. All known
    r1 = nd.sugar_totals([
        {"source": "ai", "qty": 2, "sugar": 5.0, "added_sugar": 2.0},
        {"source": "ai", "qty": 1, "sugar": 3.0, "added_sugar": 0.0},
    ])
    assert r1["sugar"] == 13.0
    assert r1["added_sugar"] == 4.0
    assert r1["sugar_complete"] is True
    assert r1["added_sugar_complete"] is True

    # 2. Partial known -> known subtotal marked incomplete
    r2 = nd.sugar_totals([
        {"source": "ai", "qty": 1, "sugar": 8.0, "added_sugar": 4.0},
        {"source": "ai", "qty": 1, "sugar": None, "added_sugar": None},
    ])
    assert r2["sugar"] == 8.0
    assert r2["added_sugar"] == 4.0
    assert r2["sugar_complete"] is False
    assert r2["added_sugar_complete"] is False
    assert r2["sugar_known_count"] == 1
    assert r2["item_count"] == 2

    # 3. All missing -> None (N/A), never 0
    r3 = nd.sugar_totals([
        {"source": "ai", "qty": 1, "sugar": None, "added_sugar": None},
    ])
    assert r3["sugar"] is None
    assert r3["added_sugar"] is None
    assert r3["sugar_complete"] is False


def test_ai_sugar_validation_rejects_impossible_values():
    # Valid sugar values preserved
    ok = ap._validate_and_clean_per_100g({
        "calories": 250, "protein_g": 5, "carbs_g": 40, "fat_g": 8,
        "fiber_g": 3, "sugar_g": 12, "added_sugar_g": 6,
    })
    assert ok["sugar_g"] == 12.0
    assert ok["added_sugar_g"] == 6.0

    # Impossible: sugar > carbs -> nulled without altering carbs
    bad1 = ap._validate_and_clean_per_100g({
        "calories": 200, "protein_g": 4, "carbs_g": 20, "fat_g": 10,
        "sugar_g": 35, "added_sugar_g": 10,
    })
    assert bad1["carbs_g"] == 20.0
    assert bad1["sugar_g"] is None
    assert bad1["added_sugar_g"] is None

    # Impossible: added_sugar > sugar -> added_sugar nulled
    bad2 = ap._validate_and_clean_per_100g({
        "calories": 200, "protein_g": 4, "carbs_g": 30, "fat_g": 6,
        "sugar_g": 8, "added_sugar_g": 15,
    })
    assert bad2["sugar_g"] == 8.0
    assert bad2["added_sugar_g"] is None


def test_calories_not_double_counted_with_sugar():
    # Pick a dish with known sugar
    f = next(x for x in nd.FOODS if x.get("sugar") and x["sugar"] > 2.0)
    tot, _, _ = nd.totals([{"source": "db", "id": f["id"], "qty": 1}])
    assert abs(tot["kcal"] - f["kcal"]) < 0.05


def test_detected_page_ui_structure_and_bottom_bar_css(client):
    matched_food = next(x for x in nd.FOODS if x.get("sugar") is not None)
    unmatched_food = next(x for x in nd.FOODS if x.get("sugar") is None)

    r = client.post(
        "/api/flow/items",
        json={"items": [{"id": matched_food["id"], "qty": 1}, {"id": unmatched_food["id"], "qty": 1}]},
        headers={"X-CSRF-Token": "test-csrf"},
    )
    assert r.status_code == 200

    page = client.get("/analysis/detected")
    assert page.status_code == 200
    html = page.get_data(as_text=True)

    # 10-nutrient card order: Sugar & Added Sugar above Iron & Vitamin C
    idx_calcium = html.index("['calcium'")
    idx_sugar = html.index("['sugar'")
    idx_added = html.index("['added_sugar'")
    idx_iron = html.index("['iron'")
    idx_vitc = html.index("['vitc'")
    assert idx_calcium < idx_sugar < idx_added < idx_iron < idx_vitc

    # Total Nutrition Composition & Compact Tag Summary (no Key Items badge)
    assert "totalCompBox" in html
    assert "det-comp-kcal" in html
    assert "det-comp-macros" in html
    assert "det-comp-pairs" in html
    assert "plateTags" in html
    assert "Key Items" not in html
    assert "pkgTotalBadge" in html

    # Bottom action bar CSS fix present
    css_resp = client.get("/static/css/style.css")
    assert css_resp.status_code == 200
    css = css_resp.get_data(as_text=True)
    assert ".detected-page .mob-sticky-bar" in css
    assert "background:transparent !important" in css


def test_meal_logging_mydash_and_history_sugar(client):
    matched_food = next(x for x in nd.FOODS if x.get("sugar") is not None and x["sugar"] > 1.0)
    r = client.post(
        "/api/meals",
        json={
            "meal_time": "b",
            "items": [
                {"source": "db", "id": matched_food["id"], "qty": 1},
                {
                    "source": "ai", "id": "ai_test_1", "name": "Sweet Lassi", "qty": 1, "grams": 200,
                    "kcal": 180, "protein": 5, "carbs": 26, "fats": 6, "fiber": 0,
                    "sugar": 22.0, "added_sugar": 14.0, "calcium": 150, "iron": 0.2, "vitc": 1.0,
                },
            ],
            "idempotency_key": "sugar_test_meal_1",
        },
        headers={"X-CSRF-Token": "test-csrf"},
    )
    assert r.status_code == 200

    # My Dashboard renders Sugar Monitoring section
    md = client.get("/my-dashboard")
    assert md.status_code == 200
    md_html = md.get_data(as_text=True)
    assert "Sugar Monitoring" in md_html
    assert "AHA daily cap" in md_html

    # Summary API includes sugar_summary with AHA limit (25g or 36g depending on gender)
    s_resp = client.get("/api/summary")
    assert s_resp.status_code == 200
    s_data = s_resp.get_json()
    assert s_data["sugar_summary"]["aha_added_limit_g"] in (25, 36)
    assert s_data["sugar_summary"]["sugar"] >= 22.0
    assert s_data["sugar_summary"]["added_sugar"] >= 14.0

    # History API & page include daily and meal-wise sugar
    h_api = client.get("/api/history")
    assert h_api.status_code == 200
    h_data = h_api.get_json()
    assert h_data["daily_summary"]["sugar"]["sugar"] >= 22.0
    assert h_data["logged_meals"][0]["sugar"]["added_sugar"] >= 14.0

    h_page = client.get("/history")
    assert h_page.status_code == 200
    assert "nh-hist-sugar-row" in h_page.get_data(as_text=True)


def test_gap_combos_expose_sugar_and_never_penalize_natural_fruit():
    apple_like = {
        "name": "Fresh Apple", "sub_region": "Fruits", "state_section": "Fruits",
        "kcal": 80, "protein": 0.4, "carbs": 18.0, "fats": 0.3, "fiber": 3.4,
        "vitc": 6.0, "calcium": 10.0, "iron": 0.2,
        "sugar": 14.0, "added_sugar": 0.0,
    }
    sweet_bar = dict(apple_like, name="Sugar Candy", sugar=16.0, added_sugar=16.0)
    c_fruit = nd.classify_food_tier(apple_like)
    c_candy = nd.classify_food_tier(sweet_bar)
    assert c_fruit["health_score"] > c_candy["health_score"]

    # Combos return sugar metadata
    profile = {
        "age": 26, "gender": "Male", "weight": 70, "height": 175,
        "activity": "Moderately Active", "goal": "Maintain Weight",
        "diet": ["Vegetarian"], "allergies": [],
    }
    tg = nd.targets(profile)
    res = nd.build_gap_combos(profile, {k: 0.0 for k in nd.NUT}, target_override=tg, meal_time="l", budget="everyday")
    if res.get("combos"):
        c0 = res["combos"][0]
        assert "total_sugar" in c0
        assert "total_added_sugar" in c0
        assert "sugar_complete" in c0
        assert "added_sugar_complete" in c0
