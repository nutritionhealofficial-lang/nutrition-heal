import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

FLASK_DIR = Path(__file__).resolve().parents[1]
if str(FLASK_DIR) not in sys.path:
    sys.path.insert(0, str(FLASK_DIR))
os.environ.setdefault("DATABASE_PATH", os.path.join(tempfile.mkdtemp(), "test_vision.db"))

import app as app_mod  # noqa: E402
import nutrition_data as nd  # noqa: E402
import vision  # noqa: E402

SAMPLE_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 128


def _make_gemini_http_response(payload_dict):
    body = json.dumps({
        "candidates": [{"content": {"parts": [{"text": json.dumps(payload_dict)}]}}]
    }).encode("utf-8")
    resp = mock.MagicMock()
    resp.read.return_value = body
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    return resp


class SingleCallGeminiScanTest(unittest.TestCase):
    def setUp(self):
        self._old_env = {k: os.environ.get(k) for k in ("GEMINI_API_KEY", "GEMINI_MODEL", "DEV_DISABLE_GEMINI")}
        os.environ.pop("DEV_DISABLE_GEMINI", None)
        os.environ["GEMINI_API_KEY"] = "AQ.Ab8RN6MockTestAuthKey1234567890"
        os.environ["GEMINI_MODEL"] = "gemini-3.8-flash"

        app_mod.app.config["TESTING"] = True
        self.client = app_mod.app.test_client()
        self.client.get("/demo")
        with self.client.session_transaction() as ss:
            ss.setdefault("csrf", "tok")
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

    def test_scan_requires_login(self):
        anon = app_mod.app.test_client()
        with anon.session_transaction() as ss:
            ss["csrf"] = "anon_tok"
        r = anon.post(
            "/api/scan",
            data={"image": (io.BytesIO(SAMPLE_JPEG), "plate.jpg")},
            content_type="multipart/form-data",
            headers={"X-CSRF-Token": "anon_tok"},
        )
        self.assertEqual(r.status_code, 401)

    def test_single_gemini_call_uses_header_no_grounding_and_separates_db_vs_ai(self):
        db_count_before = len(nd.FOODS)
        db_ids_before = set(nd.FOODS_BY_ID.keys())

        gemini_payload = {
            "status": "ok",
            "items": [
                {
                    "name": "kela",
                    "estimated_grams": 115,
                    "confidence": 0.94,
                    "per_100g": {"kcal": 999, "protein": 1, "carbs": 20, "fats": 0},
                },
                {
                    "name": "Roti",
                    "estimated_grams": 80,
                    "confidence": 0.91,
                    "per_100g": {"kcal": 250, "protein": 8, "carbs": 45, "fats": 3},
                },
                {
                    "name": "Dragonfruit Chia Smoothie Bowl",
                    "estimated_grams": 200,
                    "confidence": 0.85,
                    "per_100g": {
                        "kcal": 110, "protein": 3.5, "carbs": 18.0, "fats": 2.5,
                        "fiber": 4.0, "vitc": 12.0, "calcium": 65.0, "iron": 1.1,
                    },
                },
            ],
        }
        seen_requests = []

        def fake_urlopen(req, timeout=0):
            seen_requests.append(req)
            return _make_gemini_http_response(gemini_payload)

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            r = self.client.post(
                "/api/scan",
                data={"image": (io.BytesIO(SAMPLE_JPEG), "plate.jpg")},
                content_type="multipart/form-data",
                headers=self.headers,
            )

        self.assertEqual(r.status_code, 200)
        body = r.get_json()
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["next"], "/analysis/detected")

        # Strictly ONE Gemini request, auth header only, NO URL key, NO Search grounding
        self.assertEqual(len(seen_requests), 1)
        req = seen_requests[0]
        self.assertIn("gemini-3.8-flash:generateContent", req.full_url)
        self.assertNotIn("key=", req.full_url)
        self.assertEqual(req.get_header("X-goog-api-key"), "AQ.Ab8RN6MockTestAuthKey1234567890")
        sent = json.loads(req.data.decode("utf-8"))
        self.assertNotIn("tools", sent)
        self.assertNotIn("google_search", json.dumps(sent).lower())

        # Check detected page renders both Verified DB items and Approx. (AI estimate) + Scan Again
        det_html = self.client.get("/analysis/detected").get_data(as_text=True)
        self.assertIn("Verified DB", det_html)
        self.assertIn("Approx. (AI estimate)", det_html)
        self.assertIn("Dragonfruit Chia Smoothie Bowl", det_html)
        self.assertIn("Scan Again", det_html)

        # DB matches must use ONLY verified DB values, NOT Gemini per_100g (kela had 999 kcal sentinel)
        # Unknown item stays out of nd.FOODS / nd.FOODS_BY_ID
        self.assertEqual(len(nd.FOODS), db_count_before)
        self.assertEqual(set(nd.FOODS_BY_ID.keys()), db_ids_before)

        # Check flow session items & edit quantity -> save meal WITHOUT calling Gemini again
        with self.client.session_transaction() as ss:
            flow_items = list(ss.get("flow", {}).get("items", []))
        self.assertEqual(flow_items[0]["source"], "db")
        self.assertEqual(flow_items[0]["id"], "in_32")  # kela alias -> Banana
        self.assertEqual(flow_items[1]["source"], "db")
        self.assertEqual(flow_items[1]["id"], "pb_pb_001")  # Roti exact/alias
        self.assertEqual(flow_items[2]["source"], "ai")
        self.assertEqual(flow_items[2]["kcal"], 220.0)  # 200g of 110 kcal/100g

        # User edits AI item name and grams -> saved cleanly to /api/meals
        edited_ai = dict(flow_items[2], name="Pitaya Chia Bowl", grams=150, qty=1.0)
        save_items = [
            {"source": "db", "id": "in_32", "qty": 1.0},
            {"source": "db", "id": "pb_pb_001", "qty": 2.0},
            edited_ai,
        ]
        r_save = self.client.post("/api/meals", json={"meal_time": "l", "items": save_items}, headers=self.headers)
        self.assertEqual(r_save.status_code, 200)
        meal_res = r_save.get_json()
        self.assertTrue(meal_res["ok"])
        self.assertEqual(meal_res["next"], "/analysis/overview")

        summary = self.client.get("/api/summary").get_json()
        self.assertTrue(summary["has_ai_estimate"])
        self.assertTrue(any(m["has_ai_estimate"] and "Pitaya Chia Bowl" in m["name"] for m in summary["today_meals"]))

        ov_html = self.client.get("/analysis/overview").get_data(as_text=True)
        self.assertIn("Approx. (AI estimate)", ov_html)
        self.assertIn("Pitaya Chia Bowl", ov_html)
        self.assertEqual(len(nd.FOODS), db_count_before)

    def test_realism_validation_blocks_negative_or_impossible_ai_values(self):
        self.assertIsNone(vision.validate_per_100g({"kcal": -50, "protein": 5, "carbs": 5, "fats": 1}))
        self.assertIsNone(vision.validate_per_100g({"kcal": 950, "protein": 10, "carbs": 10, "fats": 80}))
        self.assertIsNone(vision.validate_per_100g({"kcal": 300, "protein": 50, "carbs": 50, "fats": 20}))
        self.assertIsNone(vision.validate_per_100g({"kcal": 10, "protein": 0, "carbs": 0, "fats": 50}))
        ok = vision.validate_per_100g({"kcal": 160, "protein": 12, "carbs": 18, "fats": 4})
        self.assertIsNotNone(ok)

        # Server-side items_valid drops malicious/unrealistic AI payloads
        bad_client_items = [{
            "source": "ai",
            "id": "ai_bad",
            "name": "Fake Dish",
            "qty": 1,
            "grams": 100,
            "per_100g": {"kcal": -100, "protein": 200, "carbs": 0, "fats": 0},
        }]
        self.assertIsNone(app_mod.items_valid(bad_client_items))

        # Unrealistic item returned by Gemini goes into skipped_items
        payload = {
            "status": "ok",
            "items": [
                {"name": "Banana", "estimated_grams": 100, "per_100g": {"kcal": 89, "protein": 1, "carbs": 23, "fats": 0}},
                {"name": "Impossible Oil", "estimated_grams": 100, "per_100g": {"kcal": 50, "protein": 80, "carbs": 80, "fats": 50}},
            ],
        }
        with mock.patch("urllib.request.urlopen", return_value=_make_gemini_http_response(payload)):
            r = self.client.post(
                "/api/scan",
                data={"image": (io.BytesIO(SAMPLE_JPEG), "plate.jpg")},
                content_type="multipart/form-data",
                headers=self.headers,
            )
        self.assertEqual(r.status_code, 200)
        det_html = self.client.get("/analysis/detected").get_data(as_text=True)
        self.assertIn("Impossible Oil", det_html)

    def test_quota_429_timeout_bad_json_blurry_and_invalid_file_errors(self):
        # 1. Quota 429
        err_429 = urllib.error.HTTPError(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent",
            429, "Too Many Requests", {}, io.BytesIO(b'{"error":{"status":"RESOURCE_EXHAUSTED"}}'),
        )
        with mock.patch("urllib.request.urlopen", side_effect=err_429):
            r = self.client.post(
                "/api/scan",
                data={"image": (io.BytesIO(SAMPLE_JPEG), "plate.jpg")},
                content_type="multipart/form-data",
                headers=self.headers,
            )
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.get_json()["message"], "Scan limit reached, try later")

        # 2. Timeout -> 504
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError("timed out")):
            r = self.client.post(
                "/api/scan",
                data={"image": (io.BytesIO(SAMPLE_JPEG), "plate.jpg")},
                content_type="multipart/form-data",
                headers=self.headers,
            )
        self.assertEqual(r.status_code, 504)
        self.assertEqual(r.get_json()["code"], "timeout")

        # 3. Bad JSON -> 502
        bad_resp = mock.MagicMock()
        bad_resp.read.return_value = json.dumps(
            {"candidates": [{"content": {"parts": [{"text": "not json at all"}]}}]}
        ).encode("utf-8")
        bad_resp.__enter__.return_value = bad_resp
        bad_resp.__exit__.return_value = False
        with mock.patch("urllib.request.urlopen", return_value=bad_resp):
            r = self.client.post(
                "/api/scan",
                data={"image": (io.BytesIO(SAMPLE_JPEG), "plate.jpg")},
                content_type="multipart/form-data",
                headers=self.headers,
            )
        self.assertEqual(r.status_code, 502)
        self.assertEqual(r.get_json()["code"], "bad_json")

        # 4. Blurry / non-food photo -> retry
        blur_payload = {"status": "not_food", "reason": "Photo shows a keyboard, not food.", "items": []}
        with mock.patch("urllib.request.urlopen", return_value=_make_gemini_http_response(blur_payload)):
            r = self.client.post(
                "/api/scan",
                data={"image": (io.BytesIO(SAMPLE_JPEG), "keyboard.jpg")},
                content_type="multipart/form-data",
                headers=self.headers,
            )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["status"], "retry")
        self.assertIn("not food", r.get_json()["message"].lower())

        # 5. Oversized > 5 MB -> 413
        big_jpg = b"\xff\xd8\xff\xe0" + b"0" * (5 * 1024 * 1024 + 50)
        r = self.client.post(
            "/api/scan",
            data={"image": (io.BytesIO(big_jpg), "huge.jpg")},
            content_type="multipart/form-data",
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 413)

        # 6. Invalid bytes -> 400
        r = self.client.post(
            "/api/scan",
            data={"image": (io.BytesIO(b"plain text file"), "bad.txt")},
            content_type="multipart/form-data",
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 400)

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
