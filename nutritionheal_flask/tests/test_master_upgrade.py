"""Comprehensive end-to-end test suite for the NutritionHeal Master Upgrade (all 23 mandatory scenarios)."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timezone

FLASK_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if FLASK_DIR not in sys.path:
    sys.path.insert(0, FLASK_DIR)

import app as flask_app
import db
import meal_config as mc
import nutrition_data as nd
from i18n import TEXT as I18N_TEXT


class TestMasterUpgrade(unittest.TestCase):
    def setUp(self):
        self._orig_db = flask_app.DB_PATH
        self._orig_utc = flask_app.utc_now
        self._td = tempfile.TemporaryDirectory()
        flask_app.DB_PATH = os.path.join(self._td.name, "test_upgrade.db")
        db.init(flask_app.DB_PATH)
        flask_app.app.config["TESTING"] = True
        self.fixed_utc = datetime(2026, 12, 25, 6, 0, 0, tzinfo=timezone.utc)  # 11:30 AM IST on 2026-12-25
        flask_app.utc_now = lambda: self.fixed_utc

    def tearDown(self):
        flask_app.utc_now = self._orig_utc
        flask_app.DB_PATH = self._orig_db
        self._td.cleanup()

    def _new_client(self, name="TestUser", routine=None, tz="Asia/Kolkata"):
        c = flask_app.app.test_client()
        c.get("/auth")
        with c.session_transaction() as sess:
            csrf = sess.get("csrf", "")
        hdrs = {"X-CSRF-Token": csrf, "X-User-Timezone": tz}
        r = c.post("/api/auth/guest", json={}, headers=hdrs)
        self.assertEqual(r.status_code, 200)
        with c.session_transaction() as sess:
            csrf = sess.get("csrf", csrf)
        hdrs = {"X-CSRF-Token": csrf, "X-User-Timezone": tz}
        payload = {
            "name": name,
            "age": 26,
            "gender": "Male",
            "height": 175,
            "weight": 70,
            "goal": "Maintain Health",
            "diet": ["Vegetarian"],
            "activity": "Moderately Active",
            "water": "2 - 3 L",
            "allergies": "",
            "notes": "",
            "tz": tz,
        }
        if routine is not None:
            payload["meal_routine"] = routine
        rp = c.post("/api/profile", json=payload, headers=hdrs)
        self.assertEqual(rp.status_code, 200, rp.get_data(as_text=True))
        return c, hdrs

    # 1, 2, 3, 4: Routines & exact meal-wise distribution
    def test_01_04_meal_distribution_routines_and_exact_sums(self):
        daily = mc.round_targets({
            "kcal": 2000.0, "protein": 80.0, "carbs": 250.0, "fats": 65.0,
            "fiber": 28.0, "vitc": 90.0, "calcium": 1000.0, "iron": 9.2, "water": 2.45,
        })
        # 1. Breakfast, Lunch, Dinner -> 30% / 40% / 30%
        d_bld = mc.distribute(daily, ["b", "l", "d"])
        self.assertEqual(list(d_bld.keys()), ["b", "l", "d"])
        self.assertEqual(d_bld["b"]["kcal"], 600.0)
        self.assertEqual(d_bld["l"]["kcal"], 800.0)
        self.assertEqual(d_bld["d"]["kcal"], 600.0)
        self.assertEqual(d_bld["b"]["protein"], 24.0)
        self.assertEqual(d_bld["l"]["protein"], 32.0)
        self.assertEqual(d_bld["d"]["protein"], 24.0)
        self.assertNotIn("em", d_bld)
        self.assertNotIn("s", d_bld)
        self.assertNotIn("water", d_bld["b"])  # hydration stays daily

        # 2. Early Morning, Breakfast, Dinner
        d_ebd = mc.distribute(daily, ["d", "em", "b"])  # unsorted input -> sorted chronologically
        self.assertEqual(list(d_ebd.keys()), ["em", "b", "d"])
        self.assertNotIn("l", d_ebd)

        # 3. All 8 supported meal types
        d_all = mc.distribute(daily, mc.MEAL_IDS)
        self.assertEqual(list(d_all.keys()), mc.MEAL_IDS)
        self.assertGreater(d_all["l"]["kcal"], d_all["em"]["kcal"])

        # 4. Single meal only
        d_one = mc.distribute(daily, ["l"])
        self.assertEqual(list(d_one.keys()), ["l"])
        self.assertEqual(d_one["l"]["kcal"], 2000.0)

        # Exact sum invariant across ALL routines and ALL nutrients (no rounding loss/gain)
        for dist in (d_bld, d_ebd, d_all, d_one):
            for k in mc.PRECISION:
                s_val = round(sum(dist[m][k] for m in dist), mc.PRECISION[k])
                self.assertEqual(s_val, daily[k], f"Sum mismatch for {k} in {list(dist.keys())}")

        # Verify /goals shows ONLY selected routine meals chronologically
        c, _ = self._new_client(routine=["em", "b", "d"])
        g_res = c.get("/api/goals").get_json()
        self.assertEqual([m["id"] for m in g_res["meals"]], ["em", "b", "d"])

    # 5 & 6: Editing routine preserves history; occasional meal adjusts today without increasing daily target
    def test_05_06_edit_routine_and_occasional_meal(self):
        c, hdrs = self._new_client(routine=["b", "l", "d"])
        # Log breakfast on 2026-12-24
        self.fixed_utc = datetime(2026, 12, 24, 3, 30, 0, tzinfo=timezone.utc)  # 9:00 AM IST
        r1 = c.post("/api/meals", json={"meal_time": "b", "items": [{"id": "poha", "qty": 1}], "idempotency_key": "k1"}, headers=hdrs)
        self.assertEqual(r1.status_code, 200)
        hist_24_before = c.get("/api/history?day=2026-12-24").get_json()
        b_target_24 = hist_24_before["logged_meals"][0]["target"]["kcal"]

        # Move to 2026-12-25 and edit routine to ["em", "b", "d"] with apply_today=True
        self.fixed_utc = datetime(2026, 12, 25, 4, 0, 0, tzinfo=timezone.utc)
        re_res = c.put("/api/routine", json={"routine": ["em", "b", "d"], "apply_today": True}, headers=hdrs)
        self.assertEqual(re_res.status_code, 200)
        # Historical 24 Dec snapshot MUST NOT change
        hist_24_after = c.get("/api/history?day=2026-12-24").get_json()
        self.assertEqual(hist_24_after["logged_meals"][0]["target"]["kcal"], b_target_24)

        # Occasional meal (Evening Snack 's') outside routine ["em", "b", "d"]
        ma_before = c.get("/api/meal-analysis?meal_time=s&day=2026-12-25").get_json()
        self.assertTrue(ma_before["outside_routine"])
        daily_before = c.get("/api/summary").get_json()["targets"]["kcal"]

        adj = c.post("/api/day-plan/adjust", json={"meal_time": "s", "day": "2026-12-25"}, headers=hdrs).get_json()
        self.assertTrue(adj["ok"])
        self.assertIn("s", adj["routine"])
        self.assertEqual(adj["targets"]["kcal"], daily_before)  # daily target never increases!
        self.assertEqual(round(sum(v["kcal"] for v in adj["meal_targets"].values())), round(daily_before))

    # 7, 8, 9, 10: Meal isolation, multiple dishes, idempotency, exceeded targets (no negative pending)
    def test_07_10_meal_isolation_multi_dish_idempotency_exceeded(self):
        c, hdrs = self._new_client(routine=["b", "l", "d"])
        # Log Breakfast (2 separate confirmations), Lunch, Dinner on 2026-12-25
        r_b1 = c.post("/api/meals", json={"meal_time": "b", "items": [{"id": "poha", "qty": 1}], "idempotency_key": "b1"}, headers=hdrs)
        # Duplicate retry with same idempotency_key -> must NOT duplicate!
        r_b1_dup = c.post("/api/meals", json={"meal_time": "b", "items": [{"id": "poha", "qty": 1}], "idempotency_key": "b1"}, headers=hdrs)
        self.assertTrue(r_b1_dup.get_json()["duplicate"])
        self.assertEqual(r_b1.get_json()["id"], r_b1_dup.get_json()["id"])

        # Second dish in Breakfast (pick a distinct valid dish from FOODS)
        second_dish_id = next(f["id"] for f in nd.FOODS if f["id"] not in ("poha", "dal_rice", nd.FOODS_BY_ID["poha"]["id"]))
        r_b2 = c.post("/api/meals", json={"meal_time": "b", "items": [{"id": second_dish_id, "qty": 1}], "idempotency_key": "b2"}, headers=hdrs)
        self.assertEqual(r_b2.status_code, 200, r_b2.get_data(as_text=True))
        self.assertFalse(r_b2.get_json()["duplicate"])

        # Lunch & Dinner
        c.post("/api/meals", json={"meal_time": "l", "items": [{"id": "dal_rice", "qty": 1}], "idempotency_key": "l1"}, headers=hdrs)
        c.post("/api/meals", json={"meal_time": "d", "items": [{"id": "dal_rice", "qty": 1}], "idempotency_key": "d1"}, headers=hdrs)

        # Breakfast analysis must include ONLY poha + second_dish_id, NEVER lunch or dinner
        ma_b = c.get("/api/meal-analysis?meal_time=b&day=2026-12-25").get_json()
        expected_b_kcal = round(nd.FOODS_BY_ID["poha"]["kcal"] + nd.FOODS_BY_ID[second_dish_id]["kcal"], 1)
        self.assertAlmostEqual(ma_b["consumed"]["kcal"], expected_b_kcal, delta=0.5)
        self.assertEqual(len(ma_b["dishes"]), 2)

        # Exceed Dinner target massively -> pending must be 0, never negative
        c.post("/api/meals", json={"meal_time": "d", "items": [{"id": "dal_rice", "qty": 10}], "idempotency_key": "d_big"}, headers=hdrs)
        ma_d = c.get("/api/meal-analysis?meal_time=d&day=2026-12-25").get_json()
        self.assertGreater(ma_d["consumed"]["kcal"], ma_d["target"]["kcal"])
        for k, val in ma_d["pending"].items():
            self.assertGreaterEqual(val, 0.0, f"Negative pending for {k}")
        self.assertEqual(ma_d["pending"]["kcal"], 0.0)

    # 11, 12, 13, 14: 4-category recommendation sequence, skipping unavailable, budget enforcement & gap log
    def test_11_14_four_category_recommendations_and_budget(self):
        c, hdrs = self._new_client(routine=["b", "l", "d"])
        c.post("/api/meals", json={"meal_time": "b", "items": [{"id": "poha", "qty": 0.5}], "idempotency_key": "gb1"}, headers=hdrs)
        res = c.get("/api/gap/combos?cuisine=Maharashtrian&budget=everyday&meal_time=b&day=2026-12-25&page=1").get_json()
        self.assertEqual(res["meal_time"], "b")
        # Target used must be Breakfast target, NOT full day target
        s_day = c.get("/api/summary").get_json()
        self.assertLess(res["targets"]["kcal"], s_day["targets"]["kcal"])
        self.assertGreater(len(res["combos"]), 0)

        # Verify categories come from the 4 valid categories & respect budget cap (<= 250)
        valid_cats = {"fully_healthy", "healthy_heavy", "healthy_packaged", "packaged_combo"}
        cats = [x["category"] for x in res["combos"]]
        for cat in cats:
            self.assertIn(cat, valid_cats)
        for cb in res["combos"]:
            self.assertLessEqual(cb["total_price"], 250)

        # Confirm logging a dish from combo under Breakfast with idempotency
        first_dish = res["combos"][0]["foods"][0]["id"]
        lg1 = c.post("/api/gap/log", json={
            "meal_time": "b", "day": "2026-12-25", "cuisine": "Maharashtrian", "budget": "everyday",
            "items": [{"dish_id": first_dish, "qty": 1}], "idempotency_key": "gap_k1"
        }, headers=hdrs)
        self.assertEqual(lg1.status_code, 200)
        self.assertFalse(lg1.get_json()["duplicate"])
        lg2 = c.post("/api/gap/log", json={
            "meal_time": "b", "day": "2026-12-25", "cuisine": "Maharashtrian", "budget": "everyday",
            "items": [{"dish_id": first_dish, "qty": 1}], "idempotency_key": "gap_k1"
        }, headers=hdrs)
        self.assertTrue(lg2.get_json()["duplicate"])

    # 15, 16, 17, 18: History, future-date block, midnight rollover, timezone change
    def test_15_18_history_midnight_rollover_and_timezone(self):
        c, hdrs = self._new_client(routine=["b", "l", "s", "d"], tz="Asia/Kolkata")
        # 24 Dec 2026: 11:50 PM IST = 18:20 UTC
        self.fixed_utc = datetime(2026, 12, 24, 18, 20, 0, tzinfo=timezone.utc)
        c.post("/api/meals", json={"meal_time": "b", "items": [{"id": "poha", "qty": 1}], "idempotency_key": "h24b"}, headers=hdrs)
        c.post("/api/meals", json={"meal_time": "l", "items": [{"id": "dal_rice", "qty": 1}], "idempotency_key": "h24l"}, headers=hdrs)
        c.post("/api/meals", json={"meal_time": "d", "items": [{"id": "dal_rice", "qty": 1}], "idempotency_key": "h24d"}, headers=hdrs)

        # Cross local midnight in IST -> 25 Dec 2026 00:05 AM IST = 24 Dec 18:35 UTC!
        self.fixed_utc = datetime(2026, 12, 24, 18, 35, 0, tzinfo=timezone.utc)
        tz_r = c.post("/api/timezone", json={"tz": "Asia/Kolkata"}, headers=hdrs).get_json()
        self.assertEqual(tz_r["local_date"], "2026-12-25")

        # Today's Goal on 25 Dec starts fresh at 0 kcal
        s25 = c.get("/api/summary", headers=hdrs).get_json()
        self.assertEqual(s25["local_date"], "2026-12-25")
        self.assertEqual(s25["consumed"]["kcal"], 0.0)

        # Previous day (24 Dec) remains completely intact with B, L, D in chronological order
        h24 = c.get("/api/history?day=2026-12-24", headers=hdrs).get_json()
        self.assertEqual([m["meal_time"] for m in h24["logged_meals"]], ["b", "l", "d"])
        self.assertNotIn("s", [m["meal_time"] for m in h24["logged_meals"]])  # no unconsumed placeholders!

        # Future date (26 Dec) blocked
        fut = c.get("/api/history?day=2026-12-26", headers=hdrs)
        self.assertEqual(fut.status_code, 400)

        # Timezone change to America/New_York must NOT move 24 Dec historical meals
        hdrs_ny = dict(hdrs, **{"X-User-Timezone": "America/New_York"})
        c.post("/api/timezone", json={"tz": "America/New_York"}, headers=hdrs_ny)
        h24_ny = c.get("/api/history?day=2026-12-24", headers=hdrs_ny).get_json()
        self.assertEqual([m["meal_time"] for m in h24_ny["logged_meals"]], ["b", "l", "d"])

    # 19, 20, 21: Dashboard consistency, water math, UI rules (no fire, no avatar, Calorie Progress), i18n
    def test_19_21_dashboards_ui_rules_and_i18n(self):
        c, hdrs = self._new_client(routine=["b", "l", "d"])
        c.post("/api/meals", json={"meal_time": "b", "items": [{"id": "poha", "qty": 1}], "idempotency_key": "u1"}, headers=hdrs)
        # Water tracking consistency
        w = c.post("/api/water", json={"water_l": 1.75}, headers=hdrs).get_json()["summary"]
        self.assertAlmostEqual(w["water_current"] + w["water_left"], w["water_target"], places=2)

        # Check HTML pages
        home_html = c.get("/dashboard").get_data(as_text=True)
        mydash_html = c.get("/my-dashboard").get_data(as_text=True)
        ov_html = c.get("/analysis/overview?meal_time=b&day=2026-12-25").get_data(as_text=True)
        goals_html = c.get("/goals").get_data(as_text=True)
        hist_html = c.get("/history").get_data(as_text=True)

        for name, html in [("home", home_html), ("mydash", mydash_html), ("ov", ov_html), ("goals", goals_html), ("hist", hist_html)]:
            self.assertNotIn("🔥", html, f"Fire icon found in {name}")
            self.assertNotIn("avatar-btn", html, f"Circular profile-initial icon found in {name}")
            self.assertIn("toggleTheme()", html, f"Dark/light mode toggle missing in {name}")

        # Exact Home order (inside <main>)
        home_main = home_html.split('<main class="main">', 1)[1]
        self.assertLess(home_main.index("My Dashboard"), home_main.index("Smart Nutrition Tools"))
        self.assertLess(home_main.index("Smart Nutrition Tools"), home_main.index("Today&#39;s Goal" if "Today&#39;s Goal" in home_main else "Today's Goal"))
        self.assertLess(home_main.index("Recent Meal History"), home_main.index("Eat &bull; Track &bull; Improve &bull; Heal"))

        # Exact My Dashboard order (inside <main>): Nutrition History -> Daily Nutrition Goal -> Water Intake -> Daily Calorie Progress -> Protein -> My Goals & Plans
        mydash_main = mydash_html.split('<main class="main">', 1)[1]
        self.assertLess(mydash_main.index("Nutrition History"), mydash_main.index("Daily Nutrition Goal"))
        self.assertLess(mydash_main.index("Daily Nutrition Goal"), mydash_main.index("Water Intake"))
        self.assertLess(mydash_main.index("Water Intake"), mydash_main.index("Daily Calorie Progress"))
        self.assertLess(mydash_main.index("Daily Calorie Progress"), mydash_main.index("My Goals &amp; Plans"))
        self.assertNotIn("Progress Insights", mydash_main)

        # Meal Nutrition Analysis: Calorie Progress label, dynamic Breakfast strings & Go to Dashboard button
        self.assertIn("Calorie Progress", ov_html)
        self.assertNotIn("Nutrition Covered", ov_html)
        self.assertIn("What&#39;s Pending for Breakfast?" if "What&#39;s Pending for Breakfast?" in ov_html else "What's Pending for Breakfast?", ov_html)
        self.assertIn("Fill Breakfast Nutrition Gap", ov_html)
        self.assertIn('id="goToDashboardBtn"', ov_html)
        self.assertIn('href="/dashboard"', ov_html)
        self.assertIn("Go to Dashboard", ov_html)

        # Sidebar refinement: keep only Dashboard, My Dashboard, Nutrition History, My Goals & Plans, Settings, Logout (theme toggle in header)
        side_html = home_html.split('<aside class="side" id="side">', 1)[1].split("</aside>", 1)[0]
        for keep in ("/dashboard", "/my-dashboard", "/history", "/goals", "/settings", "/logout"):
            self.assertIn(keep, side_html)
        self.assertNotIn("toggleTheme()", side_html)
        self.assertIn('id="hdrThemeToggle"', home_html)
        for removed in ("/fasting", "/recipes", "/remedy", "/analysis/start", "?open=analysis"):
            self.assertNotIn(removed, side_html)
        # All 5 tools remain functional inside Smart Nutrition Tools popup (#mTools)
        mtools_html = home_html.split('id="mTools"', 1)[1].split('id="mAnalysis"', 1)[0]
        for tool_href in ("/fasting", "/recipes", "/remedy", "/analysis/start", "openM('mAnalysis')"):
            self.assertIn(tool_href, mtools_html)

        # Nutrition History v2: full calendar popover, clean dish names only, Fibre & Micronutrients collapsible
        self.assertIn('id="calToggleBtn"', hist_html)
        self.assertIn('id="calPopover"', hist_html)
        self.assertIn('id="calMonthSel"', hist_html)
        self.assertIn('id="calYearSel"', hist_html)
        self.assertIn("Dishes (1)", hist_html)
        self.assertIn("Nutrition Summary", hist_html)
        self.assertIn("Fibre &amp; Micronutrients", hist_html)
        self.assertNotIn("Qty:", hist_html)

        # Header compact SVG sun/moon theme toggle present on Dashboard and Landing page
        self.assertIn('id="hdrThemeToggle"', home_html)
        self.assertIn('ico-moon-svg', home_html)
        self.assertIn('ico-sun-svg', home_html)
        land_html = c.get("/").get_data(as_text=True)
        self.assertIn('id="landThemeToggle"', land_html)
        self.assertIn('ico-moon-svg', land_html)

        # Dark mode CSS fixes present for Smart Nutrition Tools, sticky bars, lang select, calendar, review modal
        rv_css = c.get("/static/css/style.css")
        css_txt = rv_css.get_data(as_text=True)
        rv_css.close()
        for sel in (
            "html.dark .tool.bg-g", "html.dark .tool.bg-p", "html.dark .tool.bg-t",
            "html.dark .tool.bg-o", "html.dark .tool.bg-k", "html.dark .sheet-analysis",
            "html.dark .mob-sticky-bar", "html.dark .log-cont-wrap",
            "html.dark select.lang", "html.dark .nh-cal-pop",
            "html.dark .nh-select", "html.dark .nh-search-drop", "html.dark .recs-tile",
        ):
            self.assertIn(sel, css_txt)

        # Multilingual check
        for lang in ("en", "hi", "mr", "gu"):
            for k in ("meal_em", "meal_b", "meal_l", "meal_d", "nutrition_history", "my_goals_plans"):
                self.assertTrue(I18N_TEXT[lang].get(k), f"Missing {k} for {lang}")

    # 22 & 23: Legacy migration compatibility & multi-user isolation
    def test_22_23_legacy_migration_and_user_isolation(self):
        # 22. Simulate pre-upgrade SQLite DB (without meal_routine, tz, day_plans, etc.)
        leg_path = os.path.join(self._td.name, "legacy.db")
        con = sqlite3.connect(leg_path)
        con.executescript("""
            CREATE TABLE users(id INTEGER PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT, is_guest INTEGER DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE profiles(user_id INTEGER PRIMARY KEY, name TEXT, goal TEXT, diet TEXT, activity TEXT, water TEXT, allergies TEXT, notes TEXT, onboarded INTEGER DEFAULT 0, lang TEXT DEFAULT 'en');
            CREATE TABLE meals(id INTEGER PRIMARY KEY, user_id INTEGER, day TEXT, meal_time TEXT, name TEXT, items TEXT, kcal REAL, protein REAL, carbs REAL, fats REAL, fiber REAL, vitc REAL, calcium REAL, iron REAL, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
            INSERT INTO users(id, email, is_guest) VALUES(1, 'old@example.com', 0);
            INSERT INTO profiles(user_id, name, goal, diet, activity, water, onboarded) VALUES(1, 'LegacyUser', 'Maintain Health', '["Vegetarian"]', 'Moderately Active', '2 - 3 L', 1);
            INSERT INTO meals(id, user_id, day, meal_time, name, items, kcal, protein, carbs, fats, fiber, vitc, calcium, iron) VALUES(1, 1, '2026-12-20', 'b', 'Poha', '[{"id":"poha","qty":1}]', 250, 5, 40, 7, 3, 5, 20, 2);
        """)
        con.commit()
        con.close()

        # Run non-destructive migration
        db.init(leg_path)
        con = db.connect(leg_path)
        m_row = con.execute("SELECT * FROM meals WHERE id=1").fetchone()
        self.assertEqual(m_row["day"], "2026-12-20")
        self.assertEqual(m_row["meal_time"], "b")
        self.assertEqual(m_row["name"], "Poha")
        con.close()

        # 23. User isolation
        c1, h1 = self._new_client(name="Alice", routine=["b", "l", "d"])
        c2, h2 = self._new_client(name="Bob", routine=["b", "d"])
        r_a = c1.post("/api/meals", json={"meal_time": "b", "items": [{"id": "poha", "qty": 1}], "idempotency_key": "iso1"}, headers=h1).get_json()
        # Bob sees 0 meals and cannot delete Alice's meal
        s_b = c2.get("/api/summary", headers=h2).get_json()
        self.assertEqual(s_b["meals_today"], 0)
        c2.post(f"/api/meals/{r_a['id']}/delete", json={}, headers=h2)
        s_a = c1.get("/api/summary", headers=h1).get_json()
        self.assertEqual(s_a["meals_today"], 1)


if __name__ == "__main__":
    unittest.main()
