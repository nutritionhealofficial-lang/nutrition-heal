import os
import sys
import time

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import app as nh_app
import db as nh_db
import i18n
import nutrition_data as nd


@pytest.fixture
def env(tmp_path, monkeypatch):
    db_file = str(tmp_path / "test_guest_reset.db")
    monkeypatch.setattr(nh_app, "DB_PATH", db_file)
    monkeypatch.setattr(nh_app, "SHOW_OTP", True)
    nh_app._AUTH_RATE.clear()
    nh_db.init(db_file)
    nh_app.app.config["TESTING"] = True
    nh_app.app.config["SECRET_KEY"] = "test-guest-reset-secret"
    return db_file


def _new_client_csrf():
    c = nh_app.app.test_client()
    c.get("/auth")
    with c.session_transaction() as sess:
        csrf = sess.get("csrf", "")
    return c, {"X-CSRF-Token": csrf}


def _complete_guest_onboarding(c, hdrs):
    r = c.post("/api/auth/guest", json={}, headers=hdrs)
    assert r.status_code == 200
    with c.session_transaction() as sess:
        assert sess.permanent is False
        csrf = sess.get("csrf", "")
    hdrs = {"X-CSRF-Token": csrf}
    prof = {
        "name": "Guest Tester",
        "age": 25,
        "gender": "Male",
        "height": 176,
        "weight": 72,
        "goal": "Maintain Health",
        "diet": ["Vegetarian"],
        "activity": "Moderately Active",
        "water": "2 - 3 L",
        "allergies": "",
        "notes": "",
        "meal_routine": ["b", "l", "d"],
        "tz": "Asia/Kolkata",
    }
    rp = c.post("/api/profile", json=prof, headers=hdrs)
    assert rp.status_code == 200, rp.get_data(as_text=True)
    return hdrs, r.get_json()


def test_guest_mode_temporary_storage_expiry_and_save_button_visibility(env):
    c, hdrs = _new_client_csrf()
    hdrs, g_meta = _complete_guest_onboarding(c, hdrs)
    gsid = g_meta["guest_sid"]
    assert g_meta["expires_at"] <= time.time() + 86405

    # Log a DB dish + an AI dish with sugar & null added_sugar
    f0 = next(x for x in nd.FOODS if x.get("sugar") is not None)
    rm = c.post(
        "/api/meals",
        json={
            "meal_time": "b",
            "items": [
                {"source": "db", "id": f0["id"], "qty": 1},
                {
                    "source": "ai", "id": "ai_g1", "name": "Masala Chai", "qty": 1, "grams": 150,
                    "kcal": 95, "protein": 3, "carbs": 14, "fats": 3, "fiber": 0,
                    "sugar": 10.5, "added_sugar": None, "calcium": 80, "iron": 0.1, "vitc": 0,
                },
            ],
            "idempotency_key": "guest_meal_1",
        },
        headers=hdrs,
    )
    assert rm.status_code == 200

    # Zero permanent rows written to users, profiles, meals, or day_plans
    with nh_app.app.app_context():
        assert nh_app.q1("SELECT COUNT(*) AS n FROM users")["n"] == 0
        assert nh_app.q1("SELECT COUNT(*) AS n FROM profiles")["n"] == 0
        assert nh_app.q1("SELECT COUNT(*) AS n FROM meals")["n"] == 0
        assert nh_app.q1("SELECT COUNT(*) AS n FROM day_plans")["n"] == 0
        assert nh_app.q1("SELECT COUNT(*) AS n FROM guest_sessions")["n"] == 1

    # Save button MUST be visible across all nutrition-status screens for guests
    for path in (
        "/dashboard",
        "/my-dashboard",
        "/history",
        "/goals",
        "/analysis/overview?meal_time=b",
        "/analysis/gap?meal_time=b",
        "/analysis/recommendations?meal_time=b",
    ):
        resp = c.get(path)
        assert resp.status_code == 200, f"{path} failed"
        assert "data-guest-save-btn" in resp.get_data(as_text=True), f"Save button missing on {path}"

    # Refreshing preserves guest state via /api/guest/state
    st = c.get("/api/guest/state").get_json()
    assert st["is_guest"] is True
    assert len(st["state"]["meals"]) == 1

    # Fresh browser session starts with no previous guest nutrition data
    c2, _ = _new_client_csrf()
    assert c2.get("/api/guest/state").get_json()["is_guest"] is False
    assert c2.get("/dashboard", follow_redirects=False).status_code in (301, 302)

    # Simulate 24h expiry -> automatic cleanup removes expired guest session gracefully
    with nh_app.app.app_context():
        nh_app.run("UPDATE guest_sessions SET expires_at=? WHERE sid=?", (time.time() - 5, gsid))
    assert c.get("/api/guest/state").get_json()["is_guest"] is False
    with nh_app.app.app_context():
        assert nh_app.q1("SELECT COUNT(*) AS n FROM guest_sessions")["n"] == 0


def test_guest_transfer_new_account_idempotency_and_redirect_safety(env):
    c, hdrs = _new_client_csrf()
    hdrs, g_meta = _complete_guest_onboarding(c, hdrs)
    f0 = next(x for x in nd.FOODS if x.get("sugar") is not None)
    assert c.post(
        "/api/meals",
        json={"meal_time": "b", "items": [{"source": "db", "id": f0["id"], "qty": 2}], "idempotency_key": "gm_new"},
        headers=hdrs,
    ).status_code == 200
    snap = c.get("/api/guest/state").get_json()

    # Unauthenticated / guest transfer MUST be rejected
    assert c.post(
        "/api/guest/transfer",
        json={"transfer_id": "tx_unauth", "guest_data": snap["state"]},
        headers=hdrs,
    ).status_code == 401

    # Register a new account via existing OTP flow
    em = "newguest@example.com"
    r_otp = c.post("/api/auth/send-otp", json={"email": em}, headers=hdrs).get_json()
    rv = c.post("/api/auth/verify-otp", json={"email": em, "otp": r_otp["dev_otp"], "purpose": "register"}, headers=hdrs).get_json()
    rs = c.post(
        "/api/auth/signup",
        json={
            "email": em, "otp": r_otp["dev_otp"], "verificationToken": rv["verification_token"],
            "password": "Password123", "confirmPassword": "Password123", "rememberMe": True,
        },
        headers=hdrs,
    )
    assert rs.status_code == 200
    with c.session_transaction() as sess:
        hdrs = {"X-CSRF-Token": sess["csrf"]}

    # Tamper browser targets in payload -> backend MUST recalculate server-side and ignore tampered values
    tampered_state = dict(snap["state"], targets={"kcal": 99999})
    rt = c.post(
        "/api/guest/transfer",
        json={
            "transfer_id": "tx_new_001",
            "guest_sid": snap["guest_sid"],
            "guest_data": tampered_state,
            "is_new_account": True,
            "return_to": "/my-dashboard",
        },
        headers=hdrs,
    )
    assert rt.status_code == 200, rt.get_data(as_text=True)
    td = rt.get_json()
    assert td["ok"] is True
    assert td["profile_transferred"] is True
    assert td["transferred_meals"] == 1
    assert td["next"] == "/my-dashboard"
    assert td["message"] == "Your data has been saved."

    # Verify recalculated kcal (2x f0) & recalculated targets (not 99999)
    sm = c.get("/api/summary").get_json()
    assert sm["targets"]["kcal"] < 5000
    assert abs(sm["consumed"]["kcal"] - (f0["kcal"] * 2)) < 1.0

    # Idempotency: repeat transfer with same transfer_id -> zero duplicates
    rt2 = c.post(
        "/api/guest/transfer",
        json={"transfer_id": "tx_new_001", "guest_data": tampered_state, "is_new_account": True, "return_to": "https://evil.com/phish"},
        headers=hdrs,
    ).get_json()
    assert rt2["already_transferred"] is True
    assert rt2["next"] == "/dashboard"  # Unsafe external redirect blocked!
    with nh_app.app.app_context():
        assert nh_app.q1("SELECT COUNT(*) AS n FROM meals")["n"] == 1

    # Save button MUST be hidden for authenticated users across all pages
    for path in ("/dashboard", "/my-dashboard", "/history", "/goals", "/analysis/overview?meal_time=b"):
        html = c.get(path).get_data(as_text=True)
        assert "data-guest-save-btn" not in html, f"Save button leaked to authenticated user on {path}"


def test_guest_transfer_existing_account_merges_meals_without_overwriting_profile(env):
    # Create an existing onboarded account with an existing meal
    c1, h1 = _new_client_csrf()
    em = "existing@example.com"
    r_otp = c1.post("/api/auth/send-otp", json={"email": em}, headers=h1).get_json()
    rv = c1.post("/api/auth/verify-otp", json={"email": em, "otp": r_otp["dev_otp"], "purpose": "register"}, headers=h1).get_json()
    assert c1.post(
        "/api/auth/signup",
        json={
            "email": em, "otp": r_otp["dev_otp"], "verificationToken": rv["verification_token"],
            "password": "Password123", "confirmPassword": "Password123",
        },
        headers=h1,
    ).status_code == 200
    with c1.session_transaction() as sess:
        h1 = {"X-CSRF-Token": sess["csrf"]}
    assert c1.post(
        "/api/profile",
        json={
            "name": "Original Owner", "age": 32, "gender": "Female", "height": 162, "weight": 58,
            "goal": "Maintain Health", "diet": ["Vegetarian"], "activity": "Lightly Active",
            "water": "2 - 3 L", "meal_routine": ["b", "l", "d"],
        },
        headers=h1,
    ).status_code == 200
    f_existing = nd.FOODS[0]
    f_guest = nd.FOODS[1]
    assert c1.post("/api/meals", json={"meal_time": "b", "items": [{"source": "db", "id": f_existing["id"], "qty": 1}]}, headers=h1).status_code == 200
    orig_target_kcal = c1.get("/api/summary").get_json()["targets"]["kcal"]

    # Now a guest logs a different meal and logs into the existing account to save
    cg, hg = _new_client_csrf()
    hg, _ = _complete_guest_onboarding(cg, hg)
    assert cg.post("/api/meals", json={"meal_time": "l", "items": [{"source": "db", "id": f_guest["id"], "qty": 1}]}, headers=hg).status_code == 200
    gsnap = cg.get("/api/guest/state").get_json()

    assert cg.post("/api/auth/login", json={"email": em, "password": "Password123"}, headers=hg).status_code == 200
    with cg.session_transaction() as sess:
        hg = {"X-CSRF-Token": sess["csrf"]}

    rt = cg.post(
        "/api/guest/transfer",
        json={
            "transfer_id": "tx_merge_001",
            "guest_sid": gsnap["guest_sid"],
            "guest_data": gsnap["state"],
            "is_new_account": False,
            "return_to": "/analysis/overview?meal_time=l",
        },
        headers=hg,
    ).get_json()
    assert rt["ok"] is True
    assert rt["profile_transferred"] is False
    assert rt["transferred_meals"] == 1
    assert rt["next"] == "/analysis/overview?meal_time=l"

    # Existing profile & targets preserved; both meals merged
    prof = cg.get("/api/profile").get_json()["profile"]
    assert prof["name"] == "Original Owner"
    sm = cg.get("/api/summary").get_json()
    assert sm["targets"]["kcal"] == orig_target_kcal
    assert abs(sm["consumed"]["kcal"] - (f_existing["kcal"] + f_guest["kcal"])) < 1.0


def test_three_step_reset_password_ui_and_security(env):
    c, hdrs = _new_client_csrf()
    auth_html = c.get("/auth").get_data(as_text=True)
    # Sequential 3-step structure: Step 1 visible, Step 2 & 3 hidden initially
    assert 'id="rStep1"' in auth_html
    assert 'id="rStep2" class="hidden"' in auth_html
    assert 'id="rStep3" class="hidden"' in auth_html
    assert 'id="rChangeEmailBtn"' in auth_html
    assert 'id="rResendBtn"' in auth_html
    assert 'id="rNotRegErr"' in auth_html
    assert 'id="rCreateAcctLink"' in auth_html
    assert "This email address is not registered." in auth_html
    assert "Create an account" in auth_html
    assert "If this email is registered, an OTP has been sent to it." not in auth_html

    # Register user first
    em = "resetuser@example.com"
    r_otp = c.post("/api/auth/send-otp", json={"email": em}, headers=hdrs).get_json()
    rv = c.post("/api/auth/verify-otp", json={"email": em, "otp": r_otp["dev_otp"], "purpose": "register"}, headers=hdrs).get_json()
    assert c.post(
        "/api/auth/signup",
        json={"email": em, "otp": r_otp["dev_otp"], "verificationToken": rv["verification_token"],
              "password": "OldPassword1", "confirmPassword": "OldPassword1"},
        headers=hdrs,
    ).status_code == 200

    # Keep an active session client to verify session invalidation after reset
    c_old = nh_app.app.test_client()
    c_old.get("/auth")
    with c_old.session_transaction() as sess:
        h_old = {"X-CSRF-Token": sess["csrf"]}
    assert c_old.post("/api/auth/login", json={"email": em, "password": "OldPassword1"}, headers=h_old).status_code == 200
    assert c_old.get("/api/auth/me").status_code == 200

    # Step 1: invalid email -> 400; unregistered email -> 404 (no OTP generated); registered email -> 200 + OTP
    c_rst, h_rst = _new_client_csrf()
    assert c_rst.post("/api/auth/forgot-password", json={"email": "bad-email"}, headers=h_rst).status_code == 400
    r_unreg = c_rst.post("/api/auth/forgot-password", json={"email": "nobody@example.com"}, headers=h_rst)
    assert r_unreg.status_code == 404
    j_unreg = r_unreg.get_json()
    assert j_unreg.get("not_registered") is True
    assert j_unreg.get("message") == "This email address is not registered."
    assert "dev_otp" not in j_unreg
    with nh_app.app.app_context():
        assert nh_app.q1("SELECT COUNT(*) AS n FROM auth_otps WHERE email='nobody@example.com'")["n"] == 0

    # OTP delivery failure -> 502 and deletes unsent OTP so user can retry immediately
    from unittest import mock
    orig_show = nh_app.SHOW_OTP
    nh_app.SHOW_OTP = False
    try:
        with mock.patch.object(nh_app, "send_otp_email", side_effect=RuntimeError("SMTP down")):
            r_fail = c_rst.post("/api/auth/forgot-password", json={"email": em}, headers=h_rst)
        assert r_fail.status_code == 502
        with nh_app.app.app_context():
            assert nh_app.q1("SELECT COUNT(*) AS n FROM auth_otps WHERE email=? AND purpose='reset'", (em,))["n"] == 0
    finally:
        nh_app.SHOW_OTP = orig_show

    r_fp_resp = c_rst.post("/api/auth/forgot-password", json={"email": em}, headers=h_rst)
    assert r_fp_resp.status_code == 200
    r_fp = r_fp_resp.get_json()
    assert r_fp["message"] == "A verification OTP has been sent to your registered email."
    otp = r_fp["dev_otp"]

    # Step 2: wrong OTP fails; valid OTP succeeds & issues token
    assert c_rst.post("/api/auth/verify-otp", json={"email": em, "otp": "000000", "purpose": "reset"}, headers=h_rst).status_code == 400
    r_ver = c_rst.post("/api/auth/verify-otp", json={"email": em, "otp": otp, "purpose": "reset"}, headers=h_rst).get_json()
    assert r_ver["verified"] is True
    vtok = r_ver["verification_token"]

    # Step 3: mismatched passwords fail; valid new password succeeds without old password
    assert c_rst.post(
        "/api/auth/reset-password",
        json={"email": em, "verificationToken": vtok, "newPassword": "NewPassword9", "confirmPassword": "Wrong"},
        headers=h_rst,
    ).status_code == 400

    r_done = c_rst.post(
        "/api/auth/reset-password",
        json={"email": em, "verificationToken": vtok, "newPassword": "NewPassword9", "confirmPassword": "NewPassword9"},
        headers=h_rst,
    )
    assert r_done.status_code == 200

    # Single-use token cannot be reused
    assert c_rst.post(
        "/api/auth/reset-password",
        json={"email": em, "verificationToken": vtok, "newPassword": "AnotherPass9", "confirmPassword": "AnotherPass9"},
        headers=h_rst,
    ).status_code == 400

    # Previous session MUST be invalidated
    assert c_old.get("/api/auth/me").status_code == 401

    # Login with new password works
    c_new, h_new = _new_client_csrf()
    assert c_new.post("/api/auth/login", json={"email": em, "password": "NewPassword9"}, headers=h_new).status_code == 200


def test_four_language_translations_for_guest_save_and_reset():
    keys = (
        "save_data_btn", "guest_save_hint", "save_auth_banner", "continue_as_guest",
        "data_saved_ok", "change_email", "resend_otp",
        "reset_step1_sub", "reset_step2_sub", "reset_step3_sub",
        "email_not_registered", "create_account_link", "reset_otp_sent_ok",
    )
    for lang in ("en", "hi", "mr", "gu"):
        for k in keys:
            val = i18n.t(k, lang)
            assert val and val != k, f"Missing translation {lang}.{k}"
