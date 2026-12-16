"""Integration tests for Log Your Meal search, ranking, fuzzy typos, EN/HI/MR/GU, multi-select & gap filling."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_PATH", os.path.join(tempfile.mkdtemp(), "test_log_search.db"))
os.environ["DEV_SHOW_OTP"] = "1"
os.environ["DEV_DISABLE_GEMINI"] = "1"

import app as A  # noqa: E402
import nutrition_data as nd  # noqa: E402
from i18n import TEXT as I18N_TEXT  # noqa: E402


class TestLogMealSearch(unittest.TestCase):
    def setUp(self):
        self.client = A.app.test_client()
        self.client.get("/demo")
        with self.client.session_transaction() as ss:
            ss.setdefault("csrf", "tok")
            self.headers = {"X-CSRF-Token": ss["csrf"]}
        self.client.post("/api/meals", json={"meal_time": "l", "items": [{"id": "dal_rice", "qty": 1}]}, headers=self.headers)
        r = self.client.post(
            "/api/flow",
            json={
                "cuisine": "Maharashtrian",
                "meal_time": "l",
                "prefs": {"meal_type": "Vegetarian", "food_pref": "Homemade Food", "cooking_time": "Under 15 Minutes"},
            },
            headers=self.headers,
        )
        self.assertEqual(r.status_code, 200)

    def test_search_full_dataset_with_non_selected_cuisine(self):
        r1 = self.client.get("/api/foods?q=dosa&meta=1").get_json()
        self.assertTrue(any("dosa" in it["name_en"].lower() for it in r1["items"]), r1)
        r2 = self.client.get("/api/foods?q=chole&meta=1").get_json()
        self.assertTrue(any("chole" in it["name_en"].lower() for it in r2["items"]), r2)
        self.assertTrue(any("Maharashtrian" not in it["cuisines"] for it in r2["items"]))

    def test_cuisine_preference_ranks_first_and_view_more_loads_rest(self):
        init = self.client.get("/api/foods?meta=1").get_json()
        self.assertLessEqual(len(init["items"]), 10)
        self.assertTrue(all(it["preferred"] for it in init["items"]), init["items"])
        self.assertTrue(init["has_more"])

        more = self.client.get("/api/foods?all=1&limit=40&meta=1").get_json()
        prefs = [it["preferred"] for it in more["items"]]
        self.assertIn(True, prefs)
        self.assertIn(False, prefs)
        # All preferred items must precede non-preferred items
        first_false = prefs.index(False)
        self.assertTrue(all(prefs[:first_false]))

        # Typed query also ranks preferred cuisine first when both match
        res = self.client.get("/api/foods?q=poha&meta=1").get_json()["items"]
        self.assertTrue(res[0]["preferred"], res[0])

    def test_fuzzy_spelling_mistakes(self):
        cases = {
            "panir": "paneer",
            "vadapav": "vada pav",
            "mishal pav": "misal pav",
            "chiken": "chicken",
        }
        for typo, expected in cases.items():
            res = self.client.get(f"/api/foods?q={typo}&meta=1").get_json()
            self.assertLessEqual(len(res["items"]), 10)
            self.assertTrue(
                any(expected in it["name_en"].lower() for it in res["items"]),
                (typo, expected, res["items"][:5]),
            )

    def test_multilingual_search_and_localized_names(self):
        queries = [
            ("\u092a\u0928\u0940\u0930", "paneer", "hi"),       # Hindi: पनीर
            ("\u0935\u0921\u093e \u092a\u093e\u0935", "vada pav", "mr"),  # Marathi: वडा पाव
            ("\u092e\u093f\u0938\u0933 \u092a\u093e\u0935", "misal pav", "mr"),  # Marathi: मिसळ पाव
            ("\u0aa2\u0acb\u0ab8\u0abe", "dosa", "gu"),         # Gujarati: ઢોસા
            ("\u0aaa\u0aa8\u0abf\u0ab0", "paneer", "gu"),       # Gujarati typo: પનિર
        ]
        for q, expect_en, lang in queries:
            res = self.client.get(f"/api/foods?q={q}&lang={lang}&meta=1").get_json()
            self.assertTrue(res["items"], (q, res))
            self.assertTrue(any(expect_en in it["name_en"].lower() for it in res["items"]), (q, res["items"][:3]))
            for it in res["items"][:3]:
                self.assertTrue(it.get("name_hi"))
                self.assertTrue(it.get("name_mr"))
                self.assertTrue(it.get("name_gu"))
                self.assertEqual(it["name"], it[f"name_{lang}"])

    def test_no_results_returns_translated_msg_and_five_suggestions(self):
        res = self.client.get("/api/foods?q=zzzzqwertyunknown&meta=1").get_json()
        self.assertEqual(res["items"], [])
        self.assertEqual(len(res["suggestions"]), 5)

    def test_ui_translations_and_photo_notice_on_log_page(self):
        for lang in ("en", "hi", "mr", "gu"):
            r = self.client.post("/api/lang", json={"lang": lang}, headers=self.headers)
            self.assertEqual(r.status_code, 200)
            html = self.client.get("/analysis/log").get_data(as_text=True)
            for key in ("log_meal", "search_placeholder", "closest_matches", "select_items_hint",
                        "view_more", "continue", "no_dish_found"):
                self.assertIn(I18N_TEXT[lang][key], html)
            self.assertIn("/analysis/camera", html)

    def test_multiselect_quantity_and_dashboard_totals(self):
        before = self.client.get("/api/summary").get_json()["consumed"]["kcal"]
        items = [{"id": "vada_pav", "qty": 2}, {"id": "masala_dosa", "qty": 3}]
        r = self.client.post("/api/flow/items", json={"items": items}, headers=self.headers)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get("/analysis/detected").status_code, 200)
        r_save = self.client.post("/api/meals", json={"meal_time": "s", "items": items}, headers=self.headers)
        self.assertEqual(r_save.status_code, 200)
        after = self.client.get("/api/summary").get_json()["consumed"]["kcal"]
        expected_added = 2 * nd.FOODS_BY_ID["vada_pav"]["kcal"] + 3 * nd.FOODS_BY_ID["masala_dosa"]["kcal"]
        self.assertAlmostEqual(after - before, expected_added, delta=1.5)

    def test_gap_filling_remains_strictly_cuisine_filtered(self):
        # Strictly Maharashtrian recommendations in gap filling
        r = self.client.get("/api/recommendations?cuisine=Maharashtrian&budget=medium").get_json()
        self.assertTrue(r["foods"], r)
        for f in r["foods"]:
            self.assertIn("Maharashtrian", nd.FOODS_BY_ID[f["id"]]["cuisines"], f)


if __name__ == "__main__":
    unittest.main()
