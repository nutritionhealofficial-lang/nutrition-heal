"""Static curated dishes + state-wise Indian & regional CSV nutrition datasets."""

import csv
import os
import re

from indic_search import prepare_food_index, search_foods

GENDERS = ["Male", "Female", "Other"]
GOALS = ["Weight Loss", "Weight Gain", "Muscle Gain", "Maintain Health", "Better Digestion",
         "Manage a Health Condition"]
DIETS = ["Vegetarian", "Non-Vegetarian", "Eggetarian", "Vegan", "Jain"]
ACTIVITY = ["Sedentary", "Lightly Active", "Moderately Active", "Very Active"]
WATER = ["Less than 1 L", "1 - 2 L", "2 - 3 L", "More than 3 L"]
WATER_MID_L = {"Less than 1 L": 0.8, "1 - 2 L": 1.5, "2 - 3 L": 2.5, "More than 3 L": 3.5}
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
    "North Indian": ["North Indian", "Punjabi", "Rajasthani", "Kashmiri"],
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
    ("rajma_rice", "Rajma Rice", "North Indian,Punjabi", "l,d", "veg", 0, 520, 16, 85, 12, 9, 10, 90, 4.5, 130, "1 plate", "", 30),
    ("chole_rice", "Chole Rice", "North Indian,Punjabi", "l,d", "veg", 0, 560, 17, 88, 14, 10, 9, 100, 5, 140, "1 plate", "", 30),
    ("paneer_paratha", "Paneer Paratha", "North Indian,Punjabi", "b,br,l", "veg", 0, 380, 14, 42, 17, 4, 3, 220, 2, 120, "1 large", "gluten,dairy", 25),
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

_BASE_STATE_SECTION = {
    "misal_pav": ("Maharashtra", "Western Maharashtra"),
    "vada_pav": ("Maharashtra", "Mumbai & Konkan"),
    "poha": ("Maharashtra", "Common"),
    "pav_bhaji": ("Maharashtra", "Mumbai & Konkan"),
    "thalipeeth": ("Maharashtra", "Western Maharashtra"),
    "sabudana_khichdi": ("Maharashtra", "Common"),
    "egg_bhurji_pav": ("Maharashtra", "Mumbai & Konkan"),
    "dhokla": ("Gujarat", "Central Gujarat (Charotar, Ahmedabad, Vadodara)"),
    "thepla": ("Gujarat", "Common (All Gujarat)"),
    "khichdi_kadhi": ("Gujarat", "Common (All Gujarat)"),
    "rajma_rice": ("Punjab", "Common (All Punjab)"),
    "chole_rice": ("Punjab", "Common (All Punjab)"),
    "paneer_paratha": ("Punjab", "Common (All Punjab)"),
    "dal_tadka_roti": ("North India Home Food", "North India"),
    "dal_rice": ("Pan-India Everyday Staples", "Pan-India Everyday Staples and Basics"),
    "dal_khichdi": ("Pan-India Everyday Staples", "Pan-India Everyday Staples and Basics"),
    "veg_pulao": ("North India Home Food", "North India"),
    "dal_baati": ("Rajasthan & Madhya Pradesh", "Rajasthan And Madhya Pradesh"),
    "kashmiri_dum_aloo": ("Kashmir", "Everyday Kashmiri Home Food"),
    "idli_sambar": ("Tamil Nadu", "Breakfast and tiffin"),
    "masala_dosa": ("Karnataka", "Breakfast and tiffin"),
    "upma": ("South India Home Classics", "South India"),
    "curd_rice": ("Tamil Nadu", "Rice dishes"),
    "sprouts_chaat": ("Indian Street Food", "Fruit, Roasted And Healthy Carts"),
    "bhel": ("Indian Street Food", "Mumbai And Maharashtra"),
    "veg_biryani": ("Hyderabad & Telangana", "Biryani, Dawat And Ramzan Foods"),
    "chicken_biryani": ("Hyderabad & Telangana", "Biryani, Dawat And Ramzan Foods"),
    "chicken_curry_rice": ("North India Home Food", "North India"),
    "fish_curry_rice": ("Goa", "Goan Fish & Seafood Dishes (cooked, per 100 g as eaten)"),
    "machher_jhol": ("East India (Bengal, Bihar & Odisha)", "East India"),
    "bengali_khichuri": ("East India (Bengal, Bihar & Odisha)", "East India"),
    "fried_rice": ("Chinese & Indo-Chinese", "Indo-Chinese Home Favourites"),
    "hakka_noodles": ("Chinese & Indo-Chinese", "Indo-Chinese Home Favourites"),
    "manchow_soup": ("Chinese & Indo-Chinese", "Indo-Chinese Home Favourites"),
    "roti": ("Pan-India Everyday Staples", "Pan-India Everyday Staples and Basics"),
    "sabji": ("Pan-India Everyday Staples", "Pan-India Everyday Staples and Basics"),
    "rice": ("Pan-India Everyday Staples", "Pan-India Everyday Staples and Basics"),
}

STATE_SECTION_ORDER = [
    "Maharashtra",
    "Gujarat",
    "Punjab",
    "Tamil Nadu",
    "Kerala",
    "Karnataka",
    "Andhra Pradesh",
    "Telangana",
    "Hyderabad & Telangana",
    "Kashmir",
    "Goa",
    "East India (Bengal, Bihar & Odisha)",
    "Rajasthan & Madhya Pradesh",
    "North India Home Food",
    "West & Central India",
    "South India Home Classics",
    "North-East India",
    "Indian Street Food",
    "Chinese & Indo-Chinese",
    "Pan-India Everyday Staples",
]

CUISINE_TO_STATES = {
    "Maharashtrian": ["Maharashtra"],
    "Gujarati": ["Gujarat"],
    "Punjabi": ["Punjab", "North India Home Food"],
    "South Indian": ["Tamil Nadu", "Kerala", "Karnataka", "Andhra Pradesh", "Telangana", "South India Home Classics"],
    "Bengali": ["East India (Bengal, Bihar & Odisha)"],
    "Rajasthani": ["Rajasthan & Madhya Pradesh", "West & Central India", "North India Home Food"],
    "Hyderabadi": ["Hyderabad & Telangana", "Telangana"],
    "Kashmiri": ["Kashmir"],
    "Goan": ["Goa"],
    "Indian Street Food": ["Indian Street Food", "Rajasthan & Madhya Pradesh"],
    "Chinese": ["Chinese & Indo-Chinese"],
    "Other": ["North-East India", "West & Central India", "Pan-India Everyday Staples"],
}

_MEAT_RE = re.compile(
    r"\b(chicken|chn|mutton|mut|lamb|goat|keema|kheema|meat|gosht|pork|beef|bacon|ham|sausage|chouri[cç]o|"
    r"sorpotel|vindaloo|xacuti|cafreal|nihari|haleem|paya|paye|seekh|shami|kebab|kabab|biryani chicken|"
    r"fish|fsh|machh?i|macchi|maach|pomfret|surmai|kingfish|bangda|mackerel|bombil|bombay duck|rawas|"
    r"mandeli|tarli|sardine|rohu|rui|katla|hilsa|ilishi|bhetki|prawn|prawns|prw|kolambi|shrimp|crab|crb|"
    r"khekda|lobster|clam|tisrya|tisryo|mussel|kalva|oyster|squid|mankyo|anchov|seafood|dry fish|"
    r"sukem|sukat|liver|kaleji|bheja|duck|quail|turkey)\b",
    re.I,
)
_EGG_RE = re.compile(r"\b(egg|eggs|anda|ande|omelette|omlet|bhurji egg|half fry|boiled egg)\b", re.I)
_DAIRY_RE = re.compile(
    r"\b(milk|mlk|doodh|curd|crd|dahi|yogurt|yoghurt|paneer|pan|chenna|chhena|ghee|ghe|butter|but|makkhan|cheese|"
    r"khoya|kho|mawa|khoa|malai|mal|cream|rabri|rabdi|kheer|phirni|firni|payasam|palada|lassi|chaas|taak|mattha|"
    r"buttermilk|shrikhand|amrakhand|basundi|rasmalai|rasgulla|gulab jamun|kalakand|peda|barfi|"
    r"kadhi|kulfi|ice cream|milkshake|shake|latte|cappuccino|cold coffee|chai|tea with milk|coffee)\b",
    re.I,
)
_JAIN_BLOCK_RE = re.compile(
    r"\b(onion|onn|pyaz|pyaaz|kanda|garlic|gar|lahsun|lasun|potato|pot|aloo|batata|ginger|gin|adrak|"
    r"carrot|car|gajar|beet|beetroot|mooli|radish|yam|suran|sweet potato|shakarkand|turnip|mushroom)\b",
    re.I,
)
_ALLERGY_PATTERNS = {
    "dairy": _DAIRY_RE,
    "gluten": re.compile(
        r"\b(wheat|wht|atta|maida|mad|roti|chapati|phulka|paratha|naan|kulcha|bhature|puri|poori|pav|pao|"
        r"bread|toast|sandwich|roll|wrap|momos|noodles|hakka|chowmein|pasta|macaroni|suji|rava|rav|"
        r"semolina|dalia|daliya|vermicelli|sewai|seviyan|thepla|bhakri wheat|khakhra|samosa|kachori|"
        r"bhatura|bun|burger|pizza|biscuit|cake|pastry|waffle|pancake|barley|jau)\b",
        re.I,
    ),
    "peanut": re.compile(r"\b(peanut|peanuts|pnt|moongphali|shengdana|groundnut|chikki|dabeli|sabudana)\b", re.I),
    "egg": _EGG_RE,
    "fish": re.compile(
        r"\b(fish|machh?i|macchi|maach|pomfret|surmai|bangda|bombil|rawas|mandeli|tarli|rohu|rui|katla|"
        r"hilsa|ilishi|bhetki|prawn|prawns|kolambi|shrimp|crab|lobster|clam|tisrya|tisryo|mussel|kalva|seafood|sukem|sukat)\b",
        re.I,
    ),
    "soy": re.compile(r"\b(soy|soya|tofu|manchurian|chilli paneer|soy sauce)\b", re.I),
}


def _sf(val, default=0.0):
    try:
        v = float(val)
        return round(v, 2) if v >= 0 else default
    except (TypeError, ValueError):
        return default


def _infer_diet_and_allergens(name, raw_ing="", nonveg_flag=0, cat_hint=""):
    hay = f"{name} {raw_ing} {cat_hint}"
    has_meat = bool(_MEAT_RE.search(hay))
    has_egg = bool(_EGG_RE.search(hay))
    if nonveg_flag or has_meat or has_egg:
        if has_egg and not has_meat and not ("meat" in cat_hint.lower() and not has_egg):
            diet = "egg"
        elif nonveg_flag and has_egg and not has_meat:
            diet = "egg"
        else:
            diet = "nonveg"
        jain = 0
    else:
        if _DAIRY_RE.search(hay) or "honey" in hay.lower():
            diet = "veg"
        else:
            diet = "vegan"
        jain = 0 if _JAIN_BLOCK_RE.search(hay) else 1
    allergens = [k for k, pat in _ALLERGY_PATTERNS.items() if pat.search(hay)]
    if diet == "egg" and "egg" not in allergens:
        allergens.append("egg")
    return diet, jain, allergens


def _infer_meals_price_cook(name, category="", unit="", kcal=200.0):
    low = f"{name} {category}".lower()
    meals = []
    if any(k in low for k in ("idli", "dosa", "upma", "poha", "paratha", "thepla", "dhokla", "cheela", "chilla",
                               "omelette", "porridge", "oats", "toast", "bhakri", "tea", "chai", "coffee", "breakfast", "tiffin")):
        meals.extend(["b", "br"])
    if any(k in low for k in ("chaat", "bhel", "pani puri", "sev", "samosa", "kachori", "pakora", "bhajiya", "vada",
                               "roll", "frankie", "momos", "juice", "shake", "lassi", "snack", "sandwich", "burger")):
        meals.append("s")
    if any(k in low for k in ("rice", "biryani", "pulao", "dal", "curry", "thali", "sabzi", "sabji", "bhaji", "roti",
                               "khichdi", "khichuri", "sambar", "rasam", "fish", "chicken", "mutton", "korma", "kadhi")):
        meals.extend(["l", "d"])
    if not meals:
        meals = ["l", "d"] if kcal >= 220 else ["b", "s"]
    cook = 15 if any(k in low for k in ("chai", "coffee", "juice", "lassi", "chaat", "salad", "fruit", "curd", "boiled", "toast", "raw")) else (
        35 if any(k in low for k in ("biryani", "haleem", "nihari", "baati", "korma", "rogan", "mutton", "yakhni")) else 25
    )
    price = 60 if kcal < 180 else (180 if "chicken" in low or "mutton" in low or "biryani" in low or "fish" in low or "prawn" in low else 120)
    return list(dict.fromkeys(meals)), price, cook


def _make_food(fid, name, state_section, sub_region, cuisines, kcal, protein, carbs, fats, fiber, vitc, calcium, iron,
               unit="1 serving", raw_ing="", nonveg_flag=0, cat_hint="", is_raw=False):
    diet, jain, allergens = _infer_diet_and_allergens(name, raw_ing, nonveg_flag, cat_hint)
    meals, price, cook = _infer_meals_price_cook(name, f"{state_section} {sub_region} {cat_hint}", unit, kcal)
    return {
        "id": fid,
        "name": name,
        "state_section": state_section,
        "sub_region": sub_region,
        "cuisines": list(dict.fromkeys(cuisines)),
        "meals": meals,
        "diet": diet,
        "jain": jain,
        "kcal": round(kcal, 1),
        "protein": round(protein, 1),
        "carbs": round(carbs, 1),
        "fats": round(fats, 1),
        "fiber": round(fiber, 1),
        "vitc": round(vitc, 1),
        "calcium": round(calcium, 1),
        "iron": round(iron, 2),
        "price": price,
        "unit": unit,
        "allergens": allergens,
        "cook": cook,
        "component": False,
        "raw": is_raw,
        "emoji": "\U0001F357" if diet == "nonveg" else ("\U0001F373" if diet == "egg" else "\U0001F35B"),
    }


def _slug_id(prefix, raw_id, idx):
    base = re.sub(r"[^a-z0-9]+", "_", (raw_id or "").lower()).strip("_")
    return f"{prefix}_{base}" if base else f"{prefix}_{idx}"


def _read_csv_rows(path):
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
        return list(csv.DictReader(f))


def _load_csv_datasets():
    data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    if not os.path.isdir(data_dir):
        return []
    out = []
    seen_ids = {r[0] for r in _ROWS}

    def add(item):
        if item["id"] in seen_ids:
            return
        seen_ids.add(item["id"])
        out.append(item)

    # 1. State-specific 25-column files (per serving)
    per_serving_files = [
        ("maharashtra_food.csv", "mh", "Maharashtra", ["Maharashtrian"]),
        ("punjab_food.csv", "pb", "Punjab", ["Punjabi", "North Indian"]),
        ("gujarat_food.csv", "gj", "Gujarat", ["Gujarati"]),
        ("kashmir_food.csv", "ks", "Kashmir", ["Kashmiri", "North Indian"]),
        ("hyderabad_telangana_food.csv", "hy", "Hyderabad & Telangana", ["Hyderabadi", "South Indian"]),
    ]
    for fname, prefix, section, default_cuisines in per_serving_files:
        p = os.path.join(data_dir, fname)
        if not os.path.isfile(p):
            continue
        for idx, r in enumerate(_read_csv_rows(p), 1):
            name = (r.get("food") or "").strip()
            if not name:
                continue
            srv = (r.get("serving") or "1 serving").strip()
            sg = _sf(r.get("serving_g"))
            unit = f"{srv} ({int(sg)}g)" if sg and "g)" not in srv.lower() else srv
            sub = (r.get("region") or section).strip()
            cuisines = list(default_cuisines)
            if "Konkan" in sub:
                cuisines.append("Goan")
            add(_make_food(
                _slug_id(prefix, r.get("id"), idx), name, section, sub, cuisines,
                _sf(r.get("energy_kcal")), _sf(r.get("protein_g")), _sf(r.get("carbs_g")),
                _sf(r.get("fat_g")), _sf(r.get("fibre_g")), _sf(r.get("vit_c_mg")),
                _sf(r.get("calcium_mg")), _sf(r.get("iron_mg")),
                unit=unit, raw_ing=r.get("ingredients_raw_g") or "",
                nonveg_flag=int(float(r.get("contains_nonveg") or 0)),
            ))

    # 2. Indian Street Food (25-column per serving, 13 street food sub-regions)
    p = os.path.join(data_dir, "indian_street_food.csv")
    if os.path.isfile(p):
        street_cuisine_map = {
            "Mumbai And Maharashtra": ["Indian Street Food", "Maharashtrian"],
            "Gujarat Streets": ["Indian Street Food", "Gujarati"],
            "Delhi, Punjab And Uttar Pradesh": ["Indian Street Food", "Punjabi", "North Indian"],
            "Kolkata, Bihar And Odisha": ["Indian Street Food", "Bengali"],
            "Rajasthan And Madhya Pradesh": ["Indian Street Food", "Rajasthani"],
            "South India": ["Indian Street Food", "South Indian"],
            "Indo-Chinese And Fusion Carts": ["Indian Street Food", "Chinese"],
            "Northeast India": ["Indian Street Food", "Other"],
        }
        for idx, r in enumerate(_read_csv_rows(p), 1):
            name = (r.get("food") or "").strip()
            if not name:
                continue
            sub = (r.get("region") or "Indian Street Food").strip()
            section = "Rajasthan & Madhya Pradesh" if sub == "Rajasthan And Madhya Pradesh" else "Indian Street Food"
            cuisines = street_cuisine_map.get(sub, ["Indian Street Food"])
            srv = (r.get("serving") or "1 serving").strip()
            sg = _sf(r.get("serving_g"))
            unit = f"{srv} ({int(sg)}g)" if sg and "g)" not in srv.lower() else srv
            add(_make_food(
                _slug_id("st", r.get("id"), idx), name, section, sub, cuisines,
                _sf(r.get("energy_kcal")), _sf(r.get("protein_g")), _sf(r.get("carbs_g")),
                _sf(r.get("fat_g")), _sf(r.get("fibre_g")), _sf(r.get("vit_c_mg")),
                _sf(r.get("calcium_mg")), _sf(r.get("iron_mg")),
                unit=unit, raw_ing=r.get("ingredients_raw_g") or "",
                nonveg_flag=int(float(r.get("contains_nonveg") or 0)),
            ))

    # 3. South India states CSV (Tamil Nadu, Kerala, Karnataka, Andhra Pradesh, Telangana)
    p = os.path.join(data_dir, "south_india_states.csv")
    if os.path.isfile(p):
        for idx, r in enumerate(_read_csv_rows(p), 1):
            name = (r.get("food_item") or "").strip()
            if not name:
                continue
            st = (r.get("state") or "South India").strip()
            mg = (r.get("meal_group") or "").strip()
            cuisines = ["South Indian"] + (["Hyderabadi"] if st == "Telangana" else [])
            add(_make_food(
                f"si_{idx}", name, st, mg or st, cuisines,
                _sf(r.get("energy_kcal")), _sf(r.get("protein_g")), _sf(r.get("carbs_g")),
                _sf(r.get("fat_g")), _sf(r.get("fibre_g")), _sf(r.get("vitamin_c_mg")),
                _sf(r.get("calcium_mg")), _sf(r.get("iron_mg")),
                unit="1 serving", cat_hint=mg,
            ))

    # 4. Indian & Chinese home cooking (per 100 g across all regions)
    p = os.path.join(data_dir, "indian_chinese_home_100g.csv")
    if os.path.isfile(p):
        home_map = {
            "Pan-India Everyday Staples and Basics": ("Pan-India Everyday Staples", ["North Indian", "Maharashtrian", "South Indian", "Other"]),
            "North India": ("North India Home Food", ["North Indian", "Punjabi", "Rajasthani"]),
            "South India": ("South India Home Classics", ["South Indian"]),
            "West and Central India": ("West & Central India", ["Maharashtrian", "Gujarati", "Rajasthani", "Goan"]),
            "East India": ("East India (Bengal, Bihar & Odisha)", ["Bengali"]),
            "North-East India": ("North-East India", ["Other"]),
            "Chinese Home Cooking": ("Chinese & Indo-Chinese", ["Chinese"]),
            "Indo-Chinese Home Favourites": ("Chinese & Indo-Chinese", ["Chinese"]),
        }
        for idx, r in enumerate(_read_csv_rows(p), 1):
            name = (r.get("food_item") or "").strip()
            if not name:
                continue
            reg = (r.get("region") or "").strip()
            section, cuisines = home_map.get(reg, ("Pan-India Everyday Staples", ["Other"]))
            add(_make_food(
                f"in_{idx}", name, section, reg, cuisines,
                _sf(r.get("energy_kcal")), _sf(r.get("protein_g")), _sf(r.get("carbs_g")),
                _sf(r.get("fat_g")), _sf(r.get("fibre_g")), _sf(r.get("vitamin_c_mg")),
                _sf(r.get("calcium_mg")), _sf(r.get("iron_mg")),
                unit="100 g",
            ))

    # 5. Goa comprehensive dataset (per serving with per-100g fallback)
    p = os.path.join(data_dir, "goa_food.csv")
    if os.path.isfile(p):
        raw_cats = {
            "Cereals, Millets & Flours", "Pulses & Legumes", "Vegetables", "Leafy Greens",
            "Fish (raw, edible portion)", "Shellfish & Other Seafood (raw)", "Meat, Poultry & Eggs (raw)",
        }
        nonveg_cats = {
            "Fish (raw, edible portion)", "Shellfish & Other Seafood (raw)",
            "Dried & Salted Fish (sukem / sukhe masle)", "Meat, Poultry & Eggs (raw)",
            "Goan Fish & Seafood Dishes (cooked, per 100 g as eaten)",
            "Goan Meat, Poultry & Egg Dishes (cooked, per 100 g as eaten)",
        }
        for idx, r in enumerate(_read_csv_rows(p), 1):
            name = (r.get("food") or "").strip()
            if not name:
                continue
            cat = (r.get("category") or "").strip()
            srv = (r.get("typical_serving") or "100 g").strip()
            sg = _sf(r.get("serving_g"))
            unit = f"{srv} ({int(sg)}g)" if sg and "g" not in srv.lower() else srv
            kcal = _sf(r.get("kcal_per_serving")) or _sf(r.get("kcal_per_100g"))
            pro = _sf(r.get("protein_g_per_serving")) or _sf(r.get("protein_g_per_100g"))
            carb = _sf(r.get("carbs_g_per_serving")) or _sf(r.get("carbs_g_per_100g"))
            fat = _sf(r.get("fat_g_per_serving")) or _sf(r.get("fat_g_per_100g"))
            fib = _sf(r.get("fibre_g_per_serving")) or _sf(r.get("fibre_g_per_100g"))
            vitc = _sf(r.get("vitC_mg_per_serving")) or _sf(r.get("vitC_mg_per_100g"))
            calc = _sf(r.get("calcium_mg_per_serving")) or _sf(r.get("calcium_mg_per_100g"))
            iron = _sf(r.get("iron_mg_per_serving")) or _sf(r.get("iron_mg_per_100g"))
            add(_make_food(
                _slug_id("go", r.get("id"), idx), name, "Goa", cat or "Goa", ["Goan"],
                kcal, pro, carb, fat, fib, vitc, calc, iron,
                unit=unit, nonveg_flag=1 if cat in nonveg_cats else 0, cat_hint=cat,
                is_raw=cat in raw_cats,
            ))

    return out


def _build():
    out = []
    for r in _ROWS:
        f = dict(zip(["id", "name", "cuisines", "meals", "diet", "jain", "kcal", "protein", "carbs", "fats",
                      "fiber", "vitc", "calcium", "iron", "price", "unit", "allergens", "cook"], r))
        f["cuisines"] = f["cuisines"].split(",")
        f["meals"] = f["meals"].split(",")
        f["allergens"] = [a for a in f["allergens"].split(",") if a]
        f["component"] = f["id"] in COMPONENTS
        f["raw"] = False
        sec, sub = _BASE_STATE_SECTION.get(f["id"], ("Pan-India Everyday Staples", "Common"))
        f["state_section"] = sec
        f["sub_region"] = sub
        f["emoji"] = "\U0001F35B" if f["diet"] != "nonveg" else "\U0001F357"
        out.append(f)
    out.extend(_load_csv_datasets())
    return out


FOODS = _build()
prepare_food_index(FOODS)
FOODS_BY_ID = {f["id"]: f for f in FOODS}


def localized_name(food, lang="en"):
    if lang in ("hi", "mr", "gu"):
        return food.get(f"name_{lang}") or food["name"]
    return food["name"]
FOODS_BY_SECTION = {}
for _f in FOODS:
    FOODS_BY_SECTION.setdefault(_f["state_section"], []).append(_f)

STATE_SECTIONS = []
for _sec_name in STATE_SECTION_ORDER:
    _items = FOODS_BY_SECTION.get(_sec_name)
    if _items:
        _subs = []
        for _it in _items:
            if _it["sub_region"] not in _subs:
                _subs.append(_it["sub_region"])
        STATE_SECTIONS.append({"name": _sec_name, "count": len(_items), "sub_regions": _subs})
for _sec_name, _items in FOODS_BY_SECTION.items():
    if _sec_name not in STATE_SECTION_ORDER:
        STATE_SECTIONS.append({"name": _sec_name, "count": len(_items), "sub_regions": []})

POPULAR = ["dal_rice", "dal_khichdi", "rajma_rice", "chole_rice", "veg_pulao",
           "misal_pav", "idli_sambar", "dhokla", "poha", "masala_dosa", "chicken_biryani", "fried_rice"]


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
           "peanuts": "peanut", "eggs": "egg", "seafood": "fish", "prawns": "fish"}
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
    """Daily targets via Mifflin-St Jeor + activity + goal/target_weight + diet + health concerns."""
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

    # Macro shares tailored to goal, diet, and health concerns
    notes = (p.get("notes") or "").lower()
    diet = p.get("diet") or "Vegetarian"
    if goal in ("Muscle Gain", "Build Muscle"):
        p_share, c_share, f_share = 0.28, 0.46, 0.26
    elif goal == "Weight Loss":
        p_share, c_share, f_share = 0.26, 0.44, 0.30
    elif goal == "Weight Gain":
        p_share, c_share, f_share = 0.22, 0.50, 0.28
    elif "diab" in notes or "sugar" in notes or "pcos" in notes:
        p_share, c_share, f_share = 0.25, 0.40, 0.35
    else:
        p_share, c_share, f_share = 0.24, 0.48, 0.28

    water = round(max(1.8, weight * 0.035), 1)
    if "kidney" in notes or "constip" in notes or goal == "Better Digestion":
        fiber = max(30.0, round(kcal / 1000.0 * 15.0, 1))
    else:
        fiber = max(25.0, round(kcal / 1000.0 * 14.0, 1))
    vitc = {"Male": 90.0, "Female": 75.0}.get(gender, 80.0)
    calcium = 1200.0 if age >= 51 else 1000.0
    iron = 8.0 if (gender == "Male" or (gender == "Female" and age >= 51)) else (18.0 if gender == "Female" else 13.0)
    if diet in ("Vegan", "Vegetarian", "Jain"):
        # Plant-based non-heme iron has lower bioavailability
        iron = round(iron * 1.15, 1)

    return {
        "kcal": float(kcal),
        "protein": round(kcal * p_share / 4.0, 1),
        "carbs": round(kcal * c_share / 4.0, 1),
        "fats": round(kcal * f_share / 9.0, 1),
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
