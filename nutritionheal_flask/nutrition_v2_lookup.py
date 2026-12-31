"""Safe supplementary nutritional lookup loader (NutritionHeal_Nutrition_V2_Safe_Lookup.csv).

Kept separate from dish_prices.csv (V4) and synchronized 1:1 via pricing_row_number,
dish_key, group_id, home_state, and serving weight.

Strict rules:
  - Only rows with lookup_action == "overlay_nonblank_reference_values_only" may overlay
    existing nutrition fields.
  - Rows with lookup_action == "retain_existing_lookup" leave existing nutritional lookup
    values completely untouched.
  - Blank fields are NEVER interpreted as zero and NEVER overwrite existing values.
  - All 13 nutritional parameters (per 100 g edible food) are supported and scaled cleanly
    to the dish's gram serving weight (never converting ml to g without a reliable basis).
  - Enforces 0 <= added_sugar <= total_sugar <= carbs without double-counting sugar in calories.
"""

from __future__ import annotations

import csv
import os
import re

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
NUTRITION_V2_CSV_PATH = os.path.join(DATA_DIR, "NutritionHeal_Nutrition_V2_Safe_Lookup.csv")

OVERLAY_ACTION = "overlay_nonblank_reference_values_only"
RETAIN_ACTION = "retain_existing_lookup"

# Mapping from V2 CSV column (per 100 g edible food) -> internal food dict key & decimal precision
V2_NUTRIENT_MAP = (
    ("energy_kcal_per_100g", "kcal", 1),
    ("protein_g_per_100g", "protein", 2),
    ("carbohydrate_g_per_100g", "carbs", 2),
    ("fat_g_per_100g", "fats", 2),
    ("fiber_g_per_100g", "fiber", 2),
    ("iron_mg_per_100g", "iron", 2),
    ("calcium_mg_per_100g", "calcium", 1),
    ("vitamin_a_ug_per_100g", "vitamin_a", 1),
    ("vitamin_c_mg_per_100g", "vitc", 2),
    ("vitamin_b12_ug_per_100g", "vitamin_b12", 2),
    ("sodium_mg_per_100g", "sodium", 1),
    ("total_sugar_g_per_100g", "sugar", 2),
    ("added_sugar_g_per_100g", "added_sugar", 2),
)

_GRAMS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:g|gm|gms|gram|grams)\b", re.I)
_ML_ONLY_RE = re.compile(r"\b\d+(?:\.\d+)?\s*ml\b", re.I)

_CACHE = {
    "mtime": None,
    "path": None,
    "available": False,
    "total_rows": 0,
    "overlay_eligible_count": 0,
    "retain_existing_count": 0,
    "duplicate_keys": [],
    "rows": [],
    "by_row_number": {},
    "by_key": {},
    "by_key_all": {},
    "overlay_stats": {},
}


def _to_opt_float(val):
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


def _extract_grams_strict(unit_str):
    """Extract gram weight from serving string; returns None for ml-only servings without gram basis."""
    s = str(unit_str or "")
    m = _GRAMS_RE.search(s)
    if m:
        try:
            g = float(m.group(1))
            return g if g > 0.0 else None
        except ValueError:
            return None
    if _ML_ONLY_RE.search(s):
        return None
    return None


def invalidate_cache():
    _CACHE["mtime"] = None


def ensure_loaded(path=None):
    csv_path = path or NUTRITION_V2_CSV_PATH
    try:
        mtime = os.path.getmtime(csv_path)
    except OSError:
        _CACHE.update(
            mtime=None, path=csv_path, available=False, total_rows=0,
            overlay_eligible_count=0, retain_existing_count=0, duplicate_keys=[],
            rows=[], by_row_number={}, by_key={}, by_key_all={},
        )
        return _CACHE

    if _CACHE["mtime"] == mtime and _CACHE["path"] == csv_path:
        return _CACHE

    rows = []
    by_row_number = {}
    by_key = {}
    by_key_all = {}
    dup_keys = []
    overlay_cnt = 0
    retain_cnt = 0

    try:
        with open(csv_path, encoding="utf-8-sig", newline="") as f:
            for idx, raw in enumerate(csv.DictReader(f), start=1):
                row_num_raw = (raw.get("pricing_row_number") or "").strip()
                try:
                    row_num = int(row_num_raw) if row_num_raw else idx
                except ValueError:
                    row_num = idx
                dk = (raw.get("dish_key") or "").strip()
                action = (raw.get("lookup_action") or "").strip()
                if action == OVERLAY_ACTION:
                    overlay_cnt += 1
                else:
                    retain_cnt += 1

                per_100g = {}
                for csv_col, internal_key, _prec in V2_NUTRIENT_MAP:
                    per_100g[internal_key] = _to_opt_float(raw.get(csv_col))

                rec = {
                    "pricing_row_number": row_num,
                    "dish_key": dk,
                    "group_id": (raw.get("group_id") or "").strip(),
                    "dish_name": (raw.get("dish_name") or "").strip(),
                    "home_state": (raw.get("home_state") or "").strip(),
                    "pricing_serving": (raw.get("pricing_serving") or "").strip(),
                    "pricing_serving_grams": _to_opt_float(raw.get("pricing_serving_grams")),
                    "composition_basis": (raw.get("composition_basis") or "").strip(),
                    "per_100g": per_100g,
                    "lookup_action": action,
                    "nutrition_status": (raw.get("nutrition_status") or "").strip(),
                    "source_name": (raw.get("source_name") or "").strip(),
                    "source_record_id": (raw.get("source_record_id") or "").strip(),
                    "source_url": (raw.get("source_url") or "").strip(),
                    "notes": (raw.get("notes") or "").strip(),
                }
                rows.append(rec)
                by_row_number[row_num] = rec
                if dk:
                    by_key_all.setdefault(dk, []).append(rec)
                    if dk in by_key:
                        dup_keys.append(dk)
                    else:
                        by_key[dk] = rec
    except Exception:
        _CACHE.update(
            mtime=None, path=csv_path, available=False, total_rows=0,
            overlay_eligible_count=0, retain_existing_count=0, duplicate_keys=[],
            rows=[], by_row_number={}, by_key={}, by_key_all={},
        )
        return _CACHE

    _CACHE.update(
        mtime=mtime,
        path=csv_path,
        available=True,
        total_rows=len(rows),
        overlay_eligible_count=overlay_cnt,
        retain_existing_count=retain_cnt,
        duplicate_keys=dup_keys,
        rows=rows,
        by_row_number=by_row_number,
        by_key=by_key,
        by_key_all=by_key_all,
    )
    return _CACHE


def schema_stats():
    c = ensure_loaded()
    return {
        "available": c["available"],
        "total_rows": c["total_rows"],
        "overlay_eligible_count": c["overlay_eligible_count"],
        "retain_existing_count": c["retain_existing_count"],
        "duplicate_keys": list(c["duplicate_keys"]),
        "overlay_stats": dict(c.get("overlay_stats") or {}),
    }


def lookup_v2_row(food, price_row=None):
    """Synchronized lookup: prefer exact pricing_row_number from V4 pricing row, then exact dish_key."""
    c = ensure_loaded()
    if not c["available"]:
        return None
    if price_row:
        rnum = price_row.get("pricing_row_number")
        if rnum and rnum in c["by_row_number"]:
            v2 = c["by_row_number"][rnum]
            if not price_row.get("dish_key") or v2["dish_key"] == price_row.get("dish_key"):
                return v2
        dk = price_row.get("dish_key")
        if dk and dk in c["by_key"]:
            return c["by_key"][dk]
    f_dk = food.get("dish_key")
    if f_dk and f_dk in c["by_key"]:
        return c["by_key"][f_dk]
    return None


def apply_safe_v2_overlay(foods, lookup_price_fn, get_price_fn=None):
    """Synchronize loaded foods with V4 pricing identifiers and apply safe V2 nutritional overlays.

    - Strictly follows lookup_action:
      * overlay_nonblank_reference_values_only -> overlays non-blank per-100g values scaled to serving grams.
      * retain_existing_lookup -> preserves existing nutritional values untouched.
    - Never treats blank fields as zero; never overwrites valid values with None.
    - Preserves all existing food IDs and metadata.
    """
    c = ensure_loaded()
    synced = 0
    overlaid = 0
    retained = 0
    skipped_basis = 0
    overlaid_examples = []
    matched_overlay_rows = set()

    for f in foods:
        # Ensure all 13 nutritional keys exist cleanly (None when unavailable, never fabricated 0)
        f.setdefault("vitamin_a", None)
        f.setdefault("vitamin_b12", None)
        f.setdefault("sodium", None)
        f.setdefault("nutrition_source", f.get("sugar_source") or "")
        f.setdefault("nutrition_status", "legacy_dataset")
        f.setdefault("nutrition_lookup_action", RETAIN_ACTION)

        price_row = lookup_price_fn(f) if lookup_price_fn else None
        if price_row:
            f["dish_key"] = price_row.get("dish_key") or ""
            f["group_id"] = price_row.get("group_id") or ""
            f["pricing_row_number"] = price_row.get("pricing_row_number")
            if get_price_fn is not None:
                p_info = get_price_fn(f)
                if p_info and p_info.get("price") is not None:
                    f["price"] = p_info["price"]

        v2 = lookup_v2_row(f, price_row=price_row) if c["available"] else None
        if not v2:
            continue
        synced += 1
        f["nutrition_lookup_action"] = v2["lookup_action"] or RETAIN_ACTION
        if v2["nutrition_status"]:
            f["nutrition_status"] = v2["nutrition_status"]
        if v2["source_name"]:
            f["nutrition_source"] = v2["source_name"]

        if v2["lookup_action"] != OVERLAY_ACTION:
            retained += 1
            continue

        # Validate per-100g edible food basis and gram serving weight (never convert ml to g blindly)
        basis_low = (v2.get("composition_basis") or "").lower()
        if "100 g" not in basis_low:
            skipped_basis += 1
            continue
        serving_g = _extract_grams_strict(f.get("unit"))
        if serving_g is None:
            # Only fall back to pricing_serving_grams if pricing_serving is explicitly in grams (not ml)
            psrv = v2.get("pricing_serving") or ""
            if not _ML_ONLY_RE.search(psrv) and v2.get("pricing_serving_grams"):
                serving_g = float(v2["pricing_serving_grams"])
        if serving_g is None or serving_g <= 0.0:
            skipped_basis += 1
            continue

        scale = serving_g / 100.0
        before_snap = {
            "kcal": f.get("kcal"), "protein": f.get("protein"), "carbs": f.get("carbs"),
            "fats": f.get("fats"), "sugar": f.get("sugar"), "added_sugar": f.get("added_sugar"),
        }
        updated_fields = []
        p100 = v2["per_100g"]
        for _csv_col, internal_key, prec in V2_NUTRIENT_MAP:
            val_100 = p100.get(internal_key)
            if val_100 is None:
                # Blank in V2 -> strictly preserve existing value (never overwrite with 0 or None)
                continue
            f[internal_key] = round(val_100 * scale, prec)
            updated_fields.append(internal_key)

        # Enforce sugar invariants: 0 <= added_sugar <= sugar <= carbs (never modify calories)
        carbs_v = f.get("carbs")
        sug_v = f.get("sugar")
        asug_v = f.get("added_sugar")
        if sug_v is not None and carbs_v is not None and sug_v > carbs_v + 0.05:
            f["sugar"] = round(float(carbs_v), 2)
            sug_v = f["sugar"]
        if asug_v is not None and sug_v is not None and asug_v > sug_v + 0.05:
            f["added_sugar"] = round(float(sug_v), 2)
        if f.get("sugar") is not None and p100.get("sugar") is not None:
            f["sugar_source"] = v2["source_name"] or f.get("sugar_source") or "NutritionHeal_V2_Safe_Lookup"
            f["sugar_status"] = "verified_ref"

        overlaid += 1
        matched_overlay_rows.add(v2["pricing_row_number"])
        if len(overlaid_examples) < 12:
            overlaid_examples.append({
                "id": f["id"],
                "dish_key": v2["dish_key"],
                "name": f["name"],
                "state": f["state_section"],
                "serving_g": serving_g,
                "before": before_snap,
                "after": {
                    "kcal": f.get("kcal"), "protein": f.get("protein"), "carbs": f.get("carbs"),
                    "fats": f.get("fats"), "sugar": f.get("sugar"), "added_sugar": f.get("added_sugar"),
                    "vitamin_a": f.get("vitamin_a"), "vitamin_b12": f.get("vitamin_b12"), "sodium": f.get("sodium"),
                },
                "updated_fields": updated_fields,
                "source": v2["source_name"],
            })

    unmatched_overlay_v2 = [
        {"row": r["pricing_row_number"], "dish_key": r["dish_key"], "dish_name": r["dish_name"], "home_state": r["home_state"]}
        for r in c["rows"]
        if r["lookup_action"] == OVERLAY_ACTION and r["pricing_row_number"] not in matched_overlay_rows
    ]
    stats = {
        "total_v2_rows": c["total_rows"],
        "overlay_eligible_v2_rows": c["overlay_eligible_count"],
        "retain_existing_v2_rows": c["retain_existing_count"],
        "foods_synced": synced,
        "foods_overlaid": overlaid,
        "foods_retained": retained,
        "skipped_basis": skipped_basis,
        "matched_overlay_v2_rows": len(matched_overlay_rows),
        "unmatched_overlay_v2_count": len(unmatched_overlay_v2),
        "unmatched_overlay_v2_rows": unmatched_overlay_v2,
        "overlaid_examples": overlaid_examples,
    }
    c["overlay_stats"] = stats
    return stats
