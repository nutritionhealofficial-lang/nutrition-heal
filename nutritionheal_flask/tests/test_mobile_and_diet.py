"""Tests for multi-select food types, neutral dish placeholder, 4 budgets, and mobile CSS isolation."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_PATH", os.path.join(tempfile.mkdtemp(), "test_mobile_diet.db"))
os.environ["DEV_SHOW_OTP"] = "1"
os.environ["DEV_DISABLE_GEMINI"] = "1"

import app as A  # noqa: E402
import nutrition_data as nd  # noqa: E402


class TestMultiFoodTypesAndAssets(unittest.TestCase):
    def setUp(self):
        self.client = A.app.test_client()
        self.client.get("/demo")
        with self.client.session_transaction() as ss:
            self.headers = {"X-CSRF-Token": ss.setdefault("csrf", "tok_m")}

    def test_multi_food_types_saved_and_vegan_includes_vegetarian(self):
        # Update with ['Vegan'] -> expands cleanly to ['Vegetarian', 'Vegan']
        r = self.client.put("/api/profile", json={
            "name": "Aryan", "age": 26, "gender": "Male", "height": 175, "weight": 70,
            "goal": "Maintain Health", "diet": ["Vegan"], "activity": "Moderately Active",
            "water": "2 - 3 L", "allergies": "", "notes": ""
        }, headers=self.headers)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()["profile"]["diet"], ["Vegetarian", "Vegan"])

        # Survives fresh GET /api/profile
        p2 = self.client.get("/api/profile").get_json()["profile"]
        self.assertEqual(p2["diet"], ["Vegetarian", "Vegan"])

        # Verify dish matching ANY selected food type works (Vegetarian + Non-Vegetarian allows nonveg)
        r2 = self.client.put("/api/profile", json={
            "name": "Aryan", "age": 26, "gender": "Male", "height": 175, "weight": 70,
            "goal": "Maintain Health", "diet": ["Vegetarian", "Non-Vegetarian"],
            "activity": "Moderately Active", "water": "2 - 3 L", "allergies": "", "notes": ""
        }, headers=self.headers)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.get_json()["profile"]["diet"], ["Vegetarian", "Non-Vegetarian"])
        self.assertTrue(nd.diet_ok({"diet": "nonveg"}, ["Vegetarian", "Non-Vegetarian"]))
        self.assertTrue(nd.diet_ok({"diet": "veg"}, ["Vegetarian", "Non-Vegetarian"]))
        self.assertFalse(nd.diet_ok({"diet": "nonveg"}, ["Vegetarian"]))

    def test_old_single_string_diet_value_converted_cleanly(self):
        uid = self.client.get("/api/profile").get_json()["profile"]["id"]
        with A.app.app_context():
            A.run("UPDATE profiles SET diet='Vegetarian' WHERE user_id=?", (uid,))
        p = self.client.get("/api/profile").get_json()["profile"]
        self.assertEqual(p["diet"], ["Vegetarian"])

    def test_neutral_dish_placeholder_and_not_all_pav(self):
        items = self.client.get("/api/foods?section=Maharashtra&limit=15").get_json()
        imgs = [it["img"] for it in items]
        self.assertIn("/static/img/foods/default_dish.svg", imgs)
        self.assertNotIn("/static/img/cuisines/maharashtrian.jpg", imgs)
        rv = self.client.get("/static/img/foods/default_dish.svg")
        self.assertEqual(rv.status_code, 200)
        rv.close()

    def test_four_budget_options_present_on_gap_screen(self):
        html = self.client.get("/analysis/gap").get_data(as_text=True)
        for lbl in ("Budget Friendly", "Everyday", "Special", "Premium"):
            self.assertIn(lbl, html)

    def test_brand_name_preserved_in_all_languages(self):
        for lang in ("en", "hi", "mr", "gu"):
            self.client.post("/api/lang", json={"lang": lang}, headers=self.headers)
            html = self.client.get("/analysis/log").get_data(as_text=True)
            self.assertIn("Nutrition<b>Heal</b>", html)

    def test_mobile_dashboard_side_by_side_charts_no_duplicate_no_clipping(self):
        dash = self.client.get("/my-dashboard").get_data(as_text=True)
        self.assertIn('id="dashCharts"', dash)
        self.assertIn('class="dash-charts-grid', dash)
        self.assertIn('id="achievedChartCard"', dash)
        self.assertIn('id="pendingChartCard"', dash)
        self.assertNotIn("Nutrient Status", dash)

        rv_css = self.client.get("/static/css/style.css")
        css = rv_css.get_data(as_text=True)
        rv_css.close()
        mob_idx = css.rfind("@media (max-width: 768px)")
        self.assertNotEqual(mob_idx, -1)
        mob_css = css[mob_idx:]
        self.assertIn("overflow-x: hidden", mob_css)
        self.assertIn("min-width: 0", mob_css)
        self.assertIn(".dash-charts-grid { grid-template-columns: repeat(2, minmax(0, 1fr)) !important;", mob_css)


if __name__ == "__main__":
    unittest.main()
