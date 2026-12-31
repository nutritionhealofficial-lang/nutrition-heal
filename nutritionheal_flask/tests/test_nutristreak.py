import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app as nh_app
import db as nh_db
import i18n
import nutristreak as ns_mod
import nutrition_data as nd


@pytest.fixture
def env(tmp_path, monkeypatch):
    db_file = str(tmp_path / "test_nutristreak.db")
    monkeypatch.setattr(nh_app, "DB_PATH", db_file)
    monkeypatch.setattr(nh_app, "SHOW_OTP", True)
    nh_app._AUTH_RATE.clear()
    nh_db.init(db_file)
    nh_app.app.config["TESTING"] = True
    nh_app.app.config["SECRET_KEY"] = "test-ns-secret"
    return db_file


def _register_and_onboard(email="ns_user@example.com"):
    c = nh_app.app.test_client()
    c.get("/auth")
    with c.session_transaction() as sess:
        hdrs = {"X-CSRF-Token": sess.get("csrf", "")}
    r_otp = c.post("/api/auth/send-otp", json={"email": email}, headers=hdrs).get_json()
    rv = c.post("/api/auth/verify-otp", json={"email": email, "otp": r_otp["dev_otp"], "purpose": "register"}, headers=hdrs).get_json()
    assert c.post(
        "/api/auth/signup",
        json={
            "email": email, "otp": r_otp["dev_otp"], "verificationToken": rv["verification_token"],
            "password": "Password123", "confirmPassword": "Password123",
        },
        headers=hdrs,
    ).status_code == 200
    with c.session_transaction() as sess:
        hdrs = {"X-CSRF-Token": sess["csrf"]}
    assert c.post(
        "/api/profile",
        json={
            "name": "Streak User", "age": 26, "gender": "Male", "height": 175, "weight": 70,
            "goal": "Maintain Health", "diet": ["Vegetarian"], "activity": "Moderately Active",
            "water": "2 - 3 L", "meal_routine": ["b", "l", "d"], "tz": "Asia/Kolkata",
        },
        headers=hdrs,
    ).status_code == 200
    return c, hdrs


def test_mydash_placement_and_empty_state(env):
    c, _ = _register_and_onboard("empty_ns@example.com")

    # 1. My Dashboard places NutriStreak ABOVE Nutrition History banner card inside main content
    md_html = c.get("/my-dashboard").get_data(as_text=True)
    main_html = md_html[md_html.index("<main"):]
    idx_heading = main_html.index("My Dashboard")
    idx_ns = main_html.index('id="nutristreakBanner"')
    idx_hist = main_html.index('href="/history"')
    assert idx_heading < idx_ns < idx_hist

    # 2. Empty NutriStreak state for new user with zero meals
    ns_html = c.get("/nutristreak").get_data(as_text=True)
    assert "Download NutriStreak" in ns_html
    assert "Your nutrition journey starts with your first meal." in ns_html
    assert 'href="/analysis/start"' in ns_html
    assert "Day 1" not in ns_html

    ns_api = c.get("/api/nutristreak").get_json()
    assert ns_api["total_active_days"] == 0
    assert ns_api["cards"] == []
    assert ns_api["overall"]["curve"] == []


def test_active_day_counting_overall_template_and_page_order(env):
    c, hdrs = _register_and_onboard("active_days@example.com")
    f0 = nd.FOODS[0]
    f1 = nd.FOODS[1]

    # Log on Jan 1 (Day 1), skip Jan 2, log 2 meals on Jan 3 (Day 2), log Jan 4 (Day 3), skip Jan 5, log Jan 6 (Day 4)
    for day_str, mt, fid, ik in (
        ("2026-01-01", "b", f0["id"], "k1"),
        ("2026-01-03", "b", f0["id"], "k2"),
        ("2026-01-03", "l", f1["id"], "k3"),
        ("2026-01-04", "l", f0["id"], "k4"),
        ("2026-01-06", "d", f1["id"], "k5"),
    ):
        r = c.post(
            "/api/meals",
            json={"meal_time": mt, "day": day_str, "items": [{"source": "db", "id": fid, "qty": 1}], "idempotency_key": ik},
            headers=hdrs,
        )
        assert r.status_code == 200

    # Verify exact NutriStreak page section order
    ns_html = c.get("/nutristreak").get_data(as_text=True)
    main_ns = ns_html[ns_html.index("<main"):]
    i_h1 = main_ns.index("Download NutriStreak")
    i_cal = main_ns.index('id="nsCalWrap"')
    i_ov = main_ns.index('id="nsOverallSection"')
    i_daily = main_ns.index('id="nsDailyHeading"')
    i_rows = main_ns.index('id="nsRowsList"')
    assert i_h1 < i_cal < i_ov < i_daily < i_rows
    assert "Daily NutriStreak" in main_ns
    assert "Your NutriStreak" not in main_ns

    data = c.get("/api/nutristreak").get_json()
    assert data["total_active_days"] == 4
    assert data["active_dates"] == ["2026-01-01", "2026-01-03", "2026-01-04", "2026-01-06"]
    assert "2026-01-02" not in data["active_dates"]
    assert "2026-01-05" not in data["active_dates"]

    # Overall Nutrition Journey template: NO Protein, Carbs, or Fats
    ov = data["overall"]
    assert ov["is_overall"] is True
    assert ov["badge_label"] == "4 Days Completed"
    assert ov["caption"] == "kcal fuelled overall"
    assert "protein" not in ov and "carbs" not in ov and "fats" not in ov
    assert abs(ov["kcal"] - round(3 * f0["kcal"] + 2 * f1["kcal"])) <= 2
    assert len(ov["curve"]) == 5

    # Cards are newest-first: Day 4 (Jan 6) -> Day 1 (Jan 1)
    assert [(x["day"], x["day_number"]) for x in data["cards"]] == [
        ("2026-01-06", 4),
        ("2026-01-04", 3),
        ("2026-01-03", 2),
        ("2026-01-01", 1),
    ]
    # Jan 3 has BOTH meals summed on the SAME Day 2 card
    day2 = next(x for x in data["cards"] if x["day"] == "2026-01-03")
    assert day2["meal_count"] == 2
    assert abs(day2["kcal"] - round(f0["kcal"] + f1["kcal"])) <= 1
    assert len(day2["curve"]) == 5

    # Delete all meals on Jan 3 -> remaining days recalculate dynamically to Day 1, 2, 3
    with nh_app.app.app_context():
        nh_app.run("DELETE FROM meals WHERE day='2026-01-03'")
    data_after = c.get("/api/nutristreak").get_json()
    assert data_after["total_active_days"] == 3
    assert data_after["overall"]["badge_label"] == "3 Days Completed"
    assert [(x["day"], x["day_number"]) for x in data_after["cards"]] == [
        ("2026-01-06", 3),
        ("2026-01-04", 2),
        ("2026-01-01", 1),
    ]

    # Calendar filtering: active date returns only that day; skipped/inactive date never creates a fake day
    cal_hit = c.get("/api/nutristreak?day=2026-01-04").get_json()
    assert cal_hit["selected_day"] == "2026-01-04"
    assert len(cal_hit["cards"]) == 1
    assert cal_hit["cards"][0]["day"] == "2026-01-04"
    assert cal_hit["cards"][0]["day_number"] == 2
    assert cal_hit["overall"]["total_active_days"] == 3

    cal_miss = c.get("/api/nutristreak?day=2026-01-02").get_json()
    assert cal_miss["selected_day"] is None
    assert len(cal_miss["cards"]) == 3

    # Editing an existing meal automatically updates daily kcal, overall kcal, and regenerates curve
    before_ov_kcal = data_after["overall"]["kcal"]
    before_curve = next(x["curve"] for x in data_after["cards"] if x["day"] == "2026-01-01")
    with nh_app.app.app_context():
        nh_app.run("UPDATE meals SET kcal=kcal+300, fats=fats+25 WHERE day='2026-01-01'")
    data_edited = c.get("/api/nutristreak").get_json()
    assert data_edited["overall"]["kcal"] == before_ov_kcal + 300
    after_curve = next(x["curve"] for x in data_edited["cards"] if x["day"] == "2026-01-01")
    assert after_curve != before_curve

    # Nutrition History remains completely unaffected
    hist_resp = c.get("/history?day=2026-01-06")
    assert hist_resp.status_code == 200
    hist_html = hist_resp.get_data(as_text=True)
    assert "Nutrition History" in hist_html
    assert f1["name"] in hist_html


def test_food_level_color_assessment_and_creative_curves(env):
    # 1. Nutritious balanced food -> Bright green or Lime green
    balanced_item = {
        "source": "ai", "name": "Moong Dal & Veg Bowl", "qty": 1,
        "kcal": 240, "protein": 15, "carbs": 34, "fats": 4, "fiber": 7.5,
        "added_sugar": 0, "grams": 220, "iron": 2.6, "vitc": 14,
    }
    a_bal = ns_mod.assess_food_item(balanced_item)
    assert a_bal["score"] >= 76.0
    assert a_bal["color"] == ns_mod.COLOR_BRIGHT_GREEN

    # 2. Less balanced foods (Cheese Pav Bhaji / Chinese Bhel style) -> NEVER green!
    cheese_pav_bhaji = {
        "source": "ai", "name": "Cheese Pav Bhaji", "qty": 1,
        "kcal": 680, "protein": 14, "carbs": 74, "fats": 36, "fiber": 3.5,
        "added_sugar": 4, "grams": 280,
    }
    chinese_bhel = {
        "source": "ai", "name": "Chinese Bhel", "qty": 1,
        "kcal": 540, "protein": 7, "carbs": 62, "fats": 29, "fiber": 1.2,
        "added_sugar": 14, "grams": 150,
    }
    a_cpb = ns_mod.assess_food_item(cheese_pav_bhaji)
    a_cb = ns_mod.assess_food_item(chinese_bhel)
    assert a_cpb["score"] < 48.0
    assert a_cpb["color"] in (ns_mod.COLOR_ORANGE, ns_mod.COLOR_RED)
    assert a_cb["score"] < 34.0
    assert a_cb["color"] == ns_mod.COLOR_RED

    # 3. Mixed breakfast (nutritious + less balanced) produces multi-colour gradient (not all-green)
    stops = ns_mod.build_color_stops([a_bal, a_cpb, a_cb])
    colors = [s["color"] for s in stops]
    assert ns_mod.COLOR_HEALTHY_CYAN in colors
    assert ns_mod.COLOR_HEALTHY_GREEN in colors
    assert any(col in (ns_mod.COLOR_ORANGE, ns_mod.COLOR_RED) for col in colors)
    # Endpoints reflect actual first (healthy cyan->green span start) & last (red) foods
    assert stops[0]["color"] == ns_mod.COLOR_HEALTHY_CYAN
    assert stops[-1]["color"] == ns_mod.COLOR_RED

    # 4. Insufficient nutritional info -> neutral colour fallback
    unknown_item = {"source": "ai", "name": "Mystery Snack", "qty": 1, "kcal": 0}
    a_unk = ns_mod.assess_food_item(unknown_item)
    assert a_unk["score"] is None
    assert a_unk["color"] == ns_mod.COLOR_NEUTRAL

    # 5. Creative artistic curves: deterministic for same seed, varied (including non-rising) across seeds
    c1 = ns_mod.build_artistic_curve("user1|2026-01-01|m1", stops)
    c1_repeat = ns_mod.build_artistic_curve("user1|2026-01-01|m1", stops)
    assert c1 == c1_repeat
    shapes = [ns_mod.build_artistic_curve(f"user1|2026-01-{d:02d}|m", stops) for d in range(1, 15)]
    assert len({tuple(p["y"] for p in sh) for sh in shapes}) >= 10
    # Must include falling/non-rising curves (decoupled from goal completion!)
    assert any(sh[-1]["y"] < sh[0]["y"] for sh in shapes)
    assert any(sh[-1]["y"] > sh[0]["y"] for sh in shapes)

    # 6. Cross-user isolation: User B must NEVER see User A's NutriStreak
    c_a, h_a = _register_and_onboard("user_a@example.com")
    c_b, _ = _register_and_onboard("user_b@example.com")
    assert c_a.post(
        "/api/meals",
        json={"meal_time": "b", "day": "2026-01-10", "items": [{"source": "db", "id": nd.FOODS[0]["id"], "qty": 1}]},
        headers=h_a,
    ).status_code == 200

    assert c_a.get("/api/nutristreak").get_json()["total_active_days"] == 1
    assert c_b.get("/api/nutristreak").get_json()["total_active_days"] == 0


def test_guest_nutristreak_and_four_language_keys(env):
    c = nh_app.app.test_client()
    c.get("/auth")
    with c.session_transaction() as sess:
        hdrs = {"X-CSRF-Token": sess.get("csrf", "")}
    assert c.post("/api/auth/guest", json={}, headers=hdrs).status_code == 200
    with c.session_transaction() as sess:
        hdrs = {"X-CSRF-Token": sess["csrf"]}
    assert c.post(
        "/api/profile",
        json={
            "name": "Guest Streak", "age": 24, "gender": "Female", "height": 164, "weight": 56,
            "goal": "Maintain Health", "diet": ["Vegetarian"], "activity": "Moderately Active",
            "water": "2 - 3 L", "meal_routine": ["b", "l", "d"],
        },
        headers=hdrs,
    ).status_code == 200
    assert c.post(
        "/api/meals",
        json={"meal_time": "b", "items": [{"source": "db", "id": nd.FOODS[0]["id"], "qty": 1}]},
        headers=hdrs,
    ).status_code == 200

    ns_html = c.get("/nutristreak").get_data(as_text=True)
    assert "data-guest-save-btn" in ns_html
    assert c.get("/api/nutristreak").get_json()["total_active_days"] == 1

    keys = (
        "nutristreak_card_sub", "ns_empty_msg", "ns_all_active_days", "ns_overall_journey",
        "ns_daily_heading", "ns_download_btn", "ns_apply_photo_btn", "ns_dl_sub",
        "ns_download_png", "ns_photo_sub", "ns_download_img", "ns_share_btn",
    )
    for lang in ("en", "hi", "mr", "gu"):
        for k in keys:
            assert i18n.t(k, lang) != k, f"Missing {lang}.{k}"
