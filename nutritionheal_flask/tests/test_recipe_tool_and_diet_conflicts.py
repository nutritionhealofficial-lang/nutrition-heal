import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_PATH", os.path.join(tempfile.mkdtemp(), "test_recipe_tool.db"))

import app as nh_app
import nutrition_data as nd
import recipe_catalog as rc


class TestDietaryConflictsAndRecipeTool(unittest.TestCase):
    def setUp(self):
        nh_app.app.config["TESTING"] = True
        self.client = nh_app.app.test_client()
        self.client.get("/demo")
        with self.client.session_transaction() as sess:
            self.headers = {"X-CSRF-Token": sess.setdefault("csrf", "tok_rt")}

    # 1. Exhaustive test of ALL 31 non-empty combinations of the 5 food types across
    #    Onboarding (POST /api/profile), Meal Preferences (POST /api/flow), and Settings (PUT /api/profile)
    def test_all_31_food_type_combinations_across_all_three_surfaces(self):
        import itertools

        diets = ["Vegetarian", "Non-Vegetarian", "Eggetarian", "Vegan", "Jain"]
        combos = [list(c) for r in range(1, len(diets) + 1) for c in itertools.combinations(diets, r)]
        self.assertEqual(len(combos), 31)

        def expected_conflict(subset):
            s = set(subset)
            has_vj = ("Vegan" in s) or ("Jain" in s)
            has_ne = ("Non-Vegetarian" in s) or ("Eggetarian" in s)
            return (has_vj and has_ne) or ("Jain" in s and "Vegan" in s)

        conflict_count = 0
        clean_count = 0
        base_profile = {
            "name": "Test User", "age": 26, "gender": "Male", "height": 174, "weight": 70,
            "goal": "Maintain Health", "activity": "Moderately Active",
            "water": "2 - 3 L", "allergies": "", "notes": "",
            "meal_routine": ["b", "l", "d"],
        }

        for combo in combos:
            want_conflict = expected_conflict(combo)
            if want_conflict:
                conflict_count += 1
            else:
                clean_count += 1

            # Verify reverse selection order gives identical detection
            self.assertEqual(bool(nd.detect_diet_conflicts(combo)), want_conflict, combo)
            self.assertEqual(bool(nd.detect_diet_conflicts(list(reversed(combo)))), want_conflict, combo)

            # A. Meal Preferences (POST /api/flow)
            r_flow = self.client.post("/api/flow", json={
                "prefs": {
                    "meal_type": combo,
                    "food_pref": "Homemade Food",
                    "cooking_time": "No Time Restriction",
                    "conflict_confirmed": False,
                }
            }, headers=self.headers)
            if want_conflict:
                self.assertEqual(r_flow.status_code, 400, (combo, r_flow.get_json()))
                self.assertTrue(r_flow.get_json().get("conflict"))
                r_flow_ok = self.client.post("/api/flow", json={
                    "prefs": {
                        "meal_type": combo,
                        "food_pref": "Homemade Food",
                        "cooking_time": "No Time Restriction",
                        "conflict_confirmed": True,
                    }
                }, headers=self.headers)
                self.assertEqual(r_flow_ok.status_code, 200, (combo, r_flow_ok.get_json()))
            else:
                self.assertEqual(r_flow.status_code, 200, (combo, r_flow.get_json()))

            # B. Onboarding (POST /api/profile) & Settings (PUT /api/profile)
            for method in ("POST", "PUT"):
                fn = self.client.post if method == "POST" else self.client.put
                r_prof = fn("/api/profile", json={**base_profile, "diet": combo}, headers=self.headers)
                if want_conflict:
                    self.assertEqual(r_prof.status_code, 400, (method, combo, r_prof.get_json()))
                    self.assertTrue(r_prof.get_json().get("conflict"))
                    r_prof_ok = fn(
                        "/api/profile",
                        json={**base_profile, "diet": combo, "diet_conflict_confirmed": True},
                        headers=self.headers,
                    )
                    self.assertEqual(r_prof_ok.status_code, 200, (method, combo, r_prof_ok.get_json()))
                else:
                    self.assertEqual(r_prof.status_code, 200, (method, combo, r_prof.get_json()))

        # Exactly 20 conflicting subsets and 11 non-conflicting subsets out of 31
        self.assertEqual(conflict_count, 20)
        self.assertEqual(clean_count, 11)

        # Verify exact message formatting examples
        self.assertEqual(
            nd.format_diet_conflict_message(["Vegan", "Eggetarian"]),
            "Vegan and Eggetarian are both selected. Please confirm if you want to keep both.",
        )
        self.assertEqual(
            nd.format_diet_conflict_message(["Jain", "Non-Vegetarian"]),
            "Jain and Non-Vegetarian are both selected. Please confirm if you want to keep both.",
        )
        self.assertEqual(
            nd.format_diet_conflict_message(["Jain", "Vegan"]),
            "Jain and Vegan are both selected. Please confirm if you want to keep both.",
        )
        self.assertEqual(
            nd.format_diet_conflict_message(["Vegan", "Non-Vegetarian", "Eggetarian"]),
            "Vegan, Non-Vegetarian and Eggetarian are selected. Please confirm if you want to keep these selected.",
        )

        # Verify all 3 UI pages wire centralized NHDietConflict helper
        for path in ("/onboarding", "/analysis/preferences", "/settings"):
            html = self.client.get(path).get_data(as_text=True)
            self.assertIn("NHDietConflict.bind", html, path)
            self.assertIn("Yes, keep these selected.", html, path)

    # 2. Recipe Tool landing, build, selections, and integration pages
    def test_recipe_tool_pages_and_integrations(self):
        r_land = self.client.get("/recipes")
        self.assertEqual(r_land.status_code, 200)
        html = r_land.get_data(as_text=True)
        self.assertIn("Build Your Own Recipe", html)
        self.assertIn("Get Recipe from My Selection", html)
        self.assertIn("/recipes/build", html)
        self.assertIn("/recipes/selections", html)

        r_build = self.client.get("/recipes/build")
        self.assertEqual(r_build.status_code, 200)
        self.assertIn("Get Step-by-Step Recipes", r_build.get_data(as_text=True))

        r_sel = self.client.get("/recipes/selections")
        self.assertEqual(r_sel.status_code, 200)

        # Overview page includes Get Meal Recipes
        r_ov = self.client.get("/analysis/overview?meal_time=l&day=2027-01-01")
        self.assertEqual(r_ov.status_code, 200)
        self.assertIn("Get Meal Recipes", r_ov.get_data(as_text=True))

        # Gap-filling recommendations page includes Get Recipe
        r_recs = self.client.get("/analysis/recommendations?cuisine=Maharashtrian&budget=everyday")
        self.assertEqual(r_recs.status_code, 200)
        self.assertIn("rvGetRecipeBtn", r_recs.get_data(as_text=True))

    # 3. Dataset availability rules (localhost review vs production publish_ready gate)
    def test_catalog_availability_scaling_and_packaged_exclusions(self):
        cat = rc.load_catalog()
        self.assertTrue(cat["loaded"])
        self.assertEqual(cat["coverage"]["catalog_entries"], 6271)

        # Populated recipe visible in localhost review mode (marked review required), hidden in production
        rev = rc.resolve_dish_recipe("Poha batata (Gujarati)", requested_servings=4, state_section="Gujarat", review_mode=True)
        self.assertTrue(rev["available"])
        self.assertTrue(rev["requires_review"])
        self.assertEqual(rev["availability"], "review_preview")
        # Base servings = 2, requested = 4 -> factor 2x (thick poha 120g -> 240g)
        poha_ing = next(i for i in rev["recipe"]["ingredients"] if i["name"] == "thick poha")
        self.assertEqual(poha_ing["quantity"], 240)

        prod = rc.resolve_dish_recipe("Poha batata (Gujarati)", requested_servings=4, state_section="Gujarat", review_mode=False)
        self.assertFalse(prod["available"])
        self.assertEqual(prod["availability"], "coming_soon")
        self.assertEqual(prod["message"], "Recipe coming soon.")

        # Commercial packaged product excluded from recipes
        pkg = rc.resolve_dish_recipe("Potato Chips - Classic Salted", requested_servings=1, state_section="Pan-India (Snacks)", unit="30 g pack", review_mode=True)
        self.assertFalse(pkg["available"])
        self.assertEqual(pkg["availability"], "excluded_packaged")

        # Combined missing ingredients only combines compatible name + unit
        comb = rc.combine_missing_ingredients([
            {"name": "Oil", "quantity": 10, "unit": "ml", "dish": "Poha"},
            {"name": "oil", "quantity": 15, "unit": "ml", "dish": "Dal"},
            {"name": "oil", "quantity": 1, "unit": "tbsp", "dish": "Sabji"},
        ])
        self.assertEqual(len(comb), 2)
        ml_row = next(x for x in comb if x["unit"] == "ml")
        self.assertEqual(ml_row["quantity"], 25)

    # 4. Multi-dish results do not auto-log meals & combined logged + gap-filled meals work
    def test_results_do_not_auto_log_and_combined_meal_recipes(self):
        with nh_app.app.app_context():
            before_cnt = len(nh_app.q("SELECT id FROM meals"))
        items = [
            {"name": "Chapati (poli), plain", "qty": 2, "state_section": "Maharashtra"},
            {"name": "Plain rice (bhat)", "qty": 1, "state_section": "Maharashtra"},
            {"name": "Unknown Custom Dish XYZ", "qty": 1},
        ]
        r = self.client.post("/recipes/results", data={
            "items": json.dumps(items),
            "title": "My Dinner",
            "save_selection": "1",
        }, headers=self.headers)
        self.assertEqual(r.status_code, 200)
        html = r.get_data(as_text=True)
        self.assertIn("Chapati (poli), plain", html)
        self.assertIn("Recipe coming soon.", html)
        self.assertIn("Combined Missing Ingredients", html)
        # Must NOT have auto-logged any meal
        with nh_app.app.app_context():
            after_cnt = len(nh_app.q("SELECT id FROM meals"))
        self.assertEqual(before_cnt, after_cnt)

    # 5. Packaged exclusion in Build Recipe search preserves normal Nutrition Analysis search
    def test_packaged_exclusion_scoped_to_recipe_builder(self):
        r_excl = self.client.get("/api/foods?q=biscuit&exclude_packaged=1&meta=1").get_json()["items"]
        self.assertFalse(any("biscuit" in it["name_en"].lower() for it in r_excl))
        r_norm = self.client.get("/api/foods?q=biscuit&meta=1").get_json()["items"]
        self.assertTrue(any("biscuit" in it["name_en"].lower() for it in r_norm))


if __name__ == "__main__":
    unittest.main()
