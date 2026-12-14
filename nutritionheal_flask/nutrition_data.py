"""Static data and nutrition maths. Values are approximate per serving (demo dataset).
Replace/extend FOODS with a verified database (e.g. IFCT / USDA) before real use."""

GENDERS = ["Male", "Female", "Other"]
GOALS = ["Weight Loss", "Weight Gain", "Muscle Gain", "Maintain Health", "Better Digestion",
         "Manage a Health Condition"]
DIETS = ["Vegetarian", "Non-Vegetarian", "Eggetarian", "Vegan", "Jain"]
ACTIVITY = ["Sedentary", "Lightly Active", "Moderately Active", "Very Active"]
WATER = ["Less than 1 L", "1 - 2 L", "2 - 3 L", "More than 3 L"]
FOOD_PREF = ["Homemade Food", "Restaurant-style Food", "Quick & Easy Meals", "Traditional Indian Meals"]
COOK_TIME = {"Under 15 Minutes": 15, "15 - 30 Minutes": 30, "30 - 60 Minutes": 60, "No Time Restriction": 999}

CUISINES = [  # (name, emoji)
    ("Maharashtrian", "\U0001F35E"), ("Gujarati", "\U0001F7E1"), ("Punjabi", "\U0001F35B"),
    ("South Indian", "\U0001F95E"), ("Bengali", "\U0001F41F"), ("Rajasthani", "\U0001F958"),
    ("Hyderabadi", "\U0001F35A"), ("Kashmiri", "\U0001F336"), ("Goan", "\U0001F990"),
    ("Indian Street Food", "\U0001F959"), ("Chinese", "\U0001F35C"), ("Other", "\U0001F37D")]
MEAL_TIMES = [  # (id, label, emoji, share of daily needs)
    ("b", "Breakfast", "\U0001F373", 0.25), ("br", "Brunch", "\U0001F95E", 0.30),
    ("l", "Lunch", "\U0001F35B", 0.35), ("s", "Evening Snack", "\U0001F95F", 0.10),
    ("d", "Dinner", "\U0001F372", 0.30), ("n", "Late Night Meal", "\U0001F963", 0.10),
    ("o", "Other", "\U0001F37D", 0.15)]
MEAL_SHARE = {m[0]: m[3] for m in MEAL_TIMES}
MEAL_LABEL = {m[0]: m[1] for m in MEAL_TIMES}
REC_CUISINES = {  # recommendation groups -> specific food cuisines
    "Maharashtrian": ["Maharashtrian"], "South Indian": ["South Indian"],
    "North Indian": ["North Indian", "Rajasthani", "Kashmiri"],
    "Indian Street Food": ["Indian Street Food"], "Chinese": ["Chinese"],
    "Others": ["Gujarati", "Bengali", "Hyderabadi", "Goan", "Other"]}
CUISINE_TO_GROUP = {"Punjabi": "North Indian", "Rajasthani": "North Indian", "Kashmiri": "North Indian",
                    "Gujarati": "Others", "Bengali": "Others", "Hyderabadi": "Others", "Goan": "Others",
                    "Other": "Others"}
BUDGETS = {"budget": ("Budget Friendly", 0, 100), "medium": ("Medium", 101, 250),
           "premium": ("Premium", 251, 10 ** 6)}

NUT = ["kcal", "protein", "carbs", "fats", "fiber", "vitc", "calcium", "iron"]
LABEL = {"kcal": "Calories", "protein": "Protein", "carbs": "Carbohydrates", "fats": "Fats",
         "fiber": "Fiber", "vitc": "Vitamin C", "calcium": "Calcium", "iron": "Iron"}
UNIT = {"kcal": "kcal", "protein": "g", "carbs": "g", "fats": "g", "fiber": "g",
        "vitc": "mg", "calcium": "mg", "iron": "mg"}
CORE = ["kcal", "protein", "carbs", "fats", "fiber", "vitc"]

# id, name, cuisines, meals, diet, jain, kcal, protein, carbs, fats, fiber, vitC, calcium, iron, price, unit, allergens, cook
_ROWS = [
    ("misal_pav", "Misal Pav", "Maharashtrian,Indian Street Food", "b,br,s", "veg", 0, 320, 12, 45, 10, 8, 12, 60, 3, 120, "1 plate", "gluten", 20),
    ("vada_pav", "Vada Pav", "Maharashtrian,Indian Street Food", "s,b", "veg", 0, 290, 9, 40, 11, 3, 6, 40, 1.5, 100, "1 piece", "gluten", 15),
    ("poha", "Poha", "Maharashtrian,Indian Street Food", "b,br,s", "veg", 0, 260, 7, 45, 6, 3, 8, 30, 4, 110, "1 plate", "peanut", 15),
    ("pav_bhaji", "Pav Bhaji", "Maharashtrian,Indian Street Food", "l,d,s", "veg", 0, 450, 14, 60, 17, 7, 25, 80, 4, 200, "1 plate", "gluten,dairy", 30),
    ("thalipeeth", "Thalipeeth with Curd", "Maharashtrian", "b,br,l", "veg", 0, 230, 8, 30, 8, 5, 5, 120, 2.5, 90, "2 pieces", "gluten,dairy", 20),
    ("sabudana_khichdi", "Sabudana Khichdi", "Maharashtrian", "b,s", "veg", 1, 350, 6, 58, 11, 2, 4, 25, 1.5, 80, "1 plate", "peanut", 20),
    ("egg_bhurji_pav", "Egg Bhurji Pav", "Maharashtrian,Indian Street Food", "b,br,s", "egg", 0, 380, 18, 32, 19, 2, 6, 90, 2.8, 130, "1 plate", "egg,gluten", 15),
    ("dhokla", "Khaman Dhokla", "Gujarati", "b,s", "veg", 1, 160, 6, 26, 4, 2, 2, 40, 1.5, 60, "4 pieces", "", 10),
    ("thepla", "Methi Thepla", "Gujarati", "b,l,d", "veg", 0, 240, 7, 34, 9, 5, 6, 70, 2.5, 70, "2 pieces", "gluten", 20),
    ("khichdi_kadhi", "Gujarati Khichdi Kadhi", "Gujarati", "l,d,n", "veg", 1, 430, 15, 65, 12, 7, 6, 150, 3.5, 140, "1 plate", "dairy", 25),
    ("rajma_rice", "Rajma Rice", "North Indian", "l,d", "veg", 0, 520, 16, 85, 12, 9, 10, 90, 4.5, 130, "1 plate", "", 30),
    ("chole_rice", "Chole Rice", "North Indian", "l,d", "veg", 0, 560, 17, 88, 14, 10, 9, 100, 5, 140, "1 plate", "", 30),
    ("paneer_paratha", "Paneer Paratha", "North Indian", "b,br,l", "veg", 0, 380, 14, 42, 17, 4, 3, 220, 2, 120, "1 large", "gluten,dairy", 25),
    ("dal_tadka_roti", "Dal Tadka with Roti", "North Indian", "l,d", "veg", 0, 420, 16, 62, 11, 9, 6, 90, 4.5, 110, "1 plate", "gluten", 25),
    ("dal_rice", "Dal Rice", "North Indian", "l,d", "vegan", 0, 540, 15, 90, 11, 6, 5, 70, 3.5, 100, "1 plate", "", 25),
    ("dal_khichdi", "Dal Khichdi", "North Indian", "l,d,n", "veg", 1, 480, 16, 78, 10, 8, 6, 60, 4, 110, "1 bowl", "", 25),
    ("veg_pulao", "Vegetable Pulao", "North Indian", "l,d", "vegan", 0, 520, 18, 78, 14, 4, 10, 50, 3, 120, "1 plate", "", 25),
    ("dal_baati", "Dal Baati Churma", "Rajasthani", "l,d", "veg", 0, 650, 18, 80, 28, 8, 4, 100, 5, 260, "1 plate", "gluten,dairy", 45),
    ("kashmiri_dum_aloo", "Kashmiri Dum Aloo with Rice", "Kashmiri", "l,d", "veg", 0, 480, 9, 76, 15, 5, 18, 50, 2.5, 180, "1 plate", "dairy", 40),
    ("idli_sambar", "Idli Sambar", "South Indian", "b,br,s", "vegan", 0, 250, 9, 48, 3, 5, 10, 40, 2, 80, "3 idlis", "", 20),
    ("masala_dosa", "Masala Dosa", "South Indian", "b,br,d", "veg", 0, 350, 8, 52, 12, 4, 12, 35, 2, 110, "1 dosa", "", 20),
    ("upma", "Vegetable Upma", "South Indian", "b,br", "vegan", 0, 230, 6, 36, 7, 4, 8, 30, 2, 70, "1 bowl", "gluten", 15),
    ("curd_rice", "Curd Rice", "South Indian", "l,d,n", "veg", 0, 300, 9, 48, 7, 1, 2, 200, 1, 80, "1 bowl", "dairy", 10),
    ("sprouts_chaat", "Sprouts Chaat", "Indian Street Food", "s,br", "vegan", 0, 180, 11, 28, 3, 8, 30, 60, 3, 70, "1 bowl", "", 10),
    ("bhel", "Bhel Puri", "Indian Street Food", "s", "vegan", 0, 250, 6, 42, 7, 4, 15, 30, 2, 60, "1 plate", "peanut,gluten", 10),
    ("veg_biryani", "Veg Biryani", "Hyderabadi", "l,d", "veg", 0, 480, 11, 72, 15, 4, 9, 70, 3, 160, "1 plate", "dairy", 40),
    ("chicken_biryani", "Hyderabadi Chicken Biryani", "Hyderabadi", "l,d", "nonveg", 0, 620, 30, 76, 22, 3, 6, 70, 3, 320, "1 plate", "dairy", 60),
    ("chicken_curry_rice", "Chicken Curry Rice", "North Indian", "l,d", "nonveg", 0, 580, 32, 72, 18, 3, 8, 60, 3, 240, "1 plate", "", 40),
    ("fish_curry_rice", "Goan Fish Curry Rice", "Goan", "l,d", "nonveg", 0, 540, 28, 70, 16, 3, 10, 80, 2.5, 260, "1 plate", "fish", 35),
    ("machher_jhol", "Machher Jhol with Rice", "Bengali", "l,d", "nonveg", 0, 520, 30, 68, 14, 3, 8, 90, 2.5, 250, "1 plate", "fish", 35),
    ("bengali_khichuri", "Bengali Khichuri", "Bengali", "l,d", "veg", 0, 450, 15, 70, 12, 7, 8, 70, 4, 150, "1 plate", "", 30),
    ("fried_rice", "Veg Fried Rice", "Chinese", "l,d,n", "vegan", 0, 420, 9, 66, 13, 3, 10, 40, 2.5, 140, "1 plate", "soy", 20),
    ("hakka_noodles", "Veg Hakka Noodles", "Chinese", "l,d,n", "vegan", 0, 440, 10, 68, 14, 4, 12, 45, 2.5, 150, "1 plate", "gluten,soy", 20),
    ("manchow_soup", "Veg Manchow Soup", "Chinese", "s,d,n", "vegan", 0, 120, 4, 18, 4, 3, 10, 30, 1.5, 110, "1 bowl", "soy,gluten", 15),
    # components used by the scanner (not recommended on their own)
    ("roti", "Roti", "North Indian", "l,d", "vegan", 1, 110, 3.5, 20, 2, 2.5, 0, 10, 0.8, 10, "1 piece", "gluten", 10),
    ("sabji", "Mixed Veg Sabji", "North Indian", "l,d", "vegan", 0, 190, 5, 14, 12, 4, 15, 40, 1.2, 40, "1 bowl", "", 20),
    ("rice", "Steamed Rice", "North Indian", "l,d", "vegan", 1, 210, 4.2, 45, 0.5, 0.6, 0, 10, 0.4, 30, "1 bowl", "", 20),
]
COMPONENTS = {"roti", "sabji", "rice"}


def _build():
    out = []
    for r in _ROWS:
        f = dict(zip(["id", "name", "cuisines", "meals", "diet", "jain", "kcal", "protein", "carbs", "fats",
                      "fiber", "vitc", "calcium", "iron", "price", "unit", "allergens", "cook"], r))
        f["cuisines"] = f["cuisines"].split(",")
        f["meals"] = f["meals"].split(",")
        f["allergens"] = [a for a in f["allergens"].split(",") if a]
        f["component"] = f["id"] in COMPONENTS
        f["emoji"] = "\U0001F35B" if f["diet"] != "nonveg" else "\U0001F357"
        out.append(f)
    return out


FOODS = _build()
FOODS_BY_ID = {f["id"]: f for f in FOODS}
POPULAR = ["dal_rice", "dal_khichdi", "rajma_rice", "chole_rice", "veg_pulao"]


def diet_ok(food, pref):
    d = food["diet"]
    if not pref or pref == "Non-Vegetarian":
        return True
    if pref == "Eggetarian":
        return d in ("veg", "vegan", "egg")
    if pref == "Vegetarian":
        return d in ("veg", "vegan")
    if pref == "Vegan":
        return d == "vegan"
    if pref == "Jain":
        return bool(food["jain"])
    return True


def allergy_ok(food, allergies):
    tokens = [t.strip().lower() for t in (allergies or "").replace(";", ",").split(",") if t.strip()]
    tokens = [t for t in tokens if t not in ("none", "no", "nil", "na", "n/a")]
    hay = " ".join(food["allergens"]).lower() + " " + food["name"].lower()
    syn = {"wheat": "gluten", "milk": "dairy", "curd": "dairy", "lactose": "dairy", "nuts": "peanut",
           "peanuts": "peanut", "eggs": "egg"}
    for t in tokens:
        t = syn.get(t, t).rstrip("s") if t not in syn else syn[t]
        if t and t in hay:
            return False
    return True


def _fnum(val, default):
    try:
        v = float(val)
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


def targets(profile):
    """Daily targets via Mifflin-St Jeor + activity factor + goal adjustment."""
    p = profile or {}
    age = _fnum(p.get("age"), 25.0)
    height = _fnum(p.get("height"), 168.0)
    weight = _fnum(p.get("weight"), 65.0)
    gender = p.get("gender") or "Other"
    sex_offset = {"Male": 5.0, "Female": -161.0}.get(gender, -78.0)

    bmr = 10.0 * weight + 6.25 * height - 5.0 * age + sex_offset
    factor = {
        "Sedentary": 1.2,
        "Lightly Active": 1.375,
        "Moderately Active": 1.55,
        "Very Active": 1.725,
        "Athlete": 1.9,
    }.get(p.get("activity"), 1.375)
    tdee = bmr * factor

    goal = p.get("goal")
    tw = _fnum(p.get("target_weight"), 0.0)
    adj = {"Weight Loss": -400.0, "Weight Gain": 350.0, "Muscle Gain": 250.0, "Build Muscle": 250.0}.get(goal, 0.0)
    if goal == "Weight Loss" and tw and weight - tw >= 5.0:
        adj = -500.0
    elif goal == "Weight Gain" and tw and tw - weight >= 5.0:
        adj = 450.0

    kcal = max(1200, round((tdee + adj) / 10.0) * 10)
    water = round(max(1.8, weight * 0.035), 1)
    fiber = max(25.0, round(kcal / 1000.0 * 14.0, 1))
    vitc = {"Male": 90.0, "Female": 75.0}.get(gender, 80.0)
    calcium = 1200.0 if age >= 51 else 1000.0
    iron = 8.0 if (gender == "Male" or (gender == "Female" and age >= 51)) else (18.0 if gender == "Female" else 13.0)

    return {
        "kcal": float(kcal),
        "protein": round(kcal * 0.30 / 4.0, 1),
        "carbs": round(kcal * 0.42 / 4.0, 1),
        "fats": round(kcal * 0.28 / 9.0, 1),
        "fiber": fiber,
        "vitc": vitc,
        "calcium": calcium,
        "iron": iron,
        "water": water,
    }


def totals(items):
    tot = {k: 0.0 for k in NUT}
    names = []
    for it in items:
        f = FOODS_BY_ID[it["id"]]
        q = float(it["qty"])
        for k in NUT:
            tot[k] += f[k] * q
        names.append(f["name"] if q == 1 else "%s x%g" % (f["name"], q))
    return tot, names


JUNK = {  # remedy tips (general wellness guidance, not medical advice)
    "Pizza / Burger": ["Make the next meal light: dal, vegetables and curd.", "Add a 15-20 minute walk after eating.",
                       "Drink 2 extra glasses of water to offset the sodium."],
    "French fries / Fried snacks": ["Pair the next meal with a big salad or sprouts for fibre.",
                                    "Skip other fried items for the rest of the day.", "Have a fruit as your next snack."],
    "Soft drink / Packaged juice": ["Switch to water or nimbu pani without sugar next.",
                                    "Add protein (curd, paneer, eggs) at the next meal.",
                                    "A short walk helps with the sugar spike."],
    "Sweets / Ice cream": ["Keep the next meal protein-rich and low in sugar.",
                           "Eat slowly and keep the portion to one serving.",
                           "Add fibre: a fruit or a bowl of vegetables."],
    "Instant noodles / Chips": ["Drink water and add a potassium-rich food such as banana or coconut water.",
                                "Next meal: home-cooked khichdi or dal with vegetables.",
                                "Avoid more salty snacks today."]}
