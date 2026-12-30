import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app as nh_app
import db as nh_db


@pytest.fixture
def env(tmp_path, monkeypatch):
    db_file = str(tmp_path / "test_global_ui_persist.db")
    monkeypatch.setattr(nh_app, "DB_PATH", db_file)
    monkeypatch.setattr(nh_app, "DATABASE_URL", "")
    monkeypatch.setattr(nh_app, "SHOW_OTP", True)
    nh_app._AUTH_RATE.clear()
    nh_db.init(db_file)
    nh_app.app.config["TESTING"] = True
    nh_app.app.config["SECRET_KEY"] = "test-global-secret"
    return db_file


def _signup_and_onboard(email="persist_user@example.com", password="Password123"):
    c = nh_app.app.test_client()
    c.get("/auth")
    with c.session_transaction() as sess:
        hdrs = {"X-CSRF-Token": sess.get("csrf", "")}
    r_otp = c.post("/api/auth/send-otp", json={"email": email}, headers=hdrs).get_json()
    rv = c.post("/api/auth/verify-otp", json={"email": email, "otp": r_otp["dev_otp"], "purpose": "register"}, headers=hdrs).get_json()
    r_su = c.post(
        "/api/auth/signup",
        json={
            "email": email, "otp": r_otp["dev_otp"], "verificationToken": rv["verification_token"],
            "password": password, "confirmPassword": password,
        },
        headers=hdrs,
    )
    assert r_su.status_code == 200
    assert r_su.get_json()["user"]["emailVerified"] is True
    with c.session_transaction() as sess:
        hdrs = {"X-CSRF-Token": sess["csrf"]}
    assert c.post(
        "/api/profile",
        json={
            "name": "Shriraj Tester", "age": 25, "gender": "Male", "height": 175, "weight": 70,
            "goal": "Maintain Health", "diet": ["Vegetarian"], "activity": "Moderately Active",
            "water": "2 - 3 L", "meal_routine": ["b", "l", "d"],
        },
        headers=hdrs,
    ).status_code == 200
    return c, hdrs


def test_global_branding_navbar_language_and_back_bars(env):
    c, _ = _signup_and_onboard("nav_brand@example.com")

    # 1. Landing, Home Dashboard, My Dashboard -> Combined logo + NutritionHeal text
    for path in ("/", "/dashboard", "/my-dashboard"):
        html = c.get(path).get_data(as_text=True)
        assert "nh-brand-combined" in html
        assert "data-lang-menu" in html
        assert 'class="lang"' not in html  # Removed from topbar

    # Home dashboard has NO back button row
    dash_html = c.get("/dashboard").get_data(as_text=True)
    assert 'class="nh-back-row"' not in dash_html

    # My Dashboard has Back row below navbar
    md_html = c.get("/my-dashboard").get_data(as_text=True)
    assert 'class="nh-back-row"' in md_html

    # 2. Other pages -> Logo-only mark in topbar, NO language dropdown in topbar, Back button below navbar
    for path in ("/history", "/nutristreak", "/analysis/cuisine", "/settings"):
        html = c.get(path).get_data(as_text=True)
        assert "nh-brand-mark" in html
        assert 'class="lang"' not in html
        assert "data-lang-menu" in html
        assert 'class="nh-back-row"' in html

    # Meal Time keeps contextual bottom Back/Next without duplicate top Back row
    mt_html = c.get("/analysis/meal-time").get_data(as_text=True)
    assert "nh-brand-mark" in mt_html
    assert 'class="nh-back-row"' not in mt_html
    assert 'nh-btn-back' in mt_html


def test_account_persistence_across_logout_new_client_and_reset(env):
    email = "durable.user@example.com"
    c1, hdrs1 = _signup_and_onboard(email, "InitialPass123")

    # Logout terminates session only, never deletes user
    assert c1.post("/api/auth/logout", json={}, headers=hdrs1).status_code == 200
    assert c1.get("/api/auth/me").status_code == 401

    # Fresh client (simulates new browser / device / server restart against same DB)
    c2 = nh_app.app.test_client()
    c2.get("/auth")
    with c2.session_transaction() as sess:
        h2 = {"X-CSRF-Token": sess.get("csrf", "")}
    r_login = c2.post("/api/auth/login", json={"email": "  DURABLE.USER@EXAMPLE.COM ", "password": "InitialPass123"}, headers=h2)
    assert r_login.status_code == 200
    assert r_login.get_json()["user"]["email"] == email

    # Forgot Password -> OTP -> Reset -> Old password rejected, New password accepted
    with c2.session_transaction() as sess:
        h2 = {"X-CSRF-Token": sess.get("csrf", "")}
    r_fp = c2.post("/api/auth/forgot-password", json={"email": email}, headers=h2)
    assert r_fp.status_code == 200
    otp = r_fp.get_json()["dev_otp"]
    rv = c2.post("/api/auth/verify-otp", json={"email": email, "otp": otp, "purpose": "reset"}, headers=h2).get_json()
    r_rs = c2.post(
        "/api/auth/reset-password",
        json={"email": email, "verificationToken": rv["verification_token"], "newPassword": "NewStrongPass456", "confirmPassword": "NewStrongPass456"},
        headers=h2,
    )
    assert r_rs.status_code == 200

    # Fresh client: old password rejected, new password accepted
    c3 = nh_app.app.test_client()
    c3.get("/auth")
    with c3.session_transaction() as sess:
        h3 = {"X-CSRF-Token": sess.get("csrf", "")}
    assert c3.post("/api/auth/login", json={"email": email, "password": "InitialPass123"}, headers=h3).status_code == 401
    assert c3.post("/api/auth/login", json={"email": email, "password": "NewStrongPass456"}, headers=h3).status_code == 200


def test_postgres_dialect_translation_and_persistence_flags():
    assert nh_db.is_postgres_url("postgresql://user:pass@ep-cool.neon.tech/neondb?sslmode=require")
    assert nh_db.is_postgres_url("postgres://user:pass@host/db")
    assert nh_db.is_persistent("postgresql://user:pass@ep-cool.neon.tech/neondb") is True
    assert nh_db.is_persistent("/tmp/nutritionheal.db") is False

    pg_sql, ret = nh_db._translate_sql_for_pg("INSERT INTO users(email, password_hash) VALUES(?,?)")
    assert "%s" in pg_sql and ret is True and "RETURNING id" in pg_sql

    pg_rep, ret2 = nh_db._translate_sql_for_pg("INSERT OR REPLACE INTO profiles(user_id, name) VALUES(?,?)")
    assert "ON CONFLICT (user_id) DO UPDATE SET name=EXCLUDED.name" in pg_rep and ret2 is False

    pg_ign, _ = nh_db._translate_sql_for_pg("INSERT OR IGNORE INTO favorites(user_id, food_id) VALUES(?,?)")
    assert "ON CONFLICT DO NOTHING" in pg_ign


def test_nutristreak_photo_editor_controls(env):
    c, _ = _signup_and_onboard("ns_photo_ui@example.com")
    html = c.get("/nutristreak").get_data(as_text=True)
    assert 'id="nsZoomRange"' in html
    assert 'id="nsZoomVal"' in html
    assert 'id="nsScaleRange"' in html
    assert 'id="nsRotRange"' in html
    assert 'id="nsPosRange"' in html
    assert 'id="nsPosResetBtn"' in html
    assert 'Reset Layout' in html
    assert 'data-pos="0"' in html and 'data-pos="50"' in html and 'data-pos="100"' in html
    assert 'data-drag-mode="overlay"' in html and 'data-drag-mode="photo"' in html


def test_guest_to_registered_conversion_with_csrf_rotation_and_continue_as_guest(env):
    import nutrition_data as nd

    c = nh_app.app.test_client()
    c.get("/auth")
    with c.session_transaction() as sess:
        hdrs = {"X-CSRF-Token": sess.get("csrf", "")}

    # 1. Start guest session & complete 5-step onboarding + log meal
    rg = c.post("/api/auth/guest", json={}, headers=hdrs).get_json()
    assert rg["ok"] and rg["csrf_token"]
    hdrs = {"X-CSRF-Token": rg["csrf_token"]}
    gsid = rg["guest_sid"]

    assert c.post(
        "/api/profile",
        json={
            "name": "Guest Converter", "age": 27, "gender": "Male", "height": 176, "weight": 72,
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

    # 2. Verify OTP on /auth?save=1, then test "Continue as Guest" AFTER OTP verification -> preserves guest data!
    email = "converted_guest@example.com"
    r_otp = c.post("/api/auth/send-otp", json={"email": email}, headers=hdrs).get_json()
    rv = c.post("/api/auth/verify-otp", json={"email": email, "otp": r_otp["dev_otp"], "purpose": "register"}, headers=hdrs).get_json()
    assert rv["verified"] is True

    # Calling /api/auth/guest or returning to /dashboard keeps the SAME guest session & meals!
    rg_reuse = c.post("/api/auth/guest", json={}, headers=hdrs).get_json()
    assert rg_reuse["guest_sid"] == gsid
    assert rg_reuse["next"] == "/dashboard"
    assert c.get("/api/nutristreak").get_json()["total_active_days"] == 1

    # 3. Now Create Account -> receives rotated csrf_token -> immediately calls /api/guest/transfer (NO 400 Session expired!)
    r_su = c.post(
        "/api/auth/signup",
        json={
            "email": email, "otp": r_otp["dev_otp"], "verificationToken": rv["verification_token"],
            "password": "StrongPassword123", "confirmPassword": "StrongPassword123",
        },
        headers=hdrs,
    )
    assert r_su.status_code == 200
    su_json = r_su.get_json()
    assert su_json["csrf_token"] and su_json["csrf_token"] != hdrs["X-CSRF-Token"]
    new_hdrs = {"X-CSRF-Token": su_json["csrf_token"]}

    r_tr = c.post(
        "/api/guest/transfer",
        json={"transfer_id": "tr_guest_001", "guest_sid": gsid, "is_new_account": True, "return_to": "/dashboard"},
        headers=new_hdrs,
    )
    assert r_tr.status_code == 200
    tr_json = r_tr.get_json()
    assert tr_json["ok"] is True
    assert tr_json["profile_transferred"] is True
    assert tr_json["transferred_meals"] == 1
    assert tr_json["next"] == "/dashboard"  # Goes straight to dashboard without repeating onboarding!
    assert c.get("/api/nutristreak").get_json()["total_active_days"] == 1

    # 4. Logout & Login with converted account -> persists cleanly
    assert c.post("/api/auth/logout", json={}, headers=new_hdrs).status_code == 200
    c2 = nh_app.app.test_client()
    c2.get("/auth")
    with c2.session_transaction() as sess:
        h2 = {"X-CSRF-Token": sess.get("csrf", "")}
    r_li = c2.post("/api/auth/login", json={"email": email, "password": "StrongPassword123"}, headers=h2)
    assert r_li.status_code == 200
    assert r_li.get_json()["user"]["profileCompleted"] is True
    assert r_li.get_json()["next"] == "/dashboard"


def test_language_persistence_across_logout_and_new_device(env):
    email = "lang_persist@example.com"
    c1, hdrs1 = _signup_and_onboard(email, "LangPass123")

    # Switch language to Marathi ("mr") -> persisted in profiles.lang
    r_lang = c1.post("/api/lang", json={"lang": "mr"}, headers=hdrs1)
    assert r_lang.status_code == 200
    assert r_lang.get_json()["lang"] == "mr"

    # Logout and log in from a completely fresh client (simulates another device)
    assert c1.post("/api/auth/logout", json={}, headers=hdrs1).status_code == 200
    c2 = nh_app.app.test_client()
    c2.get("/auth")
    with c2.session_transaction() as sess:
        h2 = {"X-CSRF-Token": sess.get("csrf", "")}
    r_li = c2.post("/api/auth/login", json={"email": email, "password": "LangPass123"}, headers=h2)
    assert r_li.status_code == 200
    with c2.session_transaction() as sess:
        assert sess.get("lang") == "mr"


def test_pg_schema_upsert_unique_violation_and_meal_dedup(env):
    import nutrition_data as nd

    # 1. Verify all SCHEMA_PG DDL statements contain zero SQLite-only keywords
    for stmt in nh_db.SCHEMA_PG:
        up = stmt.upper()
        assert "AUTOINCREMENT" not in up
        assert "PRAGMA" not in up
        assert "REPLACE INTO" not in up

    # 2. Verify bare REPLACE INTO and ON CONFLICT translation
    pg_rep, _ = nh_db._translate_sql_for_pg("REPLACE INTO auth_otps(email, purpose, code_hash) VALUES(?,?,?)")
    assert "ON CONFLICT (email, purpose) DO UPDATE SET code_hash=EXCLUDED.code_hash" in pg_rep
    assert "%s" in pg_rep

    # 3. Verify backend-agnostic unique-violation detection (SQLite + PostgreSQL SQLSTATE 23505)
    class FakePgUniqueViolation(Exception):
        sqlstate = "23505"

    assert nh_db.is_unique_violation(FakePgUniqueViolation("duplicate key value violates unique constraint")) is True
    assert nh_db.is_unique_violation(ValueError("unrelated error")) is False

    # 4. Verify duplicate meal submission_id is safely deduplicated
    c, hdrs = _signup_and_onboard("dedup_meal@example.com", "DedupPass123")
    payload = {"meal_time": "b", "items": [{"source": "db", "id": nd.FOODS[0]["id"], "qty": 1}], "idempotency_key": "same-key-99"}
    r1 = c.post("/api/meals", json=payload, headers=hdrs)
    r2 = c.post("/api/meals", json=payload, headers=hdrs)
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.get_json()["id"] == r2.get_json()["id"]
