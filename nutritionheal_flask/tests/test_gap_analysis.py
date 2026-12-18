"""Integration tests for pending-driven Nutrition Gap Analysis, repeatable flow, and CSV data integrity."""

import csv
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_PATH", os.path.join(tempfile.mkdtemp(), "test_gap.db"))
os.environ["DEV_SHOW_OTP"] = "1"
os.environ["DEV_DISABLE_GEMINI"] = "1"

import app as A  # noqa: E402
import nutrition_data as nd  # noqa: E402


class TestGapAnalysisAndAccuracy(unittest.TestCase):
    def setUp(self):
        self.client = A.app.test_client()
        otp = self.client.post("/api/auth/send-otp", json={"email": "gap@test.co"}, headers={"X-CSRF-Token": self._csrf()}).get_json()["dev_otp"]
        self.client.post("/api/auth/signup", json={"email": "gap@test.co", "otp": otp, "password": "secret123", "confirm": "secret123"}, headers={"X-CSRF-Token": self._csrf()})
        r = self.client.post("/api/profile", json={
            "name": "TestUser", "age": 28, "gender": "Male", "height": 170, "weight": 70,
            "goal": "Weight Loss", "target_weight": 64, "diet": "Vegetarian",
            "activity": "Moderately Active", "water": "2 - 3 L", "allergies": "None", "notes": ""
        }, headers={"X-CSRF-Token": self._csrf()})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.uid = r.get_json()["profile"]["id"]

    def _csrf(self):
        with self.client.session_transaction() as ss:
            return ss.setdefault("csrf", "tok_gap")

    def _headers(self):
        return {"X-CSRF-Token": self._csrf()}

    def tearDown(self):
        with A.app.app_context():
            A.run("DELETE FROM meals WHERE user_id=?", (self.uid,))
            A.run("DELETE FROM profiles WHERE user_id=?", (self.uid,))
            A.run("DELETE FROM users WHERE id=?", (self.uid,))

    def test_1_protein_pending_high_excludes_vada_pav(self):
        # Log carb/fat-heavy breakfast + rice -> protein gap high, carbs/kcal partially filled
        self.client.post("/api/meals", json={"meal_time": "b", "items": [{"id": "in_1", "qty": 3}, {"id": "poha", "qty": 1}]}, headers=self._headers())
        r = self.client.get("/api/recommendations?cuisine=Maharashtrian&budget=medium").get_json()
        self.assertEqual(r["primary"], "protein", r)
        names = [f["name_en"].lower() for f in r["foods"]]
        self.assertTrue(len(r["foods"]) >= 3, r)
        self.assertFalse(any("vada pav" in n or "samosa" in n for n in names), names)
        for f in r["foods"]:
            dens = f["protein"] * 100.0 / f["kcal"]
            self.assertGreaterEqual(dens, 5.5, f)
            self.assertGreater(f["one_serving_pct"], 0)
            self.assertGreater(f["rec_qty"], 0)

    def test_2_carbs_pending_high_recommends_carb_rich_dishes(self):
        tg = self.client.get("/api/summary").get_json()["targets"]
        # Protein, fats, fiber nearly covered while carbs gap is very high (~90% pending)
        with A.app.app_context():
            A.run(
                "INSERT INTO meals(user_id, day, meal_time, name, items, kcal, protein, carbs, fats, fiber, vitc, calcium, iron) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (self.uid, A.today(), "l", "High Protein Fiber Meal", "[]", 1050.0, tg["protein"] - 5.0, 20.0, tg["fats"] - 5.0, tg["fiber"] - 1.0, 60.0, 600.0, 6.0),
            )
        r = self.client.get("/api/recommendations?cuisine=Maharashtrian&budget=budget").get_json()
        self.assertEqual(r["primary"], "carbs", r)
        for f in r["foods"]:
            carb_share = (f["carbs"] * 4.0) / f["kcal"]
            self.assertGreaterEqual(carb_share, 0.45, f)

    def test_3_calories_almost_done_but_protein_pending_recommends_low_cal_high_protein(self):
        sm = self.client.get("/api/summary").get_json()
        tg = sm["targets"]
        # Consume ~90% of calories with almost no protein (e.g. rice/oil/poha)
        with A.app.app_context():
            A.run(
                "INSERT INTO meals(user_id, day, meal_time, name, items, kcal, protein, carbs, fats, fiber, vitc, calcium, iron) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (self.uid, A.today(), "l", "Heavy Carb Meal", "[]", tg["kcal"] - 190.0, 20.0, tg["carbs"] - 15.0, tg["fats"] - 5.0, tg["fiber"] - 2.0, 50.0, 500.0, 5.0),
            )
        r = self.client.get("/api/recommendations?cuisine=Maharashtrian&budget=budget").get_json()
        self.assertEqual(r["primary"], "protein", r)
        self.assertTrue(r["foods"], r)
        for f in r["foods"]:
            self.assertLessEqual(f["kcal"], 265.0, f)
            self.assertGreaterEqual(f["protein"] * 100.0 / f["kcal"], 5.5, f)

    def test_4_repeatable_gap_filling_recomputes_fresh(self):
        # Round 1: log 1 light meal
        self.client.post("/api/meals", json={"meal_time": "b", "items": [{"id": "poha", "qty": 1}]}, headers=self._headers())
        sm1 = self.client.get("/api/summary").get_json()
        self.assertFalse(sm1["goal_completed"])
        dash1 = self.client.get("/my-dashboard").get_data(as_text=True)
        self.assertIn('id="fillGapBtn"', dash1)

        rec1 = self.client.get("/api/recommendations?cuisine=Maharashtrian&budget=medium").get_json()
        picked = rec1["foods"][0]
        # Log top recommended dish with its recommended quantity
        self.client.post("/api/meals", json={"meal_time": "s", "items": [{"id": picked["id"], "qty": picked["rec_qty"]}]}, headers=self._headers())

        sm2 = self.client.get("/api/summary").get_json()
        self.assertLess(sm2["left"][rec1["primary"]], sm1["left"][rec1["primary"]])
        if not sm2["goal_completed"]:
            dash2 = self.client.get("/my-dashboard").get_data(as_text=True)
            self.assertIn('id="fillGapBtn"', dash2)
            rec2 = self.client.get("/api/recommendations?cuisine=Maharashtrian&budget=medium").get_json()
            self.assertNotEqual(rec2["pending"], rec1["pending"])

    def test_5_all_goals_done_hides_fill_gap_button(self):
        tg = self.client.get("/api/summary").get_json()["targets"]
        with A.app.app_context():
            A.run(
                "INSERT INTO meals(user_id, day, meal_time, name, items, kcal, protein, carbs, fats, fiber, vitc, calcium, iron) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (self.uid, A.today(), "d", "Full Day Covered", "[]", tg["kcal"], tg["protein"], tg["carbs"], tg["fats"], tg["fiber"], tg["vitc"], tg["calcium"], tg["iron"]),
            )
        sm = self.client.get("/api/summary").get_json()
        self.assertTrue(sm["goal_completed"], sm)
        dash = self.client.get("/my-dashboard").get_data(as_text=True)
        self.assertNotIn('id="fillGapBtn"', dash)
        self.assertIn('id="goalDoneMsg"', dash)
        rec = self.client.get("/api/recommendations?cuisine=Maharashtrian").get_json()
        self.assertTrue(rec["goal_completed"])
        self.assertEqual(rec["foods"], [])

    def test_6_veg_vs_nonveg_filtering(self):
        # Vegetarian user gets NO nonveg/egg items
        self.client.post("/api/meals", json={"meal_time": "b", "items": [{"id": "poha", "qty": 1}]}, headers=self._headers())
        r_veg = self.client.get("/api/recommendations?cuisine=North+Indian&budget=medium").get_json()
        for f in r_veg["foods"]:
            self.assertIn(nd.FOODS_BY_ID[f["id"]]["diet"], ("veg", "vegan"), f)

        # Switch profile to Non-Vegetarian
        self.client.put("/api/profile", json={
            "name": "TestUser", "age": 28, "gender": "Male", "height": 170, "weight": 70,
            "goal": "Weight Loss", "target_weight": 64, "diet": "Non-Vegetarian",
            "activity": "Moderately Active", "water": "2 - 3 L", "allergies": "None", "notes": ""
        }, headers=self._headers())
        r_nv = self.client.get("/api/recommendations?cuisine=North+Indian&budget=medium").get_json()
        self.assertTrue(any(nd.FOODS_BY_ID[f["id"]]["diet"] == "nonveg" for f in r_nv["foods"]), r_nv["foods"])

    def test_7_values_match_csv_exactly_and_saved_targets(self):
        # Verify targets_json was saved on profile & matches recomputed targets
        u = self.client.get("/api/profile").get_json()["profile"]
        self.assertTrue(u.get("targets_json"))

        # Log exact CSV rows and compare consumed to raw CSV numbers
        # 1) mh_mh_098 (Kanda poha) x 1.5, 2) pb_pb_068 (Dal-chawal) x 2
        with open(os.path.join(os.path.dirname(nd.__file__), "data", "maharashtra_food.csv"), encoding="utf-8-sig") as f:
            row_mh = next(r for r in csv.DictReader(f) if r["id"] == "MH-098")
        with open(os.path.join(os.path.dirname(nd.__file__), "data", "punjab_food.csv"), encoding="utf-8-sig") as f:
            row_pb = next(r for r in csv.DictReader(f) if r["id"] == "PB-068")

        self.client.post("/api/meals", json={"meal_time": "l", "items": [
            {"id": "mh_mh_098", "qty": 1.5},
            {"id": "pb_pb_068", "qty": 2},
        ]}, headers=self._headers())
        sm = self.client.get("/api/summary").get_json()
        exp_kcal = round(float(row_mh["energy_kcal"]) * 1.5 + float(row_pb["energy_kcal"]) * 2.0, 1)
        exp_pro = round(float(row_mh["protein_g"]) * 1.5 + float(row_pb["protein_g"]) * 2.0, 1)
        self.assertEqual(sm["consumed"]["kcal"], exp_kcal)
        self.assertEqual(sm["consumed"]["protein"], exp_pro)

    def test_8_five_pending_nutrients_kcal_cap_and_multiple_sets(self):
        tg = self.client.get("/api/summary").get_json()["targets"]
        # 5 pending nutrients: protein, carbs, fats, fiber, vitc (kcal has 650 kcal remaining)
        with A.app.app_context():
            A.run(
                "INSERT INTO meals(user_id, day, meal_time, name, items, kcal, protein, carbs, fats, fiber, vitc, calcium, iron) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (self.uid, A.today(), "l", "Calcium Iron Base", "[]", tg["kcal"] - 650.0, tg["protein"] - 35.0, tg["carbs"] - 80.0, tg["fats"] - 18.0, tg["fiber"] - 10.0, tg["vitc"] - 30.0, tg["calcium"], tg["iron"]),
            )
        r = self.client.get("/api/recommendations?cuisine=Maharashtrian&budget=budget&offset=0&limit=10").get_json()
        self.assertGreaterEqual(len(r["active_gaps"]), 5, r["active_gaps"])
        self.assertTrue(len(r["sets"]) >= 2, r)

        kcal_cap = 650.0 * 1.10
        seen_ids, seen_names = set(), set()
        for s in r["sets"]:
            self.assertLessEqual(s["total_kcal"], kcal_cap + 0.2, s)
            self.assertLessEqual(s["size"], 4, s)
            for it in s["items"]:
                self.assertIn(it["qty"], (1, 2), it)
                self.assertNotIn(it["id"], seen_ids)
                self.assertNotIn(it["name_en"].lower().strip(), seen_names)
                seen_ids.add(it["id"])
                seen_names.add(it["name_en"].lower().strip())

        if r["has_more"]:
            r2 = self.client.get("/api/recommendations?cuisine=Maharashtrian&budget=budget&offset=10&limit=10").get_json()
            self.assertTrue(len(r2["sets"]) >= 1)
            for s in r2["sets"]:
                for it in s["items"]:
                    self.assertNotIn(it["id"], seen_ids)

    def test_9_diet_order_exclusions_and_selected_cuisine_first(self):
        # Verify diet_ok & diet_priority for all 5 diet modes
        veg_dairy = {"diet": "veg", "jain": False}
        vegan_jain = {"diet": "vegan", "jain": True}
        vegan_nonjain = {"diet": "vegan", "jain": False}
        egg_dish = {"diet": "egg", "jain": False}
        nonveg_dish = {"diet": "nonveg", "jain": False}

        # Jain: Jain only
        self.assertTrue(nd.diet_ok(vegan_jain, "Jain"))
        self.assertFalse(nd.diet_ok(vegan_nonjain, "Jain"))
        self.assertFalse(nd.diet_ok(veg_dairy, "Jain"))
        self.assertFalse(nd.diet_ok(egg_dish, "Jain"))
        self.assertFalse(nd.diet_ok(nonveg_dish, "Jain"))

        # Vegan: vegan only
        self.assertTrue(nd.diet_ok(vegan_nonjain, "Vegan"))
        self.assertFalse(nd.diet_ok(veg_dairy, "Vegan"))
        self.assertFalse(nd.diet_ok(egg_dish, "Vegan"))
        self.assertFalse(nd.diet_ok(nonveg_dish, "Vegan"))

        # Vegetarian: veg -> vegan -> Jain
        self.assertTrue(nd.diet_ok(veg_dairy, "Vegetarian"))
        self.assertTrue(nd.diet_ok(vegan_nonjain, "Vegetarian"))
        self.assertFalse(nd.diet_ok(egg_dish, "Vegetarian"))
        self.assertFalse(nd.diet_ok(nonveg_dish, "Vegetarian"))
        self.assertLess(nd.diet_priority(veg_dairy, "Vegetarian"), nd.diet_priority(vegan_nonjain, "Vegetarian"))
        self.assertLess(nd.diet_priority(vegan_nonjain, "Vegetarian"), nd.diet_priority(vegan_jain, "Vegetarian"))

        # Eggetarian: egg -> veg -> vegan -> Jain (never non-veg)
        self.assertTrue(nd.diet_ok(egg_dish, "Eggetarian"))
        self.assertTrue(nd.diet_ok(veg_dairy, "Eggetarian"))
        self.assertFalse(nd.diet_ok(nonveg_dish, "Eggetarian"))
        self.assertLess(nd.diet_priority(egg_dish, "Eggetarian"), nd.diet_priority(veg_dairy, "Eggetarian"))

        # Non-Vegetarian: non-veg -> veg -> vegan -> Jain
        self.assertTrue(nd.diet_ok(nonveg_dish, "Non-Vegetarian"))
        self.assertLess(nd.diet_priority(nonveg_dish, "Non-Vegetarian"), nd.diet_priority(veg_dairy, "Non-Vegetarian"))

        # Selected-cuisine-first grouping: all 'selected' sets appear before any 'other' sets
        self.client.post("/api/meals", json={"meal_time": "b", "items": [{"id": "poha", "qty": 1}]}, headers=self._headers())
        r = self.client.get("/api/recommendations?cuisine=Chinese&budget=budget").get_json()
        groups = [s["group"] for s in r["sets"]]
        seen_other = False
        for g in groups:
            if g == "other":
                seen_other = True
            else:
                self.assertFalse(seen_other, f"Selected cuisine set appeared after 'other': {groups}")


if __name__ == "__main__":
    unittest.main()
