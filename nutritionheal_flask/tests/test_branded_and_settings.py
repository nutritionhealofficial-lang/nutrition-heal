"""Acceptance tests for Branded Packaged-Food Recognition, Intelligent Portion Estimation,
Normalized Nutrition Calculations, and Mobile Settings & Profile Target Card Fix."""
import base64
import json
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

FLASK_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if FLASK_DIR not in sys.path:
    sys.path.insert(0, FLASK_DIR)
os.environ.setdefault("DATABASE_PATH", os.path.join(tempfile.mkdtemp(), "test_branded_settings.db"))

import ai_providers  # noqa: E402
import app as A  # noqa: E402
import nutrition_data as nd  # noqa: E402
import vision  # noqa: E402


def _img(seed: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + seed * 32).decode("ascii")


def _resp(status=200, json_obj=None, text=""):
    r = MagicMock()
    r.status_code = status
    r.headers = {}
    r.text = text or (json.dumps(json_obj) if json_obj is not None else "")
    if json_obj is not None:
        r.json.return_value = json_obj
    else:
        r.json.side_effect = ValueError("No JSON")
    return r


def _gemini_ok(payload, model="gemini-3.6-flash"):
    return _resp(200, {
        "model": model,
        "usageMetadata": {"totalTokenCount": 1400},
        "candidates": [{"content": {"parts": [{"text": json.dumps(payload)}]}}],
    })


def _groq_ok(payload, model="qwen/qwen3.8-27b"):
    return _resp(200, {
        "model": model,
        "usage": {"total_tokens": 1200},
        "choices": [{"message": {"content": json.dumps(payload)}}],
    })


class TestBrandedScanningAndMobileSettings(unittest.TestCase):
    def setUp(self):
        vision.reset_scan_caches()
        A._SCAN_RATE.clear()
        A._MEAL_IDEMP.clear()
        A.app.config["TESTING"] = True
        self.client = A.app.test_client()
        self.client.get("/demo")
        with self.client.session_transaction() as ss:
            ss.setdefault("csrf", "tok_branded")
            self.headers = {"X-CSRF-Token": ss["csrf"]}

    def tearDown(self):
        vision.reset_scan_caches()

    def test_01_popular_brands_independent_lays_vs_balaji_and_packet_weight(self):
        """Lay's and Balaji evaluated independently with full branded names, distinct nutrition & packet weight."""
        env = {"GEMINI_API_KEY": "AIzaFakeKeyTest123456", "GEMINI_MODELS": ""}
        payload = {
            "is_food": True,
            "items": [
                {
                    "name": "Potato Chips",
                    "brand": "Lay's",
                    "variant": "American Style Cream & Onion",
                    "is_packaged": True,
                    "estimate_basis": "product_specific",
                    "scale_basis": "packet_weight",
                    "packet_net_weight_g": 52,
                    "grams": 52,
                    "unit_type": "g",
                    "confidence": 0.94,
                    "per_100g": {"calories": 532, "protein_g": 7.0, "carbs_g": 52.0, "fat_g": 33.0, "fiber_g": 4.2, "calcium_mg": None, "iron_mg": None, "vitamin_c_mg": None},
                },
                {
                    "name": "Wafers",
                    "brand": "Balaji",
                    "variant": "Simply Salted",
                    "is_packaged": True,
                    "estimate_basis": "product_specific",
                    "scale_basis": "packet_weight",
                    "packet_net_weight_g": 40,
                    "grams": 40,
                    "unit_type": "g",
                    "confidence": 0.92,
                    "per_100g": {"calories": 556, "protein_g": 6.5, "carbs_g": 50.0, "fat_g": 36.5, "fiber_g": 3.5, "calcium_mg": None, "iron_mg": None, "vitamin_c_mg": None},
                },
            ],
        }
        with patch.dict(os.environ, env, clear=False), patch("ai_providers.requests.post", return_value=_gemini_ok(payload)):
            r = self.client.post("/api/scan", json={"image": _img(b"lb1")}, headers=self.headers)
        self.assertEqual(r.status_code, 200, r.get_json())
        items = r.get_json()["items"]
        self.assertEqual(len(items), 2)
        lays, balaji = items[0], items[1]
        self.assertIn("Lay's", lays["name"])
        self.assertIn("American Style Cream & Onion", lays["name"])
        self.assertEqual(lays["source_label"], "AI product estimate")
        self.assertEqual(lays["packet_net_weight_g"], 52.0)
        self.assertAlmostEqual(lays["kcal"], 532 * 52 / 100.0, delta=0.5)
        self.assertIsNone(lays["calcium"])

        self.assertIn("Balaji", balaji["name"])
        self.assertIn("Simply Salted", balaji["name"])
        self.assertAlmostEqual(balaji["kcal"], 556 * 40 / 100.0, delta=0.5)
        self.assertNotEqual(lays["per_100g"]["kcal"], balaji["per_100g"]["kcal"])

        # Detected Meal UI displays branded name, estimate badge & Pack weight
        det_html = self.client.get("/analysis/detected").get_data(as_text=True)
        self.assertIn("Lay&#39;s", det_html if "Lay&#39;s" in det_html else "Lay's")
        self.assertIn("AI product estimate", det_html)
        self.assertIn("packet_net_weight_g", det_html)

    def test_02_unfamiliar_brand_vs_unbranded_transparent_packet_and_groq_path(self):
        """Unfamiliar brand keeps name + category_based nutrition; unbranded transparent packet never invents brand."""
        env = {"GEMINI_API_KEY": "", "GROQ_API_KEY": "gsk_FakeGroqTest123456"}
        payload = {
            "is_food": True,
            "items": [
                {
                    "name": "Banana Chips",
                    "brand": "Shree Ganesh Snacks",
                    "variant": "Black Pepper",
                    "is_packaged": True,
                    "estimate_basis": "category_based",
                    "scale_basis": "packet_weight",
                    "packet_net_weight_g": 100,
                    "grams": 50,
                    "unit_type": "g",
                    "confidence": 0.85,
                    "per_100g": {"calories": 519, "protein_g": 2.3, "carbs_g": 58.0, "fat_g": 31.0, "fiber_g": 7.0, "calcium_mg": None, "iron_mg": None, "vitamin_c_mg": None},
                },
                {
                    "name": "Potato Chips",
                    "brand": None,
                    "variant": None,
                    "is_packaged": True,
                    "estimate_basis": "category_based",
                    "scale_basis": "standard_serving",
                    "packet_net_weight_g": None,
                    "grams": 30,
                    "unit_type": "g",
                    "confidence": 0.82,
                    "per_100g": {"calories": 536, "protein_g": 7.0, "carbs_g": 53.0, "fat_g": 34.0, "fiber_g": 4.4, "calcium_mg": None, "iron_mg": None, "vitamin_c_mg": None},
                },
            ],
        }
        with patch.dict(os.environ, env, clear=False), patch("ai_providers.requests.post", return_value=_groq_ok(payload)):
            out = vision.scan_plate(_img(b"grq1"), nd)
        self.assertEqual(out["provider_used"], "groq")
        self.assertEqual(len(out["items"]), 2)
        unfam, unbr = out["items"][0], out["items"][1]
        self.assertIn("Shree Ganesh Snacks", unfam["name"])
        self.assertEqual(unfam["source_label"], "AI category estimate")
        # Consumed weight (50g) is distinct from packet net weight (100g)
        self.assertEqual(unfam["packet_net_weight_g"], 100.0)
        self.assertEqual(unfam["grams"], 50.0)
        self.assertAlmostEqual(unfam["kcal"], 519 * 50 / 100.0, delta=0.5)

        self.assertEqual(unbr["name"], "Potato Chips")
        self.assertIsNone(unbr["brand"])
        self.assertIsNone(unbr["variant"])

    def test_03_per_serving_normalization_liquids_and_standard_serving_apple(self):
        """Per-serving converts cleanly to per-100g; liquids keep explicit ml; plain-bg apple uses standard serving."""
        env = {"GEMINI_API_KEY": "AIzaFakeKeyTest123456", "GEMINI_MODELS": ""}
        payload = {
            "is_food": True,
            "items": [
                {
                    "name": "Amul Kool Badam Milk",
                    "brand": "Amul",
                    "variant": "Kool Badam",
                    "is_packaged": True,
                    "estimate_basis": "label_read",
                    "scale_basis": "packet_weight",
                    "packet_net_weight_g": 180,
                    "grams": 180,
                    "unit_type": "ml",
                    "density_g_per_ml": 1.05,
                    "confidence": 0.93,
                    "serving_size_g": 180,
                    "per_serving": {"calories": 153, "protein_g": 5.4, "carbs_g": 23.4, "fat_g": 4.5, "fiber_g": 0.0, "calcium_mg": 180, "iron_mg": None, "vitamin_c_mg": None},
                },
                {
                    "name": "Apple",
                    "brand": None,
                    "variant": None,
                    "is_packaged": False,
                    "portion_size": "standard",
                    "scale_basis": "standard_serving",
                    "grams": 180,
                    "unit_type": "g",
                    "confidence": 0.95,
                    "per_100g": {"calories": 52, "protein_g": 0.3, "carbs_g": 14.0, "fat_g": 0.2, "fiber_g": 2.4, "calcium_mg": 6, "iron_mg": 0.1, "vitamin_c_mg": 4.6},
                },
            ],
        }
        with patch.dict(os.environ, env, clear=False), patch("ai_providers.requests.post", return_value=_gemini_ok(payload)):
            out = vision.scan_plate(_img(b"liq1"), nd)
        milk, apple = out["items"][0], out["items"][1]
        self.assertEqual(milk["unit_type"], "ml")
        self.assertEqual(milk["source_label"], "Read from pack (approx.)")
        self.assertAlmostEqual(milk["per_100g"]["kcal"], 85.0, delta=0.5)
        self.assertAlmostEqual(milk["kcal"], 153.0, delta=0.5)
        self.assertEqual(apple["portion_size"], "standard")
        self.assertEqual(apple["scale_basis"], "standard_serving")
        self.assertAlmostEqual(apple["kcal"], 52 * 180 / 100.0, delta=0.5)

    def test_04_mobile_settings_target_card_and_water_formatting(self):
        """Settings Personalized Daily Target uses compact responsive grid and formats water to <= 2 decimals."""
        # Profile whose water target could have floating-point precision artifacts
        fake_targets = {"kcal": 2747.4, "water": 1.8900000000000001, "protein": 97.2, "carbs": 353.1, "fats": 104.4}
        with patch.object(nd, "targets", return_value=fake_targets):
            html = self.client.get("/settings").get_data(as_text=True)

        self.assertIn("nh-target-card", html)
        self.assertIn("nh-target-primary", html)
        self.assertIn("nh-target-macros", html)
        self.assertIn("2,747 kcal", html)
        self.assertIn("1.89 L", html)
        self.assertNotIn("1.8900000000000001", html)
        self.assertIn("97 g", html)
        self.assertIn("353 g", html)
        self.assertIn("104 g", html)

        # Verify all 4 languages render Settings cleanly
        for lang in ("en", "hi", "mr", "gu"):
            self.client.post("/api/lang", json={"lang": lang}, headers=self.headers)
            r_lang = self.client.get("/settings")
            self.assertEqual(r_lang.status_code, 200)
            self.assertIn("nh-target-card", r_lang.get_data(as_text=True))

        # Verify CSS defines responsive grid rules with minmax(0, 1fr)
        rv_css = self.client.get("/static/css/style.css")
        css = rv_css.get_data(as_text=True)
        rv_css.close()
        self.assertIn(".nh-target-primary{display:grid;grid-template-columns:repeat(2,minmax(0,1fr))", css)
        self.assertIn(".nh-target-macros{display:grid;grid-template-columns:repeat(3,minmax(0,1fr))", css)

    def test_05_log_camera_svg_manual_confirmation_ui_and_failed_scan_preserves_state(self):
        """Log Meal uses green SVG camera icon; manual-only confirmation shows Selected Food Items & placeholder; failed scan preserves valid selections."""
        # 1. Log Your Meal uses SVG camera icon (no picture-frame emoji) + stale-response guard
        log_html = self.client.get("/analysis/log").get_data(as_text=True)
        self.assertIn("drop-cam-ico", log_html)
        self.assertNotIn("🖼", log_html)
        self.assertIn("clearStaleScanPhoto", log_html)
        self.assertIn("scanReqSeq", log_html)

        # 2. Failed scan followed by manual selection -> manual-only confirmation UI (no stale photo)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "GROQ_API_KEY": ""}, clear=False):
            r_fail = self.client.post("/api/scan", json={"image": _img(b"fail_before_man")}, headers=self.headers)
        self.assertEqual(r_fail.status_code, 503)

        r_man = self.client.post("/api/flow/items", json={"items": [{"id": "poha", "qty": 2}]}, headers=self.headers)
        self.assertEqual(r_man.status_code, 200)
        det_man = self.client.get("/analysis/detected").get_data(as_text=True)
        self.assertIn("Selected Food Items", det_man)
        self.assertIn("manualPhotoPlaceholder", det_man)
        self.assertIn("const IS_SCAN_FLOW = false;", det_man)
        self.assertIn('id="scanAgainBtn"', det_man)
        self.assertIn('id="choosePhotoBtn"', det_man)
        self.assertIn('id="scanCameraInput"', det_man)
        self.assertIn('id="scanGalleryInput"', det_man)
        self.assertIn('id="next"', det_man)
        self.assertIn("rescanSeq", det_man)

        # 3. Failed replacement scan MUST NOT overwrite valid manual selections on server
        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "GROQ_API_KEY": ""}, clear=False):
            r_fail2 = self.client.post("/api/scan", json={"image": _img(b"fail_replace")}, headers=self.headers)
        self.assertEqual(r_fail2.status_code, 503)
        det_after_fail = self.client.get("/analysis/detected").get_data(as_text=True)
        self.assertIn("Selected Food Items", det_after_fail)
        self.assertIn("const IS_SCAN_FLOW = false;", det_after_fail)
        self.assertIn("poha", det_after_fail.lower())

        # 4. Successful scan sets IS_SCAN_FLOW = true and active scan_id
        env = {"GEMINI_API_KEY": "AIzaFakeKeyTest123456", "GEMINI_MODELS": ""}
        ok_payload = {
            "is_food": True,
            "items": [{
                "name": "Idli Sambar", "grams": 200, "confidence": 0.9, "unit_type": "g",
                "per_100g": {"calories": 120, "protein_g": 4.0, "carbs_g": 22.0, "fat_g": 1.8},
            }],
        }
        with patch.dict(os.environ, env, clear=False), patch("ai_providers.requests.post", return_value=_gemini_ok(ok_payload)):
            r_ok = self.client.post("/api/scan", json={"image": _img(b"ok_scan_ui")}, headers=self.headers)
        self.assertEqual(r_ok.status_code, 200)
        scan_id = r_ok.get_json().get("scan_id")
        self.assertTrue(scan_id)
        det_scan = self.client.get("/analysis/detected").get_data(as_text=True)
        self.assertIn("const IS_SCAN_FLOW = true;", det_scan)
        self.assertIn(scan_id, det_scan)
        self.assertNotIn("manualPhotoPlaceholder", det_scan)


if __name__ == "__main__":
    unittest.main()
