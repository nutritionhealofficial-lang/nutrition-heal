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

import ai_providers  # noqa: E402
import app as app_mod  # noqa: E402
import nutrition_data as nd  # noqa: E402
import vision  # noqa: E402

SAMPLE_JPG_1 = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x11" * 96).decode("ascii")
SAMPLE_JPG_2 = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x22" * 96).decode("ascii")
SAMPLE_JPG_3 = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x33" * 96).decode("ascii")


def _resp(status_code=200, text="", json_obj=None, headers=None):
    r = mock.MagicMock()
    r.status_code = status_code
    r.text = text or (json.dumps(json_obj) if json_obj is not None else "")
    r.headers = headers or {}
    if json_obj is not None:
        r.json.return_value = json_obj
    else:
        r.json.side_effect = ValueError("No JSON")
    return r


def _gemini_ok(payload_dict, model="gemini-3.6-flash"):
    return _resp(
        200,
        json_obj={
            "model": model,
            "usageMetadata": {"totalTokenCount": 1400},
            "candidates": [{"content": {"parts": [{"text": json.dumps(payload_dict)}]}}],
        },
    )


def _groq_ok(payload_dict, model="qwen/qwen3.8-27b"):
    return _resp(
        200,
        json_obj={
            "model": model,
            "usage": {"total_tokens": 1300},
            "choices": [{"message": {"content": json.dumps(payload_dict)}}],
        },
    )


def _sample_item(name="Masala Dosa", grams=180, kcal=210, conf=0.91, alts=None):
    return {
        "name": name,
        "alternatives": alts or ["Plain Dosa"],
        "uncertain": conf < 0.65,
        "brand": None,
        "variant": None,
        "preparation": "crispy",
        "serving_label": "1 pc",
        "unit_type": "g",
        "count": 1,
        "grams": grams,
        "confidence": conf,
        "typical_serving_g": grams,
        "per_100g": {
            "calories": kcal,
            "protein_g": 4.5,
            "carbs_g": 32.0,
            "fat_g": 7.0,
            "fiber_g": 2.4,
            "calcium_mg": 30.0,
            "iron_mg": 1.2,
            "vitamin_c_mg": None,
        },
    }


class MultiProviderVisionPipelineTest(unittest.TestCase):
    """Regression suite for the Gemini (primary) -> Groq (secondary) vision failover pipeline."""

    _ENV_KEYS = (
        "GEMINI_API_KEY",
        "GEMINI_MODELS",
        "GROQ_API_KEY",
        "GROQ_MODELS",
        "XAI_API_KEY",
        "OPENROUTER_API_KEY",
        "OPENROUTER_MODELS",
        "NVIDIA_API_KEY",
        "ENABLE_NVIDIA_NIM_PROTOTYPE",
        "CLOUDFLARE_API_TOKEN",
        "CLOUDFLARE_ACCOUNT_ID",
        "MISTRAL_API_KEY",
        "OPENROUTER_PAID_MODEL",
    )

    def setUp(self):
        self._old_env = {k: os.environ.get(k) for k in self._ENV_KEYS}
        os.environ["GEMINI_API_KEY"] = "AQ.MockGeminiKey1234567890"
        os.environ["GEMINI_MODELS"] = ""
        os.environ["GROQ_API_KEY"] = "gsk_MockGroqKey1234567890"
        os.environ["GROQ_MODELS"] = ""
        os.environ["OPENROUTER_API_KEY"] = ""
        os.environ["NVIDIA_API_KEY"] = ""
        os.environ["ENABLE_NVIDIA_NIM_PROTOTYPE"] = ""
        os.environ["CLOUDFLARE_API_TOKEN"] = ""
        os.environ["CLOUDFLARE_ACCOUNT_ID"] = ""
        # Legacy paid/unsupported keys must NEVER be called
        os.environ["XAI_API_KEY"] = "xai-LegacyKeyShouldNeverBeCalled"
        os.environ["MISTRAL_API_KEY"] = "mistralLegacyKeyShouldNeverBeCalled"
        os.environ["OPENROUTER_PAID_MODEL"] = "openai/gpt-4o-mini"

        vision.reset_scan_caches()
        app_mod._SCAN_RATE.clear()
        app_mod.app.config["TESTING"] = True
        self.client = app_mod.app.test_client()
        self.client.get("/demo")
        with self.client.session_transaction() as ss:
            ss.setdefault("csrf", "tok_multi")
            self.headers = {"X-CSRF-Token": ss["csrf"]}
        self.client.post(
            "/api/profile",
            json={"cuisine": "Maharashtrian", "food_types": ["Non-Vegetarian"]},
            headers=self.headers,
        )

    def tearDown(self):
        vision.reset_scan_caches()
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_scan_requires_login_and_csrf(self):
        anon = app_mod.app.test_client()
        with anon.session_transaction() as ss:
            ss["csrf"] = "anon_tok"
        r = anon.post("/api/scan", json={"image": SAMPLE_JPG_1}, headers={"X-CSRF-Token": "anon_tok"})
        self.assertEqual(r.status_code, 401)
        r_nocsrf = self.client.post("/api/scan", json={"image": SAMPLE_JPG_1})
        self.assertEqual(r_nocsrf.status_code, 400)

    def test_exact_fallback_order_gemini_chain_to_groq_only(self):
        """Strict priority: gemini-3.6-flash -> gemini-3.5-flash-lite -> gemini-3.1-flash-lite -> Groq qwen/qwen3.8-27b."""
        call_log = []

        def fake_post(url, headers=None, json=None, timeout=None):
            self.assertLessEqual(timeout, ai_providers.REQUEST_TIMEOUT_SECONDS)
            call_log.append((url, dict(json or {})))
            if "gemini-3.6-flash:generateContent" in url:
                raise requests.Timeout("timed out")
            if "gemini-3.5-flash-lite:generateContent" in url:
                return _resp(429, text='{"error":"model rate limit"}')
            if "gemini-3.1-flash-lite:generateContent" in url:
                return _resp(500, text="internal server error")
            if "api.groq.com" in url:
                self.assertEqual(json["model"], "qwen/qwen3.8-27b")
                return _groq_ok({"is_food": True, "items": [_sample_item("Masala Dosa", grams=180, kcal=210)]})
            raise AssertionError(f"Unexpected provider called: {url}")

        with mock.patch("ai_providers.requests.post", side_effect=fake_post):
            r = self.client.post("/api/scan", json={"image": SAMPLE_JPG_1}, headers=self.headers)

        self.assertEqual(r.status_code, 200, r.get_json())
        body = r.get_json()
        self.assertEqual(body["source"], "ai_estimate")
        self.assertEqual(body["items"][0]["source"], "ai")
        self.assertNotIn("provider_used", body)  # Never expose internal provider metadata to client
        self.assertEqual(body["food_name"], "Masala Dosa")
        self.assertEqual(body["confidence"], 0.91)
        self.assertAlmostEqual(body["nutrition"]["calories"], 378.0, delta=0.5)
        self.assertIsNone(body["items"][0]["vitc"])

        urls = [u for u, _ in call_log]
        self.assertEqual(len(urls), 4)
        self.assertIn("gemini-3.6-flash:generateContent", urls[0])
        self.assertIn("gemini-3.5-flash-lite:generateContent", urls[1])
        self.assertIn("gemini-3.1-flash-lite:generateContent", urls[2])
        self.assertIn("api.groq.com/openai/v1/chat/completions", urls[3])

        # Verify identical detection prompt sent across models
        for _, payload in call_log:
            txt = payload["contents"][0]["parts"][0]["text"] if "contents" in payload else payload["messages"][0]["content"][0]["text"]
            self.assertEqual(txt, ai_providers.DETECTION_PROMPT)

    def test_429_trips_cooldown_and_skips_cooled_model_on_next_scan(self):
        calls = []

        def fake_post(url, headers=None, json=None, timeout=None):
            calls.append(url)
            if "gemini-3.6-flash:generateContent" in url:
                return _resp(429, text='{"error":"rate limit"}')
            if "gemini-3.5-flash-lite:generateContent" in url:
                return _gemini_ok({"is_food": True, "items": [_sample_item("Roti", grams=60, kcal=290)]}, model="gemini-3.5-flash-lite")
            raise AssertionError(f"Should not reach {url}")

        with mock.patch("ai_providers.requests.post", side_effect=fake_post):
            res1 = ai_providers.analyze_food_image(SAMPLE_JPG_1)
        self.assertEqual(res1["provider_used"], "gemini")
        self.assertEqual(res1["model_used"], "gemini-3.5-flash-lite")
        self.assertEqual(len(calls), 2)

        # Second scan within cooldown skips gemini-3.6-flash immediately!
        calls.clear()
        with mock.patch("ai_providers.requests.post", side_effect=fake_post):
            res2 = ai_providers.analyze_food_image(SAMPLE_JPG_2)
        self.assertEqual(res2["model_used"], "gemini-3.5-flash-lite")
        self.assertEqual(len(calls), 1)
        self.assertIn("gemini-3.5-flash-lite:generateContent", calls[0])

    def test_missing_keys_skipped_and_image_hash_cache_avoids_duplicate_calls(self):
        os.environ.pop("GEMINI_API_KEY", None)
        calls = []

        def fake_post(url, headers=None, json=None, timeout=None):
            calls.append(url)
            self.assertEqual(url, "https://api.groq.com/openai/v1/chat/completions")
            self.assertEqual(json["model"], "qwen/qwen3.8-27b")
            return _groq_ok({"is_food": True, "items": [_sample_item("Kanda Poha", grams=150, kcal=170)]})

        with mock.patch("ai_providers.requests.post", side_effect=fake_post):
            r1 = self.client.post("/api/scan", json={"image": SAMPLE_JPG_3}, headers=self.headers)
            r2 = self.client.post("/api/scan", json={"image": SAMPLE_JPG_3}, headers=self.headers)

        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(len(calls), 1)
        self.assertEqual(r1.get_json()["source"], "ai_estimate")
        self.assertEqual(r1.get_json()["items"][0]["source"], "ai")

    def test_dataset_independent_ai_scan_and_detected_ui(self):
        """Dishes absent from dataset are returned directly with AI nutrition; dataset untouched; UI safe."""
        db_count_before = len(nd.FOODS)
        resp = _gemini_ok({
            "is_food": True,
            "items": [_sample_item("Truffle Quinoa Harvest Bowl", grams=280, kcal=150, conf=0.84, alts=["Mediterranean Quinoa Bowl"])],
        })
        with mock.patch("ai_providers.requests.post", return_value=resp) as mp:
            r = self.client.post("/api/scan", json={"image": SAMPLE_JPG_2}, headers=self.headers)

        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(mp.call_count, 1)
        j = r.get_json()
        self.assertEqual(j["source"], "ai_estimate")
        self.assertEqual(j["items"][0]["source"], "ai")
        self.assertEqual(j["food_name"], "Truffle Quinoa Harvest Bowl")
        self.assertAlmostEqual(j["nutrition"]["calories"], 420.0, delta=0.5)
        self.assertEqual(len(nd.FOODS), db_count_before)

        det_html = self.client.get("/analysis/detected").get_data(as_text=True)
        self.assertIn("Estimated by AI", det_html)
        self.assertIn("Truffle Quinoa Harvest Bowl", det_html)
        self.assertNotIn("openrouter", det_html.lower())

    def test_no_food_and_silent_all_providers_fail_error(self):
        nf_resp = _gemini_ok({"is_food": False, "items": []})
        with mock.patch("ai_providers.requests.post", return_value=nf_resp):
            r = self.client.post("/api/scan", json={"image": SAMPLE_JPG_1}, headers=self.headers)
        self.assertEqual(r.status_code, 200)
        j = r.get_json()
        self.assertFalse(j["is_food"])
        self.assertEqual(j["message"], "No food detected. Please try again.")

        # All providers fail -> generic friendly error ONLY (no 429/rate-limit/quota/provider names/keys)
        vision.reset_scan_caches()

        def all_fail(url, headers=None, json=None, timeout=None):
            return _resp(429, text='{"error":"rate limit quota exceeded gsk_MockGroqKey1234567890"}')

        with mock.patch("ai_providers.requests.post", side_effect=all_fail):
            r_err = self.client.post("/api/scan", json={"image": SAMPLE_JPG_2}, headers=self.headers)
        self.assertEqual(r_err.status_code, 429)
        j_err = r_err.get_json()
        self.assertEqual(j_err["error_code"], "quota_exhausted")
        err_txt = json.dumps(j_err).lower()
        for forbidden in ("429", "rate limit", "rate-limit", "cooldown", "gemini", "grok", "groq", "openrouter", "mistral", "mock", "gsk_"):
            self.assertNotIn(forbidden, err_txt)

    def test_frontend_resize_and_no_secrets_or_provider_strings(self):
        for route in ("/analysis/log", "/analysis/camera"):
            html = self.client.get(route, follow_redirects=True).get_data(as_text=True)
            self.assertIn("image/jpeg", html)
            self.assertIn('capture="environment"', html)
            self.assertIn("1024", html)
            low = html.lower()
            for secret in ("gemini_api_key", "xai_api_key", "openrouter_api_key", "groq_api_key", "mistral_api_key", "openrouter_paid_model", "rate limit", "cooldown"):
                self.assertNotIn(secret, low)


if __name__ == "__main__":
    unittest.main()
