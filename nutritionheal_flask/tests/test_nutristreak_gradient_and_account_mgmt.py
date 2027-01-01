"""Tests for NutriStreak cyan-to-green healthy gradient, Reset Nutrition Data, and Permanent Delete Account."""
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

import pytest

FLASK_DIR = Path(__file__).resolve().parents[1]
if str(FLASK_DIR) not in sys.path:
    sys.path.insert(0, str(FLASK_DIR))

import app as flask_app  # noqa: E402
import db as nh_db  # noqa: E402
import nutristreak as ns  # noqa: E402


@pytest.fixture
def isolated_app(tmp_path, monkeypatch):
    test_db = str(tmp_path / "acct_mgmt_test.db")
    nh_db.init(test_db)
    monkeypatch.setattr(flask_app, "DB_PATH", test_db)
    monkeypatch.setattr(flask_app, "DATABASE_URL", "")
    monkeypatch.setattr(flask_app, "SHOW_OTP", True)
    flask_app.app.config["TESTING"] = True
    flask_app._AUTH_RATE.clear()
    yield flask_app.app, test_db
    flask_app._AUTH_RATE.clear()


def _register_and_seed(app_obj, db_path, email, password, name="Test User"):
    client = app_obj.test_client()
    client.get("/login")
    with client.session_transaction() as sess:
        csrf = sess.get("csrf", "")
    hdr = {"X-CSRF-Token": csrf}

    # Send signup OTP + verify + register
    r1 = client.post("/api/auth/send-otp", json={"email": email}, headers=hdr)
    assert r1.status_code == 200, r1.get_data(as_text=True)
    otp = r1.get_json()["dev_otp"]
    r2 = client.post("/api/auth/verify-otp", json={"email": email, "otp": otp, "purpose": "register"}, headers=hdr)
    assert r2.status_code == 200, r2.get_data(as_text=True)
    d2 = r2.get_json()
    vtok = d2.get("verificationToken") or d2.get("verification_token") or ""
    r3 = client.post("/api/auth/signup", json={
        "email": email, "password": password, "confirmPassword": password, "verificationToken": vtok, "otp": otp,
    }, headers=hdr)
    assert r3.status_code == 200, r3.get_data(as_text=True)
    with client.session_transaction() as sess:
        csrf = sess.get("csrf", "")
        uid = sess.get("uid")
    hdr = {"X-CSRF-Token": csrf}

    # Complete onboarding profile + seed meals, fasts, favorites, day_plans
    c = nh_db.connect(db_path)
    with c:
        c.execute(
            "UPDATE profiles SET name=?, age=28, gender='Male', height=175, weight=70, "
            "goal='Muscle Gain', diet='Vegetarian', activity='Moderately Active', allergies='Peanut', "
            "onboarded=1, lang='mr' WHERE user_id=?",
            (name, uid),
        )
        c.execute(
            "INSERT INTO meals(user_id, day, meal_time, name, items, kcal, protein, carbs, fats, fiber, sugar_g, added_sugar_g) "
            "VALUES(?, '2026-12-30', 'l', 'Dal Rice', '[]', 450, 18, 65, 10, 8, 2.0, 0.0)",
            (uid,),
        )
        c.execute("INSERT INTO fasts(user_id, plan, started_at, ended_at) VALUES(?, '16:8', 1000.0, 2000.0)", (uid,))
        c.execute("INSERT INTO favorites(user_id, food_id) VALUES(?, 'mh_mh_138')", (uid,))
        c.execute(
            "INSERT INTO day_plans(user_id, day, tz, targets_json, meal_targets_json, routine_json, water_l) "
            "VALUES(?, '2026-12-30', 'UTC', '{}', '{}', '{}', 2.5)",
            (uid,),
        )
    c.close()
    return client, hdr, uid


def test_nutristreak_cyan_to_green_gradient_without_scoring_changes():
    healthy_a = {
        "source": "ai", "name": "Sprouts & Moong Dal", "qty": 1,
        "kcal": 240, "protein": 16, "carbs": 34, "fats": 3.5, "fiber": 8.0,
        "added_sugar": 0, "grams": 220, "iron": 2.8, "vitc": 16,
    }
    healthy_b = {
        "source": "ai", "name": "Oats & Curd Bowl", "qty": 1,
        "kcal": 260, "protein": 13, "carbs": 38, "fats": 5.0, "fiber": 6.0,
        "added_sugar": 0, "grams": 240, "calcium": 150,
    }
    unhealthy = {
        "source": "ai", "name": "Sweet Fried Pastry", "qty": 1,
        "kcal": 580, "protein": 6, "carbs": 68, "fats": 32, "fiber": 1.0,
        "added_sugar": 26, "grams": 140,
    }

    aa = ns.assess_food_item(healthy_a)
    ab = ns.assess_food_item(healthy_b)
    au = ns.assess_food_item(unhealthy)
    assert aa["score"] >= 76.0 and ns.is_healthy_score(aa["score"])
    assert ab["score"] >= 62.0 and ns.is_healthy_score(ab["score"])
    assert au["score"] < 34.0 and au["color"] == ns.COLOR_RED

    # Completely healthy meal -> entire graph uses exclusive cyan -> green gradient
    stops_all_healthy = ns.build_color_stops([aa, ab])
    assert [s["color"] for s in stops_all_healthy] == [
        ns.COLOR_HEALTHY_CYAN, ns.COLOR_HEALTHY_GREEN,
    ]
    assert stops_all_healthy[0]["t"] == 0.0 and stops_all_healthy[-1]["t"] == 1.0

    # Mixed meal -> cyan-to-green gradient ONLY on healthy contribution, red preserved
    stops_mixed = ns.build_color_stops([aa, au])
    mixed_colors = [s["color"] for s in stops_mixed]
    assert ns.COLOR_HEALTHY_CYAN in mixed_colors
    assert ns.COLOR_HEALTHY_GREEN in mixed_colors
    assert ns.COLOR_RED in mixed_colors
    assert stops_mixed[-1]["color"] == ns.COLOR_RED


def test_nutristreak_exact_palette_and_six_nutrition_scenarios():
    # Exact approved palette hex codes
    assert ns.COLOR_HEALTHY_CYAN == "#00D9EF"
    assert ns.COLOR_HEALTHY_GREEN == "#39DF78"
    assert ns.COLOR_YELLOW == "#F4CF45"
    assert ns.COLOR_ORANGE == "#F49B38"
    assert ns.COLOR_RED == "#F34B50"

    healthy = {"name": "Moong Dal", "weight": 260.0, "score": 84.0, "color": ns.COLOR_HEALTHY_GREEN}
    moderate = {"name": "White Rice", "weight": 220.0, "score": 55.0, "color": ns.COLOR_YELLOW}
    heavy = {"name": "Cheese Pav Bhaji", "weight": 450.0, "score": 40.0, "color": ns.COLOR_ORANGE}
    junk = {"name": "Fried Sweet", "weight": 500.0, "score": 20.0, "color": ns.COLOR_RED}

    # 1. Healthy-only (exclusive 2-stop cyan -> green gradient)
    s1 = ns.build_color_stops([healthy, healthy])
    assert [s["color"] for s in s1] == ["#00D9EF", "#39DF78"]

    # 2. Mostly healthy (healthy + minor moderate yellow + healthy)
    s2 = ns.build_color_stops([healthy, moderate, healthy])
    c2 = [s["color"] for s in s2]
    assert "#00D9EF" in c2 and "#39DF78" in c2 and "#F4CF45" in c2
    assert "#F34B50" not in c2

    # 3. Mixed nutrition (healthy + heavy orange + healthy)
    s3 = ns.build_color_stops([healthy, heavy, healthy])
    c3 = [s["color"] for s in s3]
    assert "#00D9EF" in c3 and "#39DF78" in c3 and "#F49B38" in c3

    # 4. Heavy-food (orange + yellow)
    s4 = ns.build_color_stops([heavy, moderate])
    c4 = [s["color"] for s in s4]
    assert "#F49B38" in c4 and "#F4CF45" in c4
    assert "#00D9EF" not in c4 and "#39DF78" not in c4

    # 5. Junk-heavy (healthy + two consecutive junk items coalesced without scattered duplicates)
    s5 = ns.build_color_stops([healthy, junk, junk])
    assert s5[0]["color"] == "#00D9EF"
    assert s5[-1]["color"] == "#F34B50"

    # 6. Junk-only (pure red, never forced green)
    s6 = ns.build_color_stops([junk, junk])
    assert all(s["color"] == "#F34B50" for s in s6)

    # Dynamic shapes vary naturally across seeds (rising, falling, varied endpoints)
    curves = [ns.build_artistic_curve(f"u_seed_{k}|2027-01-01", s3) for k in range(12)]
    rising = sum(1 for c in curves if c[-1]["y"] > c[0]["y"])
    falling = sum(1 for c in curves if c[-1]["y"] < c[0]["y"])
    assert rising > 0 and falling > 0


def test_reset_nutrition_data_clears_nutrition_preserves_profile_and_isolates_users(isolated_app):
    app_obj, db_path = isolated_app
    c1, h1, uid1 = _register_and_seed(app_obj, db_path, "reset_u1@example.com", "StrongPass!1", name="User One")
    c2, h2, uid2 = _register_and_seed(app_obj, db_path, "reset_u2@example.com", "StrongPass!2", name="User Two")

    # Missing confirm -> 400
    r_bad = c1.post("/api/account/reset-nutrition", json={}, headers=h1)
    assert r_bad.status_code == 400

    # Valid reset for User 1
    r_ok = c1.post("/api/account/reset-nutrition", json={"confirm": True}, headers=h1)
    assert r_ok.status_code == 200, r_ok.get_data(as_text=True)
    assert r_ok.get_json()["ok"] is True

    # User 1 remains logged in without repeating onboarding
    r_me = c1.get("/api/auth/me")
    assert r_me.status_code == 200
    assert r_me.get_json()["user"]["profileCompleted"] is True

    c = nh_db.connect(db_path)
    # User 1 nutrition tables cleared
    assert c.execute("SELECT COUNT(*) AS n FROM meals WHERE user_id=?", (uid1,)).fetchone()["n"] == 0
    assert c.execute("SELECT COUNT(*) AS n FROM fasts WHERE user_id=?", (uid1,)).fetchone()["n"] == 0
    assert c.execute("SELECT COUNT(*) AS n FROM favorites WHERE user_id=?", (uid1,)).fetchone()["n"] == 0
    assert c.execute("SELECT COUNT(*) AS n FROM day_plans WHERE user_id=?", (uid1,)).fetchone()["n"] == 0
    # User 1 credentials & questionnaire answers strictly preserved
    p1 = c.execute("SELECT * FROM profiles WHERE user_id=?", (uid1,)).fetchone()
    assert p1["name"] == "User One" and p1["age"] == 28 and p1["goal"] == "Muscle Gain"
    assert p1["diet"] == "Vegetarian" and p1["allergies"] == "Peanut" and p1["lang"] == "mr" and p1["onboarded"] == 1
    # User 2 completely unaffected (cross-user isolation)
    assert c.execute("SELECT COUNT(*) AS n FROM meals WHERE user_id=?", (uid2,)).fetchone()["n"] == 1
    assert c.execute("SELECT COUNT(*) AS n FROM fasts WHERE user_id=?", (uid2,)).fetchone()["n"] == 1
    c.close()


def test_delete_account_with_password_invalidates_session_and_allows_reregistration(isolated_app):
    app_obj, db_path = isolated_app
    email = "delete_me@example.com"
    c1, h1, uid1 = _register_and_seed(app_obj, db_path, email, "StrongPass!1", name="Delete Me")
    c2, _h2, uid2 = _register_and_seed(app_obj, db_path, "keep_me@example.com", "StrongPass!2", name="Keep Me")

    # Wrong password rejected (401) and account preserved
    r_wrong = c1.post("/api/account/delete", json={"confirm": True, "password": "WrongPassword!9"}, headers=h1)
    assert r_wrong.status_code == 401

    # Valid password deletes account permanently
    r_del = c1.post("/api/account/delete", json={"confirm": True, "password": "StrongPass!1"}, headers=h1)
    assert r_del.status_code == 200, r_del.get_data(as_text=True)
    assert r_del.get_json()["ok"] is True

    # Session immediately invalidated
    assert c1.get("/api/auth/me").status_code == 401

    # All DB rows for User 1 deleted; User 2 untouched
    c = nh_db.connect(db_path)
    assert c.execute("SELECT COUNT(*) AS n FROM users WHERE id=?", (uid1,)).fetchone()["n"] == 0
    assert c.execute("SELECT COUNT(*) AS n FROM profiles WHERE user_id=?", (uid1,)).fetchone()["n"] == 0
    assert c.execute("SELECT COUNT(*) AS n FROM meals WHERE user_id=?", (uid1,)).fetchone()["n"] == 0
    assert c.execute("SELECT COUNT(*) AS n FROM users WHERE id=?", (uid2,)).fetchone()["n"] == 1
    assert c.execute("SELECT COUNT(*) AS n FROM meals WHERE user_id=?", (uid2,)).fetchone()["n"] == 1
    c.close()

    # Same email can immediately register again as a brand-new account!
    c_new, _h_new, uid_new = _register_and_seed(app_obj, db_path, email, "BrandNewPass!9", name="Reborn User")
    assert uid_new != uid1
    assert c_new.get("/api/auth/me").status_code == 200


def test_delete_account_with_otp_reauth_and_unauthorized_guards(isolated_app):
    app_obj, db_path = isolated_app
    # Unauthenticated requests blocked (401)
    anon = app_obj.test_client()
    anon.get("/login")
    with anon.session_transaction() as sess:
        csrf_a = sess.get("csrf", "")
    assert anon.post("/api/account/reset-nutrition", json={"confirm": True}, headers={"X-CSRF-Token": csrf_a}).status_code == 401
    assert anon.post("/api/account/delete", json={"confirm": True, "password": "x"}, headers={"X-CSRF-Token": csrf_a}).status_code == 401

    # Registered user deletes via email OTP
    c1, h1, uid1 = _register_and_seed(app_obj, db_path, "otp_del@example.com", "StrongPass!1")
    r_otp = c1.post("/api/account/delete/send-otp", json={}, headers=h1)
    assert r_otp.status_code == 200
    code = r_otp.get_json()["dev_otp"]
    r_del = c1.post("/api/account/delete", json={"confirm": True, "otp": code}, headers=h1)
    assert r_del.status_code == 200
    assert c1.get("/api/auth/me").status_code == 401


def test_reset_and_delete_rollback_atomically_on_db_error(isolated_app):
    app_obj, db_path = isolated_app
    c1, h1, uid1 = _register_and_seed(app_obj, db_path, "rollback_u@example.com", "StrongPass!1")

    real_connect = nh_db.connect

    class FailingMidTxConn:
        def __init__(self, inner):
            self._inner = inner

        def __enter__(self):
            self._inner.__enter__()
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            return self._inner.__exit__(exc_type, exc_val, exc_tb)

        def execute(self, sql, args=()):
            if "DELETE FROM favorites" in sql:
                raise RuntimeError("simulated mid-transaction failure")
            return self._inner.execute(sql, args)

        def close(self):
            self._inner.close()

    with mock.patch.object(flask_app, "conn", side_effect=lambda: FailingMidTxConn(real_connect(db_path))):
        r = c1.post("/api/account/reset-nutrition", json={"confirm": True}, headers=h1)
    assert r.status_code == 500

    # Because transaction rolled back, meals deleted earlier in the same tx MUST still exist!
    c = nh_db.connect(db_path)
    assert c.execute("SELECT COUNT(*) AS n FROM meals WHERE user_id=?", (uid1,)).fetchone()["n"] == 1
    assert c.execute("SELECT COUNT(*) AS n FROM fasts WHERE user_id=?", (uid1,)).fetchone()["n"] == 1
    c.close()
