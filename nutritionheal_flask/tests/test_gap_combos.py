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
        self.client.get("/login")
        with self.client.session_transaction() as sess:
            self.csrf = sess.get("csrf", "")
        self.headers = {"X-CSRF-Token": self.csrf}
        r = self.client.post("/api/auth/guest", json={}, headers=self.headers)
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        with self.client.session_transaction() as sess:
            self.csrf = sess.get("csrf", self.csrf)
        self.headers = {"X-CSRF-Token": self.csrf}

    def test_pricing_schema_dedup_and_aliases(self):
        self.assertTrue(gap_pricing.is_available())
        sc = gap_pricing.schema_stats()
        self.assertEqual(sc["total_rows"], 5500)
        self.assertEqual(sc["unique_rows"], 5497)
        self.assertEqual(sc["duplicates_dropped"], 3)
        self.assertEqual(gap_pricing.norm_state("Maharashtrian"), gap_pricing.norm_state("Maharashtra"))
        self.assertEqual(gap_pricing.norm_state("Gujarati"), gap_pricing.norm_state("Gujarat"))
        self.assertEqual(gap_pricing.norm_state("Bengali"), gap_pricing.norm_state("West Bengal"))

        stats = gap_pricing.compute_join_stats(nd.FOODS)
        self.assertEqual(stats["matched"] + stats["unmatched"], len(nd.FOODS))
        self.assertGreater(stats["matched"], 0)

    def test_cumulative_budget_caps_enforced(self):
        self.assertEqual(nd._normalize_budget_band("budget"), ("budget", 0, 100, True))
        self.assertEqual(nd._normalize_budget_band("everyday"), ("everyday", 0, 250, True))
        self.assertEqual(nd._normalize_budget_band("special"), ("special", 0, 500, True))
        self.assertEqual(nd._normalize_budget_band("premium"), ("premium", 0, None, False))

        res = self.client.get("/api/gap/combos?cuisine=Maharashtrian&budget=budget&page=1")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertTrue(data["budget_capped"])
        self.assertEqual(data["budget_max"], 100)
        seen_ids = set()
        for c in data["combos"]:
            self.assertIsNotNone(c["total_price"])
            self.assertLessEqual(c["total_price"], 100)
            for f in c["foods"]:
                self.assertNotIn(f["id"], seen_ids)
                seen_ids.add(f["id"])

    def test_over_cap_log_blocked_server_side(self):
        # Find a dish with price > 100 in Maharashtrian
        expensive = None
        for f in nd.FOODS:
            pr = gap_pricing.get_food_price(f, cuisine_group="Maharashtrian", qty=1.0)
            if pr and pr["price"] > 100:
                expensive = (f, pr["price"])
                break
        if expensive is not None:
            f, price = expensive
            r = self.client.post("/api/gap/log", json={
                "meal_time": "l",
                "cuisine": "Maharashtrian",
                "budget": "budget",
                "items": [{"dish_id": f["id"], "qty": 1}],
                "idempotency_key": "over-cap-test",
            }, headers=self.headers)
            self.assertEqual(r.status_code, 400, f"Expected 400 for ₹{price} under ₹100 cap")

    def test_meal_time_filter(self):
        self.assertTrue(nd.meal_time_ok({"name": "Kanda Poha", "cat": "", "state_section": "Maharashtra"}, "b"))
        self.assertTrue(nd.meal_time_ok({"name": "Dal Tadka", "cat": "", "state_section": "Punjab"}, "l"))
        self.assertTrue(nd.meal_time_ok({"name": "Roasted Makhana", "cat": "", "state_section": "Gujarat"}, "s"))
        self.assertTrue(nd.meal_time_ok({"name": "Anything", "cat": "", "state_section": "Goa"}, "o"))

    def test_gap_log_guest_and_idempotent(self):
        fid = nd.FOODS[0]["id"]
        payload = {"meal_time": "l", "items": [{"dish_id": fid, "qty": 1}], "idempotency_key": "test-idem-1"}
        r1 = self.client.post("/api/gap/log", json=payload, headers=self.headers)
        self.assertEqual(r1.status_code, 200)
        d1 = r1.get_json()
        self.assertTrue(d1["ok"])
        self.assertFalse(d1["duplicate"])

        r2 = self.client.post("/api/gap/log", json=payload, headers=self.headers)
        self.assertEqual(r2.status_code, 200)
        d2 = r2.get_json()
        self.assertTrue(d2["ok"])
        self.assertTrue(d2["duplicate"])

    def test_recs_template_unchecked_and_review_modal(self):
        tpl_path = os.path.join(FLASK_DIR, "templates", "recs.html")
        css_path = os.path.join(FLASK_DIR, "static", "css", "style.css")
        with open(tpl_path, encoding="utf-8") as f:
            tpl = f.read()
        with open(css_path, encoding="utf-8") as f:
            css = f.read()
        self.assertNotIn("&#", tpl)
        self.assertIn("reviewModal", tpl)
        self.assertIn("Review Your Selection", tpl)
        self.assertIn("selectedMap", tpl)
        self.assertIn("activeComboIdx", tpl)
        self.assertIn("independentIds", tpl)
        self.assertIn("sel-combo-btn", tpl)
        self.assertIn("sel-dish-btn", tpl)
        self.assertIn("st.count === 0 || st.overBudget", tpl)
        self.assertNotIn('class="dish-chk"', tpl)
        self.assertNotIn('class="rch-chk"', tpl)
        self.assertNotIn("checked aria-label", tpl)
        self.assertIn(".sel-dish-btn", css)
        self.assertIn(".recs-combo-head", css)
        self.assertIn("@media (max-width: 412px)", css)
        self.assertIn("overflow-x: hidden", css)


if __name__ == "__main__":
    unittest.main()
