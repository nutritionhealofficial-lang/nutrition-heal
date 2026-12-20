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


def _resp(status_code=200, text="", json_obj=None):
    r = mock.MagicMock()
    r.status_code = status_code
    r.text = text or (json.dumps(json_obj) if json_obj is not None else "")
    if json_obj is not None:
        r.json.return_value = json_obj
    else:
        r.json.side_effect = ValueError("No JSON")
    return r


def _gemini_ok(payload_dict, model="gemini-2.5-flash"):
    return _resp(
        200,
        json_obj={
            "model": model,
            "candidates": [{"content": {"parts": [{"text": json.dumps(payload_dict)}]}}],
        },
    )


def _openai_ok(payload_dict, model="mock-model"):
    return _resp(
        200,
        json_obj={
            "model": model,
            "choices": [{"message": {"content": json.dumps(payload_dict)}}],
        },
    )


class MultiProviderVisionPipelineTest(unittest.TestCase):
    _ENV_KEYS = (
        "GEMINI_API_KEY",
        "XAI_API_KEY",
        "GROK_API_KEY",
        "OPENROUTER_API_KEY",
        "GROQ_API_KEY",
        "MISTRAL_API_KEY",
        "OPENROUTER_PAID_MODEL",
    )

    def setUp(self):
        self._old_env = {k: os.environ.get(k) for k in self._ENV_KEYS}
        os.environ["GEMINI_API_KEY"] = "AQ.MockGeminiKey1234567890"
        os.environ["XAI_API_KEY"] = "xai-MockGrokKey1234567890"
        os.environ["OPENROUTER_API_KEY"] = "sk-or-MockOpenRouterKey123456"
        os.environ["GROQ_API_KEY"] = "gsk_MockGroqKey1234567890"
        os.environ["MISTRAL_API_KEY"] = "mistralMockKey1234567890"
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

    def test_exact_fallback_order_a_through_f_with_timeouts_429_empty_bad_json(self):
        """A(Gemini)->B(Grok)->C(OpenRouter free)->D(Groq)->E(Mistral)->F(OpenRouter paid)."""
        call_log = []

        def fake_post(url, headers=None, json=None, timeout=None):
            self.assertEqual(timeout, 15)
            call_log.append((url, dict(json or {})))
            if "generativelanguage.googleapis.com" in url:
                # A: Gemini 15s timeout
                raise requests.Timeout("timed out")
            if "api.x.ai" in url:
                # B: Grok hits 429 -> must immediately move to C with 60s cooldown
                return _resp(429, text='{"error":"rate limit"}')
            if "openrouter.ai" in url:
                model = json["model"]
                if model == "nvidia/nemotron-3.5-super-vl:free":
                    return _resp(404, text='{"error":"not found"}')
                if model == "google/gemma-4-31b-it:free":
                    return _resp(400, text='{"error":"image modality not supported"}')
                if model == "google/gemma-4-26b-a4b-it:free":
                    return _resp(200, json_obj={"choices": [{"message": {"content": ""}}]})  # empty moves to D
                if model == os.environ["OPENROUTER_PAID_MODEL"]:
                    # F: OpenRouter paid answers!
                    return _openai_ok(
                        {"food_name": "Masla Dosa", "confidence": 0.91, "is_food": True, "alternatives": ["Dosa"]},
                        model=model,
                    )
            if "api.groq.com" in url:
                # D: invalid JSON moves to E
                return _resp(200, json_obj={"choices": [{"message": {"content": "not-json-at-all"}}]})
            if "api.mistral.ai" in url:
                # E: 500 server error moves to F
                return _resp(500, text="internal error")
            raise AssertionError(f"Unexpected call: {url}")

        with mock.patch("ai_providers.requests.post", side_effect=fake_post):
            r = self.client.post("/api/scan", json={"image": SAMPLE_JPG_1}, headers=self.headers)

        self.assertEqual(r.status_code, 200, r.get_json())
        body = r.get_json()
        self.assertEqual(body["source"], "database")
        self.assertEqual(body["provider_used"], "openrouter_paid")
        self.assertEqual(body["food_name"].lower(), "masala dosa")
        self.assertEqual(body["confidence"], 0.91)
        self.assertGreater(body["nutrition"]["calories"], 0)
        self.assertIn("protein_g", body["nutrition"])
        self.assertIn("carbs_g", body["nutrition"])
        self.assertIn("fat_g", body["nutrition"])
        self.assertIn("fiber_g", body["nutrition"])
        self.assertIn("serving_size", body["nutrition"])

        # Verify exact call sequence and OpenRouter "models" array contents
        urls = [u for u, _ in call_log]
        self.assertEqual(len(urls), 8)
        self.assertIn("generativelanguage.googleapis.com", urls[0])
        self.assertIn("api.x.ai", urls[1])
        self.assertIn("openrouter.ai", urls[2])
        self.assertEqual(call_log[2][1]["models"], [
            "nvidia/nemotron-3.5-super-vl:free",
            "google/gemma-4-31b-it:free",
            "google/gemma-4-26b-a4b-it:free",
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
        ])
        self.assertEqual(call_log[3][1]["model"], "google/gemma-4-31b-it:free")
        self.assertEqual(call_log[4][1]["model"], "google/gemma-4-26b-a4b-it:free")
        self.assertIn("api.groq.com", urls[5])
        self.assertIn("api.mistral.ai", urls[6])
        self.assertIn("openrouter.ai", urls[7])
        self.assertEqual(call_log[7][1]["model"], "openai/gpt-4o-mini")

        # Verify identical detection prompt sent across models
        for _, payload in call_log:
            txt = payload["contents"][0]["parts"][0]["text"] if "contents" in payload else payload["messages"][0]["content"][0]["text"]
            self.assertEqual(txt, ai_providers.DETECTION_PROMPT)

    def test_429_openrouter_free_trips_cooldown_immediately_without_retrying_other_free_models(self):
        calls = []

        def fake_post(url, headers=None, json=None, timeout=None):
            calls.append((url, json.get("model")))
            if "generativelanguage.googleapis.com" in url:
                return _resp(500, text="err")
            if "api.x.ai" in url:
                return _resp(429, text="rate limit")
            if "openrouter.ai" in url and json.get("model") == "nvidia/nemotron-3.5-super-vl:free":
                # OpenRouter free hits 429 -> must NOT try gemma-4-31b etc.; jump straight to Groq!
                return _resp(429, text="rate limit")
            if "api.groq.com" in url:
                return _openai_ok({"food_name": "Roti", "confidence": 0.88, "is_food": True, "alternatives": []})
            raise AssertionError(f"Should not reach {url} ({json.get('model')})")

        with mock.patch("ai_providers.requests.post", side_effect=fake_post):
            res1 = ai_providers.analyze_food_image(SAMPLE_JPG_1)
        self.assertEqual(res1["provider_used"], "groq")
        # Exactly 4 calls: gemini, grok (429), openrouter_free[0] (429), groq (ok)
        self.assertEqual(len(calls), 4)

        # Second scan within 60s must skip BOTH grok and openrouter_free completely!
        calls.clear()
        with mock.patch("ai_providers.requests.post", side_effect=fake_post):
            res2 = ai_providers.analyze_food_image(SAMPLE_JPG_2)
        self.assertEqual(res2["provider_used"], "groq")
        self.assertEqual([u for u, _ in calls], [
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
            "https://api.groq.com/openai/v1/chat/completions",
        ])

    def test_missing_keys_skipped_and_image_hash_cache_avoids_duplicate_calls(self):
        os.environ.pop("GEMINI_API_KEY", None)
        os.environ.pop("XAI_API_KEY", None)
        os.environ.pop("OPENROUTER_API_KEY", None)
        os.environ.pop("GROQ_API_KEY", None)
        os.environ.pop("OPENROUTER_PAID_MODEL", None)
        # Only Mistral active
        calls = []

        def fake_post(url, headers=None, json=None, timeout=None):
            calls.append(url)
            self.assertEqual(url, "https://api.mistral.ai/v1/chat/completions")
            # Ensure Mistral payload passes string data URI cleanly
            self.assertTrue(isinstance(json["messages"][0]["content"][1]["image_url"], str))
            return _openai_ok({"food_name": "Kanda Poha", "confidence": 0.9, "is_food": True, "alternatives": ["Poha"]})

        with mock.patch("ai_providers.requests.post", side_effect=fake_post):
            r1 = self.client.post("/api/scan", json={"image": SAMPLE_JPG_3}, headers=self.headers)
            r2 = self.client.post("/api/scan", json={"image": SAMPLE_JPG_3}, headers=self.headers)

        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(len(calls), 1)
        self.assertEqual(r1.get_json()["provider_used"], "mistral")
        self.assertEqual(r1.get_json()["source"], "database")

    def test_alternatives_matching_and_ai_estimate_second_call_plus_ui(self):
        os.environ.pop("GEMINI_API_KEY", None)
        os.environ.pop("XAI_API_KEY", None)
        os.environ.pop("OPENROUTER_API_KEY", None)
        os.environ.pop("MISTRAL_API_KEY", None)
        # Only Groq active: test (1) unmatched name recovered via alternatives -> database
        alt_resp = _openai_ok({
            "food_name": "Golden Crispy Pancakes",
            "confidence": 0.82,
            "is_food": True,
            "alternatives": ["Masala Dosa", "Plain Dosa"],
        })
        with mock.patch("ai_providers.requests.post", return_value=alt_resp) as mp:
            r_alt = self.client.post("/api/scan", json={"image": SAMPLE_JPG_1}, headers=self.headers)
        self.assertEqual(r_alt.status_code, 200)
        self.assertEqual(r_alt.get_json()["source"], "database")
        self.assertEqual(mp.call_count, 1)  # No second AI call when alternative matched DB!

        # Test (2): neither food_name nor alternatives match DB -> second text call through same chain
        vision.reset_scan_caches()
        db_count_before = len(nd.FOODS)
        seq = [
            _openai_ok({
                "food_name": "Truffle Quinoa Harvest Bowl",
                "confidence": 0.84,
                "is_food": True,
                "alternatives": ["Mediterranean Quinoa Bowl"],
            }),
            _openai_ok({
                "calories": 420,
                "protein_g": 15.5,
                "carbs_g": 52.0,
                "fat_g": 16.0,
                "fiber_g": 7.5,
                "vitamin_c_mg": 18.0,
                "calcium_mg": 95.0,
                "iron_mg": 3.4,
                "serving_size": "1 bowl (280g)",
            }),
        ]
        sent_prompts = []

        def fake_two_step(url, headers=None, json=None, timeout=None):
            msg_content = json["messages"][0]["content"]
            sent_prompts.append(msg_content if isinstance(msg_content, str) else msg_content[0]["text"])
            return seq.pop(0)

        with mock.patch("ai_providers.requests.post", side_effect=fake_two_step):
            r_est = self.client.post("/api/scan", json={"image": SAMPLE_JPG_2}, headers=self.headers)

        self.assertEqual(r_est.status_code, 200, r_est.get_json())
        j = r_est.get_json()
        self.assertEqual(j["source"], "ai_estimate")
        self.assertEqual(j["food_name"], "Truffle Quinoa Harvest Bowl")
        self.assertEqual(j["nutrition"]["calories"], 420.0)
        self.assertEqual(j["nutrition"]["protein_g"], 15.5)
        self.assertEqual(len(nd.FOODS), db_count_before)
        self.assertIn("Estimate nutrition for one standard serving of Truffle Quinoa Harvest Bowl", sent_prompts[1])

        det_html = self.client.get("/analysis/detected").get_data(as_text=True)
        self.assertIn("Estimated by AI", det_html)
        self.assertIn("Truffle Quinoa Harvest Bowl", det_html)
        # UI must NEVER display internal provider_used names or 429/rate-limit text
        self.assertNotIn("openrouter_free", det_html)
        self.assertNotIn("openrouter_paid", det_html)

    def test_no_food_and_silent_all_providers_fail_error(self):
        nf_resp = _gemini_ok({"food_name": "", "confidence": 0.05, "is_food": False, "alternatives": []})
        with mock.patch("ai_providers.requests.post", return_value=nf_resp):
            r = self.client.post("/api/scan", json={"image": SAMPLE_JPG_1}, headers=self.headers)
        self.assertEqual(r.status_code, 200)
        j = r.get_json()
        self.assertFalse(j["is_food"])
        self.assertEqual(j["message"], "No food detected, try again")

        # All providers fail -> generic friendly error ONLY (no 429/rate-limit/quota/provider names/keys)
        vision.reset_scan_caches()

        def all_fail(url, headers=None, json=None, timeout=None):
            return _resp(429, text='{"error":"rate limit quota exceeded gsk_MockGroqKey1234567890"}')

        with mock.patch("ai_providers.requests.post", side_effect=all_fail):
            r_err = self.client.post("/api/scan", json={"image": SAMPLE_JPG_2}, headers=self.headers)
        self.assertEqual(r_err.status_code, 500)
        err_txt = json.dumps(r_err.get_json()).lower()
        for forbidden in ("429", "rate limit", "rate-limit", "quota", "cooldown", "gemini", "grok", "groq", "openrouter", "mistral", "mock"):
            self.assertNotIn(forbidden, err_txt)

    def test_frontend_resize_and_no_secrets_or_provider_strings(self):
        for route in ("/analysis/log", "/analysis/camera"):
            html = self.client.get(route).get_data(as_text=True)
            self.assertIn('accept="image/*" capture="environment"', html)
            self.assertIn("1024", html)
            low = html.lower()
            for secret in ("gemini_api_key", "xai_api_key", "openrouter_api_key", "groq_api_key", "mistral_api_key", "openrouter_paid_model", "rate limit", "cooldown"):
                self.assertNotIn(secret, low)


if __name__ == "__main__":
    unittest.main()
