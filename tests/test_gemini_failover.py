import os
import py_compile
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import gemini_ai


class _FakeError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


class _FakeResponse:
    def __init__(self, text):
        self.text = text


class TestGeminiFailover(unittest.TestCase):
    def setUp(self):
        gemini_ai.reset_failover_cache()

    def test_files_compile(self):
        py_compile.compile(str(ROOT / "gemini_ai.py"), doraise=True)
        py_compile.compile(str(ROOT / "app.py"), doraise=True)

    def test_placeholder_keys_ignored(self):
        with patch.dict(
            os.environ,
            {
                "GEMINI_API_KEY_1": "your-primary-gemini-api-key",
                "GEMINI_API_KEY_2": "AIzaSyValidBackupKey1234567890",
                "GEMINI_API_KEY_3": "",
            },
            clear=False,
        ):
            keys = gemini_ai.get_configured_keys()
            self.assertEqual(len(keys), 1)
            self.assertIn("AIzaSy", keys[0][1])

    def test_model_expiry_failover_to_second_model(self):
        calls = []

        class FakeModels:
            def __init__(self, api_key):
                self.api_key = api_key

            def generate_content(self, model, contents, config=None):
                calls.append((self.api_key, model))
                if model == "gemini-3.8-flash":
                    raise _FakeError(404, "Model is deprecated and no longer available")
                return _FakeResponse("Healthy meal plan ready!")

        fake_genai = types.SimpleNamespace(
            Client=lambda api_key: types.SimpleNamespace(models=FakeModels(api_key))
        )
        fake_types = types.SimpleNamespace(
            GenerateContentConfig=lambda **kwargs: kwargs
        )

        with patch.object(gemini_ai, "_GENAI_AVAILABLE", True), \
             patch.object(gemini_ai, "genai", fake_genai), \
             patch.object(gemini_ai, "genai_types", fake_types):
            res = gemini_ai.generate_with_fallback(
                "Plan my meals",
                models=["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"],
                extra_keys=["AIzaSyKeyOne1234567890"],
            )

        self.assertTrue(res.ok)
        self.assertEqual(res.model_used, "gemini-3.6-flash")
        self.assertTrue(res.used_fallback)
        self.assertEqual(calls, [
            ("AIzaSyKeyOne1234567890", "gemini-3.8-flash"),
            ("AIzaSyKeyOne1234567890", "gemini-3.6-flash"),
        ])

    def test_expired_key_rotates_immediately_to_backup_key(self):
        calls = []

        class FakeModels:
            def __init__(self, api_key):
                self.api_key = api_key

            def generate_content(self, model, contents, config=None):
                calls.append((self.api_key, model))
                if self.api_key == "AIzaSyExpiredKey1111111":
                    raise _FakeError(400, "API key expired. Please renew the API key.")
                return _FakeResponse("Backup key response!")

        fake_genai = types.SimpleNamespace(
            Client=lambda api_key: types.SimpleNamespace(models=FakeModels(api_key))
        )
        fake_types = types.SimpleNamespace(
            GenerateContentConfig=lambda **kwargs: kwargs
        )

        with patch.object(gemini_ai, "_GENAI_AVAILABLE", True), \
             patch.object(gemini_ai, "genai", fake_genai), \
             patch.object(gemini_ai, "genai_types", fake_types):
            res = gemini_ai.generate_with_fallback(
                "Give nutrition advice",
                models=["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"],
                extra_keys=["AIzaSyExpiredKey1111111", "AIzaSyHealthyKey2222222"],
            )

        self.assertTrue(res.ok)
        self.assertEqual(res.model_used, "gemini-3.8-flash")
        self.assertTrue(res.used_fallback)
        self.assertIn("Key #2", res.key_label)
        # Should skip remaining models on Key #1 as soon as Key #1 reports expired
        self.assertEqual(calls, [
            ("AIzaSyExpiredKey1111111", "gemini-3.8-flash"),
            ("AIzaSyHealthyKey2222222", "gemini-3.8-flash"),
        ])


if __name__ == "__main__":
    unittest.main()
