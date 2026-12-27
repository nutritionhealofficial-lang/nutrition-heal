"""Regression tests for Authentication, Contact Email, Password Toggles,
Header Profile Dropdown, Global Theme Toggle, Softer Light Mode & i18n."""
import os
import re
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

FLASK_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if FLASK_DIR not in sys.path:
    sys.path.insert(0, FLASK_DIR)
os.environ.setdefault("DATABASE_PATH", os.path.join(tempfile.mkdtemp(), "test_auth_profile.db"))

import app as A  # noqa: E402
from i18n import TEXT as I18N_TEXT  # noqa: E402


class TestAuthContactProfileTheme(unittest.TestCase):
    def setUp(self):
        A.app.config["TESTING"] = True
        A.SHOW_OTP = True
        A._AUTH_RATE.clear()
        self.client = A.app.test_client()
        self.client.get("/auth")
        with self.client.session_transaction() as ss:
            ss.setdefault("csrf", "tok_auth_suite")
            self.headers = {"X-CSRF-Token": ss["csrf"]}

    def _new_client(self):
        c = A.app.test_client()
        c.get("/auth")
        with c.session_transaction() as ss:
            ss.setdefault("csrf", "tok_auth_other")
            hdrs = {"X-CSRF-Token": ss["csrf"]}
        return c, hdrs

    def test_01_contact_email_on_landing_page(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('href="mailto:nutritionheal.team@gmail.com"', html)
        self.assertIn("nutritionheal.team@gmail.com", html)
        self.assertNotIn("hello@example.com", html)

    def test_02_signup_otp_verification_and_duplicate_email_blocks_otp(self):
        email = f"newuser_{int(time.time() * 1000)}@example.com"

        # 1. Send OTP for new email -> succeeds
        with patch.object(A, "send_otp_email") as m_mail:
            r_send = self.client.post("/api/auth/send-otp", json={"email": f"  {email.upper()}  "}, headers=self.headers)
        self.assertEqual(r_send.status_code, 200, r_send.get_json())
        self.assertEqual(m_mail.call_count, 1)
        otp = r_send.get_json()["dev_otp"]

        # 2. Wrong OTP fails verification
        r_bad = self.client.post("/api/auth/verify-otp", json={"email": email, "otp": "000000", "purpose": "register"}, headers=self.headers)
        self.assertEqual(r_bad.status_code, 400)
        self.assertFalse(r_bad.get_json().get("verified"))

        # 3. Reset purpose cannot verify a register OTP
        r_wrong_p = self.client.post("/api/auth/verify-otp", json={"email": email, "otp": otp, "purpose": "reset"}, headers=self.headers)
        self.assertEqual(r_wrong_p.status_code, 400)

        # 4. Valid OTP verifies & returns single-use token; repeat verify rejected
        r_ok = self.client.post("/api/auth/verify-otp", json={"email": email, "otp": otp, "purpose": "register"}, headers=self.headers)
        self.assertEqual(r_ok.status_code, 200, r_ok.get_json())
        vtok = r_ok.get_json()["verification_token"]
        self.assertTrue(vtok)
        r_rep = self.client.post("/api/auth/verify-otp", json={"email": email, "otp": otp, "purpose": "register"}, headers=self.headers)
        self.assertEqual(r_rep.status_code, 400)

        # 5. Weak password or mismatched confirm rejected
        r_weak = self.client.post("/api/auth/signup", json={
            "email": email, "verificationToken": vtok, "password": "abcdefgh", "confirmPassword": "abcdefgh",
        }, headers=self.headers)
        self.assertEqual(r_weak.status_code, 400)

        # 6. Valid signup creates account
        r_up = self.client.post("/api/auth/signup", json={
            "email": email, "verificationToken": vtok, "password": "StrongPass1", "confirmPassword": "StrongPass1",
        }, headers=self.headers)
        self.assertEqual(r_up.status_code, 200, r_up.get_json())

        # 7. Duplicate email (mixed case + whitespace) on /send-otp MUST NOT send OTP!
        c2, h2 = self._new_client()
        with patch.object(A, "send_otp_email") as m_mail_dup:
            r_dup = c2.post("/api/auth/send-otp", json={"email": f"  {email.upper()}  "}, headers=h2)
        self.assertEqual(r_dup.status_code, 409)
        self.assertEqual(m_mail_dup.call_count, 0)
        j_dup = r_dup.get_json()
        self.assertTrue(j_dup.get("already_registered"))
        self.assertIn("already registered", j_dup["message"].lower())

        # 8. Direct /signup with duplicate email never overwrites account
        r_dup2 = c2.post("/api/auth/signup", json={
            "email": email, "otp": "123456", "password": "OtherPass9", "confirmPassword": "OtherPass9",
        }, headers=h2)
        self.assertEqual(r_dup2.status_code, 409)

    def test_03_expired_otp_rejected_and_resend_resets_state(self):
        email = f"expire_{int(time.time() * 1000)}@example.com"
        with patch.object(A, "send_otp_email"):
            r1 = self.client.post("/api/auth/send-otp", json={"email": email}, headers=self.headers)
        self.assertEqual(r1.status_code, 200)
        otp = r1.get_json()["dev_otp"]
        with A.app.app_context():
            A.run("UPDATE auth_otps SET expires_at=? WHERE email=? AND purpose='register'", (time.time() - 5, email))
        r_exp = self.client.post("/api/auth/verify-otp", json={"email": email, "otp": otp, "purpose": "register"}, headers=self.headers)
        self.assertEqual(r_exp.status_code, 400)
        self.assertIn("expired", r_exp.get_json()["message"].lower())

    def test_04_forgot_password_recovery_session_invalidation_and_data_preserved(self):
        email = f"recover_{int(time.time() * 1000)}@example.com"
        # Create user, complete profile, and log a meal
        with patch.object(A, "send_otp_email"):
            r_s = self.client.post("/api/auth/send-otp", json={"email": email}, headers=self.headers)
        otp1 = r_s.get_json()["dev_otp"]
        r_v1 = self.client.post("/api/auth/verify-otp", json={"email": email, "otp": otp1, "purpose": "register"}, headers=self.headers)
        self.client.post("/api/auth/signup", json={
            "email": email, "verificationToken": r_v1.get_json()["verification_token"],
            "password": "OldPassword1", "confirmPassword": "OldPassword1",
        }, headers=self.headers)
        with self.client.session_transaction() as ss:
            self.headers = {"X-CSRF-Token": ss["csrf"]}
        self.client.post("/api/profile", json={
            "name": "Shriraj Tester", "age": 25, "gender": "Male", "height": 175, "weight": 70,
            "goal": "Maintain Health", "diet": ["Vegetarian"], "activity": "Moderately Active", "water": "2 - 3 L",
        }, headers=self.headers)
        self.client.post("/api/meals", json={"meal_time": "b", "items": [{"id": "poha", "qty": 1}]}, headers=self.headers)

        # Open a second active session for the same user (Device B)
        dev_b, hdr_b = self._new_client()
        r_lb = dev_b.post("/api/auth/login", json={"email": email, "password": "OldPassword1"}, headers=hdr_b)
        self.assertEqual(r_lb.status_code, 200)
        self.assertEqual(dev_b.get("/api/auth/me").status_code, 200)

        # Unregistered email is rejected with 404, sends NO OTP, and creates NO user
        c_rec, h_rec = self._new_client()
        with patch.object(A, "send_otp_email") as m_none:
            r_unreg = c_rec.post("/api/auth/forgot-password", json={"email": "nobody_here_999@example.com"}, headers=h_rec)
        self.assertEqual(r_unreg.status_code, 404)
        self.assertEqual(m_none.call_count, 0)
        self.assertTrue(r_unreg.get_json().get("not_registered"))
        self.assertEqual(r_unreg.get_json()["message"], "This email address is not registered.")

        # Registered email receives reset OTP -> verify -> reset password
        with patch.object(A, "send_otp_email") as m_rst:
            r_fp = c_rec.post("/api/auth/forgot-password", json={"email": email}, headers=h_rec)
        self.assertEqual(r_fp.status_code, 200)
        self.assertEqual(m_rst.call_count, 1)
        self.assertEqual(r_fp.get_json()["message"], "A verification OTP has been sent to your registered email.")
        rst_otp = r_fp.get_json()["dev_otp"]

        r_vr = c_rec.post("/api/auth/verify-otp", json={"email": email, "otp": rst_otp, "purpose": "reset"}, headers=h_rec)
        self.assertEqual(r_vr.status_code, 200)
        rst_tok = r_vr.get_json()["verification_token"]

        r_rst = c_rec.post("/api/auth/reset-password", json={
            "email": email, "verificationToken": rst_tok,
            "newPassword": "NewPassword9", "confirmPassword": "NewPassword9",
        }, headers=h_rec)
        self.assertEqual(r_rst.status_code, 200, r_rst.get_json())
        self.assertEqual(r_rst.get_json()["message"], "Your password has been reset successfully. Please log in.")

        # Existing sessions (self.client & dev_b) MUST be invalidated!
        self.assertEqual(dev_b.get("/api/auth/me").status_code, 401)
        self.assertEqual(self.client.get("/api/auth/me").status_code, 401)

        # Old password rejected; new password succeeds; profile & meals preserved!
        c_new, h_new = self._new_client()
        self.assertEqual(c_new.post("/api/auth/login", json={"email": email, "password": "OldPassword1"}, headers=h_new).status_code, 401)
        r_ok_login = c_new.post("/api/auth/login", json={"email": email, "password": "NewPassword9"}, headers=h_new)
        self.assertEqual(r_ok_login.status_code, 200)
        prof = c_new.get("/api/profile").get_json()["profile"]
        self.assertEqual(prof["name"], "Shriraj Tester")
        sm = c_new.get("/api/summary").get_json()
        self.assertGreater(sm["consumed"]["kcal"], 0)

    def test_05_password_svg_toggles_and_header_profile_dropdown_and_guest(self):
        # Auth page has 5 SVG password eye toggles and no emoji eye characters
        auth_html = self.client.get("/auth").get_data(as_text=True)
        self.assertEqual(auth_html.count("pw-eye-btn"), 5)
        self.assertEqual(auth_html.count("pw-ico-eye-off"), 5)
        self.assertNotIn("&#128065;", auth_html)
        self.assertIn("sDupErr", auth_html)
        self.assertIn("sVerifyBtn", auth_html)
        self.assertIn("rVerifyBtn", auth_html)
        self.assertIn('id="authThemeToggle"', auth_html)

        # Guest user dropdown shows Guest User + Login/Sign Up (no bell, no fabricated email)
        c_guest, _ = self._new_client()
        c_guest.get("/demo")
        dash_g = c_guest.get("/dashboard").get_data(as_text=True)
        self.assertNotIn("bell-btn", dash_g)
        self.assertNotIn("bell-dot", dash_g)
        self.assertIn("prof-trigger", dash_g)
        self.assertIn("Guest User", dash_g)
        self.assertIn("Login / Sign Up", dash_g)

        # Registered user dropdown shows actual full name & email + Edit Profile + Logout, and Settings has 3 SVG password toggles
        email = f"prof_{int(time.time() * 1000)}@example.com"
        c_reg, h_reg = self._new_client()
        with patch.object(A, "send_otp_email"):
            otp = c_reg.post("/api/auth/send-otp", json={"email": email}, headers=h_reg).get_json()["dev_otp"]
        vtok = c_reg.post("/api/auth/verify-otp", json={"email": email, "otp": otp, "purpose": "register"}, headers=h_reg).get_json()["verification_token"]
        c_reg.post("/api/auth/signup", json={
            "email": email, "verificationToken": vtok, "password": "RegPassword1", "confirmPassword": "RegPassword1",
        }, headers=h_reg)
        with c_reg.session_transaction() as ss:
            h_reg = {"X-CSRF-Token": ss["csrf"]}
        c_reg.post("/api/profile", json={
            "name": "Aarav Kulkarni", "age": 27, "gender": "Male", "height": 176, "weight": 72,
            "goal": "Maintain Health", "diet": ["Vegetarian"], "activity": "Moderately Active", "water": "2 - 3 L",
        }, headers=h_reg)

        dash_r = c_reg.get("/dashboard").get_data(as_text=True)
        self.assertIn("Aarav Kulkarni", dash_r)
        self.assertIn(email, dash_r)
        self.assertIn("Edit Profile", dash_r)
        self.assertIn("prof-logout", dash_r)
        self.assertNotIn("bell-btn", dash_r)

        sett_html = c_reg.get("/settings").get_data(as_text=True)
        self.assertEqual(sett_html.count("pw-eye-btn"), 3)

    def test_06_global_theme_toggle_every_page_softer_light_mode_and_i18n(self):
        c, h = self._new_client()
        c.get("/demo")
        pages = [
            "/", "/auth", "/onboarding", "/dashboard", "/my-dashboard", "/history",
            "/goals", "/settings", "/fasting", "/recipes", "/remedy",
            "/analysis/log", "/analysis/gap", "/analysis/recommendations", "/analysis/overview",
        ]
        for path in pages:
            html = c.get(path, follow_redirects=True).get_data(as_text=True)
            self.assertEqual(html.count("data-theme-toggle"), 1, f"Expected exactly 1 top-right theme toggle on {path}")
            self.assertIn("ico-sun-svg", html, f"Missing Sun SVG on {path}")
            self.assertIn("ico-moon-svg", html, f"Missing Moon SVG on {path}")
            self.assertNotIn("bell-btn", html, f"Bell still present on {path}")

        # Verify softer light-mode CSS tokens & zero global brightness filter
        rv_css = c.get("/static/css/style.css")
        css = rv_css.get_data(as_text=True)
        rv_css.close()
        self.assertIn("--bg:#e7efe7", css)
        self.assertIn("--card:#f2f5f2", css)
        self.assertNotIn("filter: brightness(", css)

        # Verify all new keys translated in all 4 languages without raw HTML entities
        ent_pat = re.compile(r"&#\d{3,};|&#x[0-9a-fA-F]+;")
        new_keys = (
            "send_otp", "verify_email", "verified_ok", "email_already_reg_line1",
            "forgot_pw", "reset_pw_btn", "reset_pw_success", "edit_profile", "guest_user", "login_signup",
        )
        for lang in ("en", "hi", "mr", "gu"):
            for k in new_keys:
                self.assertIn(k, I18N_TEXT[lang], f"Missing {k} in {lang}")
                self.assertIsNone(ent_pat.search(I18N_TEXT[lang][k]))


if __name__ == "__main__":
    unittest.main()
