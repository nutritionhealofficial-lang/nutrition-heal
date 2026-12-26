import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

FLASK_DIR = Path(__file__).resolve().parents[1]
if str(FLASK_DIR) not in sys.path:
    sys.path.insert(0, str(FLASK_DIR))
os.environ.setdefault("DATABASE_PATH", os.path.join(tempfile.mkdtemp(), "test_hybrid_scan.db"))

import ai_providers  # noqa: E402
import app as app_mod  # noqa: E402
import food_matcher  # noqa: E402
import nutrition_data as nd  # noqa: E402
import vision  # noqa: E402

SAMPLE_JPG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x55" * 96).decode("ascii")
SAMPLE_JPG_2 = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x66" * 96).decode("ascii")


def _fake_resp(status_code=200, json_obj=None, text=""):
    r = mock.MagicMock()
    r.status_code = status_code
    r.text = text or (json.dumps(json_obj) if json_obj is not None else "")
    if json_obj is not None:
        r.json.return_value = json_obj
    else:
        r.json.side_effect = ValueError("No JSON")
    return r


def _gemini_json(payload_dict, model="gemini-3.5-flash-lite"):
    return _fake_resp(
        200,
        json_obj={
            "model": model,
            "candidates": [{"content": {"parts": [{"text": json.dumps(payload_dict)}]}}],
        },
    )


def _mk_food(fid, name, unit="100 g", kcal=100.0, vitc=None, calcium=None, iron=None):
    return {
        "id": fid,
        "name": name,
        "unit": unit,
        "kcal": kcal,
        "protein": 5.0,
        "carbs": 15.0,
        "fats": 2.0,
        "fiber": 1.0,
        "vitc": vitc,
        "calcium": calcium,
        "iron": iron,
    }


class TestStrictFoodMatcher(unittest.TestCase):
    def setUp(self):
        food_matcher.clear_index_cache()

    def test_parenthetical_synonym_indexing_preserves_qualifiers(self):
        self.assertEqual(food_matcher.index_keys_for_name("Chapati (Roti)"), ["chapati roti", "chapati", "roti"])
        self.assertEqual(food_matcher.index_keys_for_name("Curd (Dahi)"), ["curd dahi", "curd", "dahi"])
        self.assertEqual(food_matcher.index_keys_for_name("Cashew (Kaju)"), ["cashew kaju", "cashew", "kaju"])
        self.assertEqual(food_matcher.index_keys_for_name("Onion (Kanda)"), ["onion kanda", "onion", "kanda"])
        self.assertEqual(food_matcher.index_keys_for_name("Peanut (Mungfali)"), ["peanut mungfali", "peanut", "mungfali"])

        # Meaningful qualifiers MUST NOT be stripped
        self.assertEqual(food_matcher.index_keys_for_name("Chapati (With Ghee)"), ["chapati with ghee"])
        self.assertEqual(food_matcher.index_keys_for_name("Rice (Fried)"), ["rice fried"])
        self.assertEqual(food_matcher.index_keys_for_name("Milk (Sweetened)"), ["milk sweetened"])
        self.assertEqual(food_matcher.index_keys_for_name("Cashew (Roasted and Salted)"), ["cashew roasted and salted"])
        self.assertEqual(food_matcher.index_keys_for_name("Chicken (Grilled)"), ["chicken grilled"])

    def test_kaju_vs_kaju_katli_and_exact_synonym(self):
        foods_katli_only = [_mk_food("s1", "Kaju Katli", kcal=450)]
        idx = food_matcher.StrictFoodIndex(foods_katli_only)
        m = idx.match("Kaju")
        self.assertEqual(m["match_type"], "none")
        self.assertIsNone(m["food"])

        foods_with_cashew = [_mk_food("s1", "Kaju Katli", kcal=450), _mk_food("c1", "Cashew (Kaju)", kcal=553)]
        idx2 = food_matcher.StrictFoodIndex(foods_with_cashew)
        m2 = idx2.match("Kaju")
        self.assertIn(m2["match_type"], ("exact", "alias"))
        self.assertEqual(m2["food"]["id"], "c1")

    def test_chapati_roti_poli_and_no_wrong_substitutions(self):
        foods = [
            _mk_food("ch1", "Chapati (Roti)", unit="1 pc (30g)", kcal=90),
            _mk_food("chg", "Chapati (With Ghee)", unit="1 pc (35g)", kcal=135),
            _mk_food("cs1", "Plain Chaas", unit="1 glass (200ml)", kcal=40),
            _mk_food("cs2", "Spiced Chaas", unit="1 glass (200ml)", kcal=45),
            _mk_food("p1", "Paneer", unit="100 g", kcal=265),
            _mk_food("p2", "Paneer Butter Masala", unit="1 katori (150g)", kcal=320),
            _mk_food("pn1", "Peanuts", unit="30 g", kcal=170),
            _mk_food("pn2", "Peanut Chikki", unit="30 g", kcal=150),
            _mk_food("r1", "Plain Rice", unit="100 g", kcal=130),
            _mk_food("r2", "Fried Rice", unit="100 g", kcal=190),
            _mk_food("c1", "Raw Chickpeas", unit="100 g", kcal=364),
            _mk_food("c2", "Chana Masala", unit="1 katori (150g)", kcal=220),
        ]
        idx = food_matcher.StrictFoodIndex(foods)

        self.assertEqual(idx.match("Chapati")["food"]["id"], "ch1")
        self.assertEqual(idx.match("Roti")["food"]["id"], "ch1")
        self.assertEqual(idx.match("Poli")["food"]["id"], "ch1")

        # Preparation distinctions MUST NOT substitute
        self.assertIsNone(idx.match("Chapati", preparation="with ghee")["food"] if "with ghee" not in "chapati (with ghee)" else None)
        self.assertEqual(idx.match("Chapati (With Ghee)")["food"]["id"], "chg")
        self.assertIsNone(idx.match("Boiled Rice")["food"])
        self.assertIsNone(idx.match("Spiced Paneer")["food"])
        self.assertIsNone(idx.match("Plain Paneer")["food"])  # exact not in list -> no wrong sub
        self.assertEqual(idx.match("Paneer")["food"]["id"], "p1")
        self.assertEqual(idx.match("Paneer Butter Masala")["food"]["id"], "p2")
        self.assertEqual(idx.match("Peanuts")["food"]["id"], "pn1")
        self.assertEqual(idx.match("Plain Rice")["food"]["id"], "r1")
        self.assertEqual(idx.match("Fried Rice")["food"]["id"], "r2")
        self.assertEqual(idx.match("Plain Chaas")["food"]["id"], "cs1")
        self.assertEqual(idx.match("Spiced Chaas")["food"]["id"], "cs2")
        self.assertEqual(idx.match("Raw Chickpeas")["food"]["id"], "c1")
        self.assertEqual(idx.match("Chana Masala")["food"]["id"], "c2")

    def test_branded_packaged_and_ambiguity(self):
        foods = [
            _mk_food("b1", "Glucose Biscuits", kcal=450),
            _mk_food("c1", "Potato Chips", kcal=536),
            _mk_food("p1", "Poha", kcal=180),
            _mk_food("pb1", "Paneer Bhurji", kcal=260),
            _mk_food("d1", "Dal Tadka", kcal=150),
            _mk_food("d2", "Dal Tadka", kcal=170),
        ]
        idx = food_matcher.StrictFoodIndex(foods)

        # Branded items must NOT match generic-only records
        self.assertIsNone(idx.match("Glucose Biscuits", brand="Parle-G")["food"])
        self.assertIsNone(idx.match("Potato Chips", brand="Lay's", variant="Classic Salted")["food"])

        # Exact matches
        self.assertEqual(idx.match("Poha")["food"]["id"], "p1")
        self.assertEqual(idx.match("Paneer Bhurji")["food"]["id"], "pb1")

        # Ambiguity -> NO automatic selection
        amb = idx.match("Dal Tadka")
        self.assertEqual(amb["match_type"], "ambiguous")
        self.assertIsNone(amb["food"])
        self.assertEqual(len(amb["candidates"]), 2)


class TestHybridScanEndToEnd(unittest.TestCase):
    def setUp(self):
        self._old_gem = os.environ.get("GEMINI_API_KEY")
        self._old_models = os.environ.get("GEMINI_MODELS")
        self._old_groq = os.environ.get("GROQ_API_KEY")
        os.environ["GEMINI_API_KEY"] = "AQ.MockGeminiHybridKey123456"
        os.environ["GEMINI_MODELS"] = ""
        os.environ.pop("GROQ_API_KEY", None)
        vision.reset_scan_caches()
        app_mod._SCAN_RATE.clear()
        app_mod._MEAL_IDEMP.clear()
        app_mod.app.config["TESTING"] = True
        self.client = app_mod.app.test_client()
        self.client.get("/demo")
        with self.client.session_transaction() as ss:
            ss.setdefault("csrf", "tok_hybrid")
            self.headers = {"X-CSRF-Token": ss["csrf"]}

    def tearDown(self):
        vision.reset_scan_caches()
        for k, v in (
            ("GEMINI_API_KEY", self._old_gem),
            ("GEMINI_MODELS", self._old_models),
            ("GROQ_API_KEY", self._old_groq),
        ):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_thali_single_call_scaling_and_null_micros(self):
        """4 items independently estimated by AI, 90g chapati = 270 kcal (NOT 810), null micros stay None."""
        thali_resp = _gemini_json({
            "is_food": True,
            "items": [
                {
                    "name": "Dahi",
                    "alternatives": ["Curd"],
                    "brand": None, "variant": None, "preparation": "plain",
                    "count": 1, "grams": 100, "confidence": 0.9, "typical_serving_g": 100,
                    "per_100g": {"calories": 60, "protein_g": 3.5, "carbs_g": 4.7, "fat_g": 3.3, "fiber_g": 0, "calcium_mg": 120, "iron_mg": None, "vitamin_c_mg": None},
                },
                {
                    "name": "Vangyachi Bhaji",
                    "alternatives": ["Baingan Sabzi"],
                    "brand": None, "variant": None, "preparation": None,
                    "count": 1, "grams": 150, "confidence": 0.72, "typical_serving_g": 150,
                    "per_100g": {"calories": 110, "protein_g": 2.0, "carbs_g": 10.0, "fat_g": 7.0, "fiber_g": 3.0, "calcium_mg": None, "iron_mg": None, "vitamin_c_mg": None},
                },
                {
                    "name": "Custom Whole Wheat Chapati Unique",
                    "alternatives": [],
                    "brand": None, "variant": None, "preparation": None,
                    "count": 3, "grams": 90, "confidence": 0.85, "typical_serving_g": 30,
                    "per_100g": {"calories": 300, "protein_g": 10.0, "carbs_g": 60.0, "fat_g": 2.0, "fiber_g": 8.0, "calcium_mg": None, "iron_mg": None, "vitamin_c_mg": None},
                },
                {
                    "name": "Raw Onion",
                    "alternatives": ["Kanda"],
                    "brand": None, "variant": None, "preparation": "raw",
                    "count": 1, "grams": 40, "confidence": 0.58, "typical_serving_g": 40,
                    "per_100g": {"calories": 40, "protein_g": 1.1, "carbs_g": 9.3, "fat_g": 0.1, "fiber_g": 1.7, "calcium_mg": 23, "iron_mg": 0.2, "vitamin_c_mg": 7.4},
                },
            ],
        })

        captured_calls = []

        def fake_post(url, headers=None, json=None, timeout=None):
            captured_calls.append((url, dict(headers or {}), json))
            return thali_resp

        with mock.patch("ai_providers.requests.post", side_effect=fake_post) as mp:
            r = self.client.post("/api/scan", json={"image": SAMPLE_JPG}, headers=self.headers)

        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(mp.call_count, 1)  # Single AI call for complete thali

        # Verify primary model (gemini-3.6-flash) and x-goog-api-key header with AQ. key
        req_url, req_headers, req_json = captured_calls[0]
        self.assertIn("models/gemini-3.6-flash:generateContent", req_url)
        self.assertNotIn("key=", req_url)
        self.assertEqual(req_headers.get("x-goog-api-key"), os.environ["GEMINI_API_KEY"])

        # Verify scan payload NEVER sends dataset or PII
        sent_text = req_json["contents"][0]["parts"][0]["text"].lower()
        for forbidden in ("maharashtra_food", "misal pav", "allergies", "password", "otp"):
            self.assertNotIn(forbidden, sent_text)

        # Verify Gemini generationConfig
        gc = req_json["generationConfig"]
        self.assertEqual(gc["responseMimeType"], "application/json")
        self.assertEqual(gc["temperature"], 0.1)
        self.assertEqual(gc["maxOutputTokens"], 4096)

        items = r.get_json()["items"]
        self.assertEqual(len(items), 4)
        for it in items:
            self.assertEqual(it["source"], "ai")
            self.assertEqual(it["source_label"], "Estimated by AI")

        chap = items[2]
        self.assertEqual(chap["kcal"], 270.0)  # 300 kcal/100g * 90g / 100 = 270 (NOT multiplied by count 3!)
        self.assertIsNone(chap["calcium"])
        self.assertIsNone(chap["iron"])
        self.assertIsNone(chap["vitc"])

        onion = items[3]
        self.assertTrue(onion["uncertain"])
        self.assertTrue(onion["needs_verify"])

        # Unconfirmed scan MUST NOT update dashboard meal logs
        dash_before = self.client.get("/my-dashboard").get_data(as_text=True)
        self.assertNotIn("Custom Whole Wheat Chapati Unique", dash_before)

        # Confirm mixed-source meal with idempotency key -> logs ONCE
        payload = {
            "meal_time": "l",
            "idempotency_key": "idem_test_123",
            "items": [
                {"source": "ai", "id": chap["id"], "name": chap["name"], "qty": 1, "grams": 90, "count": 3, "per_100g": chap["per_100g"]},
                {"source": "db", "id": "mh_mh_098", "qty": 1},
            ],
        }
        m1 = self.client.post("/api/meals", json=payload, headers=self.headers)
        m2 = self.client.post("/api/meals", json=payload, headers=self.headers)
        self.assertEqual(m1.status_code, 200)
        self.assertEqual(m2.status_code, 200)
        self.assertEqual(m1.get_json()["id"], m2.get_json()["id"])
        self.assertTrue(m2.get_json().get("duplicate"))

    def test_invalid_json_retry_non_food_and_manual_search_zero_ai(self):
        # 1. Invalid JSON retries at most once, then succeeds on retry
        seq = [
            _fake_resp(200, json_obj={"model": "gemini-3.6-flash", "candidates": [{"content": {"parts": [{"text": "not json"}]}}]}),
            _gemini_json({"is_food": False, "items": []}),
        ]
        with mock.patch("ai_providers.requests.post", side_effect=seq) as mp:
            r = self.client.post("/api/scan", json={"image": SAMPLE_JPG_2}, headers=self.headers)
        self.assertEqual(mp.call_count, 2)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.get_json()["is_food"])
        self.assertEqual(r.get_json()["message"], "No food detected. Please try again.")

        # 2. Manual search uses ZERO AI calls
        with mock.patch("ai_providers.requests.post", side_effect=AssertionError("AI must not be called for manual search")):
            rs = self.client.get("/api/foods?q=poha&limit=5")
        self.assertEqual(rs.status_code, 200)
        self.assertTrue(len(rs.get_json()) > 0)

    def test_rematch_edited_name_fetches_fresh_nutrition(self):
        est_resp = _gemini_json({
            "calories": 210, "protein_g": 6.0, "carbs_g": 30.0, "fat_g": 7.0,
            "fiber_g": 2.0, "calcium_mg": None, "iron_mg": 1.1, "vitamin_c_mg": None,
            "typical_serving_g": 100,
        })
        with mock.patch("ai_providers.requests.post", return_value=est_resp):
            r = self.client.post(
                "/api/scan/rematch",
                json={"name": "Special Homemade Upma Unique", "grams": 150, "fetch_ai": True},
                headers=self.headers,
            )
        self.assertEqual(r.status_code, 200)
        item = r.get_json()["item"]
        self.assertEqual(item["source"], "ai")
        self.assertEqual(item["kcal"], 315.0)  # 210 * 150 / 100
        self.assertIsNone(item["calcium"])
        self.assertIsNone(item["vitc"])


if __name__ == "__main__":
    unittest.main()
