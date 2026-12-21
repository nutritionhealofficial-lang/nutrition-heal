"""Hybrid Food Vision orchestrator using single-call AI recognition + strict DB lookup.

Flow:
  1. Single call to ai_providers.analyze_food_image(image_data_url) -> {is_food, items: [...]}.
     Dataset, dish names, candidates, and user profile/PII are NEVER sent to AI.
  2. If is_food is False or items is empty -> return friendly no-food response.
  3. For EACH item independently, run strict lookup via food_matcher.get_index(nd.FOODS):
     - Unique compatible DB match -> original dataset name & exclusively dataset
       nutrition, retaining estimated quantity; label "Database matched".
     - No unique match (including ambiguity) -> preserve AI name & AI per-100g nutrition
       scaled by total edible grams; label "Estimated by AI"; optional <=3
       "Did you mean?" suggestions (never auto-switched).
  4. NO second AI call for unmatched items during normal scan.
  5. Missing nutrients stay None — NEVER converted to 0.
"""

from __future__ import annotations

import logging
import re

import ai_providers
import food_matcher

logger = logging.getLogger(__name__)

_RESULT_CACHE: dict[str, dict] = {}
_MAX_RESULT_CACHE = 128

_NUT_MAP = (
    ("calories", "kcal"),
    ("protein_g", "protein"),
    ("carbs_g", "carbs"),
    ("fat_g", "fats"),
    ("fiber_g", "fiber"),
    ("calcium_mg", "calcium"),
    ("iron_mg", "iron"),
    ("vitamin_c_mg", "vitc"),
)

_UNIT_GRAMS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:g|gm|gms|gram|grams|ml)\b", re.I)


def reset_scan_caches() -> None:
    """Clear cooldowns & caches across vision, ai_providers, and matcher (used in tests)."""
    _RESULT_CACHE.clear()
    ai_providers.clear_vision_cache()
    ai_providers.reset_provider_cooldowns()
    food_matcher.clear_index_cache()


def validate_data_url(data_url: str) -> str:
    clean_url, _mime, _raw, _digest = ai_providers.normalize_image_input(data_url)
    return clean_url


def parse_serving_grams(unit_str: str | None) -> float | None:
    """Extract gram/ml weight from a DB serving string like '1 pc (40g)' or '100 g'."""
    if not unit_str:
        return None
    m = _UNIT_GRAMS_RE.search(str(unit_str))
    if not m:
        return None
    try:
        g = float(m.group(1))
        return g if g > 0.0 else None
    except ValueError:
        return None


def _resolve_total_grams(grams: float | None, count: int | None, typical_serving_g: float | None) -> tuple[float | None, bool]:
    """Resolve total edible grams. NEVER multiplies total grams by count again!

    Returns (total_grams, needs_confirmation).
    """
    if grams is not None and grams > 0:
        return round(float(grams), 1), False
    if typical_serving_g is not None and typical_serving_g > 0 and count is not None and count > 0:
        return round(float(typical_serving_g) * int(count), 1), False
    return None, True


def _scale_per_100g(per_100g: dict, total_grams: float | None) -> dict:
    """Scale per-100g nutrients to total_grams. Unknown stays None (never 0)."""
    scaled: dict[str, float | None] = {}
    for ext_k, int_k in _NUT_MAP:
        raw = (per_100g or {}).get(ext_k)
        if raw is None or total_grams is None:
            scaled[int_k] = None
        else:
            scaled[int_k] = round(float(raw) * (float(total_grams) / 100.0), 2)
    return scaled


def _db_item_payload(food: dict, raw_item: dict, match_type: str, cands: list[dict]) -> dict:
    unit_str = str(food.get("unit") or "1 serving")
    serving_g = parse_serving_grams(unit_str)
    count = raw_item.get("count")
    total_grams, needs_confirm = _resolve_total_grams(
        raw_item.get("grams"), count, raw_item.get("typical_serving_g") or serving_g
    )
    if total_grams is not None and serving_g is not None and serving_g > 0:
        qty = round(max(0.1, min(20.0, total_grams / serving_g)), 2)
    elif count is not None and count > 0:
        qty = float(min(20, count))
    else:
        qty = 1.0

    # Keep exact dataset per-serving values (None preserved for missing micros)
    db_nut = {}
    for _ext_k, int_k in _NUT_MAP:
        v = food.get(int_k)
        db_nut[int_k] = None if v is None else round(float(v), 2)

    conf = float(raw_item.get("confidence", 0.5))
    return {
        "source": "db",
        "source_label": "Database matched",
        "id": food["id"],
        "name": food["name"],
        "detected_name": raw_item["name"],
        "brand": raw_item.get("brand"),
        "variant": raw_item.get("variant"),
        "preparation": raw_item.get("preparation"),
        "count": count,
        "grams": total_grams,
        "serving_grams": serving_g,
        "qty": qty,
        "unit": unit_str,
        "estimated_portion": f"{int(round(total_grams))} g" if total_grams else unit_str,
        "confidence": conf,
        "low_confidence": conf < 0.5,
        "needs_verify": conf < 0.5 or needs_confirm,
        "needs_gram_confirm": needs_confirm,
        "ambiguous": False,
        "uncertain": False,
        "match_type": match_type,
        "estimated_calories": None if db_nut["kcal"] is None else round(db_nut["kcal"] * qty, 1),
        "db_candidates": cands,
        **db_nut,
    }


def _ai_item_payload(raw_item: dict, match_type: str, cands: list[dict]) -> dict:
    per_100g_ext = raw_item.get("per_100g") or {}
    # Store internal-keyed per_100g map for client-side gram recalculation
    per_100g_int = {int_k: per_100g_ext.get(ext_k) for ext_k, int_k in _NUT_MAP}
    total_grams, needs_confirm = _resolve_total_grams(
        raw_item.get("grams"), raw_item.get("count"), raw_item.get("typical_serving_g")
    )
    scaled = _scale_per_100g(per_100g_ext, total_grams)
    conf = float(raw_item.get("confidence", 0.5))
    is_amb = match_type == "ambiguous"
    slug = re.sub(r"[^a-z0-9]+", "_", raw_item["name"].lower()).strip("_") or "item"

    portion_parts = []
    if raw_item.get("count"):
        portion_parts.append(f"{raw_item['count']} pc")
    if total_grams is not None:
        portion_parts.append(f"~{int(round(total_grams))} g")
    portion = " · ".join(portion_parts) if portion_parts else "Needs quantity"

    return {
        "source": "ai",
        "source_label": "Estimated by AI",
        "id": f"ai_{slug[:48]}",
        "name": raw_item["name"],
        "detected_name": raw_item["name"],
        "brand": raw_item.get("brand"),
        "variant": raw_item.get("variant"),
        "preparation": raw_item.get("preparation"),
        "count": raw_item.get("count"),
        "grams": total_grams,
        "typical_serving_g": raw_item.get("typical_serving_g"),
        "qty": 1.0,
        "unit": portion,
        "estimated_portion": portion,
        "confidence": conf,
        "low_confidence": conf < 0.5,
        "needs_verify": conf < 0.5 or is_amb or needs_confirm,
        "needs_gram_confirm": needs_confirm,
        "ambiguous": is_amb,
        "uncertain": is_amb or bool(cands),
        "match_type": match_type,
        "per_100g": per_100g_int,
        "estimated_calories": None if scaled["kcal"] is None else round(scaled["kcal"], 1),
        "db_candidates": cands,
        **scaled,
    }


def _cand_summary(candidates: list[dict]) -> list[dict]:
    out = []
    for x in (candidates or [])[:3]:
        out.append({
            "id": x["id"],
            "name": x["name"],
            "unit": x.get("unit", "1 serving"),
            "kcal": None if x.get("kcal") is None else round(float(x["kcal"]), 1),
        })
    return out


def match_food_to_db(
    raw_name: str,
    nd_mod,
    alternatives: list[str] | None = None,
    brand: str | None = None,
    variant: str | None = None,
    preparation: str | None = None,
) -> dict:
    """Public wrapper around StrictFoodIndex.match (no fuzzy/substring auto-matching)."""
    idx = food_matcher.get_index(nd_mod.FOODS)
    return idx.match(
        raw_name,
        alternatives=alternatives,
        brand=brand,
        variant=variant,
        preparation=preparation,
    )


def scan_plate(image_data_url: str, nd_mod) -> dict:
    """Single-call hybrid plate scan: AI identify+nutrition -> strict per-item DB lookup."""
    clean_url, _mime, _raw, digest = ai_providers.normalize_image_input(image_data_url)
    if digest in _RESULT_CACHE:
        logger.info("Full plate scan cache hit: sha256=%s", digest[:12])
        return dict(_RESULT_CACHE[digest])

    detect = ai_providers.analyze_food_image(clean_url)
    provider_used = detect["provider_used"]

    if not detect["is_food"] or not detect.get("items"):
        out = {
            "is_food": False,
            "food_name": "",
            "confidence": 0.0,
            "alternatives": [],
            "nutrition": {},
            "source": "none",
            "provider_used": provider_used,
            "items": [],
        }
        if len(_RESULT_CACHE) >= _MAX_RESULT_CACHE:
            _RESULT_CACHE.pop(next(iter(_RESULT_CACHE)))
        _RESULT_CACHE[digest] = dict(out)
        return out

    idx = food_matcher.get_index(nd_mod.FOODS)
    flow_items: list[dict] = []
    for raw_item in detect["items"]:
        match = idx.match(
            raw_item["name"],
            alternatives=raw_item.get("alternatives") or [],
            brand=raw_item.get("brand"),
            variant=raw_item.get("variant"),
            preparation=raw_item.get("preparation"),
        )
        cands = _cand_summary(match.get("candidates") or [])
        if match["match_type"] in ("exact", "alias") and match["food"] is not None:
            flow_items.append(_db_item_payload(match["food"], raw_item, match["match_type"], []))
        else:
            flow_items.append(_ai_item_payload(raw_item, match["match_type"], cands))

    first = flow_items[0]
    sources = {it["source"] for it in flow_items}
    agg_source = "database" if sources == {"db"} else ("ai_estimate" if sources == {"ai"} else "mixed")
    out = {
        "is_food": True,
        "food_name": ", ".join(it["name"] for it in flow_items),
        "confidence": first["confidence"],
        "alternatives": detect["items"][0].get("alternatives") or [],
        "nutrition": {
            "calories": first.get("kcal"),
            "protein_g": first.get("protein"),
            "carbs_g": first.get("carbs"),
            "fat_g": first.get("fats"),
            "fiber_g": first.get("fiber"),
            "calcium_mg": first.get("calcium"),
            "iron_mg": first.get("iron"),
            "vitamin_c_mg": first.get("vitc"),
            "serving_size": first.get("unit", "1 serving"),
        },
        "source": agg_source,
        "provider_used": provider_used,
        "items": flow_items,
    }

    if len(_RESULT_CACHE) >= _MAX_RESULT_CACHE:
        _RESULT_CACHE.pop(next(iter(_RESULT_CACHE)))
    _RESULT_CACHE[digest] = dict(out)
    return out


def rematch_item(
    name: str,
    nd_mod,
    grams: float | None = None,
    count: int | None = None,
    brand: str | None = None,
    variant: str | None = None,
    preparation: str | None = None,
    fetch_ai_if_unmatched: bool = True,
) -> dict:
    """Rematch an edited item name strictly against DB; else fetch fresh AI nutrition."""
    clean_name = str(name or "").strip()[:120]
    if not clean_name:
        raise ValueError("Food name is required")

    idx = food_matcher.get_index(nd_mod.FOODS)
    match = idx.match(clean_name, brand=brand, variant=variant, preparation=preparation)
    cands = _cand_summary(match.get("candidates") or [])

    raw_item = {
        "name": clean_name,
        "brand": brand,
        "variant": variant,
        "preparation": preparation,
        "count": count,
        "grams": grams,
        "confidence": 0.9 if match["food"] is not None else 0.7,
        "typical_serving_g": None,
        "per_100g": {},
    }

    if match["match_type"] in ("exact", "alias") and match["food"] is not None:
        return _db_item_payload(match["food"], raw_item, match["match_type"], [])

    if fetch_ai_if_unmatched:
        est = ai_providers.estimate_food_nutrition(clean_name)
        raw_item["per_100g"] = est["nutrition"]["per_100g"]
        raw_item["typical_serving_g"] = est["nutrition"].get("typical_serving_g")
    return _ai_item_payload(raw_item, match["match_type"], cands)
