import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DATABASE_PATH", os.path.join(tempfile.mkdtemp(), "test_gap_cuisine.db"))

import app as nh_app
import nutrition_data as nd


class TestGapCuisineSelectionUI(unittest.TestCase):
    def setUp(self):
        nh_app.app.config["TESTING"] = True
        self.client = nh_app.app.test_client()
        self.client.get("/demo")
        with self.client.session_transaction() as sess:
            sess["csrf"] = "test-csrf"

    def test_gap_page_renders_six_finalized_cuisine_cards_and_modal(self):
        res = self.client.get("/analysis/gap")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)

        # Six compact cuisine cards in #cu
        for name in ("Maharashtrian", "South Indian", "North Indian", "Indian Street Food", "Chinese", "Others"):
            self.assertIn(name, html)

        # Finalized artwork: transparent PNGs + regional landmark SVGs + checkmark
        self.assertIn("nh-gap-cu-grid", html)
        self.assertIn("nh-cu-stage", html)
        self.assertIn("nh-landmark", html)
        self.assertIn("nh-sel-check", html)
        self.assertIn("img/cuisines/maharashtrian.png", html)
        self.assertIn("img/landmarks/maharashtrian.svg", html)
        self.assertIn("img/cuisines/south_indian.png", html)
        self.assertIn("img/landmarks/south_indian.svg", html)
        # North Indian reuses finalized Punjabi/North Indian artwork (not blurry jpg)
        self.assertIn("img/cuisines/punjabi.png", html)
        self.assertIn("img/landmarks/punjabi.svg", html)
        self.assertNotIn("north_indian.jpg", html)

        # Others modal with all supported cuisines
        self.assertIn('id="cuModal"', html)
        self.assertIn("Select Your Cuisine", html)
        for c in (
            "Maharashtrian", "Gujarati", "Punjabi", "South Indian",
            "Bengali", "Rajasthani", "Hyderabadi", "Kashmiri",
            "Goan", "Indian Street Food", "Chinese", "North Indian", "Other",
        ):
            self.assertIn(f'data-v="{c}"', html)

    def test_individual_cuisine_selected_from_others_flows_to_recommendations(self):
        # Selecting Gujarati from Others passes cuisine=Gujarati to /analysis/recommendations
        res = self.client.get("/analysis/recommendations?cuisine=Gujarati&budget=budget")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn('value="Gujarati" selected', html)

        # Recommendation engine resolves individual cuisines directly
        self.assertEqual(nd._resolve_cuisine_names("Gujarati"), {"Gujarati"})
        self.assertEqual(nd._resolve_cuisine_names("Bengali"), {"Bengali"})
        self.assertEqual(nd._resolve_cuisine_names("Punjabi"), {"Punjabi"})
        # Group resolution remains preserved
        self.assertEqual(
            nd._resolve_cuisine_names("North Indian"),
            {"North Indian", "Punjabi", "Rajasthani", "Kashmiri"},
        )
        self.assertEqual(
            nd._resolve_cuisine_names("Others"),
            {"Gujarati", "Bengali", "Hyderabadi", "Goan", "Other"},
        )

        # API returns valid combos for individual cuisine
        api_res = self.client.get("/api/gap/combos?cuisine=Gujarati&budget=everyday")
        self.assertEqual(api_res.status_code, 200)
        data = api_res.get_json()
        self.assertIn("combos", data)

    def test_meal_preferences_includes_jain_and_vegan_nonveg_conflict_logic(self):
        res = self.client.get("/analysis/preferences")
        self.assertEqual(res.status_code, 200)
        html = res.get_data(as_text=True)
        self.assertIn("getDietConflictKey", html)
        self.assertIn("Jain and Non-Vegetarian", html)
        self.assertIn("_lastPrefConflictKey", html)
        self.assertIn("prefDietConflictMsg", html)

    def test_manual_food_search_prioritizes_exact_and_plain_food_matches(self):
        # Searching "Rice" with Maharashtrian preference must rank Plain rice ahead of Rice kheer / Rice bhakri
        rice_res, _ = nd.search_foods(nd.FOODS, "Rice", pref_cuisine="Maharashtrian")
        rice_names = [f["name"] for f in rice_res[:25]]
        self.assertTrue(rice_names, "Expected search results for Rice")
        self.assertIn("plain", rice_names[0].lower(), f"Expected plain rice first, got {rice_names[:5]}")
        plain_idx = next(i for i, n in enumerate(rice_names) if "plain rice" in n.lower())
        jeera_idx = next((i for i, n in enumerate(rice_names) if "jeera rice" in n.lower()), None)
        kheer_idx = next((i for i, n in enumerate(rice_names) if "rice kheer" in n.lower()), 999)
        bhakri_idx = next((i for i, n in enumerate(rice_names) if "rice bhakri" in n.lower()), 999)
        self.assertLess(plain_idx, kheer_idx)
        self.assertLess(plain_idx, bhakri_idx)
        if jeera_idx is not None:
            self.assertLess(jeera_idx, kheer_idx)
            self.assertLess(jeera_idx, bhakri_idx)

        # Searching "Paneer" must rank Paneer ahead of Paneer pav bhaji and never return Pani puri in top 5
        paneer_res, _ = nd.search_foods(nd.FOODS, "Paneer", pref_cuisine="Maharashtrian")
        paneer_top5 = [f["name"].lower() for f in paneer_res[:5]]
        self.assertTrue(paneer_top5[0].startswith("paneer"), paneer_top5)
        self.assertFalse(any("pani puri" in n for n in paneer_top5), paneer_top5)

        # Searching "Egg" must prioritize Boiled egg ahead of complex curries
        egg_res, _ = nd.search_foods(nd.FOODS, "Egg", pref_cuisine="Maharashtrian")
        self.assertIn("boiled egg", egg_res[0]["name"].lower())


if __name__ == "__main__":
    unittest.main()
