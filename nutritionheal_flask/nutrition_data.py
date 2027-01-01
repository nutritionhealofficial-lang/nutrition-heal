"""Single-source-of-truth CSV dataset loader, onboarding targets, and pending-driven gap analysis."""

import csv
import itertools
import json
import os
import re
import time

import gap_pricing as _gp
import meal_config as mc
import nutrition_v2_lookup as _nv2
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
MEAL_TIMES = [  # (id, label, icon_key, weight) from central meal_config
    (m[0], m[1], m[5], m[2]) for m in mc.MEAL_TYPES
]
MEAL_SHARE = {m[0]: m[2] for m in mc.MEAL_TYPES}
MEAL_SHARE.update({"n": 0.08, "o": 0.15})  # legacy fallback shares
MEAL_LABEL = dict(mc.MEAL_LABEL)
MEAL_LABEL.update(mc.LEGACY_LABEL)
REC_CUISINES = {  # recommendation groups -> specific food cuisines
    "Maharashtrian": ["Maharashtrian"], "South Indian": ["South Indian"],
    "North Indian": ["North Indian", "Punjabi", "Rajasthani", "Kashmiri"],
    "Indian Street Food": ["Indian Street Food"], "Chinese": ["Chinese"],
    "Others": ["Gujarati", "Bengali", "Hyderabadi", "Goan", "Other"]}
CUISINE_TO_GROUP = {"Punjabi": "North Indian", "Rajasthani": "North Indian", "Kashmiri": "North Indian",
                    "Gujarati": "Others", "Bengali": "Others", "Hyderabadi": "Others", "Goan": "Others",
                    "Other": "Others"}
_KNOWN_CUISINES = {n for n, _ in CUISINES} | {"North Indian"}


def _resolve_cuisine_names(cuisine_group):
    """Resolve either a REC_CUISINES group name or an individual cuisine name to its filter set."""
    if not cuisine_group:
        return set()
    if cuisine_group in REC_CUISINES:
        return set(REC_CUISINES[cuisine_group])
    if cuisine_group in _KNOWN_CUISINES:
        return {cuisine_group}
    return set()
BUDGETS = {
    "budget": ("Budget Friendly", 0, 100),
    "everyday": ("Everyday", 0, 250),
    "special": ("Special", 0, 500),
    "premium": ("Premium", 0, None),
}

NUT = ["kcal", "protein", "carbs", "fats", "fiber", "vitc", "calcium", "iron"]
CORE_TRACKED = ["kcal", "protein", "carbs", "fats", "fiber"]
GAP_NUTRIENTS = ["protein", "carbs", "fats", "fiber", "vitc", "calcium", "iron"]
UNCLASSIFIABLE_DISHES = []
LABEL = {"kcal": "Calories", "protein": "Protein", "carbs": "Carbohydrates", "fats": "Fats",
         "fiber": "Fiber", "vitc": "Vitamin C", "calcium": "Calcium", "iron": "Iron"}
UNIT = {"kcal": "kcal", "protein": "g", "carbs": "g", "fats": "g", "fiber": "g",
        "vitc": "mg", "calcium": "mg", "iron": "mg"}
CORE = ["kcal", "protein", "carbs", "fats", "fiber", "vitc"]

# Maps scanner / legacy IDs strictly to exact rows loaded from nutritionheal_flask/data/*.csv (no guessed numbers)
LEGACY_ALIAS_IDS = {
    "roti": "pb_pb_001",
    "sabji": "pb_pb_177",
    "rice": "in_1",
    "dal_rice": "pb_pb_068",
    "dal_khichdi": "mh_mh_014",
    "rajma_rice": "pb_pb_065",
    "chole_rice": "pb_pb_066",
    "veg_pulao": "pb_pb_050",
    "veg_biryani": "si_403",
    "fried_rice": "st_ic_006",
    "hakka_noodles": "st_ic_001",
    "manchow_soup": "st_ic_024",
    "masala_dosa": "st_si_007",
    "idli_sambar": "hy_tg_012",
    "poha": "mh_mh_098",
    "pav_bhaji": "st_mu_007",
    "misal_pav": "st_mu_013",
    "vada_pav": "mh_kh_036",
    "egg_bhurji_pav": "st_em_002",
    "thalipeeth": "mh_mh_106",
    "sabudana_khichdi": "mh_mh_104",
    "dhokla": "gj_gj_018",
    "thepla": "gj_gj_005",
    "paneer_paratha": "pb_pb_023",
    "dal_baati": "st_rm_024",
    "kashmiri_dum_aloo": "ks_kp_001",
    "upma": "mh_mh_102",
    "curd_rice": "pb_pb_063",
    "sprouts_chaat": "mh_mh_037",
    "bhel": "st_gj_017",
    "chicken_biryani": "hy_dw_001",
    "chicken_curry_rice": "in_55",
    "fish_curry_rice": "go_219",
    "machher_jhol": "in_330",
    "bengali_khichuri": "in_316",
    "dal_tadka_roti": "pb_pb_068",
    "khichdi_kadhi": "gj_gj_151",
}
COMPONENTS = {"roti", "sabji", "rice"}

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
    r"\b(chicken|chn|mutton|mut|lamb|goat|keema|kheema|meat|meatball|meatballs|gosht|pork|beef|bacon|ham|sausage|"
    r"chouri[cç]o|sorpotel|vindaloo|xacuti|cafreal|nihari|haleem|paya|paye|seekh|shami|kebab|kabab|"
    r"fish|fsh|machh?i|macchi|maach|pomfret|surmai|kingfish|bangda|mackerel|bombil|bombay duck|rawas|"
    r"mandeli|tarli|sardine|rohu|rui|katla|hilsa|ilishi|bhetki|trout|karimeen|pearl spot|nethili|netholi|anchovy|"
    r"prawn|prawns|prw|kolambi|shrimp|crab|crb|khekda|lobster|clam|tisrya|tisryo|mussel|mussels|kallummakkaya|"
    r"kalva|oyster|squid|kanava|mankyo|anchov|seafood|dry fish|sukem|sukat|liver|kaleji|bheja|duck|quail|turkey|"
    r"rista|gushtaba|tabak|yakhni|murgh|murgi|mangsho|chingri|kombdi|carp|salmon|tuna|tilapia|cod|snapper|eel|scallop|octopus|char siu|hong shao)\b",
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
        r"\b(fish|fsh|machh?i|macchi|maach|pomfret|surmai|bangda|bombil|rawas|mandeli|tarli|rohu|rui|katla|"
        r"hilsa|ilishi|bhetki|trout|karimeen|pearl spot|nethili|anchovy|prawn|prawns|prw|kolambi|shrimp|crab|"
        r"lobster|clam|tisrya|tisryo|mussel|mussels|kallummakkaya|kalva|seafood|sukem|sukat|squid|kanava)\b",
        re.I,
    ),
    "soy": re.compile(r"\b(soy|soya|tofu|manchurian|chilli paneer|soy sauce)\b", re.I),
}


def _sf_opt(val):
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    try:
        v = float(s)
        return v if v >= 0.0 else None
    except (TypeError, ValueError):
        return None


def _infer_diet_and_allergens(name, raw_ing="", nonveg_flag=0, cat_hint="", has_nonveg_col=False):
    hay = f"{name} {raw_ing} {cat_hint}"
    cat_low = (cat_hint or "").lower().strip()
    cat_is_nonveg = cat_low in ("non-vegetarian", "more non-vegetarian", "non-vegetarian curries and fry")
    has_meat = bool(_MEAT_RE.search(f"{name} {raw_ing}") or cat_is_nonveg)
    has_egg = bool(_EGG_RE.search(f"{name} {raw_ing}"))
    if has_meat or (has_nonveg_col and nonveg_flag and not has_egg) or (not has_nonveg_col and nonveg_flag and not has_egg):
        diet = "nonveg"
        jain = False
    elif has_egg:
        diet = "egg"
        jain = False
    else:
        diet = "veg" if _DAIRY_RE.search(hay) else "vegan"
        jain = not bool(_JAIN_BLOCK_RE.search(hay))
    allergens = [k for k, pat in _ALLERGY_PATTERNS.items() if pat.search(hay)]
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
    cook = 15 if any(k in low for k in ("chai", "coffee", "juice", "lassi", "chaat", "salad", "fruit", "curd", "boiled", "raw", "paneer", "soya")) else (
        35 if any(k in low for k in ("biryani", "haleem", "nihari", "baati", "korma", "rogan", "mutton", "yakhni")) else 25
    )
    price = 60 if kcal < 180 else (180 if "chicken" in low or "mutton" in low or "biryani" in low or "fish" in low or "prawn" in low else 120)
    return list(dict.fromkeys(meals)), price, cook


_RAW_ING_RE = re.compile(r"\b(gram flour|wheat flour|maida|atta|cooking oil|sugar, white|clarified butter)\b", re.I)


def _make_food(fid, name, state_section, sub_region, cuisines, kcal, protein, carbs, fats, fiber, vitc, calcium, iron,
               unit="1 serving", raw_ing="", nonveg_flag=0, cat_hint="", is_raw=False, source_file="", has_nonveg_col=False,
               sugar=None, added_sugar=None, sugar_source="", sugar_status="unavailable"):
    diet, jain, allergens = _infer_diet_and_allergens(name, raw_ing, nonveg_flag, cat_hint, has_nonveg_col=has_nonveg_col)
    meals, price, cook = _infer_meals_price_cook(name, f"{state_section} {sub_region} {cat_hint}", unit, kcal)
    raw_flag = bool(is_raw or _RAW_ING_RE.search(name))
    return {
        "id": fid,
        "name": name,
        "state_section": state_section,
        "sub_region": sub_region,
        "cuisines": list(dict.fromkeys(cuisines)),
        "meals": meals,
        "diet": diet,
        "jain": jain,
        "kcal": float(kcal),
        "protein": float(protein),
        "carbs": float(carbs),
        "fats": float(fats),
        "fiber": float(fiber) if fiber is not None else None,
        "vitc": float(vitc) if vitc is not None else None,
        "calcium": float(calcium) if calcium is not None else None,
        "iron": float(iron) if iron is not None else None,
        "sugar": float(sugar) if sugar is not None else None,
        "added_sugar": float(added_sugar) if added_sugar is not None else None,
        "sugar_source": sugar_source or "",
        "sugar_status": sugar_status or ("unavailable" if sugar is None else "verified_ref"),
        "category": cat_hint or sub_region or "",
        "price": price,
        "unit": unit,
        "allergens": allergens,
        "cook": cook,
        "component": False,
        "raw": raw_flag,
        "source_file": source_file,
        "emoji": "\U0001F357" if diet == "nonveg" else ("\U0001F373" if diet == "egg" else "\U0001F35B"),
    }


def _slug_id(prefix, raw_id, idx):
    base = re.sub(r"[^a-z0-9]+", "_", (raw_id or "").lower()).strip("_")
    return f"{prefix}_{base}" if base else f"{prefix}_{idx}"


def _read_csv_rows(path):
    with open(path, encoding="utf-8-sig", errors="replace", newline="") as f:
        return list(csv.DictReader(f))


DATASET_AUDIT = {"files": [], "total_rows": 0, "loaded": 0, "skipped": []}


def _validate_macros(kcal, pro, carb, fat):
    if kcal is None or pro is None or carb is None or fat is None:
        return "missing required macro/kcal"
    if kcal <= 0.0:
        return "zero or negative calories"
    if pro == 0.0 and carb == 0.0 and fat == 0.0:
        return "zero protein, carbs, and fat"
    return None


def _west_central_cuisines(name):
    low = name.lower()
    out = []
    if any(k in low for k in ("kolhapuri", "maharasht", "vada", "misal", "poha", "thalipeeth", "bhakri", "puran", "zunka", "pithla", "modak", "usli", "usal", "solkadhi", "tambda", "pandhra")):
        out.append("Maharashtrian")
    if any(k in low for k in ("gujarat", "dhokla", "khandvi", "thepla", "undhiyu", "fafda", "jalebi", "handvo", "khakhra", "khaman", "shrikhand", "basundi")):
        out.append("Gujarati")
    if any(k in low for k in ("goan", "xacuti", "vindaloo", "sorpotel", "bebinca")):
        out.append("Goan")
    if any(k in low for k in ("rajasthan", "dal baati", "gatte", "ker sangri", "malpua", "indori", "poha")):
        out.append("Rajasthani")
    return out or ["Maharashtrian", "Gujarati", "Rajasthani"]


def _load_csv_datasets():
    data_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    DATASET_AUDIT["files"].clear()
    DATASET_AUDIT["skipped"].clear()
    DATASET_AUDIT["total_rows"] = 0
    DATASET_AUDIT["loaded"] = 0
    if not os.path.isdir(data_dir):
        return []

    out = []
    seen_ids = set()

    def try_add(fname, row_num, fid, name, section, sub, cuisines, kcal, pro, carb, fat, fib, vitc, calc, iron,
                unit, raw_ing="", nonveg_flag=0, cat_hint="", is_raw=False, has_nonveg_col=False,
                sugar=None, added_sugar=None, sugar_source="", sugar_status="unavailable"):
        DATASET_AUDIT["total_rows"] += 1
        err = _validate_macros(kcal, pro, carb, fat)
        if err:
            DATASET_AUDIT["skipped"].append({"file": fname, "row": row_num, "name": name, "reason": err})
            return False
        if fid in seen_ids:
            return False
        seen_ids.add(fid)
        out.append(_make_food(
            fid, name, section, sub, cuisines, kcal, pro, carb, fat, fib, vitc, calc, iron,
            unit=unit, raw_ing=raw_ing, nonveg_flag=nonveg_flag, cat_hint=cat_hint, is_raw=is_raw,
            source_file=fname, has_nonveg_col=has_nonveg_col,
            sugar=sugar, added_sugar=added_sugar, sugar_source=sugar_source, sugar_status=sugar_status,
        ))
        DATASET_AUDIT["loaded"] += 1
        return True

    def record_file(fname, total, loaded, skipped):
        DATASET_AUDIT["files"].append({"file": fname, "rows": total, "loaded": loaded, "skipped": skipped})
        print(f"[dataset] {fname}: {loaded}/{total} dishes loaded ({skipped} skipped)", flush=True)

    # 1. State-specific 25-column files (already per serving)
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
        rows = _read_csv_rows(p)
        lc = 0
        for idx, r in enumerate(rows, 1):
            name = (r.get("food") or "").strip()
            if not name:
                DATASET_AUDIT["total_rows"] += 1
                DATASET_AUDIT["skipped"].append({"file": fname, "row": idx, "name": "", "reason": "missing name"})
                continue
            srv = (r.get("serving") or "1 serving").strip()
            sg = _sf_opt(r.get("serving_g"))
            unit = f"{srv} ({int(sg)}g)" if sg and "g)" not in srv.lower() else srv
            sub = (r.get("region") or section).strip()
            cuisines = list(default_cuisines)
            if "Konkan" in sub:
                cuisines.append("Goan")
            if try_add(
                fname, idx, _slug_id(prefix, r.get("id"), idx), name, section, sub, cuisines,
                _sf_opt(r.get("energy_kcal")), _sf_opt(r.get("protein_g")), _sf_opt(r.get("carbs_g")),
                _sf_opt(r.get("fat_g")), _sf_opt(r.get("fibre_g")), _sf_opt(r.get("vit_c_mg")),
                _sf_opt(r.get("calcium_mg")), _sf_opt(r.get("iron_mg")),
                unit, raw_ing=r.get("ingredients_raw_g") or "", nonveg_flag=int(float(r.get("contains_nonveg") or 0)), has_nonveg_col=True,
                sugar=_sf_opt(r.get("sugar_g")), added_sugar=_sf_opt(r.get("added_sugar_g")),
                sugar_source=(r.get("sugar_source") or "").strip(), sugar_status=(r.get("sugar_status") or "unavailable").strip(),
            ):
                lc += 1
        record_file(fname, len(rows), lc, len(rows) - lc)

    # 2. Indian Street Food (per serving, 13 street food sub-regions)
    fname = "indian_street_food.csv"
    p = os.path.join(data_dir, fname)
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
        rows = _read_csv_rows(p)
        lc = 0
        for idx, r in enumerate(rows, 1):
            name = (r.get("food") or "").strip()
            if not name:
                DATASET_AUDIT["total_rows"] += 1
                DATASET_AUDIT["skipped"].append({"file": fname, "row": idx, "name": "", "reason": "missing name"})
                continue
            sub = (r.get("region") or "Indian Street Food").strip()
            section = "Rajasthan & Madhya Pradesh" if sub == "Rajasthan And Madhya Pradesh" else "Indian Street Food"
            cuisines = street_cuisine_map.get(sub, ["Indian Street Food"])
            srv = (r.get("serving") or "1 serving").strip()
            sg = _sf_opt(r.get("serving_g"))
            unit = f"{srv} ({int(sg)}g)" if sg and "g)" not in srv.lower() else srv
            if try_add(
                fname, idx, _slug_id("st", r.get("id"), idx), name, section, sub, cuisines,
                _sf_opt(r.get("energy_kcal")), _sf_opt(r.get("protein_g")), _sf_opt(r.get("carbs_g")),
                _sf_opt(r.get("fat_g")), _sf_opt(r.get("fibre_g")), _sf_opt(r.get("vit_c_mg")),
                _sf_opt(r.get("calcium_mg")), _sf_opt(r.get("iron_mg")),
                unit, raw_ing=r.get("ingredients_raw_g") or "", nonveg_flag=int(float(r.get("contains_nonveg") or 0)), has_nonveg_col=True,
                sugar=_sf_opt(r.get("sugar_g")), added_sugar=_sf_opt(r.get("added_sugar_g")),
                sugar_source=(r.get("sugar_source") or "").strip(), sugar_status=(r.get("sugar_status") or "unavailable").strip(),
            ):
                lc += 1
        record_file(fname, len(rows), lc, len(rows) - lc)

    # 3. South India states CSV (per serving)
    fname = "south_india_states.csv"
    p = os.path.join(data_dir, fname)
    if os.path.isfile(p):
        rows = _read_csv_rows(p)
        lc = 0
        for idx, r in enumerate(rows, 1):
            name = (r.get("food_item") or "").strip()
            if not name:
                DATASET_AUDIT["total_rows"] += 1
                DATASET_AUDIT["skipped"].append({"file": fname, "row": idx, "name": "", "reason": "missing name"})
                continue
            st = (r.get("state") or "South India").strip()
            mg = (r.get("meal_group") or "").strip()
            cuisines = ["South Indian"] + (["Hyderabadi"] if st == "Telangana" else [])
            if try_add(
                fname, idx, f"si_{idx}", name, st, mg or st, cuisines,
                _sf_opt(r.get("energy_kcal")), _sf_opt(r.get("protein_g")), _sf_opt(r.get("carbs_g")),
                _sf_opt(r.get("fat_g")), _sf_opt(r.get("fibre_g")), _sf_opt(r.get("vitamin_c_mg")),
                _sf_opt(r.get("calcium_mg")), _sf_opt(r.get("iron_mg")),
                "1 serving", cat_hint=mg,
                sugar=_sf_opt(r.get("sugar_g")), added_sugar=_sf_opt(r.get("added_sugar_g")),
                sugar_source=(r.get("sugar_source") or "").strip(), sugar_status=(r.get("sugar_status") or "unavailable").strip(),
            ):
                lc += 1
        record_file(fname, len(rows), lc, len(rows) - lc)

    # 4. Indian & Chinese home cooking (per 100 g basis)
    fname = "indian_chinese_home_100g.csv"
    p = os.path.join(data_dir, fname)
    if os.path.isfile(p):
        home_map = {
            "Pan-India Everyday Staples and Basics": ("Pan-India Everyday Staples", ["North Indian", "Maharashtrian", "South Indian", "Other"]),
            "North India": ("North India Home Food", ["North Indian", "Punjabi", "Rajasthani"]),
            "South India": ("South India Home Classics", ["South Indian"]),
            "East India": ("East India (Bengal, Bihar & Odisha)", ["Bengali"]),
            "North-East India": ("North-East India", ["Other"]),
            "Chinese Home Cooking": ("Chinese & Indo-Chinese", ["Chinese"]),
            "Indo-Chinese Home Favourites": ("Chinese & Indo-Chinese", ["Chinese"]),
        }
        rows = _read_csv_rows(p)
        lc = 0
        for idx, r in enumerate(rows, 1):
            name = (r.get("food_item") or "").strip()
            if not name:
                DATASET_AUDIT["total_rows"] += 1
                DATASET_AUDIT["skipped"].append({"file": fname, "row": idx, "name": "", "reason": "missing name"})
                continue
            reg = (r.get("region") or "").strip()
            if reg == "West and Central India":
                section = "West & Central India"
                cuisines = _west_central_cuisines(name)
            else:
                section, cuisines = home_map.get(reg, ("Pan-India Everyday Staples", ["Other"]))
            if try_add(
                fname, idx, f"in_{idx}", name, section, reg, cuisines,
                _sf_opt(r.get("energy_kcal")), _sf_opt(r.get("protein_g")), _sf_opt(r.get("carbs_g")),
                _sf_opt(r.get("fat_g")), _sf_opt(r.get("fibre_g")), _sf_opt(r.get("vitamin_c_mg")),
                _sf_opt(r.get("calcium_mg")), _sf_opt(r.get("iron_mg")),
                "100 g",
                sugar=_sf_opt(r.get("sugar_g")), added_sugar=_sf_opt(r.get("added_sugar_g")),
                sugar_source=(r.get("sugar_source") or "").strip(), sugar_status=(r.get("sugar_status") or "unavailable").strip(),
            ):
                lc += 1
        record_file(fname, len(rows), lc, len(rows) - lc)

    # 5. Goa comprehensive dataset (strictly using *_per_serving matching typical_serving/serving_g; fallback to 100g only if labeled 100g)
    fname = "goa_food.csv"
    p = os.path.join(data_dir, fname)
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
        rows = _read_csv_rows(p)
        lc = 0
        for idx, r in enumerate(rows, 1):
            name = (r.get("food") or "").strip()
            if not name:
                DATASET_AUDIT["total_rows"] += 1
                DATASET_AUDIT["skipped"].append({"file": fname, "row": idx, "name": "", "reason": "missing name"})
                continue
            cat = (r.get("category") or "").strip()
            srv = (r.get("typical_serving") or "").strip()
            sg = _sf_opt(r.get("serving_g"))
            has_srv = _sf_opt(r.get("kcal_per_serving")) is not None
            if has_srv:
                unit = f"{srv} ({int(sg)}g)" if (srv and sg and "g" not in srv.lower()) else (srv or f"{int(sg)} g" if sg else "1 serving")
                kcal = _sf_opt(r.get("kcal_per_serving"))
                pro = _sf_opt(r.get("protein_g_per_serving"))
                carb = _sf_opt(r.get("carbs_g_per_serving"))
                fat = _sf_opt(r.get("fat_g_per_serving"))
                fib = _sf_opt(r.get("fibre_g_per_serving"))
                vitc = _sf_opt(r.get("vitC_mg_per_serving"))
                calc = _sf_opt(r.get("calcium_mg_per_serving"))
                iron = _sf_opt(r.get("iron_mg_per_serving"))
                sug = _sf_opt(r.get("sugar_g_per_serving"))
                asug = _sf_opt(r.get("added_sugar_g_per_serving"))
            else:
                unit = "100 g"
                kcal = _sf_opt(r.get("kcal_per_100g"))
                pro = _sf_opt(r.get("protein_g_per_100g"))
                carb = _sf_opt(r.get("carbs_g_per_100g"))
                fat = _sf_opt(r.get("fat_g_per_100g"))
                fib = _sf_opt(r.get("fibre_g_per_100g"))
                vitc = _sf_opt(r.get("vitC_mg_per_100g"))
                calc = _sf_opt(r.get("calcium_mg_per_100g"))
                iron = _sf_opt(r.get("iron_mg_per_100g"))
                sug = _sf_opt(r.get("sugar_g_per_100g"))
                asug = _sf_opt(r.get("added_sugar_g_per_100g"))
            if try_add(
                fname, idx, _slug_id("go", r.get("id"), idx), name, "Goa", cat or "Goa", ["Goan"],
                kcal, pro, carb, fat, fib, vitc, calc, iron,
                unit, nonveg_flag=1 if cat in nonveg_cats else 0, cat_hint=cat, is_raw=cat in raw_cats,
                sugar=sug, added_sugar=asug,
                sugar_source=(r.get("sugar_source") or "").strip(), sugar_status=(r.get("sugar_status") or "unavailable").strip(),
            ):
                lc += 1
        record_file(fname, len(rows), lc, len(rows) - lc)

    print(f"[dataset] TOTAL: {DATASET_AUDIT['loaded']}/{DATASET_AUDIT['total_rows']} dishes loaded ({len(DATASET_AUDIT['skipped'])} skipped)", flush=True)
    return out


FOODS = _load_csv_datasets()
V2_OVERLAY_STATS = _nv2.apply_safe_v2_overlay(FOODS, _gp.lookup_price_row, _gp.get_food_price)
prepare_food_index(FOODS)
FOODS_BY_ID = {f["id"]: f for f in FOODS}
for _alias, _target in LEGACY_ALIAS_IDS.items():
    if _target in FOODS_BY_ID and _alias not in FOODS_BY_ID:
        FOODS_BY_ID[_alias] = FOODS_BY_ID[_target]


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

POPULAR = [
    i for i in (
        "pb_pb_068", "mh_mh_014", "pb_pb_065", "pb_pb_066", "pb_pb_050",
        "st_mu_013", "hy_tg_012", "gj_gj_018", "mh_mh_098", "st_si_007", "hy_dw_001", "st_ic_006",
    ) if i in FOODS_BY_ID
]


DIET_CONFLICT_PAIRS = (
    ("Jain", "Vegan"),
    ("Vegan", "Non-Vegetarian"),
    ("Vegan", "Eggetarian"),
    ("Jain", "Non-Vegetarian"),
    ("Jain", "Eggetarian"),
)
_CONFLICT_DISPLAY_ORDER = ("Jain", "Vegan", "Non-Vegetarian", "Eggetarian")


def detect_diet_conflicts(val):
    """Return list of conflicting (a, b) food-type pairs from raw selected diets.
    Conflict exists whenever (Vegan or Jain) is combined with (Non-Vegetarian or Eggetarian),
    or whenever Jain and Vegan are both selected — regardless of order or Vegetarian."""
    raw = set(_raw_diets(val))
    return [(a, b) for (a, b) in DIET_CONFLICT_PAIRS if a in raw and b in raw]


def format_diet_conflict_message(val):
    """Format clear human-readable confirmation message listing all participating conflicting food types."""
    pairs = detect_diet_conflicts(val)
    if not pairs:
        return ""
    involved_set = {x for pair in pairs for x in pair}
    ordered = [d for d in _CONFLICT_DISPLAY_ORDER if d in involved_set]
    if len(ordered) == 2:
        return f"{ordered[0]} and {ordered[1]} are both selected. Please confirm if you want to keep both."
    lead = ", ".join(ordered[:-1])
    return f"{lead} and {ordered[-1]} are selected. Please confirm if you want to keep these selected."


def parse_diets(val):
    """Normalize single string, JSON list string, or list into valid DIETS list (Vegan includes Vegetarian)."""
    if isinstance(val, (list, tuple, set)):
        raw = [str(x).strip() for x in val if str(x).strip()]
    elif isinstance(val, str):
        s = val.strip()
        if s.startswith("["):
            try:
                arr = json.loads(s)
                raw = [str(x).strip() for x in arr if str(x).strip()] if isinstance(arr, list) else []
            except Exception:
                raw = [p.strip() for p in s.split(",") if p.strip()]
        else:
            raw = [p.strip() for p in s.split(",") if p.strip()]
    else:
        raw = []
    out = [item for item in DIETS if item in raw]
    if "Vegan" in out and "Vegetarian" not in out:
        out.insert(0, "Vegetarian")
    return out


def diets_label(val):
    return ", ".join(parse_diets(val))


def _raw_diets(val):
    if not val:
        return []
    if isinstance(val, (list, tuple, set)):
        raw = [str(x).strip() for x in val if str(x).strip()]
    elif isinstance(val, str):
        s = val.strip()
        if s.startswith("["):
            try:
                arr = json.loads(s)
                raw = [str(x).strip() for x in arr if str(x).strip()] if isinstance(arr, list) else [s]
            except Exception:
                raw = [s]
        else:
            raw = [p.strip() for p in s.split(",") if p.strip()]
    else:
        raw = []
    return [item for item in DIETS if item in raw]


def diet_ok(food, pref):
    selected = _raw_diets(pref)
    if not selected:
        return True
    d = food.get("diet")
    if d not in ("veg", "vegan", "egg", "nonveg"):
        return False
    for p in selected:
        if p == "Non-Vegetarian":
            return True
        if p == "Eggetarian" and d in ("egg", "veg", "vegan"):
            return True
        if p == "Vegetarian" and d in ("veg", "vegan"):
            return True
        if p == "Vegan" and d == "vegan":
            return True
        if p == "Jain" and food.get("jain") is True and d in ("veg", "vegan"):
            return True
    return False


def diet_priority(food, pref):
    """Lower is better:
    - Jain: Jain only (0)
    - Vegan: vegan only (0)
    - Vegetarian: veg (0) -> vegan (1) -> Jain (2)
    - Non-Vegetarian: non-veg (0) -> veg/egg (1) -> vegan (2) -> Jain (3)
    - Eggetarian: egg (0) -> veg (1) -> vegan (2) -> Jain (3) (never non-veg)
    """
    selected = _raw_diets(pref)
    if not selected:
        return 0
    d = food.get("diet")
    is_jain = bool(food.get("jain"))
    best = 99
    for p in selected:
        if p == "Jain":
            if is_jain and d in ("veg", "vegan"):
                best = min(best, 0)
        elif p == "Vegan":
            if d == "vegan":
                best = min(best, 0)
        elif p == "Vegetarian":
            if d == "veg" and not is_jain:
                best = min(best, 0)
            elif d == "vegan" and not is_jain:
                best = min(best, 1)
            elif is_jain and d in ("veg", "vegan"):
                best = min(best, 2)
        elif p == "Eggetarian":
            if d == "egg":
                best = min(best, 0)
            elif d == "veg" and not is_jain:
                best = min(best, 1)
            elif d == "vegan" and not is_jain:
                best = min(best, 2)
            elif is_jain and d in ("veg", "vegan"):
                best = min(best, 3)
        elif p == "Non-Vegetarian":
            if d == "nonveg":
                best = min(best, 0)
            elif d in ("veg", "egg") and not is_jain:
                best = min(best, 1)
            elif d == "vegan" and not is_jain:
                best = min(best, 2)
            elif is_jain and d in ("veg", "vegan"):
                best = min(best, 3)
    return best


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
    """Daily targets via Mifflin-St Jeor + activity factor + goal/target_weight + protein g/kg."""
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

    goal = p.get("goal") or "Maintain Health"
    tw = _fnum(p.get("target_weight"), 0.0)
    adj = {"Weight Loss": -400.0, "Weight Gain": 350.0, "Muscle Gain": 250.0, "Build Muscle": 250.0}.get(goal, 0.0)
    if goal == "Weight Loss" and tw and weight - tw >= 5.0:
        adj = -500.0
    elif goal == "Weight Gain" and tw and tw - weight >= 5.0:
        adj = 450.0

    kcal = max(1200.0, tdee + adj)

    # Protein g/kg based on goal and activity level
    act_boost = {"Sedentary": 0.0, "Lightly Active": 0.1, "Moderately Active": 0.2, "Very Active": 0.3, "Athlete": 0.4}.get(p.get("activity"), 0.1)
    base_pkg = {"Muscle Gain": 1.6, "Build Muscle": 1.6, "Weight Loss": 1.4, "Weight Gain": 1.3}.get(goal, 1.0)
    protein = min(kcal * 0.35 / 4.0, weight * (base_pkg + act_boost))

    notes = (p.get("notes") or "").lower()
    diet_list = parse_diets(p.get("diet")) or ["Vegetarian"]
    rem_kcal = max(0.0, kcal - protein * 4.0)
    carb_share_of_rem = 0.56 if (goal == "Weight Loss" or "diab" in notes or "sugar" in notes or "pcos" in notes) else (0.64 if goal == "Weight Gain" else 0.60)
    carbs = rem_kcal * carb_share_of_rem / 4.0
    fats = rem_kcal * (1.0 - carb_share_of_rem) / 9.0

    water = weight * 0.035
    if water < 1.8:
        water = 1.8
    if "kidney" in notes or "constip" in notes or goal == "Better Digestion":
        fiber = max(30.0, kcal / 1000.0 * 15.0)
    else:
        fiber = max(25.0, kcal / 1000.0 * 14.0)
    vitc = {"Male": 90.0, "Female": 75.0}.get(gender, 80.0)
    calcium = 1200.0 if age >= 51 else 1000.0
    iron = 8.0 if (gender == "Male" or (gender == "Female" and age >= 51)) else (18.0 if gender == "Female" else 13.0)
    if "Non-Vegetarian" not in diet_list:
        iron *= 1.15

    return {
        "kcal": kcal,
        "protein": protein,
        "carbs": carbs,
        "fats": fats,
        "fiber": fiber,
        "vitc": vitc,
        "calcium": calcium,
        "iron": iron,
        "water": water,
    }


def totals(items):
    tot = {k: 0.0 for k in NUT}
    names = []
    has_ai_estimate = False
    for it in items:
        q = float(it["qty"])
        if it.get("source") == "ai":
            has_ai_estimate = True
            disp = str(it.get("name") or "Estimated item").strip()
            for k in NUT:
                val = it.get(k)
                if val is not None:
                    tot[k] += float(val) * q
            names.append(f"{disp} (AI)" if q == 1 else "%s (AI) x%g" % (disp, q))
        else:
            f = FOODS_BY_ID[it["id"]]
            disp = str(it.get("custom_name") or "").strip() or f["name"]
            for k in NUT:
                val = f.get(k)
                if val is not None:
                    tot[k] += float(val) * q
            names.append(disp if q == 1 else "%s x%g" % (disp, q))
    return tot, names, has_ai_estimate


def sugar_totals(items):
    """Aggregate total sugar & added sugar with strict null/completeness tracking.
    Never coerces missing values to 0 and never double-counts calories."""
    s_sum = 0.0
    a_sum = 0.0
    s_known = 0
    a_known = 0
    total_items = 0
    for it in (items or []):
        total_items += 1
        q = float(it.get("qty") or 1.0)
        if it.get("source") == "ai":
            sv = it.get("sugar")
            av = it.get("added_sugar")
        else:
            f = FOODS_BY_ID.get(it.get("id")) or {}
            sv = it.get("sugar") if it.get("sugar") is not None else f.get("sugar")
            av = it.get("added_sugar") if it.get("added_sugar") is not None else f.get("added_sugar")
        if sv is not None:
            s_sum += max(0.0, float(sv)) * q
            s_known += 1
        if av is not None:
            a_sum += max(0.0, float(av)) * q
            a_known += 1
    return {
        "sugar": round(s_sum, 2) if s_known > 0 else None,
        "added_sugar": round(a_sum, 2) if a_known > 0 else None,
        "sugar_known": s_known,
        "added_sugar_known": a_known,
        "sugar_known_count": s_known,
        "added_sugar_known_count": a_known,
        "total_items": total_items,
        "item_count": total_items,
        "sugar_complete": (total_items > 0 and s_known == total_items),
        "added_sugar_complete": (total_items > 0 and a_known == total_items),
    }


def _relevant_for_gap(food, primary, pending):
    """Hard relevance threshold per pending primary nutrient; rejects low-density filler foods."""
    val = food.get(primary)
    kcal = food.get("kcal") or 0.0
    if val is None or val <= 0.0 or kcal <= 0.0:
        return False
    p_rem = max(pending.get(primary, 0.0), 1e-6)
    k_rem = pending.get("kcal", 0.0)
    dens = val * 100.0 / kcal  # nutrient per 100 kcal

    if primary == "protein":
        # Must provide substantial density (>= 5.5g/100kcal so fried snacks like Vada Pav/Samosa fail)
        # AND either >= 15% of pending protein per serving OR high protein density (>= 8g/100kcal)
        if dens < 5.5 or val < 3.0:
            return False
        if not (val >= 0.15 * p_rem or dens >= 8.0):
            return False
        # Avoid large calorie bombs when remaining calories/protein are modest
        if k_rem < 300.0 and kcal > max(260.0, k_rem * 1.3):
            return False
        if p_rem <= 10.0 and kcal > max(240.0, k_rem * 1.25):
            return False
        return True

    if primary == "carbs":
        carb_kcal_share = (val * 4.0) / kcal
        return (val >= max(8.0, 0.15 * p_rem) or dens >= 14.0) and carb_kcal_share >= 0.45

    if primary == "fats":
        return (val >= max(3.0, 0.15 * p_rem) or dens >= 5.0) and val >= 3.0

    if primary == "fiber":
        return (val >= max(2.5, 0.15 * p_rem) or dens >= 2.2) and val >= 2.0

    if primary == "kcal":
        return kcal >= min(100.0, 0.15 * k_rem) and kcal <= max(220.0, k_rem * 1.15)

    return val >= 0.15 * p_rem


def _pick_rec_qty(food, primary, pending):
    """Choose practical serving count (0.5..4) to cover pending[primary] without blowing calorie budget."""
    val = food.get(primary) or 0.0
    kcal = food.get("kcal") or 1.0
    p_rem = max(pending.get(primary, 0.0), 0.1)
    k_rem = pending.get("kcal", 0.0)
    if val <= 0:
        return 1.0
    ideal = p_rem / val
    # Round to nearest 0.5 step clamped to [0.5, 4.0]
    best = 1.0
    best_err = 1e9
    for q in (0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0):
        if k_rem >= 80.0 and q * kcal > max(k_rem * 1.2, kcal):
            continue
        cov_diff = abs(p_rem - val * q)
        if cov_diff < best_err:
            best_err = cov_diff
            best = q
    if ideal < 0.75 and val * 0.5 >= p_rem * 0.6:
        best = 0.5
    return best


def _eval_gap_set(items_with_qty, pending, tg, active_gaps, diet_pref=None, group="selected", lang="en", food_img_fn=None):
    """Evaluate combined coverage of a 1+ food set with quantities in {1, 2}."""
    totals_map = {k: sum(((f.get(k) or 0.0) * q) for f, q in items_with_qty) for k in NUT}
    rem = {g: max(0.0, pending[g] - totals_map[g]) for g in active_gaps}
    cov_ratios = [min(1.0, totals_map[g] / max(pending[g], 1e-6)) for g in active_gaps]
    overall_cov = sum(cov_ratios) / len(active_gaps) if active_gaps else 1.0
    is_complete = all(rem[g] <= 0.05 * tg[g] for g in active_gaps)
    excess_kcal = max(0.0, totals_map["kcal"] - pending["kcal"])
    excess_fats = max(0.0, totals_map["fats"] - pending["fats"])
    avg_diet_prio = sum(diet_priority(f, diet_pref) for f, _ in items_with_qty) / len(items_with_qty)

    dto_items = []
    for f, q in items_with_qty:
        cov_dict = {}
        for g in active_gaps:
            p_rem = max(pending[g], 1e-6)
            cov_dict[g] = round(min(100.0, (((f.get(g) or 0.0) * q) / p_rem) * 100.0), 1)
        cui_tag = (f.get("cuisines") or [f.get("state_section") or ""])[0]
        dto_items.append({
            "id": f["id"],
            "name": localized_name(f, lang),
            "name_en": f["name"],
            "unit": f["unit"],
            "qty": q,
            "kcal": round(f["kcal"] * q, 1),
            "protein": round(f["protein"] * q, 1),
            "carbs": round(f["carbs"] * q, 1),
            "fats": round(f["fats"] * q, 1),
            "fiber": round(f["fiber"] * q, 1) if f.get("fiber") is not None else None,
            "price": f["price"],
            "cuisine": cui_tag,
            "state_section": f["state_section"],
            "diet": f.get("diet"),
            "emoji": f["emoji"],
            "img": food_img_fn(f["id"]) if food_img_fn else "",
            "coverage": cov_dict,
        })

    remaining_incomplete = {
        g: round(rem[g], 1)
        for g in active_gaps if rem[g] > 0.05 * tg[g]
    }
    return {
        "type": "single" if len(items_with_qty) == 1 else "set",
        "size": len(items_with_qty),
        "group": group,
        "status": "Complete" if is_complete else "Partial",
        "is_partial": not is_complete,
        "coverage_pct": round(overall_cov * 100.0, 1),
        "total_kcal": round(totals_map["kcal"], 1),
        "total_fats": round(totals_map["fats"], 1),
        "excess_kcal": round(excess_kcal, 1),
        "excess_fats": round(excess_fats, 1),
        "remaining": remaining_incomplete,
        "items": dto_items,
        "_cov": overall_cov,
        "_complete": is_complete,
        "_diet_prio": avg_diet_prio,
    }


def _build_sets_from_pool(pool, pending, tg, active_gaps, kcal_cap, diet_pref, group, used_ids, used_names, t0, time_limit=2.0, lang="en", food_img_fn=None):
    """Build single-food complete matches first, then multi-food sets up to min(N, 4) foods,
    preferring smallest full-coverage set, max 2 servings per food, <= kcal_cap, no duplicates."""
    if not active_gaps or not pool:
        return []

    max_size = min(len(active_gaps), 4)
    dedup_pool = []
    for f in pool:
        kn = f["name"].lower().strip()
        if f["id"] in used_ids or kn in used_names:
            continue
        if f["kcal"] <= 0 or f["kcal"] > kcal_cap:
            continue
        dedup_pool.append(f)

    if not dedup_pool:
        return []

    results = []

    # 1) Single foods covering ALL pending gaps (checking qty=1 then qty=2, within kcal_cap)
    single_cands = []
    for f in dedup_pool:
        if time.monotonic() - t0 >= time_limit:
            break
        for q in (1, 2):
            if f["kcal"] * q > kcal_cap:
                continue
            ev = _eval_gap_set([(f, q)], pending, tg, active_gaps, diet_pref=diet_pref, group=group, lang=lang, food_img_fn=food_img_fn)
            if ev["_complete"]:
                single_cands.append((ev, [(f, q)]))
                break
    single_cands.sort(key=lambda x: (x[0]["_diet_prio"], x[0]["excess_kcal"], x[0]["excess_fats"], x[0]["total_kcal"]))
    for ev, iwq in single_cands:
        f = iwq[0][0]
        kn = f["name"].lower().strip()
        if f["id"] in used_ids or kn in used_names:
            continue
        used_ids.add(f["id"])
        used_names.add(kn)
        ev.pop("_cov", None)
        ev.pop("_complete", None)
        ev.pop("_diet_prio", None)
        results.append(ev)

    if max_size == 1:
        # Partial single-food sets if needed
        part_cands = []
        for f in dedup_pool:
            if time.monotonic() - t0 >= time_limit:
                break
            kn = f["name"].lower().strip()
            if f["id"] in used_ids or kn in used_names:
                continue
            for q in (2, 1):
                if f["kcal"] * q > kcal_cap:
                    continue
                ev = _eval_gap_set([(f, q)], pending, tg, active_gaps, diet_pref=diet_pref, group=group, lang=lang, food_img_fn=food_img_fn)
                if ev["_cov"] > 0.05:
                    part_cands.append((ev, f))
                    break
        part_cands.sort(key=lambda x: (-round(x[0]["_cov"], 4), x[0]["_diet_prio"], x[0]["excess_kcal"], x[0]["excess_fats"]))
        for ev, f in part_cands:
            kn = f["name"].lower().strip()
            if f["id"] in used_ids or kn in used_names:
                continue
            used_ids.add(f["id"])
            used_names.add(kn)
            ev.pop("_cov", None)
            ev.pop("_complete", None)
            ev.pop("_diet_prio", None)
            results.append(ev)
        return results

    # 2) Multi-food sets of size 2 .. min(N, 4), preferring smallest full-coverage set
    # Gather top candidates per gap
    per_gap_k = 10
    gap_cands = {}
    for g in active_gaps:
        p_rem = max(pending[g], 1e-6)
        cands = [f for f in dedup_pool if (f.get(g) or 0.0) > 0]
        cands.sort(key=lambda f: (
            diet_priority(f, diet_pref),
            -min(1.0, ((f.get(g) or 0.0) * 2.0) / p_rem),
            f["kcal"] / max((f.get(g) or 0.0), 1e-6),
        ))
        gap_cands[g] = cands[:per_gap_k]

    all_multi_cands = []
    # Search sizes 2..max_size; prefer smallest full-coverage set
    for sz in range(2, max_size + 1):
        if time.monotonic() - t0 >= time_limit:
            break
        # Pick top sz gaps for this size, plus also try covering all active_gaps
        gap_lists = [gap_cands[g][:6 if sz <= 3 else 4] for g in active_gaps[:sz]]
        if any(not gl for gl in gap_lists):
            continue
        seen_keys = set()
        for prod in itertools.product(*gap_lists):
            if time.monotonic() - t0 >= time_limit:
                break
            ids = [f["id"] for f in prod]
            names = [f["name"].lower().strip() for f in prod]
            if len(set(ids)) < sz or len(set(names)) < sz:
                continue
            if any(fid in used_ids for fid in ids) or any(nm in used_names for nm in names):
                continue
            ckey = tuple(sorted(ids))
            if ckey in seen_keys:
                continue
            seen_keys.add(ckey)

            # Evaluate best qty assignment in {1, 2} within kcal_cap
            best_ev = None
            best_iwq = None
            for qtys in itertools.product((1, 2), repeat=sz):
                tot_k = sum(f["kcal"] * q for f, q in zip(prod, qtys))
                if tot_k > kcal_cap:
                    continue
                iwq = list(zip(prod, qtys))
                ev = _eval_gap_set(iwq, pending, tg, active_gaps, diet_pref=diet_pref, group=group, lang=lang, food_img_fn=food_img_fn)
                rank_key = (0 if ev["_complete"] else 1, -round(ev["_cov"], 4), ev["excess_kcal"], ev["excess_fats"])
                if best_ev is None or rank_key < (0 if best_ev["_complete"] else 1, -round(best_ev["_cov"], 4), best_ev["excess_kcal"], best_ev["excess_fats"]):
                    best_ev = ev
                    best_iwq = iwq
                if ev["_complete"] and sum(qtys) == sz:
                    break
            if best_ev is not None:
                all_multi_cands.append((best_ev, best_iwq))

    # Rank: full coverage first, smallest size when complete, best coverage, diet priority, least excess kcal & fats
    all_multi_cands.sort(key=lambda x: (
        0 if x[0]["_complete"] else 1,
        x[0]["size"] if x[0]["_complete"] else 0,
        -round(x[0]["_cov"], 4),
        x[0]["_diet_prio"],
        x[0]["excess_kcal"],
        x[0]["excess_fats"],
    ))

    for ev, iwq in all_multi_cands:
        if any(f["id"] in used_ids or f["name"].lower().strip() in used_names for f, _ in iwq):
            continue
        for f, _ in iwq:
            used_ids.add(f["id"])
            used_names.add(f["name"].lower().strip())
        ev.pop("_cov", None)
        ev.pop("_complete", None)
        ev.pop("_diet_prio", None)
        results.append(ev)
    return results


def analyze_gap(profile, consumed, cuisine_group=None, budget=None, prefs=None, fav_ids=None, lang="en", food_img_fn=None):
    """Always recompute pending nutrition fresh, find primary/secondary gaps, and score dataset dishes."""
    t0 = time.monotonic()
    tg = targets(profile)
    pending = {k: max(0.0, tg[k] - float(consumed.get(k, 0.0))) for k in NUT}
    pend_pct = {k: (pending[k] / tg[k] if tg.get(k, 0.0) > 0.0 else 0.0) for k in CORE_TRACKED}
    pend_pct_gap = {k: (pending[k] / tg[k] if tg.get(k, 0.0) > 0.0 else 0.0) for k in GAP_NUTRIENTS}

    goal_completed = all(pend_pct[k] <= 0.05 for k in CORE_TRACKED) and all(pend_pct_gap[k] <= 0.05 for k in GAP_NUTRIENTS)
    active_gaps = sorted([k for k in CORE_TRACKED if pend_pct[k] > 0.05], key=lambda k: -pend_pct[k])
    active_gap_nuts = sorted([k for k in GAP_NUTRIENTS if pend_pct_gap[k] > 0.05], key=lambda k: -pend_pct_gap[k])
    primary = active_gaps[0] if active_gaps else max(CORE_TRACKED, key=lambda k: pend_pct[k])
    secondary = active_gaps[1:] if len(active_gaps) > 1 else []

    if goal_completed:
        return {
            "goal_completed": True,
            "targets": tg,
            "consumed": dict(consumed),
            "pending": pending,
            "pend_pct": pend_pct,
            "primary": primary,
            "secondary": secondary,
            "active_gaps": [],
            "foods": [],
            "sets": [],
            "all_sets": [],
            "total_sets": 0,
            "combos": [],
            "note": "Today's goal completed! All core nutrients are within 5% of your daily target.",
        }

    diet = (prefs or {}).get("meal_type") or profile.get("diet")
    max_cook = COOK_TIME.get((prefs or {}).get("cooking_time"), 999)
    if (prefs or {}).get("food_pref") == "Quick & Easy Meals":
        max_cook = min(max_cook, 20)
    lo, hi = BUDGETS.get(budget or "", (None, 101, 250) if budget == "medium" else (None, 0, 10 ** 6))[1:]
    cui_names = _resolve_cuisine_names(cuisine_group)

    # Drop unclassifiable dishes (never guess diet) and strictly enforce diet & allergies
    base_pool = []
    for f in FOODS:
        if f["component"] or f.get("raw"):
            continue
        if f.get("diet") not in ("veg", "vegan", "egg", "nonveg"):
            if f["id"] not in UNCLASSIFIABLE_DISHES:
                UNCLASSIFIABLE_DISHES.append(f["id"])
            continue
        if diet_ok(f, diet) and allergy_ok(f, profile.get("allergies")):
            base_pool.append(f)

    # Calorie cap: reject/exclude sets exceeding remaining kcal by > 10%
    kcal_cap = pending["kcal"] * 1.10 if pending["kcal"] > 0 else 0.0

    # Selected-cuisine pool with cook/price-band fallback
    cui_all = [f for f in base_pool if not cui_names or (set(f["cuisines"]) & cui_names)]
    cui_cook = [f for f in cui_all if f["cook"] <= max_cook]
    cui_budget = [f for f in cui_cook if lo <= f["price"] <= hi]
    if len(cui_budget) >= 5:
        sel_pool = cui_budget
    elif len(cui_cook) >= 5:
        sel_pool = cui_cook
    else:
        sel_pool = cui_all

    used_ids = set()
    used_names = set()
    gap_sets = _build_sets_from_pool(
        sel_pool, pending, tg, active_gap_nuts, kcal_cap, diet, "selected",
        used_ids, used_names, t0, time_limit=2.0, lang=lang, food_img_fn=food_img_fn,
    )

    # If < 10 sets from selected cuisine, append "Other cuisines" sets with per-food cuisine
    if len(gap_sets) < 10 and cui_names and (time.monotonic() - t0 < 2.0):
        other_all = [f for f in base_pool if not (set(f["cuisines"]) & cui_names)]
        other_cook = [f for f in other_all if f["cook"] <= max_cook]
        other_budget = [f for f in other_cook if lo <= f["price"] <= hi]
        other_pool = other_budget if len(other_budget) >= 5 else (other_cook if len(other_cook) >= 5 else other_all)
        other_sets = _build_sets_from_pool(
            other_pool, pending, tg, active_gap_nuts, kcal_cap, diet, "other",
            used_ids, used_names, t0, time_limit=2.0, lang=lang, food_img_fn=food_img_fn,
        )
        gap_sets.extend(other_sets)

    # Strictly follow diet preference, allergies, cooked/edible status, and primary relevance threshold for individual dish cards
    rel_pool = [
        f for f in base_pool
        if _relevant_for_gap(f, primary, pending)
    ]

    note = ""
    cui_matches = [f for f in rel_pool if not cui_names or (set(f["cuisines"]) & cui_names)]
    cui_cook = [f for f in cui_matches if f["cook"] <= max_cook]
    cui_budget = [f for f in cui_cook if lo <= f["price"] <= hi]

    if len(cui_budget) >= 5:
        pool = cui_budget
    elif len(cui_cook) >= 5:
        pool = cui_cook
        note = "Expanded price range to find high-%s matches in your cuisine." % LABEL[primary].lower()
    elif len(cui_matches) >= 5:
        pool = cui_matches
        note = "Showing %s-rich dishes in %s across cooking times." % (LABEL[primary].lower(), cuisine_group or "your cuisine")
    else:
        # Keep cuisine matches ranked ahead, then add top relevant dishes from dataset up to 8
        pool = cui_matches + [f for f in rel_pool if f not in cui_matches]
        if cuisine_group:
            note = "Few high-%s dishes found in %s alone, showing top matches across Indian dishes." % (LABEL[primary].lower(), cuisine_group)

    p_rem = max(pending[primary], 1e-6)
    k_rem = max(pending["kcal"], 50.0)
    c_rem = max(pending["carbs"], 10.0)
    f_rem = max(pending["fats"], 10.0)
    tight_kcal = pending["kcal"] < tg["kcal"] * 0.25 or pending["kcal"] < 300.0
    dens_cap = {"protein": 14.0, "carbs": 22.0, "fats": 10.0, "fiber": 6.0, "kcal": 100.0}.get(primary, 15.0)

    scored = []
    for f in pool:
        val = f[primary]
        kcal = max(f["kcal"], 1.0)
        cov = min(1.0, val / p_rem)
        dens = min(1.0, (val * 100.0 / kcal) / dens_cap) if primary != "kcal" else max(0.0, 1.0 - abs(kcal - min(k_rem, 450.0)) / 450.0)
        sec_scores = [min(1.0, (f.get(s) or 0.0) / max(pending[s], 1e-6)) for s in secondary if pending[s] > 0]
        sec_bonus = (0.18 * sum(sec_scores) / len(sec_scores)) if sec_scores else 0.0

        pen = 0.0
        if f["kcal"] > k_rem:
            pen += 0.50 * min(2.0, (f["kcal"] - k_rem) / max(k_rem, 120.0))
        if primary != "carbs" and f["carbs"] > c_rem:
            pen += 0.20 * min(2.0, (f["carbs"] - c_rem) / max(c_rem, 25.0))
        if primary != "fats" and f["fats"] > f_rem:
            pen += 0.20 * min(2.0, (f["fats"] - f_rem) / max(f_rem, 15.0))

        w_cov, w_dens = (0.35, 0.55) if tight_kcal else (0.50, 0.40)
        cui_bonus = 0.14 if (cui_names and (set(f["cuisines"]) & cui_names)) else 0.0
        score = w_cov * cov + w_dens * dens + sec_bonus + cui_bonus - pen
        scored.append((score, f))

    scored.sort(key=lambda x: (-x[0], -x[1][primary]))

    # Deduplicate identical dish names across regional CSVs
    fav_set = set(fav_ids or ())
    top_foods = []
    seen_names = set()
    for sc, f in scored:
        key = f["name"].lower().strip()
        if key in seen_names:
            continue
        seen_names.add(key)
        rec_qty = _pick_rec_qty(f, primary, pending)
        one_pct = min(100.0, (f[primary] / p_rem) * 100.0)
        rec_pct = min(100.0, ((f[primary] * rec_qty) / p_rem) * 100.0)
        disp_name = localized_name(f, lang)
        dto = {
            "id": f["id"],
            "name": disp_name,
            "name_en": f["name"],
            "kcal": round(f["kcal"], 1),
            "protein": round(f["protein"], 1),
            "carbs": round(f["carbs"], 1),
            "fats": round(f["fats"], 1),
            "fiber": round(f["fiber"], 1) if f.get("fiber") is not None else None,
            "price": f["price"],
            "unit": f["unit"],
            "state_section": f["state_section"],
            "emoji": f["emoji"],
            "img": food_img_fn(f["id"]) if food_img_fn else "",
            "fav": f["id"] in fav_set,
            "score": round(sc, 3),
            "rec_qty": rec_qty,
            "one_serving_pct": round(one_pct, 1),
            "rec_qty_pct": round(rec_pct, 1),
            "primary_unit": UNIT[primary],
            "primary_label": LABEL[primary],
        }
        top_foods.append(dto)
        if len(top_foods) >= 8:
            break

    # 2-3 dish combination builder when top single dish covers < 85% of primary gap
    combos = []
    if top_foods and top_foods[0]["one_serving_pct"] < 85.0 and len(scored) >= 2:
        chosen = []
        used_names = set()
        rem_primary = p_rem
        rem_cal = k_rem
        for _, f in scored:
            kn = f["name"].lower().strip()
            if kn in used_names:
                continue
            if chosen and rem_cal - f["kcal"] < -max(120.0, k_rem * 0.25):
                continue
            chosen.append(f)
            used_names.add(kn)
            rem_primary -= f[primary]
            rem_cal -= f["kcal"]
            if len(chosen) == 3 or rem_primary <= 0.1 * p_rem:
                break
        if len(chosen) >= 2:
            cov_p = sum(x[primary] for x in chosen)
            combos.append({
                "items": [{"id": x["id"], "name": localized_name(x, lang), "unit": x["unit"], "kcal": round(x["kcal"], 1),
                           "protein": round(x["protein"], 1), "qty": 1} for x in chosen],
                "total_kcal": round(sum(x["kcal"] for x in chosen), 1),
                "total_primary": round(cov_p, 1),
                "covers_pct": round(min(100.0, cov_p / p_rem * 100.0), 1),
            })

    return {
        "goal_completed": False,
        "targets": tg,
        "consumed": dict(consumed),
        "pending": pending,
        "pend_pct": pend_pct,
        "primary": primary,
        "secondary": secondary,
        "active_gaps": active_gap_nuts,
        "foods": top_foods,
        "sets": gap_sets[:10],
        "all_sets": gap_sets,
        "total_sets": len(gap_sets),
        "combos": combos,
        "note": note,
    }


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


def _normalize_budget_band(budget):
    """Cumulative budget bands:
    - budget (0-100): ₹100 and below (capped)
    - everyday (101-250 / medium): ₹250 and below (capped)
    - special (251-499 / high): ₹500 and below (capped)
    - premium (500+ / unlimited): No budget limit (uncapped)
    """
    b = (budget or "").strip().lower()
    if b in ("0-100", "budget", "<=100"):
        return "budget", 0, 100, True
    if b in ("101-250", "everyday", "medium", "<=250"):
        return "everyday", 0, 250, True
    if b in ("251-499", "251-500", "special", "high", "<=500"):
        return "special", 0, 500, True
    if b in ("500+", "premium", "unlimited", "none", "all"):
        return "premium", 0, None, False
    return "budget", 0, 100, True


_SNACK_KW = (
    "snack", "chaat", "chivda", "chevdo", "khakhra", "bhujia", "sev", "pakora", "pakoda",
    "bhajiya", "vada", "samosa", "kachori", "dhokla", "khandvi", "muthia", "cutlet",
    "sandwich", "toast", "biscuit", "ladoo", "laddu", "barfi", "chikki", "fruit",
    "salad", "koshimbir", "raita", "sprout", "makhana", "peanut", "chana", "juice",
    "shake", "lassi", "chaas", "taak", "chai", "tea", "coffee", "soup", "momo", "puff",
    "roll", "frankie", "bhel", "puri", "dabeli", "bhutta", "corn", "almond", "cashew",
    "walnut", "raisin", "date", "egg", "boiled", "halwa", "kheer", "milk",
)
_BREAKFAST_KW = (
    "poha", "pohe", "upma", "idli", "dosa", "uttapam", "appam", "puttu", "pesarattu",
    "cheela", "chilla", "dhirde", "thalipeeth", "thepla", "paratha", "bhakri", "roti",
    "oat", "porridge", "dalia", "cornflake", "bread", "toast", "omelette", "bhurji",
    "boiled egg", "half-fry", "dhokla", "handvo", "muthia", "khandvi", "khakhra",
    "sheera", "milk", "chai", "tea", "coffee", "juice", "shake", "fruit", "banana",
    "apple", "mango", "papaya", "guava", "orange", "pomegranate", "sprout", "curd", "dahi",
    "breakfast", "brunch", "bun", "pav", "panki", "ghavne", "amboli",
)
_HEAVY_MAIN_KW = (
    "biryani", "pulao", "khichdi", "thali", "dal", "varan", "amti", "sambar", "rasam",
    "kadhi", "curry", "rassa", "sabzi", "sabji", "bhaji", "shaak", "kura", "pulusu",
    "korma", "rogan", "haleem", "nihari", "masala", "paneer", "chole", "rajma", "rice",
    "bhat", "bhaat", "annam", "roti", "chapati", "phulka", "bhakri", "paratha", "naan",
    "kulcha", "puri", "bhature", "gosht", "mutton", "chicken", "fish", "prawn", "crab",
    "usal", "misal", "pithla", "zunka", "bharit", "bharta", "gatte", "undhiyu", "dhansak",
    "noodle", "fried rice", "manchurian",
)


_EARLY_LIGHT_KW = (
    "fruit", "banana", "apple", "papaya", "guava", "orange", "pomegranate", "almond", "walnut",
    "date", "raisin", "nut", "seed", "milk", "curd", "dahi", "chaas", "taak", "lassi", "tea",
    "chai", "coffee", "juice", "coconut", "sprout", "oat", "porridge", "dalia", "egg", "boiled",
    "makhana", "peanut", "chana", "toast", "khakhra", "poha", "upma", "idli", "salad", "koshimbir",
)

_PACKAGED_KW = (
    "biscuit", "cookie", "chips", "wafer", "noodle", "maggi", "pasta", "khakhra", "namkeen",
    "bhujia", "chivda", "chevdo", "sev", "farsan", "gathiya", "fafda", "chakli", "murukku",
    "shakarpara", "mathri", "chikki", "bar", "cornflake", "muesli", "bread", "bun", "rusk",
    "toast", "cake", "pastry", "puff", "chocolate", "candy", "soda", "cola", "soft drink",
    "packaged", "tetrapak", "roasted chana", "roasted peanut", "makhana", "peanut butter",
    "cheese", "paneer", "buttermilk", "lassi", "curd", "yogurt", "milk", "soya chunk",
    "oats", "dalia", "granola", "papad", "pickle", "jam", "ketchup", "sauce", "bun maska",
    "khari", "nankhatai", "shankarpali",
)

_HEAVY_PREP_KW = (
    "vada", "wada", "samosa", "kachori", "pakora", "pakoda", "bhajiya", "bhajji", "bonda",
    "bhature", "puri", "poori", "paratha", "parotta", "kulcha", "naan", "biryani", "pulao",
    "pav bhaji", "misal", "dabeli", "frankie", "roll", "momos", "manchurian", "fried",
    "korma", "butter", "makhani", "malai", "tikka masala", "haleem", "nihari", "rogan",
    "halwa", "sheera", "jalebi", "gulab jamun", "rasmalai", "barfi", "ladoo", "laddu",
    "kheer", "payasam", "shrikhand", "basundi", "puran poli", "modak", "pizza", "burger",
    "fries", "cutlet", "patties", "chole", "rajma", "dal makhani", "dal baati", "undhiyu",
    "aluchi vadi", "kothimbir vadi", "sabudana vada", "medu vada", "batata vada",
)

_HIGH_SUGAR_SODIUM_KW = (
    "jalebi", "gulab jamun", "rasgulla", "rasmalai", "barfi", "ladoo", "laddu", "halwa",
    "kheer", "payasam", "shrikhand", "basundi", "cake", "pastry", "chocolate", "candy",
    "soda", "cola", "soft drink", "ice cream", "pickle", "achaar", "papad", "chips",
    "instant noodle", "maggi", "bhujia", "sev",
)

REC_CATEGORY_ORDER = [
    ("fully_healthy", "Fully Healthy"),
    ("healthy_heavy", "Healthy + Heavy Food"),
    ("healthy_packaged", "Healthy + Packaged Food"),
    ("packaged_combo", "Packaged Food Combo"),
]


def classify_food_tier(food):
    """Classify a dish using nutritional composition, preparation, processing and ingredients.

    Returns dict with:
      - tier: 'healthy' | 'heavy' | 'packaged'
      - suitable_as_healthy: bool
      - suitable_as_packaged: bool
      - health_score: float (higher = more nutrient-dense & balanced)
      - high_concern: bool (excessive fat / calorie density / sugar / sodium cues)
    """
    name = (food.get("name") or "").lower()
    cat = (food.get("sub_region") or "").lower()
    sec = (food.get("state_section") or "").lower()
    txt = f"{name} {cat} {sec}"

    kcal = float(food.get("kcal") or 0.0)
    pro = float(food.get("protein") or 0.0)
    carbs = float(food.get("carbs") or 0.0)
    fats = float(food.get("fats") or 0.0)
    fib = float(food.get("fiber") or 0.0)
    vitc = float(food.get("vitc") or 0.0)
    calc = float(food.get("calcium") or 0.0)
    iron = float(food.get("iron") or 0.0)

    # Nutrient density per 100 kcal
    scale = 100.0 / max(kcal, 1.0)
    pro_d = pro * scale
    fib_d = fib * scale
    fat_kcal_ratio = (fats * 9.0) / max(kcal, 1.0)
    micro_bonus = (1.0 if vitc >= 8 else 0.0) + (1.0 if calc >= 60 else 0.0) + (1.0 if iron >= 1.5 else 0.0)

    is_packaged_cue = any(k in txt for k in _PACKAGED_KW)
    is_heavy_cue = any(k in txt for k in _HEAVY_PREP_KW)
    is_concern_cue = any(k in txt for k in _HIGH_SUGAR_SODIUM_KW)

    # Composition-based heavy / excessive fat check
    high_fat = fats >= 16.0 or fat_kcal_ratio >= 0.45
    very_heavy = kcal >= 380.0 and (high_fat or fib_d < 0.8)
    high_concern = bool(is_concern_cue or fats >= 24.0 or (fat_kcal_ratio >= 0.55 and pro_d < 3.0))

    # Nutrient-dense score (rewards protein, fiber, micronutrients; penalises high fat, empty calories & confirmed high added sugar)
    added_sug = food.get("added_sugar")
    # Gently penalize only confirmed high added sugar (>10g/serving); never penalize natural fruit sugar or reward missing (None) values
    added_sugar_penalty = min(3.0, (float(added_sug) - 10.0) * 0.25) if (added_sug is not None and float(added_sug) > 10.0) else 0.0
    health_score = (
        pro_d * 1.6
        + fib_d * 2.2
        + micro_bonus * 2.5
        - max(0.0, fat_kcal_ratio - 0.30) * 18.0
        - (4.0 if is_concern_cue else 0.0)
        - (2.0 if is_heavy_cue else 0.0)
        - added_sugar_penalty
    )

    # Packaged items can still be nutritionally suitable (e.g. roasted chana, khakhra, makhana, curd, buttermilk, oats)
    suitable_as_packaged = is_packaged_cue and (not (is_concern_cue and pro_d < 2.5 and fib_d < 1.0)) and fats <= 20.0
    # Do not label a food 'healthy' without checking composition
    suitable_as_healthy = (
        (not is_heavy_cue)
        and (not is_concern_cue)
        and (not very_heavy)
        and fat_kcal_ratio < 0.42
        and (pro_d >= 2.5 or fib_d >= 1.2 or micro_bonus >= 1.0 or kcal <= 180.0)
    )

    if is_packaged_cue and not suitable_as_healthy:
        tier = "packaged"
    elif is_packaged_cue and any(k in txt for k in ("khakhra", "makhana", "chivda", "roasted", "biscuit", "bread", "toast", "oats", "cornflake", "muesli", "chikki", "buttermilk", "lassi", "curd", "milk", "soya", "cheese")):
        tier = "packaged"
    elif is_heavy_cue or very_heavy or high_fat:
        tier = "heavy"
    elif suitable_as_healthy:
        tier = "healthy"
    else:
        tier = "heavy" if kcal >= 260.0 or fat_kcal_ratio >= 0.38 else "healthy"

    return {
        "tier": tier,
        "suitable_as_healthy": suitable_as_healthy,
        "suitable_as_packaged": suitable_as_packaged,
        "health_score": round(health_score, 2),
        "high_concern": high_concern,
    }


def meal_time_ok(food, meal_time):
    """Filter dishes appropriately by selected meal time. 'o' / empty is unrestricted."""
    mt = (meal_time or "o").strip().lower()
    if mt in ("o", "other", ""):
        return True
    txt = f"{food.get('name', '')} {food.get('sub_region', '')} {food.get('state_section', '')}".lower()
    if mt in ("em", "early_morning", "early morning meal"):
        return any(k in txt for k in _EARLY_LIGHT_KW) or (float(food.get("kcal") or 0) <= 220.0)
    if mt in ("b", "br", "breakfast", "brunch"):
        return any(k in txt for k in _BREAKFAST_KW)
    if mt in ("ms", "mid_morning", "mid-morning snack", "bs", "bedtime", "bedtime snack"):
        return any(k in txt for k in _EARLY_LIGHT_KW) or any(k in txt for k in _SNACK_KW)
    if mt in ("s", "n", "snack", "evening snack", "evening snack (high tea)", "late night", "late night meal"):
        return any(k in txt for k in _SNACK_KW)
    if mt in ("l", "d", "lunch", "dinner"):
        return any(k in txt for k in _HEAVY_MAIN_KW)
    return True


def build_gap_combos(profile, consumed, cuisine_group=None, budget="budget", page=1, per_page=10,
                     prefs=None, lang="en", time_limit=2.0, meal_time="o", price_region=None,
                     target_override=None):
    """Build Nutrition Combos for GET /api/gap/combos with:
    - Meal-specific target_override (when provided, uses ONLY that meal's targets & consumed)
    - Strict cumulative budget caps
    - Meal-time, diet, and allergy enforcement
    - Repeating 4-category sequence:
        1. Fully Healthy
        2. Healthy + Heavy Food
        3. Healthy + Packaged Food
        4. Packaged Food Combo
      Safely skipping unavailable or unsuitable categories instead of forcing bad combinations.
    """
    import gap_pricing

    t0 = time.monotonic()
    prices_avail = gap_pricing.is_available()
    join_stats = gap_pricing.compute_join_stats(FOODS) if prices_avail else {"matched": 0, "unmatched": len(FOODS), "unmatched_examples": []}

    tg = target_override if target_override is not None else targets(profile)
    # Missing/invalid targets check
    if not tg or tg.get("kcal", 0) <= 0:
        return {
            "goal_completed": False,
            "missing_targets": True,
            "error": "Nutrition targets are missing. Please complete your profile or meal routine.",
            "combos": [],
            "total_combos": 0,
            "page": page,
            "per_page": per_page,
            "has_more": False,
            "prices_available": prices_avail,
            "join_stats": join_stats,
        }

    pending = {k: max(0.0, float(tg.get(k, 0.0)) - float(consumed.get(k, 0.0))) for k in NUT}
    pend_pct = {k: (pending[k] / tg[k] if tg.get(k, 0.0) > 0.0 else 0.0) for k in CORE_TRACKED}
    pend_pct_gap = {k: (pending[k] / tg[k] if tg.get(k, 0.0) > 0.0 else 0.0) for k in GAP_NUTRIENTS}

    empty_log = all(float(consumed.get(k, 0.0)) == 0.0 for k in CORE_TRACKED)
    goal_completed = (not empty_log) and all(pend_pct[k] <= 0.05 for k in CORE_TRACKED) and all(pend_pct_gap[k] <= 0.05 for k in GAP_NUTRIENTS)
    active_core = sorted([k for k in CORE_TRACKED if pend_pct[k] > 0.05], key=lambda k: -pend_pct[k])
    active_gaps = sorted([k for k in GAP_NUTRIENTS if pend_pct_gap[k] > 0.05], key=lambda k: -pend_pct_gap[k])
    priority = active_core[0] if active_core else max(CORE_TRACKED, key=lambda k: pend_pct[k])

    budget_key, b_lo, b_hi, b_capped = _normalize_budget_band(budget)
    eff_region = (price_region or cuisine_group or "").strip() or None

    if goal_completed or not active_gaps:
        return {
            "goal_completed": True,
            "empty_log": empty_log,
            "priority": priority,
            "priority_label": LABEL[priority],
            "remaining": {k: round(pending[k], 1) for k in NUT},
            "targets": {k: round(float(tg.get(k, 0.0)), 1) for k in NUT},
            "consumed": {k: round(float(consumed.get(k, 0.0)), 1) for k in NUT},
            "prices_available": prices_avail,
            "price_region": eff_region,
            "meal_time": meal_time,
            "budget_key": budget_key,
            "budget_capped": b_capped,
            "budget_max": b_hi,
            "budget_fallback": False,
            "cuisine_relaxed": False,
            "note": "",
            "total_combos": 0,
            "page": page,
            "per_page": per_page,
            "has_more": False,
            "combos": [],
            "join_stats": join_stats,
            "unclassifiable_dishes": list(UNCLASSIFIABLE_DISHES),
        }

    diet = (prefs or {}).get("meal_type") or profile.get("diet")
    cui_names = _resolve_cuisine_names(cuisine_group)
    kcal_cap = pending["kcal"] * 1.15 if pending["kcal"] > 0 else 10 ** 6
    fat_cap = max(pending["fats"] * 1.35, 18.0) if pending["fats"] > 0 else 25.0

    base_pool = []
    unmapped_excluded = 0
    for f in FOODS:
        if f.get("component") or f.get("raw"):
            continue
        if f.get("diet") not in ("veg", "vegan", "egg", "nonveg"):
            if f["id"] not in UNCLASSIFIABLE_DISHES:
                UNCLASSIFIABLE_DISHES.append(f["id"])
            continue
        if not (diet_ok(f, diet) and allergy_ok(f, profile.get("allergies"))):
            continue
        if not meal_time_ok(f, meal_time):
            continue
        kcal_val = f.get("kcal")
        if kcal_val is None or kcal_val <= 0 or kcal_val > kcal_cap:
            continue
        if (f.get("fats") or 0.0) > fat_cap * 1.2:
            continue
        pr = gap_pricing.get_food_price(f, cuisine_group=cuisine_group, price_region=eff_region, qty=1.0) if prices_avail else None
        if prices_avail and b_capped:
            if pr is None:
                unmapped_excluded += 1
                continue
            if pr["price"] > b_hi:
                continue
        cls = classify_food_tier(f)
        if cls["high_concern"]:
            continue
        base_pool.append((f, pr, cls))

    def _eval_combo(items_with_qty, group_tag, cat_key, cat_label):
        totals = {k: 0.0 for k in NUT}
        has_missing = {k: False for k in NUT}
        foods_dto = []
        total_price = 0 if prices_avail else None
        any_unpriced = False
        for f, q in items_with_qty:
            pr = gap_pricing.get_food_price(f, cuisine_group=cuisine_group, price_region=eff_region, qty=q) if prices_avail else None
            if prices_avail:
                if pr is not None:
                    total_price += pr["price"]
                else:
                    any_unpriced = True
            covers = []
            for k in NUT:
                raw_v = f.get(k)
                if raw_v is None:
                    has_missing[k] = True
                else:
                    amt = raw_v * q
                    totals[k] += amt
                    if k in GAP_NUTRIENTS and pending.get(k, 0.0) > 0 and (amt / pending[k]) >= 0.15:
                        covers.append((k, amt / pending[k]))
            covers.sort(key=lambda x: -x[1])
            bn = {k: (round(f[k], 1) if f.get(k) is not None else None) for k in CORE_TRACKED}
            bn["sugar"] = round(f["sugar"], 1) if f.get("sugar") is not None else None
            bn["added_sugar"] = round(f["added_sugar"], 1) if f.get("added_sugar") is not None else None
            nut_dto = {k: (round(f[k] * q, 1) if f.get(k) is not None else None) for k in NUT}
            nut_dto["sugar"] = round(f["sugar"] * q, 1) if f.get("sugar") is not None else None
            nut_dto["added_sugar"] = round(f["added_sugar"] * q, 1) if f.get("added_sugar") is not None else None
            base_pr = gap_pricing.get_food_price(f, cuisine_group=cuisine_group, price_region=eff_region, qty=1.0) if prices_avail else None
            foods_dto.append({
                "id": f["id"],
                "name": localized_name(f, lang),
                "name_en": f["name"],
                "portion": f["unit"],
                "qty": q,
                "cuisine": f["cuisines"][0] if f.get("cuisines") else f.get("state_section", ""),
                "price": pr["price"] if pr else None,
                "low": pr["low"] if pr else None,
                "high": pr["high"] if pr else None,
                "range": pr["range"] if pr else "",
                "confidence": pr["confidence"] if pr else "",
                "is_estimated": pr["is_estimated"] if pr else False,
                "nutrition": nut_dto,
                "base_nutrition": bn,
                "base_price": base_pr["price"] if base_pr else None,
                "covers": [LABEL[k] if k != "carbs" else "Carbs" for k, _ in covers[:3]],
            })

        cov_vals = []
        incomplete_cov = False
        for k in active_gaps:
            if pending[k] <= 0:
                continue
            if has_missing[k]:
                incomplete_cov = True
            else:
                cov_vals.append(min(1.0, totals[k] / pending[k]))
        coverage_pct = round((sum(cov_vals) / len(cov_vals)) * 100.0, 1) if cov_vals else 0.0

        key_nutrients = []
        for k in active_gaps:
            if pending[k] > 0 and not has_missing[k] and (totals[k] / pending[k]) >= 0.15:
                key_nutrients.append((totals[k] / pending[k], LABEL[k] if k != "carbs" else "Carbs"))
        key_nutrients.sort(key=lambda x: -x[0])
        key_nut_labels = [lbl for _, lbl in key_nutrients[:4]]

        remainder = {
            k: round(max(0.0, pending[k] - totals[k]), 1)
            for k in active_gaps
            if (not has_missing[k]) and pending[k] - totals[k] > 0.05
        }
        excess_kcal = round(max(0.0, totals["kcal"] - pending["kcal"]), 1)
        excess_fats = round(max(0.0, totals["fats"] - pending["fats"]), 1)
        if prices_avail and not any_unpriced and total_price is not None:
            if (not b_capped) or total_price <= b_hi:
                budget_status = "within"
                above_by = 0
            else:
                budget_status = "above"
                above_by = round(total_price - b_hi)
        else:
            budget_status = "none"
            above_by = 0

        sug_tot = sugar_totals([
            {"source": "db", "id": f["id"], "qty": q, "sugar": f.get("sugar"), "added_sugar": f.get("added_sugar")}
            for f, q in items_with_qty
        ])
        return {
            "foods": foods_dto,
            "size": len(foods_dto),
            "group": group_tag,
            "category": cat_key,
            "category_label": cat_label,
            "coverage_pct": coverage_pct,
            "incomplete_coverage": incomplete_cov,
            "key_nutrients": key_nut_labels,
            "total_kcal": round(totals["kcal"], 1),
            "total_fats": round(totals["fats"], 1),
            "total_sugar": sug_tot["sugar"],
            "total_added_sugar": sug_tot["added_sugar"],
            "sugar_complete": sug_tot["sugar_complete"],
            "added_sugar_complete": sug_tot["added_sugar_complete"],
            "total_price": None if any_unpriced else total_price,
            "budget_status": budget_status,
            "above_by": above_by,
            "excess_kcal": excess_kcal,
            "excess_fats": excess_fats,
            "partial": bool(remainder) or incomplete_cov,
            "remainder": remainder,
            "_diet_prio": max(diet_priority(f, diet) for f, _ in items_with_qty),
        }

    def _rank_items(pool_triples):
        return sorted(
            pool_triples,
            key=lambda x: (
                diet_priority(x[0], diet),
                -sum(min(1.0, (x[0].get(g) or 0.0) / max(pending[g], 1e-6)) for g in active_gaps),
                -x[2]["health_score"],
                x[0]["kcal"],
            ),
        )

    def _build_pair_combos(primary_pool, partner_pool, group_tag, cat_key, cat_label, used_ids, limit_n=8):
        """Build 2-3 item combos pairing a dish from primary_pool with 1+ dish(es) from partner_pool."""
        out = []
        p_ranked = _rank_items(primary_pool)[:60]
        q_ranked = _rank_items(partner_pool)[:60]
        if not p_ranked or not q_ranked:
            return out
        for pf, ppr, _ in p_ranked:
            if len(out) >= limit_n or time.monotonic() - t0 >= time_limit:
                break
            if pf["id"] in used_ids:
                continue
            p_price = ppr["price"] if (prices_avail and ppr is not None) else 0
            best_partner = None
            best_score = -1.0
            for qf, qpr, qcls in q_ranked:
                if qf["id"] == pf["id"] or qf["id"] in used_ids:
                    continue
                if pf["kcal"] + qf["kcal"] > kcal_cap:
                    continue
                if (pf.get("fats") or 0) + (qf.get("fats") or 0) > fat_cap * 1.25:
                    continue
                if prices_avail and b_capped:
                    if qpr is None or p_price + qpr["price"] > b_hi:
                        continue
                gain = sum(
                    min(1.0, ((pf.get(g) or 0.0) + (qf.get(g) or 0.0)) / max(pending[g], 1e-6))
                    for g in active_gaps
                ) + qcls["health_score"] * 0.02
                if gain > best_score:
                    best_score = gain
                    best_partner = (qf, qpr)
            if best_partner is None:
                continue
            chosen = [(pf, 1.0), (best_partner[0], 1.0)]
            ev = _eval_combo(chosen, group_tag, cat_key, cat_label)
            ev.pop("_diet_prio", None)
            if prices_avail and b_capped and (ev["total_price"] is None or ev["total_price"] > b_hi):
                continue
            used_ids.add(pf["id"])
            used_ids.add(best_partner[0]["id"])
            out.append(ev)
        out.sort(key=lambda c: (-c["coverage_pct"], c["excess_kcal"], c["excess_fats"], c["total_price"] or 0))
        return out

    def _build_homogeneous_combos(sub_pool, group_tag, cat_key, cat_label, used_ids, limit_n=10):
        """Build 1..3 item combos strictly from sub_pool."""
        out = []
        ranked = _rank_items(sub_pool)
        if not ranked:
            return out
        max_sz = min(len(active_gaps), 3)
        # First try greedy multi-dish combos (or single if max_sz == 1)
        for seed_f, seed_pr, _ in ranked[:60]:
            if len(out) >= limit_n or time.monotonic() - t0 >= time_limit:
                break
            if seed_f["id"] in used_ids:
                continue
            chosen = [(seed_f, 1.0)]
            chosen_ids = {seed_f["id"]}
            cur_kcal = seed_f["kcal"]
            cur_price = (seed_pr["price"] if (prices_avail and seed_pr is not None) else 0)
            cur_tot = {k: (seed_f.get(k) or 0.0) for k in GAP_NUTRIENTS}
            while len(chosen) < max_sz:
                if time.monotonic() - t0 >= time_limit:
                    break
                best_cand = None
                best_cand_pr = None
                best_gain = 0.05
                for cand_f, cand_pr, _ in ranked[:80]:
                    if cand_f["id"] in used_ids or cand_f["id"] in chosen_ids:
                        continue
                    if cur_kcal + cand_f["kcal"] > kcal_cap:
                        continue
                    if prices_avail and b_capped:
                        if cand_pr is None or cur_price + cand_pr["price"] > b_hi:
                            continue
                    gain = 0.0
                    for g in active_gaps:
                        if pending[g] <= 0 or cur_tot[g] >= pending[g]:
                            continue
                        gain += min(1.0, (cand_f.get(g) or 0.0) / (pending[g] - cur_tot[g]))
                    if gain > best_gain:
                        best_gain = gain
                        best_cand = cand_f
                        best_cand_pr = cand_pr
                if best_cand is None:
                    break
                chosen.append((best_cand, 1.0))
                chosen_ids.add(best_cand["id"])
                cur_kcal += best_cand["kcal"]
                if prices_avail and best_cand_pr is not None:
                    cur_price += best_cand_pr["price"]
                for k in GAP_NUTRIENTS:
                    cur_tot[k] += (best_cand.get(k) or 0.0)
                if all(cur_tot[g] >= pending[g] * 0.95 for g in active_gaps):
                    break
            ev = _eval_combo(chosen, group_tag, cat_key, cat_label)
            ev.pop("_diet_prio", None)
            if prices_avail and b_capped and (ev["total_price"] is None or ev["total_price"] > b_hi):
                continue
            for f, _ in chosen:
                used_ids.add(f["id"])
            out.append(ev)
        out.sort(key=lambda c: (-c["coverage_pct"], c["excess_kcal"], c["excess_fats"], c["total_price"] or 0))
        return out

    def _mine_sequenced_pool(pool_triples, group_tag, used_ids, target_count=20):
        healthy_pool = [x for x in pool_triples if x[2]["suitable_as_healthy"] and x[2]["tier"] == "healthy"]
        heavy_pool = [x for x in pool_triples if x[2]["tier"] == "heavy"]
        packaged_pool = [x for x in pool_triples if x[2]["suitable_as_packaged"]]

        per_cat = max(4, (target_count // 4) + 2)
        buckets = {
            "fully_healthy": _build_homogeneous_combos(
                healthy_pool, group_tag, "fully_healthy", "Fully Healthy", used_ids, limit_n=per_cat + 2
            ),
            "healthy_heavy": _build_pair_combos(
                healthy_pool, heavy_pool, group_tag, "healthy_heavy", "Healthy + Heavy Food", used_ids, limit_n=per_cat
            ),
            "healthy_packaged": _build_pair_combos(
                healthy_pool, packaged_pool, group_tag, "healthy_packaged", "Healthy + Packaged Food", used_ids, limit_n=per_cat
            ),
            "packaged_combo": _build_homogeneous_combos(
                packaged_pool, group_tag, "packaged_combo", "Packaged Food Combo", used_ids, limit_n=per_cat
            ),
        }

        # Interleave strictly in repeating 1 -> 2 -> 3 -> 4 sequence, safely skipping empty categories
        sequenced = []
        idxs = {k: 0 for k, _ in REC_CATEGORY_ORDER}
        while len(sequenced) < target_count:
            added_any = False
            for cat_key, _ in REC_CATEGORY_ORDER:
                b = buckets[cat_key]
                if idxs[cat_key] < len(b):
                    sequenced.append(b[idxs[cat_key]])
                    idxs[cat_key] += 1
                    added_any = True
                    if len(sequenced) >= target_count:
                        break
            if not added_any:
                break
        return sequenced

    sel_pool = [x for x in base_pool if not cui_names or (set(x[0].get("cuisines") or []) & cui_names)]
    oth_pool = [x for x in base_pool if cui_names and not (set(x[0].get("cuisines") or []) & cui_names)]

    cuisine_relaxed = False
    note = ""
    used = set()
    want_n = max(20, page * per_page)
    all_combos = _mine_sequenced_pool(sel_pool, "selected", used, target_count=want_n)
    if not all_combos and cui_names and oth_pool:
        cuisine_relaxed = True
        note = f"No eligible dishes found in {cuisine_group} for your current filters. Showing matching options from other cuisines."
        all_combos.extend(_mine_sequenced_pool(oth_pool, "other", used, target_count=want_n))
    elif len(all_combos) < max(8, page * per_page) and oth_pool and (time.monotonic() - t0 < time_limit):
        all_combos.extend(_mine_sequenced_pool(oth_pool, "other", used, target_count=16))

    # Strict cap guarantee: NEVER return over-cap combos under a capped budget band
    if prices_avail and b_capped:
        ordered = [c for c in all_combos if c["total_price"] is not None and c["total_price"] <= b_hi]
    else:
        ordered = all_combos

    start = max(0, (page - 1) * per_page)
    page_combos = ordered[start:start + per_page]
    for idx, c in enumerate(page_combos, start + 1):
        c["combo_num"] = idx

    return {
        "goal_completed": False,
        "empty_log": empty_log,
        "missing_targets": False,
        "priority": priority,
        "priority_label": LABEL[priority],
        "remaining": {k: round(pending[k], 1) for k in NUT},
        "targets": {k: round(float(tg.get(k, 0.0)), 1) for k in NUT},
        "consumed": {k: round(float(consumed.get(k, 0.0)), 1) for k in NUT},
        "prices_available": prices_avail,
        "price_region": eff_region,
        "meal_time": meal_time,
        "budget_key": budget_key,
        "budget_capped": b_capped,
        "budget_max": b_hi,
        "budget_fallback": False,
        "cuisine_relaxed": cuisine_relaxed,
        "unmapped_excluded": unmapped_excluded,
        "note": note,
        "total_combos": len(ordered),
        "page": page,
        "per_page": per_page,
        "has_more": (start + per_page) < len(ordered),
        "combos": page_combos,
        "join_stats": join_stats,
        "unclassifiable_dishes": list(UNCLASSIFIABLE_DISHES),
    }
