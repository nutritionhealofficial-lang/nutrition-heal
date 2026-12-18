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

    def test_8_carbs_and_protein_pending_add_protein_only_updates_protein_carbs_exact_remaining(self):
        tg = self.client.get("/api/summary").get_json()["targets"]
        # Leave carbs and protein pending (kcal, fats, fiber already covered)
        with A.app.app_context():
            A.run(
                "INSERT INTO meals(user_id, day, meal_time, name, items, kcal, protein, carbs, fats, fiber, vitc, calcium, iron) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (self.uid, A.today(), "l", "Base Meal", "[]", tg["kcal"], tg["protein"] - 25.0, tg["carbs"] - 60.0, tg["fats"], tg["fiber"], 60.0, 600.0, 6.0),
            )
        sm_before = self.client.get("/api/summary").get_json()
        self.assertEqual(set(sm_before["active_gaps"]), {"protein", "carbs"}, sm_before)
        self.assertAlmostEqual(sm_before["left"]["carbs"], 60.0, places=1)
        self.assertAlmostEqual(sm_before["left"]["protein"], 25.0, places=1)
        # Guardrail: achieved_pct must NEVER be 100 while protein & carbs are pending
        self.assertLess(sm_before["achieved_pct"], 100)

        # Add a protein-only (0g carbs) food
        zero_carb_pro = next(f for f in nd.FOODS if not f["component"] and not f.get("raw") and f["protein"] >= 5.0 and f["carbs"] == 0.0)
        self.client.post("/api/meals", json={"meal_time": "s", "items": [{"id": zero_carb_pro["id"], "qty": 1}]}, headers=self._headers())

        sm_after = self.client.get("/api/summary").get_json()
        exp_pro_left = max(0.0, round(sm_before["left_raw"]["protein"] - zero_carb_pro["protein"], 1))
        self.assertAlmostEqual(sm_after["left"]["protein"], exp_pro_left, places=1)
        self.assertAlmostEqual(sm_after["left"]["carbs"], sm_before["left"]["carbs"], places=1)
        self.assertIn("carbs", sm_after["active_gaps"])
        self.assertLess(sm_after["achieved_pct"], 100)

    def test_9_three_pending_nutrients_set_generation_and_ranking(self):
        tg = self.client.get("/api/summary").get_json()["targets"]
        # Leave exactly 3 nutrients pending: protein, carbs, fiber (kcal & fats covered)
        with A.app.app_context():
            A.run(
                "INSERT INTO meals(user_id, day, meal_time, name, items, kcal, protein, carbs, fats, fiber, vitc, calcium, iron) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (self.uid, A.today(), "l", "Fat Calorie Meal", "[]", tg["kcal"], tg["protein"] - 30.0, tg["carbs"] - 80.0, tg["fats"], tg["fiber"] - 10.0, 60.0, 600.0, 6.0),
            )
        r = self.client.get("/api/recommendations?cuisine=Maharashtrian&budget=budget").get_json()
        self.assertEqual(set(r["active_gaps"]), {"protein", "carbs", "fiber"}, r)
        sets = r["sets"]
        self.assertTrue(len(sets) >= 1, r)

        # Ordering: any single-food complete matches first, then multi-food sets of size 3
        seen_multi = False
        seen_food_ids = set()
        seen_food_names = set()
        multi_sets = []
        for s in sets:
            if s["type"] == "single":
                self.assertFalse(seen_multi, "Single-food complete match must precede multi-food sets")
                self.assertEqual(s["status"], "Complete")
                self.assertEqual(s["size"], 1)
            else:
                seen_multi = True
                self.assertEqual(s["size"], 3, s)
                multi_sets.append(s)
            for it in s["items"]:
                self.assertNotIn(it["id"], seen_food_ids, "Duplicate food id across sets")
                self.assertNotIn(it["name_en"].lower().strip(), seen_food_names, "Duplicate food name across sets")
                seen_food_ids.add(it["id"])
                seen_food_names.add(it["name_en"].lower().strip())
                self.assertTrue(it["unit"])
                self.assertIn("coverage", it)
            if s["is_partial"]:
                self.assertEqual(s["status"], "Partial")
                self.assertTrue(s["remaining"])

        # Ranking check across multi-food sets: best coverage first, then lowest excess kcal & fats
        for i in range(len(multi_sets) - 1):
            a, b = multi_sets[i], multi_sets[i + 1]
            key_a = (-round(a["coverage_pct"], 2), a["excess_kcal"], a["excess_fats"])
            key_b = (-round(b["coverage_pct"], 2), b["excess_kcal"], b["excess_fats"])
            self.assertLessEqual(key_a, key_b, (a, b))

    def test_10_dashboard_achieved_mean_guardrail_excess_and_nothing_pending(self):
        tg = self.client.get("/api/summary").get_json()["targets"]
        # Massive excess in kcal, carbs, fats, fiber, but protein is still 0 (pending!)
        with A.app.app_context():
            A.run(
                "INSERT INTO meals(user_id, day, meal_time, name, items, kcal, protein, carbs, fats, fiber, vitc, calcium, iron) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (self.uid, A.today(), "l", "Excess No Protein", "[]", tg["kcal"] + 500.0, 0.0, tg["carbs"] + 50.0, tg["fats"] + 20.0, tg["fiber"] + 5.0, 60.0, 600.0, 6.0),
            )
        sm = self.client.get("/api/summary").get_json()
        # Mean of [100, 0, 100, 100, 100] = 80%
        self.assertEqual(sm["achieved_pct"], 80)
        self.assertFalse(sm["goal_completed"])
        self.assertTrue(any(e["key"] == "kcal" and e["excess"] == 500 for e in sm["excess_rows"]))

        dash = self.client.get("/my-dashboard").get_data(as_text=True)
        self.assertIn('id="achievedPieChart"', dash)
        self.assertIn('id="pendingPieChart"', dash)
        self.assertIn('id="excessBox"', dash)
        self.assertNotIn("Nutrient Status", dash)

        # Now complete protein too -> goal_completed=True, Pending chart hidden, "Nothing pending" shown
        with A.app.app_context():
            A.run(
                "INSERT INTO meals(user_id, day, meal_time, name, items, kcal, protein, carbs, fats, fiber, vitc, calcium, iron) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (self.uid, A.today(), "d", "Protein Topup", "[]", 0.0, tg["protein"], 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
            )
        dash_done = self.client.get("/my-dashboard").get_data(as_text=True)
        self.assertIn("Nothing pending", dash_done)
        self.assertNotIn('id="pendingPieChart"', dash_done)


if __name__ == "__main__":
    unittest.main()
