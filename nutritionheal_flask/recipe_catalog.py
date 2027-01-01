"""Dataset-based Recipe Catalog loader, dish matcher, ingredient scaler, and packaged-food filter.

Loads data/NutritionHeal_Recipe_Catalog_V2_Review.json separately from nutritional and pricing datasets.
Strictly follows the catalog's integration policies:
  - Production mode exposes ONLY entries with publish_ready == True and non-empty ingredients & steps.
  - Localhost development/review mode allows previewing populated reference-checked and editorial draft
    recipes, clearly marked as requiring review.
  - Pending/null entries are NEVER fabricated or rendered as completed recipes ("Recipe coming soon.").
  - Commercial packaged / ready-to-eat items are excluded from recipes while remaining available in
    Nutrition Analysis and meal logging.
  - Ingredient scaling uses explicit requested_servings / base_servings (never catalog serving_grams).
"""

from __future__ import annotations

import json
import os
import re

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
RECIPE_CATALOG_PATH = os.path.join(DATA_DIR, "NutritionHeal_Recipe_Catalog_V2_Review.json")

_SLUG_RE = re.compile(r"[^a-z0-9]+")

# Commercial packaged / ready-to-eat heuristics (only used when catalog has no explicit cookable recipe;
# never overrides genuinely homemade dishes).
_HOMEMADE_SAFE_RE = re.compile(
    r"\b(homemade|home\s*style|bhakri|roti|chapati|phulka|paratha|thepla|poha|upma|idli|dosa|"
    r"uttapam|dal|varan|amti|sambar|rasam|bhaji|sabji|sabzi|curry|masala|pulao|biryani|khichdi|"
    r"omelette|bhurji|chutney|raita|salad|soup|kheer|halwa|sheera|laddu|ladoo|modak|puran|misal|"
    r"usal|pithla|zunka|thalipeeth|dhokla|khandvi|handvo|kadhi|undhiyu|rajma|chole|paneer)\b",
    re.I,
)
_PACKAGED_COMMERCIAL_RE = re.compile(
    r"\b(chips|wafer|wafers|biscuit|biscuits|cookie|cookies|chocolate|cola|soft\s*drink|"
    r"bottled\s*soda|energy\s*drink|packaged|namkeen\s*pack|instant\s*noodles|kurkure|lay'?s|oreo|"
    r"parle|britannia|cadbury|kitkat|dairy\s*milk|snickers|coca[\s-]*cola|pepsi|sprite|"
    r"fanta|thums\s*up|maaza|frooti|real\s*juice|tropicana|tetra\s*pack|ready[\s-]*to[\s-]*eat)\b|"
    r"\b\d+\s*g\s*pack\b",
    re.I,
)

_CACHE = {
    "mtime": None,
    "path": None,
    "loaded": False,
    "coverage": {},
    "integration": {},
    "entries": [],
    "by_dish_key": {},
    "by_state_mid": {},
    "by_mid": {},
    "by_recipe_id": {},
}


def _slug(text):
    return _SLUG_RE.sub("_", str(text or "").strip().lower()).strip("_")


def _norm_state(state):
    s = _slug(state)
    aliases = {
        "maharashtra": "maharashtra",
        "gujarat": "gujarat",
        "punjab": "punjab",
        "goa": "goa",
        "kashmir": "jammu_kashmir",
        "jammu_kashmir": "jammu_kashmir",
        "jammu_and_kashmir": "jammu_kashmir",
        "hyderabad_telangana": "telangana",
        "telangana_hyderabad": "telangana",
        "telangana": "telangana",
        "south_india": "south_india",
        "indian_street_food": "pan_india_street_food",
        "pan_india_street_food": "pan_india_street_food",
        "chinese_indo_chinese": "pan_india_indian_chinese",
        "pan_india_indian_chinese": "pan_india_indian_chinese",
        "pan_india_snacks": "pan_india_snacks",
    }
    return aliases.get(s, s)


def load_catalog(path=None):
    """Load and index NutritionHeal_Recipe_Catalog_V2_Review.json with mtime caching."""
    p = path or RECIPE_CATALOG_PATH
    if not os.path.isfile(p):
        return _CACHE
    mtime = os.path.getmtime(p)
    if _CACHE["loaded"] and _CACHE["path"] == p and _CACHE["mtime"] == mtime:
        return _CACHE

    with open(p, encoding="utf-8") as fh:
        raw = json.load(fh)

    entries = raw.get("entries") or []
    by_dish_key = {}
    by_state_mid = {}
    by_mid = {}
    by_recipe_id = {}

    # Priority order when multiple entries share the same middle dish_key segment:
    # 1. publish_ready approved recipe
    # 2. reference_checked_recipe
    # 3. draft_recipe_review_required
    # 4. excluded_packaged_or_ready_to_eat
    # 5. pending_source_verification
    def _rank(entry):
        rec = entry.get("recipe")
        st = entry.get("status") or ""
        if isinstance(rec, dict) and rec.get("publish_ready") is True and rec.get("ingredients") and rec.get("steps"):
            return 5
        if st == "reference_checked_recipe" and isinstance(rec, dict) and rec.get("ingredients") and rec.get("steps"):
            return 4
        if st == "draft_recipe_review_required" and isinstance(rec, dict) and rec.get("ingredients") and rec.get("steps"):
            return 3
        if st == "excluded_packaged_or_ready_to_eat":
            return 2
        return 1

    for e in entries:
        dk = (e.get("dish_key") or "").strip().lower()
        if not dk:
            continue
        by_dish_key[dk] = e
        parts = dk.split("|")
        mid = parts[1] if len(parts) >= 2 else _slug(e.get("dish_name"))
        st_norm = _norm_state(parts[0] if parts else e.get("home_state"))

        if mid:
            sm_key = (st_norm, mid)
            if sm_key not in by_state_mid or _rank(e) > _rank(by_state_mid[sm_key]):
                by_state_mid[sm_key] = e
            if mid not in by_mid or _rank(e) > _rank(by_mid[mid]):
                by_mid[mid] = e

        rec = e.get("recipe")
        if isinstance(rec, dict) and rec.get("recipe_id"):
            by_recipe_id.setdefault(rec["recipe_id"], rec)

    _CACHE.update({
        "mtime": mtime,
        "path": p,
        "loaded": True,
        "coverage": raw.get("coverage") or {},
        "integration": raw.get("integration") or {},
        "entries": entries,
        "by_dish_key": by_dish_key,
        "by_state_mid": by_state_mid,
        "by_mid": by_mid,
        "by_recipe_id": by_recipe_id,
    })
    return _CACHE


def is_review_mode(host="", env_override=None):
    """Allow localhost development/review preview of draft & reference-checked recipes; strict in production."""
    if env_override is not None:
        return bool(env_override)
    env_flag = (os.environ.get("RECIPE_REVIEW_MODE") or "").strip().lower()
    if env_flag in ("1", "true", "yes"):
        return True
    if env_flag in ("0", "false", "no"):
        return False
    # Never auto-enable review mode on Render production
    if os.environ.get("RENDER"):
        return False
    h = str(host or "").split(":")[0].strip().lower()
    if not h or h in ("127.0.0.1", "localhost", "::1") or h.startswith("192.168.") or h.startswith("10."):
        return True
    return False


def is_packaged_product(dish_name="", state_section="", unit="", entry=None):
    """Return True if a dish is a commercial packaged / ready-to-eat product excluded from home recipes."""
    if isinstance(entry, dict):
        if entry.get("status") == "excluded_packaged_or_ready_to_eat":
            return True
        if isinstance(entry.get("recipe"), dict) and entry["recipe"].get("ingredients") and entry["recipe"].get("steps"):
            return False
    if _norm_state(state_section) == "pan_india_snacks":
        return True
    name_s = str(dish_name or "").strip()
    unit_s = str(unit or "").strip()
    if _HOMEMADE_SAFE_RE.search(name_s):
        return False
    if _PACKAGED_COMMERCIAL_RE.search(f"{name_s} {unit_s}"):
        return True
    return False


def match_catalog_entry(dish_name="", state_section="", unit="", dish_key=""):
    """Match a dish to the Recipe Catalog using exact dish_key or exact normalized middle segment."""
    cat = load_catalog()
    if not cat["loaded"]:
        return None

    if dish_key:
        hit = cat["by_dish_key"].get(dish_key.strip().lower())
        if hit:
            return hit

    st_norm = _norm_state(state_section)
    mid = _slug(dish_name)
    unit_slug = _slug(unit)

    if st_norm and mid and unit_slug:
        hit = cat["by_dish_key"].get(f"{st_norm}|{mid}|{unit_slug}")
        if hit:
            return hit

    if st_norm and mid:
        hit = cat["by_state_mid"].get((st_norm, mid))
        if hit:
            return hit

    if mid:
        hit = cat["by_mid"].get(mid)
        if hit:
            return hit

    # Try stripping parenthetical aliases e.g. "Plain rice (bhat)" -> "plain_rice"
    base_name = re.sub(r"\([^)]*\)", " ", str(dish_name or "")).strip()
    base_mid = _slug(base_name)
    if base_mid and base_mid != mid:
        if st_norm:
            hit = cat["by_state_mid"].get((st_norm, base_mid))
            if hit:
                return hit
        hit = cat["by_mid"].get(base_mid)
        if hit:
            return hit

    return None


def _fmt_qty(val):
    if val is None:
        return None
    v = round(float(val), 2)
    if abs(v - round(v)) < 1e-6:
        return int(round(v))
    if abs(v * 10 - round(v * 10)) < 1e-6:
        return round(v, 1)
    return v


def scale_ingredients(ingredients, base_servings, requested_servings):
    """Scale recipe ingredients strictly by requested_servings / base_servings (never catalog grams)."""
    try:
        base = float(base_servings or 1)
        if base <= 0:
            base = 1.0
    except (TypeError, ValueError):
        base = 1.0
    try:
        req = float(requested_servings or 1)
        if req <= 0:
            req = 1.0
    except (TypeError, ValueError):
        req = 1.0

    factor = req / base
    out = []
    for ing in ingredients or []:
        if not isinstance(ing, dict):
            continue
        qty = ing.get("quantity")
        scalable = ing.get("scalable", True)
        scaled_qty = None
        if qty is not None:
            try:
                q_num = float(qty)
                scaled_qty = _fmt_qty(q_num * factor if scalable else q_num)
            except (TypeError, ValueError):
                scaled_qty = None
        out.append({
            "name": str(ing.get("name") or "").strip(),
            "quantity": scaled_qty,
            "base_quantity": qty,
            "unit": str(ing.get("unit") or "").strip(),
            "scalable": bool(scalable),
            "note": str(ing.get("note") or "").strip(),
        })
    return out


def resolve_dish_recipe(dish_name, requested_servings=1, state_section="", unit="", dish_key="", food_id="", review_mode=False):
    """Resolve a dish into a structured recipe result card obeying all catalog & availability rules."""
    entry = match_catalog_entry(dish_name=dish_name, state_section=state_section, unit=unit, dish_key=dish_key)
    try:
        servings = max(0.5, round(float(requested_servings or 1) * 2) / 2)
    except (TypeError, ValueError):
        servings = 1.0
    servings_disp = int(servings) if abs(servings - round(servings)) < 1e-6 else servings

    base_card = {
        "food_id": food_id or "",
        "dish_name": str(dish_name or (entry.get("dish_name") if entry else "")).strip(),
        "state_section": state_section or (entry.get("home_state") if entry else ""),
        "catalog_serving": unit or (entry.get("serving") if entry else ""),
        "requested_servings": servings_disp,
        "dish_key": entry.get("dish_key") if entry else (dish_key or ""),
        "group_id": entry.get("group_id") if entry else "",
        "catalog_status": entry.get("status") if entry else "unmapped",
    }

    # 1. Commercial packaged / ready-to-eat exclusion
    if is_packaged_product(dish_name=base_card["dish_name"], state_section=base_card["state_section"], unit=base_card["catalog_serving"], entry=entry):
        return {
            **base_card,
            "available": False,
            "availability": "excluded_packaged",
            "message": "Commercially packaged or ready-to-eat items are excluded from the Recipe Tool.",
            "recipe": None,
        }

    rec = entry.get("recipe") if isinstance(entry, dict) else None
    has_valid_content = (
        isinstance(rec, dict)
        and bool(rec.get("ingredients"))
        and bool(rec.get("steps"))
    )

    if not has_valid_content:
        return {
            **base_card,
            "available": False,
            "availability": "coming_soon",
            "message": "Recipe coming soon.",
            "recipe": None,
        }

    publish_ready = rec.get("publish_ready") is True
    verif = str(rec.get("verification_status") or "").strip()

    # 2. Production gate: ONLY publish_ready == True recipes are exposed in production
    if not publish_ready and not review_mode:
        return {
            **base_card,
            "available": False,
            "availability": "coming_soon",
            "message": "Recipe coming soon.",
            "recipe": None,
        }

    # 3. Build recipe payload with accurate scaling & explicit review/verification labels
    if publish_ready:
        availability = "approved"
        review_badge = "Approved Recipe"
        requires_review = False
    elif verif == "reference_checked_home_style":
        availability = "review_preview"
        review_badge = "Reference-Checked · Review Required"
        requires_review = True
    else:
        availability = "review_preview"
        review_badge = "Editorial Draft · Review Required"
        requires_review = True

    base_servings = rec.get("base_servings") or 1
    scaled_ings = scale_ingredients(rec.get("ingredients") or [], base_servings, servings)
    notes_txt = str(rec.get("notes") or "").strip()
    tips = list(rec.get("tips") or [])
    if notes_txt and notes_txt not in tips:
        tips.append(notes_txt)

    return {
        **base_card,
        "available": True,
        "availability": availability,
        "requires_review": requires_review,
        "review_badge": review_badge,
        "message": "",
        "recipe": {
            "recipe_id": rec.get("recipe_id") or "",
            "title": rec.get("title") or base_card["dish_name"],
            "base_servings": base_servings,
            "requested_servings": servings_disp,
            "yield_description": rec.get("yield_description") or f"{base_servings} recipe portions",
            "prep_time_minutes": rec.get("prep_time_minutes"),
            "cook_time_minutes": rec.get("cook_time_minutes"),
            "ingredients": scaled_ings,
            "steps": list(rec.get("steps") or []),
            "tips": tips,
            "dietary_tags": list(rec.get("dietary_tags") or []),
            "allergens": list(rec.get("allergens") or []),
            "allergen_note": rec.get("allergen_note") or "",
            "source_references": list(rec.get("source_references") or []),
            "verification_status": verif,
            "publish_ready": publish_ready,
            "kitchen_tested": bool(rec.get("kitchen_tested")),
        },
    }


def combine_missing_ingredients(ingredient_rows):
    """Combine ingredients across recipes ONLY when normalized identity and unit are compatible."""
    combined = {}
    order = []
    for row in ingredient_rows or []:
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        unit = str(row.get("unit") or "").strip().lower()
        qty = row.get("quantity")
        key = (name.lower(), unit)
        if key not in combined:
            combined[key] = {
                "name": name,
                "unit": str(row.get("unit") or "").strip(),
                "quantity": None,
                "uncombined_notes": [],
                "dishes": [],
            }
            order.append(key)
        slot = combined[key]
        dish = str(row.get("dish") or "").strip()
        if dish and dish not in slot["dishes"]:
            slot["dishes"].append(dish)
        if qty is not None:
            try:
                q_val = float(qty)
                slot["quantity"] = _fmt_qty((slot["quantity"] or 0.0) + q_val)
            except (TypeError, ValueError):
                pass
    return [combined[k] for k in order]


def catalog_summary():
    """Return actual coverage statistics from the loaded catalog."""
    cat = load_catalog()
    return {
        "loaded": cat["loaded"],
        "coverage": dict(cat["coverage"]),
        "integration": dict(cat["integration"]),
    }
