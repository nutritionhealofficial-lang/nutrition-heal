"""Comprehensive tests for independent AI food photo scanning, Indian thali recognition,
90% proactive quota switching, Gemini -> Groq fallback, recovery, and security."""
import base64
import json
import os
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import requests

FLASK_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if FLASK_DIR not in sys.path:
    sys.path.insert(0, FLASK_DIR)

import ai_providers
import app as flask_app
import db
import nutrition_data as nd
import vision

# Valid tiny 1x1 JPEG bytes for testing
_TINY_PNG = base64.b64encode(
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\x18\xdd\x8d\xb0\x00\x00\x00\x00IEND\xaeB`\x82"
).decode("ascii")
_IMG_URL_1 = f"data:image/png;base64,{_TINY_PNG}"


def _make_img(seed: bytes) -> str:
    raw = b"\x89PNG\r\n\x1a\n" + seed + b"IEND"
    return "data:image/png;base64," + base64.b64encode(raw).decode("ascii")


class _FakeResp:
    def __init__(self, status_code=200, payload=None, text="", headers=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text or (json.dumps(payload) if payload is not None else "")
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


def _gemini_ok(obj: dict, model: str = "gemini-3.6-flash", tokens: int = 1800, headers=None):
    return _FakeResp(
        200,
        {
            "model": model,
            "candidates": [{"content": {"parts": [{"text": json.dumps(obj)}]}}],
            "usageMetadata": {"totalTokenCount": tokens},
        },
        headers=headers,
    )


def _groq_ok(obj: dict, model: str = "qwen/qwen3.8-27b", tokens: int = 2100, headers=None):
    return _FakeResp(
        200,
        {
            "model": model,
            "choices": [{"message": {"content": json.dumps(obj)}}],
            "usage": {"total_tokens": tokens},
        },
        headers=headers,
    )


class TestAIVisionUpgrade(unittest.TestCase):
    def setUp(self):
        self._orig_db = flask_app.DB_PATH
        self._td = tempfile.TemporaryDirectory()
        flask_app.DB_PATH = os.path.join(self._td.name, "vision_test.db")
        db.init(flask_app.DB_PATH)
        flask_app.app.config["TESTING"] = True
        vision.reset_scan_caches()

    def tearDown(self):
        vision.reset_scan_caches()
        flask_app.DB_PATH = self._orig_db
        self._td.cleanup()

    def test_01_provider_registry_and_model_priority_only_gemini_and_groq(self):
        pids = [c["id"] for c in ai_providers.PROVIDER_CONFIG]
        self.assertEqual(pids, ["gemini", "groq", "openrouter", "nvidia", "cloudflare"])
        # Confirm no paid billing or unsupported providers (Mistral, xAI, paid OpenRouter)
        for forbidden in ("openrouter_paid", "mistral", "grok", "xai"):
            self.assertNotIn(forbidden, pids)

        # Default verified priority order
        with patch.dict(os.environ, {"GEMINI_MODELS": "", "GROQ_MODELS": ""}, clear=False):
            self.assertEqual(
                ai_providers._get_provider_models(ai_providers.PROVIDER_CONFIG[0]),
                ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"],
            )
            self.assertEqual(
                ai_providers._get_provider_models(ai_providers.PROVIDER_CONFIG[1]),
                ["qwen/qwen3.8-27b"],
            )

        # GEMINI_MODELS reuse + deprecated gemini-3.5-flash auto-mapped to gemini-3.6-flash
        with patch.dict(os.environ, {"GEMINI_MODELS": "gemini-3.5-flash,gemini-3.5-flash-lite,gemini-3.1-flash-lite"}, clear=False):
            self.assertEqual(
                ai_providers._get_provider_models(ai_providers.PROVIDER_CONFIG[0]),
                ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"],
            )

    def test_02_proactive_90_percent_quota_switch_and_provider_bucket(self):
        env = {"GEMINI_API_KEY": "AIzaFakeKeyForTest123456", "GROQ_API_KEY": "gsk_FakeKeyForTest123456", "GEMINI_MODELS": ""}
        # Consume 9 of 10 RPM (90%) on gemini-3.6-flash
        now = time.time()
        for _ in range(9):
            ai_providers.quota_tracker.record_usage("gemini", "gemini-3.6-flash", tokens=1000, now=now)

        elig1, reason1 = ai_providers.quota_tracker.is_eligible("gemini", "gemini-3.6-flash", now=now)
        self.assertFalse(elig1)
        self.assertIn("90.0%", reason1)

        called_urls = []
        sample_resp = {"is_food": True, "items": [{"name": "Kanda Poha", "grams": 150, "confidence": 0.92, "per_100g": {"calories": 158, "protein_g": 3.2, "carbs_g": 28.0, "fat_g": 3.8}}]}

        def fake_post(url, headers=None, json=None, timeout=None):
            called_urls.append(url)
            return _gemini_ok(sample_resp, model="gemini-3.5-flash-lite")

        with patch.dict(os.environ, env, clear=False), patch("ai_providers.requests.post", side_effect=fake_post):
            res = ai_providers.analyze_food_image(_make_img(b"quota90"))
            self.assertEqual(res["provider_used"], "gemini")
            self.assertEqual(res["model_used"], "gemini-3.5-flash-lite")
            # Must NOT have even attempted gemini-3.6-flash
            self.assertTrue(all("gemini-3.6-flash" not in u for u in called_urls))

        # Now saturate shared provider-level Gemini RPM (27/30 = 90%) -> must jump straight to Groq!
        for _ in range(18):
            ai_providers.quota_tracker.record_usage("gemini", "gemini-3.5-flash-lite", tokens=1000, now=now)
        called_urls.clear()

        def fake_post_groq(url, headers=None, json=None, timeout=None):
            called_urls.append(url)
            return _groq_ok(sample_resp)

        with patch.dict(os.environ, env, clear=False), patch("ai_providers.requests.post", side_effect=fake_post_groq):
            res2 = ai_providers.analyze_food_image(_make_img(b"shared90"))
            self.assertEqual(res2["provider_used"], "groq")
            self.assertEqual(res2["model_used"], "qwen/qwen3.8-27b")
            self.assertTrue(all("groq.com" in u for u in called_urls))

    def test_03_reactive_fallback_chain_gemini_to_groq_and_auto_recovery(self):
        env = {"GEMINI_API_KEY": "AIzaFakeKeyForTest123456", "GROQ_API_KEY": "gsk_FakeKeyForTest123456", "GEMINI_MODELS": ""}
        calls = []
        thali_resp = {"is_food": True, "items": [{"name": "Misal Pav", "grams": 280, "confidence": 0.9, "per_100g": {"calories": 195, "protein_g": 6.5, "carbs_g": 26.0, "fat_g": 7.2}}]}

        def fake_post(url, headers=None, json=None, timeout=None):
            calls.append(url)
            if "gemini-3.6-flash" in url:
                return _FakeResp(429, text="rate limit exceeded", headers={"Retry-After": "15"})
            if "gemini-3.5-flash-lite" in url:
                return _FakeResp(503, text="service unavailable")
            if "gemini-3.1-flash-lite" in url:
                raise ai_providers.requests.Timeout("timed out")
            return _groq_ok(thali_resp)

        with patch.dict(os.environ, env, clear=False), patch("ai_providers.requests.post", side_effect=fake_post):
            res = ai_providers.analyze_food_image(_make_img(b"fallback_chain"))
            self.assertEqual(res["provider_used"], "groq")
            self.assertEqual(res["model_used"], "qwen/qwen3.8-27b")
            self.assertEqual(len(calls), 4)

        # Verify automatic recovery once cooldown timestamp has elapsed
        future_ts = time.time() + 120.0
        elig, _ = ai_providers.quota_tracker.is_eligible("gemini", "gemini-3.6-flash", now=future_ts)
        self.assertTrue(elig)

    def test_04_complete_indian_thali_individual_dishes_and_dataset_independence(self):
        env = {"GEMINI_API_KEY": "AIzaFakeKeyForTest123456", "GEMINI_MODELS": ""}
        maharashtrian_thali = {
            "is_food": True,
            "items": [
                {"name": "Whole Wheat Chapati", "count": 2, "grams": 70, "serving_label": "2 pcs", "confidence": 0.95,
                 "per_100g": {"calories": 297, "protein_g": 9.8, "carbs_g": 55.0, "fat_g": 3.7, "fiber_g": 7.4, "calcium_mg": 35, "iron_mg": 3.1, "vitamin_c_mg": 0}},
                {"name": "Varan (Maharashtrian Toor Dal)", "count": 1, "grams": 150, "serving_label": "1 katori", "confidence": 0.91,
                 "per_100g": {"calories": 105, "protein_g": 5.8, "carbs_g": 16.5, "fat_g": 1.8, "fiber_g": 3.5, "calcium_mg": 24, "iron_mg": 1.4, "vitamin_c_mg": 2}},
                {"name": "Steamed Indrayani Rice", "count": 1, "grams": 140, "serving_label": "1 bowl", "confidence": 0.93,
                 "per_100g": {"calories": 130, "protein_g": 2.6, "carbs_g": 28.5, "fat_g": 0.3, "fiber_g": 0.4, "calcium_mg": 10, "iron_mg": 0.4, "vitamin_c_mg": 0}},
                {"name": "Bharli Vangi (Stuffed Brinjal Bhaji)", "count": 1, "grams": 110, "serving_label": "1 katori", "confidence": 0.86,
                 "per_100g": {"calories": 142, "protein_g": 3.8, "carbs_g": 12.0, "fat_g": 8.9, "fiber_g": 4.2, "calcium_mg": 28, "iron_mg": 1.1, "vitamin_c_mg": 6}},
                {"name": "Methi Chi Bhaji", "count": 1, "grams": 90, "serving_label": "1 katori", "confidence": 0.60, "uncertain": True,
                 "alternatives": ["Palak Bhaji", "Shepu Chi Bhaji"],
                 "per_100g": {"calories": 95, "protein_g": 4.1, "carbs_g": 7.5, "fat_g": 5.2, "fiber_g": 4.8, "calcium_mg": 140, "iron_mg": 3.2, "vitamin_c_mg": 25}},
                {"name": "Shengdana Chutney", "count": 1, "grams": 15, "serving_label": "1 tbsp", "confidence": 0.88,
                 "per_100g": {"calories": 485, "protein_g": 21.0, "carbs_g": 18.0, "fat_g": 38.0, "fiber_g": 6.5, "calcium_mg": 55, "iron_mg": 2.8, "vitamin_c_mg": None}},
                {"name": "Koshimbir (Cucumber Onion Salad)", "count": 1, "grams": 60, "serving_label": "1 small bowl", "confidence": 0.90,
                 "per_100g": {"calories": 45, "protein_g": 1.5, "carbs_g": 6.8, "fat_g": 1.2, "fiber_g": 1.6, "calcium_mg": 25, "iron_mg": 0.5, "vitamin_c_mg": 12}},
                {"name": "Roasted Udad Papad", "count": 1, "grams": 14, "serving_label": "1 pc", "confidence": 0.94,
                 "per_100g": {"calories": 355, "protein_g": 22.0, "carbs_g": 56.0, "fat_g": 3.2, "fiber_g": 6.0, "calcium_mg": 80, "iron_mg": 4.5, "vitamin_c_mg": 0}},
                # Duplicate region test (same name) -> must be deduplicated!
                {"name": "Roasted Udad Papad", "count": 1, "grams": 14, "serving_label": "1 pc", "confidence": 0.80,
                 "per_100g": {"calories": 355, "protein_g": 22.0, "carbs_g": 56.0, "fat_g": 3.2}},
                # Dish absent from dataset -> must be kept as-is!
                {"name": "Matcha Chia Pudding", "count": 1, "grams": 100, "serving_label": "1 cup", "confidence": 0.89,
                 "per_100g": {"calories": 145, "protein_g": 4.5, "carbs_g": 14.0, "fat_g": 7.8, "fiber_g": 6.2, "calcium_mg": 120, "iron_mg": 1.5, "vitamin_c_mg": None}},
            ],
        }

        with patch.dict(os.environ, env, clear=False), patch("ai_providers.requests.post", return_value=_gemini_ok(maharashtrian_thali)):
            out = vision.scan_plate(_make_img(b"full_thali"), nd)
            self.assertTrue(out["is_food"])
            self.assertEqual(out["source"], "ai_estimate")
            self.assertEqual(len(out["items"]), 9)  # 10 raw minus 1 duplicate papad = 9 distinct items

            # Every item MUST be strictly independent AI (never forced/replaced by DB)
            for it in out["items"]:
                self.assertEqual(it["source"], "ai")
                self.assertEqual(it["source_label"], "Estimated by AI")
                self.assertEqual(it["match_type"], "ai_independent")

            # Specific dish names preserved, including non-dataset dish
            names = [it["name"] for it in out["items"]]
            self.assertIn("Varan (Maharashtrian Toor Dal)", names)
            self.assertIn("Matcha Chia Pudding", names)

            # Uncertain dish flagged with alternatives
            methi = next(it for it in out["items"] if "Methi" in it["name"])
            self.assertTrue(methi["uncertain"])
            self.assertIn("Palak Bhaji", methi["alternatives"])

            # Unavailable micronutrient kept as None (NEVER coerced to 0)
            chutney = next(it for it in out["items"] if "Shengdana" in it["name"])
            self.assertIsNone(chutney["vitc"])

            # Combined meal totals match sum of individual dishes
            expected_kcal = round(sum(it["kcal"] for it in out["items"]), 2)
            self.assertAlmostEqual(out["meal_totals"]["kcal"], expected_kcal, delta=0.1)

    def test_05_nutrition_validation_and_user_correction_recalculation(self):
        # Impossible macro sum (>105g per 100g) gets nulled safely; Atwater mismatch gets corrected
        bad = ai_providers._validate_and_clean_per_100g({"calories": 900, "protein_g": 60, "carbs_g": 60, "fat_g": 30})
        self.assertIsNone(bad["protein_g"])

        mismatch = ai_providers._validate_and_clean_per_100g({"calories": 850, "protein_g": 5.0, "carbs_g": 20.0, "fat_g": 2.0})
        # Atwater = 20 + 80 + 18 = 118 kcal -> 850 is > 2.5x off, so corrected to 118
        self.assertAlmostEqual(mismatch["calories"], 118.0, delta=0.5)

        # User edits food name -> rematch_item fetches fresh independent AI nutrition & scales by grams
        env = {"GEMINI_API_KEY": "AIzaFakeKeyForTest123456", "GEMINI_MODELS": ""}
        est_resp = {"calories": 165, "protein_g": 9.5, "carbs_g": 12.0, "fat_g": 8.5, "fiber_g": 3.2, "calcium_mg": 180, "iron_mg": 2.4, "vitamin_c_mg": 18, "typical_serving_g": 150, "serving_label": "1 katori"}
        with patch.dict(os.environ, env, clear=False), patch("ai_providers.requests.post", return_value=_gemini_ok(est_resp)):
            updated = vision.rematch_item("Palak Paneer", nd, grams=200.0)
            self.assertEqual(updated["source"], "ai")
            self.assertEqual(updated["name"], "Palak Paneer")
            self.assertAlmostEqual(updated["kcal"], 330.0, delta=0.5)  # 165 * 200/100
            self.assertAlmostEqual(updated["protein"], 19.0, delta=0.5)

    def test_06_complete_provider_failure_no_key_leak_and_manual_search_intact(self):
        c = flask_app.app.test_client()
        c.get("/auth")
        with c.session_transaction() as sess:
            csrf = sess.get("csrf", "")
        hdrs = {"X-CSRF-Token": csrf}
        c.post("/api/auth/guest", json={}, headers=hdrs)
        with c.session_transaction() as sess:
            csrf = sess.get("csrf", csrf)
        hdrs = {"X-CSRF-Token": csrf}
        c.post("/api/profile", json={
            "name": "ScanTester", "age": 25, "gender": "Male", "height": 170, "weight": 68,
            "goal": "Maintain Health", "diet": ["Vegetarian"], "activity": "Moderately Active",
            "water": "2 - 3 L", "meal_routine": ["b", "l", "d"],
        }, headers=hdrs)

        secret_gem = "AIzaSuperSecretTestKey99999"
        secret_grq = "gsk_SuperSecretGroqKey99999"
        env = {"GEMINI_API_KEY": secret_gem, "GROQ_API_KEY": secret_grq, "GEMINI_MODELS": ""}

        with patch.dict(os.environ, env, clear=False), patch("ai_providers.requests.post", return_value=_FakeResp(503, text=f"upstream fail {secret_gem}")):
            r = c.post("/api/scan", json={"image": _make_img(b"all_fail")}, headers=hdrs)
            self.assertEqual(r.status_code, 503)
            self.assertEqual(r.get_json()["error_code"], "service_unavailable")
            body_txt = r.get_data(as_text=True)
            self.assertNotIn(secret_gem, body_txt)
            self.assertNotIn(secret_grq, body_txt)

        # Manual dataset-based food search remains completely intact!
        r_manual = c.get("/api/foods?q=poha")
        self.assertEqual(r_manual.status_code, 200)
        items = r_manual.get_json()
        self.assertTrue(len(items) > 0)

    def test_07_overall_scan_timeout_and_verify_budget(self):
        """Overall scan timeout halts sequential fallbacks cleanly and skips optional verify when budget is low."""
        env = {"GEMINI_API_KEY": "AIzaFakeKeyForTest123456", "GROQ_API_KEY": "gsk_FakeGroqKeyForTest1234", "GEMINI_MODELS": ""}
        calls = []

        # 1. Exhausted deadline stops fallback after first slow failure
        clock = [100.0]

        def fake_monotonic():
            return clock[0]

        def slow_fail(url, headers=None, json=None, timeout=None):
            calls.append((url, timeout))
            clock[0] += ai_providers.OVERALL_SCAN_TIMEOUT_SECONDS - 1.0  # Consumes almost entire overall budget
            raise requests.Timeout("slow upstream")

        with patch.dict(os.environ, env, clear=False), \
             patch("ai_providers.time.monotonic", side_effect=fake_monotonic), \
             patch("ai_providers.requests.post", side_effect=slow_fail):
            with self.assertRaises(RuntimeError) as ctx:
                ai_providers.analyze_food_image(_make_img(b"overall_timeout_1"))
            self.assertIn("timed out", str(ctx.exception).lower())
        # Must NOT attempt all 4 models once overall deadline is exhausted
        self.assertEqual(len(calls), 1)

        # 2. Primary succeeds with low-confidence item, but only 5s left -> skips 2nd-model verify cleanly
        ai_providers.reset_provider_cooldowns()
        ai_providers.clear_vision_cache()
        calls.clear()
        clock[0] = 200.0

        def slow_uncertain_ok(url, headers=None, json=None, timeout=None):
            calls.append(url)
            clock[0] += ai_providers.OVERALL_SCAN_TIMEOUT_SECONDS - 5.0  # Only 5s remaining (< MIN_VERIFY_REMAINING_SECONDS=10s)
            return _gemini_ok({
                "is_food": True,
                "items": [{
                    "name": "Dal", "alternatives": ["Varan", "Amti"], "uncertain": True,
                    "grams": 150, "confidence": 0.45, "per_100g": {"calories": 100, "protein_g": 6, "carbs_g": 14, "fat_g": 2},
                }],
            })

        with patch.dict(os.environ, env, clear=False), \
             patch("ai_providers.time.monotonic", side_effect=fake_monotonic), \
             patch("ai_providers.requests.post", side_effect=slow_uncertain_ok):
            res = ai_providers.analyze_food_image(_make_img(b"overall_timeout_2"), verify_uncertain=True)
        self.assertEqual(len(calls), 1)  # Optional verification skipped cleanly
        self.assertIsNone(res["verified_by"])

    def test_08_cross_worker_sqlite_quota_sharing(self):
        """Two separate QuotaTracker instances (simulating Gunicorn --workers 2) share cooldowns & 90% counts."""
        db_file = os.path.join(tempfile.mkdtemp(), "shared_vision_quota.db")
        worker_a = ai_providers.QuotaTracker(db_path=db_file)
        worker_b = ai_providers.QuotaTracker(db_path=db_file)
        worker_a.reset()

        now = 1_700_000_000.0
        # Worker A marks cooldown on gemini-3.6-flash -> Worker B immediately sees it
        worker_a.mark_cooldown("gemini", "gemini-3.6-flash", seconds=60.0, provider_wide=False, now=now)
        ok_b, reason_b = worker_b.is_eligible("gemini", "gemini-3.6-flash", now=now + 5.0)
        self.assertFalse(ok_b)
        self.assertIn("model_cooldown", reason_b)

        # After cooldown expires, Worker B automatically restores eligibility
        ok_after, _ = worker_b.is_eligible("gemini", "gemini-3.6-flash", now=now + 65.0)
        self.assertTrue(ok_after)

        # Worker A consumes 9/10 RPM on gemini-3.6-flash (90%) -> Worker B immediately triggers proactive fallback
        t2 = now + 100.0
        for _ in range(9):
            worker_a.record_usage("gemini", "gemini-3.6-flash", tokens=1000, now=t2)
        ok_90, reason_90 = worker_b.is_eligible("gemini", "gemini-3.6-flash", now=t2 + 1.0)
        self.assertFalse(ok_90)
        self.assertIn("quota_threshold", reason_90)

    def test_09_null_micronutrients_end_to_end_safety(self):
        """Unavailable micronutrients (None) stay safe through scan -> /api/meals -> DB -> analysis & history."""
        c = flask_app.app.test_client()
        c.get("/demo")
        with c.session_transaction() as sess:
            sess.setdefault("csrf", "tok_null_micro")
            hdrs = {"X-CSRF-Token": sess["csrf"]}

        env = {"GEMINI_API_KEY": "AIzaFakeKeyForTest123456", "GEMINI_MODELS": ""}
        payload = {
            "is_food": True,
            "items": [{
                "name": "Homemade Bhakri Special",
                "alternatives": ["Jowar Bhakri"],
                "uncertain": False,
                "serving_label": "1 pc",
                "count": 1,
                "grams": 100,
                "confidence": 0.92,
                "per_100g": {
                    "calories": 220, "protein_g": 6.0, "carbs_g": 44.0, "fat_g": 2.0,
                    "fiber_g": 5.0, "calcium_mg": None, "iron_mg": None, "vitamin_c_mg": None,
                },
            }],
        }
        with patch.dict(os.environ, env, clear=False), patch("ai_providers.requests.post", return_value=_gemini_ok(payload)):
            r_scan = c.post("/api/scan", json={"image": _make_img(b"null_micro_e2e")}, headers=hdrs)
        self.assertEqual(r_scan.status_code, 200)
        it = r_scan.get_json()["items"][0]
        self.assertIsNone(it["calcium"])
        self.assertIsNone(it["iron"])
        self.assertIsNone(it["vitc"])

        # Detected page renders cleanly without crashing on None micronutrients
        r_det = c.get("/analysis/detected")
        self.assertEqual(r_det.status_code, 200)
        self.assertIn("Homemade Bhakri Special", r_det.get_data(as_text=True))

        # Log the AI item with null micronutrients to DB
        r_log = c.post("/api/meals", json={
            "meal_time": "l",
            "idempotency_key": "idem_null_micro_01",
            "items": [{
                "source": "ai", "id": it["id"], "name": it["name"],
                "qty": 1, "grams": 100, "count": 1, "per_100g": it["per_100g"],
            }],
        }, headers=hdrs)
        self.assertEqual(r_log.status_code, 200, r_log.get_json())

        # Meal analysis and history APIs compute cleanly without TypeError on None
        r_ana = c.get("/api/meal-analysis?meal=l")
        self.assertEqual(r_ana.status_code, 200)
        r_hist = c.get("/api/history")
        self.assertEqual(r_hist.status_code, 200)

    def test_10_distinct_error_messages_for_all_six_failure_modes(self):
        """All 6 scan failure modes return distinct, accurate messages (never misclassifying backend errors as blurry photo)."""
        c = flask_app.app.test_client()
        c.get("/demo")
        with c.session_transaction() as sess:
            sess.setdefault("csrf", "tok_six_errs")
            hdrs = {"X-CSRF-Token": sess["csrf"]}

        # 1. Missing API configuration (no GEMINI_API_KEY and no GROQ_API_KEY)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "GROQ_API_KEY": ""}, clear=False):
            r_cfg = c.post("/api/scan", json={"image": _make_img(b"err_cfg")}, headers=hdrs)
        self.assertEqual(r_cfg.status_code, 503)
        j_cfg = r_cfg.get_json()
        self.assertEqual(j_cfg["error_code"], "api_config_missing")
        self.assertIn("not configured", j_cfg["message"].lower())
        self.assertNotIn("photo clearly", j_cfg["message"].lower())

        env = {"GEMINI_API_KEY": "AIzaFakeKeyForTest123456", "GROQ_API_KEY": "gsk_FakeGroqKeyForTest1234", "GEMINI_MODELS": ""}

        # 2. Temporary AI service unavailability (503 across providers)
        vision.reset_scan_caches()
        with patch.dict(os.environ, env, clear=False), patch("ai_providers.requests.post", return_value=_FakeResp(503, text="down")):
            r_unavail = c.post("/api/scan", json={"image": _make_img(b"err_unavail")}, headers=hdrs)
        self.assertEqual(r_unavail.status_code, 503)
        j_unavail = r_unavail.get_json()
        self.assertEqual(j_unavail["error_code"], "service_unavailable")
        self.assertIn("temporarily unavailable", j_unavail["message"].lower())

        # 3. API quota exhaustion (429 across providers)
        vision.reset_scan_caches()
        with patch.dict(os.environ, env, clear=False), patch("ai_providers.requests.post", return_value=_FakeResp(429, text="quota")):
            r_quota = c.post("/api/scan", json={"image": _make_img(b"err_quota")}, headers=hdrs)
        self.assertEqual(r_quota.status_code, 429)
        j_quota = r_quota.get_json()
        self.assertEqual(j_quota["error_code"], "quota_exhausted")
        self.assertIn("usage limit", j_quota["message"].lower())

        # 4. Unclear or unsupported photograph (invalid data URL)
        r_bad = c.post("/api/scan", json={"image": "not-an-image"}, headers=hdrs)
        self.assertEqual(r_bad.status_code, 400)
        j_bad = r_bad.get_json()
        self.assertEqual(j_bad["error_code"], "invalid_photo")
        self.assertIn("unsupported format", j_bad["message"].lower())

        # 5. No recognisable food detected
        vision.reset_scan_caches()
        with patch.dict(os.environ, env, clear=False), patch("ai_providers.requests.post", return_value=_gemini_ok({"is_food": False, "items": []})):
            r_nofood = c.post("/api/scan", json={"image": _make_img(b"err_nofood")}, headers=hdrs)
        self.assertEqual(r_nofood.status_code, 200)
        j_nofood = r_nofood.get_json()
        self.assertEqual(j_nofood["status"], "no_food")
        self.assertIn("no food detected", j_nofood["message"].lower())

        # 6. Scanning timeout (requests.Timeout across providers)
        vision.reset_scan_caches()
        with patch.dict(os.environ, env, clear=False), patch("ai_providers.requests.post", side_effect=requests.Timeout("slow")):
            r_to = c.post("/api/scan", json={"image": _make_img(b"err_timeout")}, headers=hdrs)
        self.assertEqual(r_to.status_code, 504)
        j_to = r_to.get_json()
        self.assertEqual(j_to["error_code"], "scan_timeout")
        self.assertIn("timed out", j_to["message"].lower())

        # Confirm all 6 messages are pairwise distinct
        msgs = {j_cfg["message"], j_unavail["message"], j_quota["message"], j_bad["message"], j_nofood["message"], j_to["message"]}
        self.assertEqual(len(msgs), 6)


if __name__ == "__main__":
    unittest.main()
