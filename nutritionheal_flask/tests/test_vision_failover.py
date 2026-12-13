import io
import json
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import nutrition_data as nd
import vision


class _FakeHTTPResp:
    def __init__(self, payload):
        self._data = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestVisionGeminiFailover(unittest.TestCase):
    def setUp(self):
        vision.reset_failover_cache()

    def test_model_expiry_failover_switches_to_second_model(self):
        calls = []

        def fake_urlopen(req, timeout=12):
            calls.append(req.full_url)
            if "gemini-3.8-flash" in req.full_url:
                raise urllib.error.HTTPError(
                    req.full_url, 404, "Not Found", {}, io.BytesIO(b'{"error":{"message":"Model deprecated"}}')
                )
            payload = {
                "candidates": [{
                    "content": {
                        "parts": [{
                            "text": '[{"key":"poha","label":"Poha","confidence":0.92,"items":[{"id":"poha","qty":1}]}]'
                        }]
                    }
                }]
            }
            return _FakeHTTPResp(payload)

        with patch.dict(os.environ, {"GEMINI_API_KEY_1": "AIzaSyTestKey1234567890", "DEV_DISABLE_GEMINI": "0"}, clear=False), \
             patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = vision.detect(b"\x89PNG\r\n\x1a\n" + b"0" * 30, "meal.png", nd.FOODS_BY_ID)

        self.assertEqual(res[0]["key"], "poha")
        self.assertEqual(res[0]["confidence"], 0.92)
        self.assertEqual(len(calls), 2)
        self.assertIn("gemini-3.8-flash", calls[0])
        self.assertIn("gemini-3.6-flash", calls[1])

    def test_expired_key_rotates_to_backup_key(self):
        calls = []

        def fake_urlopen(req, timeout=12):
            calls.append(req.full_url)
            if "key=AIzaSyExpiredKey1111111" in req.full_url:
                raise urllib.error.HTTPError(
                    req.full_url, 400, "Bad Request", {}, io.BytesIO(b'{"error":{"message":"API key expired"}}')
                )
            payload = {
                "candidates": [{
                    "content": {
                        "parts": [{
                            "text": '[{"key":"dal_rice","label":"Dal Rice","confidence":0.88,"items":[{"id":"dal_rice","qty":1}]}]'
                        }]
                    }
                }]
            }
            return _FakeHTTPResp(payload)

        with patch.dict(
            os.environ,
            {
                "GEMINI_API_KEY_1": "AIzaSyExpiredKey1111111",
                "GEMINI_API_KEY_2": "AIzaSyBackupKey22222222",
                "DEV_DISABLE_GEMINI": "0",
            },
            clear=False,
        ), patch("urllib.request.urlopen", side_effect=fake_urlopen):
            res = vision.detect(b"\xff\xd8\xff" + b"0" * 30, "dish.jpg", nd.FOODS_BY_ID)

        self.assertEqual(res[0]["key"], "dal_rice")
        self.assertEqual(len(calls), 2)
        self.assertIn("AIzaSyExpiredKey1111111", calls[0])
        self.assertIn("AIzaSyBackupKey22222222", calls[1])

    def test_falls_back_to_demo_stub_when_no_keys(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "GEMINI_API_KEY_1": "", "GEMINI_API_KEY_2": "", "GEMINI_API_KEY_3": ""}, clear=False):
            res = vision.detect(b"\x89PNG\r\n\x1a\n" + b"0" * 30, "veg_pulao.png", nd.FOODS_BY_ID)
        self.assertEqual(res[0]["key"], "veg_pulao")
        self.assertGreaterEqual(res[0]["confidence"], 0.75)


if __name__ == "__main__":
    unittest.main()
