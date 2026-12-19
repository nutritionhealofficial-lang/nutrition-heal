import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

FLASK_DIR = Path(__file__).resolve().parents[1]
if str(FLASK_DIR) not in sys.path:
    sys.path.insert(0, str(FLASK_DIR))
os.environ.setdefault("DATABASE_PATH", os.path.join(tempfile.mkdtemp(), "test_vision.db"))

import app as app_mod  # noqa: E402
import nutrition_data as nd  # noqa: E402
import vision  # noqa: E402

SAMPLE_DATA_URL = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x00" * 128).decode("ascii")


def _make_groq_response(payload_dict, status_code=200):
    resp = mock.MagicMock()
    resp.status_code = status_code
    resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "choices": [{"message": {"content": json.dumps(payload_dict)}}]
    }
    return resp


class GroqFoodCameraTest(unittest.TestCase):
    def setUp(self):
        self._old_env = {k: os.environ.get(k) for k in ("GROQ_API_KEY", "GROQ_VISION_MODEL")}
        os.environ["GROQ_API_KEY"] = "gsk_mock_secret_test_key_never_leak"
        os.environ["GROQ_VISION_MODEL"] = "qwen/qwen3.6-27b"

        app_mod.app.config["TESTING"] = True
        self.client = app_mod.app.test_client()
        self.client.get("/demo")
        with self.client.session_transaction() as ss:
            ss.setdefault("csrf", "tok_groq")
            self.headers = {"X-CSRF-Token": ss["csrf"]}
        self.client.post(
            "/api/profile",
            json={"cuisine": "Maharashtrian", "food_types": ["Non-Vegetarian"]},
            headers=self.headers,
        )

    def tearDown(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_scan_requires_login_and_csrf(self):
        anon = app_mod.app.test_client()
        with anon.session_transaction() as ss:
            ss["csrf"] = "anon_tok"
        r = anon.post("/api/scan", json={"image": SAMPLE_DATA_URL}, headers={"X-CSRF-Token": "anon_tok"})
        self.assertEqual(r.status_code, 401)

        # Missing CSRF returns 400
        r_nocsrf = self.client.post("/api/scan", json={"image": SAMPLE_DATA_URL})
        self.assertEqual(r_nocsrf.status_code, 400)

    def test_groq_request_format_indian_dishes_db_matching_and_log_flow(self):
        db_count_before = len(nd.FOODS)
        groq_payload = {
            "is_food": True,
            "items": [
                {
                    "name": "Masala Dosa",
                    "confidence": 0.95,
                    "cuisine": "South Indian",
                    "estimated_portion": "1 dosa (180g)",
                    "estimated_calories": 380,
                },
                {
                    "name": "Roti",
                    "confidence": 0.91,
                    "cuisine": "North Indian",
                    "estimated_portion": "2 rotis",
                    "estimated_calories": 210,
                },
                {
                    "name": "Truffeled Avocado Toast",
                    "confidence": 0.84,
                    "cuisine": "Continental",
                    "estimated_portion": "1 slice",
                    "estimated_calories": 290,
                },
            ],
        }
        calls = []

        def fake_post(url, headers=None, json=None, timeout=None):
            calls.append((url, headers, json, timeout))
            return _make_groq_response(groq_payload)

        with mock.patch("vision.requests.post", side_effect=fake_post):
            r = self.client.post("/api/scan", json={"image": SAMPLE_DATA_URL}, headers=self.headers)

        self.assertEqual(r.status_code, 200, r.get_json())
        body = r.get_json()
        self.assertTrue(body["is_food"])
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["next"], "/analysis/detected")

        # Verify exact Groq endpoint, Bearer header, model, temperature, response_format, content parts, 60s timeout
        self.assertEqual(len(calls), 1)
        url, hdrs, sent, tout = calls[0]
        self.assertEqual(url, "https://api.groq.com/openai/v1/chat/completions")
        self.assertEqual(hdrs["Authorization"], "Bearer gsk_mock_secret_test_key_never_leak")
        self.assertEqual(sent["model"], "qwen/qwen3.6-27b")
        self.assertEqual(sent["temperature"], 0.2)
        self.assertEqual(sent["response_format"], {"type": "json_object"})
        self.assertEqual(tout, 60)
        parts = sent["messages"][0]["content"]
        self.assertEqual(parts[1], {"type": "image_url", "image_url": {"url": SAMPLE_DATA_URL}})

        # Detected page displays confidence, estimated calories, DB verified vs AI estimate, and Scan Again
        det_html = self.client.get("/analysis/detected").get_data(as_text=True)
        self.assertIn("Masala Dosa", det_html)
        self.assertIn("Verified DB", det_html)
        self.assertIn("Approx. (AI estimate)", det_html)
        self.assertIn("Truffeled Avocado Toast", det_html)
        self.assertIn("Scan Again", det_html)

        # Save confirmed/edited items to meal log without another Groq call
        save_items = [
            {"source": "db", "id": body["items"][0]["id"], "qty": 1.0},
            {"source": "db", "id": body["items"][1]["id"], "qty": 2.0},
            {"source": "ai", "id": "ai_toast", "name": "Avocado Toast", "qty": 1.0, "estimated_calories": 265, "kcal": 265},
        ]
        r_save = self.client.post("/api/meals", json={"meal_time": "b", "items": save_items}, headers=self.headers)
        self.assertEqual(r_save.status_code, 200)
        self.assertEqual(len(nd.FOODS), db_count_before)

        summary = self.client.get("/api/summary").get_json()
        self.assertTrue(summary["has_ai_estimate"])
        self.assertTrue(any(m["has_ai_estimate"] and "Avocado Toast" in m["name"] for m in summary["today_meals"]))

    def test_no_food_returns_friendly_message(self):
        payload = {"is_food": False, "items": []}
        with mock.patch("vision.requests.post", return_value=_make_groq_response(payload)):
            r = self.client.post("/api/scan", json={"image": SAMPLE_DATA_URL}, headers=self.headers)
        self.assertEqual(r.status_code, 200)
        j = r.get_json()
        self.assertEqual(j["status"], "no_food")
        self.assertFalse(j["is_food"])
        self.assertIn("No food detected", j["message"])

    def test_bad_input_400_and_upstream_failure_500_without_leaking_key(self):
        for bad in ({}, {"image": ""}, {"image": "https://example.com/a.jpg"}, {"image": "data:text/plain;base64,SGk="}, {"image": "data:image/jpeg;base64,!!!"}):
            r = self.client.post("/api/scan", json=bad, headers=self.headers)
            self.assertEqual(r.status_code, 400, bad)

        # Simulated upstream failure containing API key in exception text must log server-side and return clean 500
        err = requests.exceptions.RequestException("Upstream error for bearer gsk_mock_secret_test_key_never_leak")
        with mock.patch("vision.requests.post", side_effect=err):
            r = self.client.post("/api/scan", json={"image": SAMPLE_DATA_URL}, headers=self.headers)
        self.assertEqual(r.status_code, 500)
        txt = json.dumps(r.get_json())
        self.assertNotIn("gsk_mock", txt)
        self.assertNotIn("Upstream error", txt)

        # Missing GROQ_API_KEY also cleanly returns 500 without leaking traceback
        os.environ.pop("GROQ_API_KEY", None)
        r2 = self.client.post("/api/scan", json={"image": SAMPLE_DATA_URL}, headers=self.headers)
        self.assertEqual(r2.status_code, 500)

    def test_templates_use_capture_environment_and_1024_085_no_key_in_html(self):
        for route in ("/analysis/log", "/analysis/camera"):
            html = self.client.get(route).get_data(as_text=True)
            self.assertIn('accept="image/*" capture="environment"', html, route)
            self.assertNotIn("gsk_mock", html)
            self.assertNotIn("GROQ_API_KEY", html)
            self.assertIn("1024, 0.85", html)

    def test_thali_photo_closest_dataset_name_null_micros_and_low_confidence(self):
        thali_payload = {
            "status": "ok",
            "items": [
                {
                    "name": "Chapati",
                    "closest_dataset_name": "Roti",
                    "estimated_grams": 70,
                    "confidence": 0.92,
                    "per_100g": {"calories": 240, "protein": 8.0, "carbs": 45.0, "fat": 3.0, "fiber": 4.0, "calcium": None, "iron": None, "vitamin_c": None},
                },
                {
                    "name": "Homemade Dal Tadka",
                    "closest_dataset_name": "Dal",
                    "estimated_grams": 150,
                    "confidence": 0.88,
                    "per_100g": {"calories": 120, "protein": 6.5, "carbs": 16.0, "fat": 3.5, "fiber": 3.0, "calcium": None, "iron": 1.4, "vitamin_c": None},
                },
                {
                    "name": "Exotic Millet Kheer",
                    "closest_dataset_name": None,
                    "estimated_grams": 120,
                    "confidence": 0.52,
                    "per_100g": {"calories": 145, "protein": 4.0, "carbs": 22.0, "fat": 4.5, "fiber": None, "calcium": 80.0, "iron": None, "vitamin_c": None},
                },
            ],
        }
        with mock.patch("urllib.request.urlopen", return_value=_make_gemini_http_response(thali_payload)):
            r = self.client.post(
                "/api/scan",
                data={"image": (io.BytesIO(SAMPLE_JPEG), "thali.jpg")},
                content_type="multipart/form-data",
                headers=self.headers,
            )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["status"], "ok")
        det_html = self.client.get("/analysis/detected").get_data(as_text=True)
        self.assertIn("Exotic Millet Kheer", det_html)
        self.assertIn("Low confidence", det_html)

    def test_model_discovery_picks_valid_vision_model_once(self):
        os.environ.pop("GEMINI_MODEL", None)
        vision._DISCOVERED_MODELS = None
        models_resp = mock.MagicMock()
        models_resp.read.return_value = json.dumps({
            "models": [
                {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/gemini-2.0-flash", "supportedGenerationMethods": ["generateContent"]},
                {"name": "models/embedding-001", "supportedGenerationMethods": ["embedContent"]},
            ]
        }).encode("utf-8")
        models_resp.__enter__.return_value = models_resp
        models_resp.__exit__.return_value = False
        with mock.patch("urllib.request.urlopen", return_value=models_resp) as m_open:
            picked = vision.discover_vision_models("AQ.TestKey1234567890")
            picked2 = vision.discover_vision_models("AQ.TestKey1234567890")
        self.assertEqual(m_open.call_count, 1)
        self.assertEqual(picked[0], "gemini-2.5-flash")
        self.assertEqual(picked, picked2)

    def test_camera_ui_mobile_dvh_and_i18n(self):
        for lang in ("en", "hi", "mr", "gu"):
            self.client.post("/api/lang", json={"lang": lang}, headers=self.headers)
            cam = self.client.get("/analysis/camera").get_data(as_text=True)
            self.assertIn("facingMode", cam)
            self.assertIn("enumerateDevices", cam)
            self.assertIn("previewBar", cam)
            self.assertIn("usePhotoBtn", cam)
            self.assertIn("retakeBtn", cam)
            self.assertIn("stopStream", cam)

        rv_css = self.client.get("/static/css/style.css")
        css = rv_css.get_data(as_text=True)
        rv_css.close()
        self.assertIn("100dvh", css)
        self.assertIn("safe-area-inset-bottom", css)

    def test_scan_rate_limit(self):
        app_mod._SCAN_RATE.clear()
        old_lim = app_mod._SCAN_LIMIT
        app_mod._SCAN_LIMIT = 2
        try:
            os.environ["DEV_DISABLE_GEMINI"] = "1"
            for _ in range(2):
                r = self.client.post(
                    "/api/scan",
                    data={"image": (io.BytesIO(SAMPLE_JPEG), "veg_pulao.jpg")},
                    content_type="multipart/form-data",
                    headers=self.headers,
                )
                self.assertEqual(r.status_code, 200)
            r3 = self.client.post(
                "/api/scan",
                data={"image": (io.BytesIO(SAMPLE_JPEG), "veg_pulao.jpg")},
                content_type="multipart/form-data",
                headers=self.headers,
            )
            self.assertEqual(r3.status_code, 429)
        finally:
            app_mod._SCAN_LIMIT = old_lim
            app_mod._SCAN_RATE.clear()

    def test_404_invalid_model_logs_details_and_falls_back_and_render_timeout(self):
        os.environ["GEMINI_MODEL"] = "gemini-3.8-flash"
        vision._DISCOVERED_MODELS = None
        err_404 = urllib.error.HTTPError(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent",
            404, "Not Found", {},
            io.BytesIO(b'{"error":{"code":404,"message":"models/gemini-3.8-flash is not found"}}'),
        )
        models_resp = mock.MagicMock()
        models_resp.read.return_value = json.dumps({
            "models": [{"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent"]}]
        }).encode("utf-8")
        models_resp.__enter__.return_value = models_resp
        models_resp.__exit__.return_value = False
        ok_resp = _make_gemini_http_response({
            "status": "ok",
            "items": [{"name": "Roti", "estimated_grams": 70, "confidence": 0.9, "per_100g": {"calories": 240, "protein": 8, "carbs": 45, "fat": 3}}],
        })

        def fake_open(req, timeout=0):
            if req.full_url.endswith("/v1beta/models"):
                return models_resp
            if "gemini-3.8-flash" in req.full_url:
                raise err_404
            return ok_resp

        with mock.patch("urllib.request.urlopen", side_effect=fake_open), self.assertLogs("vision", level="WARNING") as cm:
            r = self.client.post(
                "/api/scan",
                data={"image": (io.BytesIO(SAMPLE_JPEG), "plate.jpg")},
                content_type="multipart/form-data",
                headers=self.headers,
            )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["status"], "ok")
        log_out = "\n".join(cm.output)
        self.assertIn("status=404", log_out)
        self.assertIn("not found", log_out)
        self.assertNotIn("AQ.Ab8RN6", log_out)

        render_txt = (FLASK_DIR / "render.yaml").read_text(encoding="utf-8")
        self.assertIn("--timeout 65", render_txt)
        self.assertNotIn("gemini-3.8-flash", render_txt)


if __name__ == "__main__":
    unittest.main()
