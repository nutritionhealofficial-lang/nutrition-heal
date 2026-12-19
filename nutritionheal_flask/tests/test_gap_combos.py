import os
import sys
import unittest

FLASK_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if FLASK_DIR not in sys.path:
    sys.path.insert(0, FLASK_DIR)

import app as flask_app
import gap_pricing
import nutrition_data as nd


class TestGapCombos(unittest.TestCase):
    def setUp(self):
        flask_app.app.config["TESTING"] = True
        self.client = flask_app.app.test_client()
        # Fetch CSRF token and start a guest session
        self.client.get("/login")
        with self.client.session_transaction() as sess:
            self.csrf = sess.get("csrf", "")
        self.headers = {"X-CSRF-Token": self.csrf}
        r = self.client.post("/api/auth/guest", json={}, headers=self.headers)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        with self.client.session_transaction() as sess:
            self.csrf = sess.get("csrf", self.csrf)
        self.headers = {"X-CSRF-Token": self.csrf}

    def test_pricing_join_and_weighted_median(self):
        self.assertTrue(gap_pricing.is_available())
        stats = gap_pricing.compute_join_stats(nd.FOODS)
        self.assertGreater(stats["matched"], 0)
        self.assertEqual(stats["matched"] + stats["unmatched"], len(nd.FOODS))

        # Check weighted median differs or is valid between Maharashtrian and Gujarati
        sample = nd.FOODS[0]
        pm = gap_pricing.get_food_price(sample, cuisine_group="Maharashtrian", qty=1.0)
        pg = gap_pricing.get_food_price(sample, cuisine_group="Gujarati", qty=1.0)
        self.assertIsNotNone(pm)
        self.assertIsNotNone(pg)
        self.assertGreaterEqual(pm["price"], 0)
        self.assertGreaterEqual(pg["price"], 0)

    def test_gap_combos_endpoint_rules(self):
        res = self.client.get("/api/gap/combos?cuisine=Maharashtrian&budget=0-100&page=1")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertIn("combos", data)
        self.assertIn("remaining", data)
        self.assertIn("priority", data)
        self.assertTrue(data["prices_available"])
        kcal_cap = data["remaining"]["kcal"] * 1.10
        seen_ids = set()
        for c in data["combos"]:
            self.assertGreaterEqual(len(c["foods"]), 1)
            self.assertLessEqual(len(c["foods"]), 4)
            self.assertLessEqual(c["total_kcal"], kcal_cap + 1.0)
            for f in c["foods"]:
                self.assertNotIn(f["id"], seen_ids)
                seen_ids.add(f["id"])

    def test_gap_log_guest_and_idempotent(self):
        fid = nd.FOODS[0]["id"]
        payload = {"meal_time": "l", "items": [{"dish_id": fid, "qty": 1}], "idempotency_key": "test-idem-1"}
        r1 = self.client.post("/api/gap/log", json=payload, headers=self.headers)
        self.assertEqual(r1.status_code, 200)
        d1 = r1.get_json()
        self.assertTrue(d1["ok"])
        self.assertFalse(d1["duplicate"])

        # Double tap with same idempotency_key is ignored
        r2 = self.client.post("/api/gap/log", json=payload, headers=self.headers)
        self.assertEqual(r2.status_code, 200)
        d2 = r2.get_json()
        self.assertTrue(d2["ok"])
        self.assertTrue(d2["duplicate"])

    def test_recs_page_no_html_entities(self):
        # Complete minimal onboarding so /analysis/recommendations renders directly
        self.client.post("/api/profile", json={
            "name": "Test", "age": 28, "gender": "Male", "height": 170, "weight": 70,
            "activity": "Moderately Active", "goal": "Maintain Health", "diet": ["Vegetarian"],
            "allergies": "None", "water": "2 - 3 L",
        }, headers=self.headers)
        res = self.client.get("/analysis/recommendations", follow_redirects=True)
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertNotIn("&#", html)
        self.assertIn("Your Remaining Nutrition", html)
        self.assertIn("Nutrition Combos", html)


if __name__ == "__main__":
    unittest.main()
