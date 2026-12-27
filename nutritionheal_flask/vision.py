"""Independent AI Food Vision orchestrator (dataset-free camera scanning).

Flow:
  1. Sends image ONLY to ai_providers.analyze_food_image(image_data_url)
     (Gemini primary -> Groq secondary, with 90% quota switching & automatic fallback).
     Dataset, dish names, candidates, and user profile/PII are NEVER sent to AI.
  2. If is_food is False or items is empty -> return friendly no-food response.
  3. Every detected dish is kept directly from AI visual recognition and independent
     AI nutritional estimation:
       - NO forced exact or fuzzy dataset matching for camera results.
       - NO replacing AI-recognised dish names with dataset names.
       - NO overriding AI nutritional estimates with dataset nutrition.
  4. Missing/unavailable nutrients stay None — NEVER converted to 0.
  5. Editing a dish name (rematch_item) generates revised independent AI nutritional
     estimates while preserving grams/count.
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
    ("sugar_g", "sugar"),
    ("added_sugar_g", "added_sugar"),
    ("calcium_mg", "calcium"),
    ("iron_mg", "iron"),
    ("vitamin_c_mg", "vitc"),
)

_UNIT_GRAMS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:g|gm|gms|gram|grams|ml)\b", re.I)


def reset_scan_caches() -> None:
    """Clear cooldowns, quota counters & caches across vision and ai_providers (used in tests)."""
    _RESULT_CACHE.clear()
    ai_providers.clear_vision_cache()
    ai_providers.reset_provider_cooldowns()
    food_matcher.clear_index_cache()


def validate_data_url(data_url: str) -> str:
    clean_url, _mime, _raw, _digest = ai_providers.normalize_image_input(data_url)
    return clean_url


def parse_serving_grams(unit_str: str | None) -> float | None:
    """Extract gram/ml weight from a serving string like '1 pc (40g)' or '100 g'."""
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


def _resolve_total_grams(
    grams: float | None,
    count: int | None,
    typical_serving_g: float | None,
    packet_net_weight_g: float | None = None,
) -> tuple[float | None, bool]:
    """Resolve consumed edible grams/ml. Distinguishes packet net weight from consumed weight; NEVER double-scales!"""
    if grams is not None and grams > 0:
        return round(float(grams), 1), False
    if packet_net_weight_g is not None and packet_net_weight_g > 0:
        # Single-serve packs (<= 150g/ml) default to full pack; larger multi-serve packs default to typical serving if known
        if packet_net_weight_g <= 150.0 or not (typical_serving_g and typical_serving_g > 0):
            return round(float(packet_net_weight_g), 1), False
        return round(float(typical_serving_g), 1), False
    if typical_serving_g is not None and typical_serving_g > 0 and count is not None and count > 0:
        return round(float(typical_serving_g) * int(count), 1), False
    if typical_serving_g is not None and typical_serving_g > 0:
        return round(float(typical_serving_g), 1), False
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


def _format_portion(raw_item: dict, total_grams: float | None) -> str:
    unit_type = "ml" if raw_item.get("unit_type") == "ml" else "g"
    parts: list[str] = []
    srv = (raw_item.get("serving_label") or "").strip()
    cnt = raw_item.get("count")
    if srv:
        parts.append(srv)
    elif cnt:
        parts.append(f"{cnt} {'pc' if cnt == 1 else 'pcs'}")
    if total_grams is not None:
        g_str = f"~{int(round(total_grams))} {unit_type}"
        if g_str not in " ".join(parts):
            parts.append(g_str)
    return " · ".join(parts) if parts else "1 serving (est.)"


_ESTIMATE_BASIS_LABELS = {
    "label_read": "Read from pack (approx.)",
    "product_specific": "AI product estimate",
    "category_based": "AI category estimate",
}


def _ai_item_payload(raw_item: dict) -> dict:
    """Normalize a single AI-recognised dish or branded packaged item into the independent scan schema."""
    per_100g_ext = raw_item.get("per_100g") or {}
    per_100g_int = {int_k: per_100g_ext.get(ext_k) for ext_k, int_k in _NUT_MAP}
    packet_net = raw_item.get("packet_net_weight_g")
    total_grams, needs_confirm = _resolve_total_grams(
        raw_item.get("grams"),
        raw_item.get("count"),
        raw_item.get("typical_serving_g"),
        packet_net_weight_g=packet_net,
    )
    scaled = _scale_per_100g(per_100g_ext, total_grams)
    conf = float(raw_item.get("confidence", 0.5))
    is_uncertain = bool(raw_item.get("uncertain")) or (conf < 0.65)
    slug = re.sub(r"[^a-z0-9]+", "_", raw_item["name"].lower()).strip("_") or "item"
    portion = _format_portion(raw_item, total_grams)
    est_basis = raw_item.get("estimate_basis")
    src_label = _ESTIMATE_BASIS_LABELS.get(est_basis, "Estimated by AI")

    return {
        "source": "ai",
        "source_label": src_label,
        "id": f"ai_{slug[:48]}",
        "name": raw_item["name"],
        "detected_name": raw_item["name"],
        "alternatives": list(raw_item.get("alternatives") or [])[:4],
        "is_packaged": bool(raw_item.get("is_packaged")),
        "brand": raw_item.get("brand"),
        "variant": raw_item.get("variant"),
        "preparation": raw_item.get("preparation"),
        "serving_label": raw_item.get("serving_label"),
        "portion_size": raw_item.get("portion_size"),
        "scale_basis": raw_item.get("scale_basis"),
        "estimate_basis": est_basis,
        "packet_net_weight_g": packet_net,
        "density_g_per_ml": raw_item.get("density_g_per_ml"),
        "unit_type": raw_item.get("unit_type", "g"),
        "count": raw_item.get("count"),
        "grams": total_grams,
        "typical_serving_g": raw_item.get("typical_serving_g"),
        "qty": 1.0,
        "unit": portion,
        "estimated_portion": portion,
        "confidence": conf,
        "low_confidence": conf < 0.55,
        "needs_verify": is_uncertain or needs_confirm,
        "needs_gram_confirm": needs_confirm,
        "ambiguous": is_uncertain and bool(raw_item.get("alternatives")),
        "uncertain": is_uncertain,
        "match_type": "ai_independent",
        "per_100g": per_100g_int,
        "estimated_calories": None if scaled["kcal"] is None else round(scaled["kcal"], 1),
        "db_candidates": [],
        **scaled,
    }


def _compute_meal_totals(items: list[dict]) -> dict:
    totals: dict[str, float | None] = {}
    for _ext_k, int_k in _NUT_MAP:
        vals = [float(it[int_k]) * float(it.get("qty", 1.0)) for it in items if it.get(int_k) is not None]
        totals[int_k] = round(sum(vals), 2) if vals else None
    return totals


def match_food_to_db(
    raw_name: str,
    nd_mod,
    alternatives: list[str] | None = None,
    brand: str | None = None,
    variant: str | None = None,
    preparation: str | None = None,
) -> dict:
    """Preserved helper for dataset lookup (used by manual search/tests, NOT camera scans)."""
    idx = food_matcher.get_index(nd_mod.FOODS)
    return idx.match(
        raw_name,
        alternatives=alternatives,
        brand=brand,
        variant=variant,
        preparation=preparation,
    )


def scan_plate(image_data_url: str, nd_mod=None) -> dict:
    """Independent AI plate scan: recognises every visible dish and estimates nutrition directly."""
    clean_url, _mime, _raw, digest = ai_providers.normalize_image_input(image_data_url)
    if digest in _RESULT_CACHE:
        logger.info("Plate scan cache hit: sha256=%s", digest[:12])
        return dict(_RESULT_CACHE[digest])

    detect = ai_providers.analyze_food_image(clean_url)
    provider_used = detect["provider_used"]
    model_used = detect.get("model_used", "")

    if not detect["is_food"] or not detect.get("items"):
        reason = detect.get("rejection_reason") or ("non_food" if not detect["is_food"] else "unidentifiable")
        out = {
            "is_food": False,
            "rejection_reason": reason,
            "food_name": "",
            "confidence": 0.0,
            "alternatives": [],
            "nutrition": {},
            "meal_totals": {},
            "source": "none",
            "provider_used": provider_used,
            "model_used": model_used,
            "items": [],
        }
        if len(_RESULT_CACHE) >= _MAX_RESULT_CACHE:
            _RESULT_CACHE.pop(next(iter(_RESULT_CACHE)))
        _RESULT_CACHE[digest] = dict(out)
        return out

    # Strictly independent AI items — NEVER overridden by or restricted to dataset entries
    flow_items = [_ai_item_payload(raw_item) for raw_item in detect["items"]]
    meal_totals = _compute_meal_totals(flow_items)
    first = flow_items[0]

    out = {
        "is_food": True,
        "food_name": ", ".join(it["name"] for it in flow_items),
        "confidence": first["confidence"],
        "alternatives": first.get("alternatives") or [],
        "nutrition": {
            "calories": meal_totals.get("kcal"),
            "protein_g": meal_totals.get("protein"),
            "carbs_g": meal_totals.get("carbs"),
            "fat_g": meal_totals.get("fats"),
            "fiber_g": meal_totals.get("fiber"),
            "sugar_g": meal_totals.get("sugar"),
            "added_sugar_g": meal_totals.get("added_sugar"),
            "calcium_mg": meal_totals.get("calcium"),
            "iron_mg": meal_totals.get("iron"),
            "vitamin_c_mg": meal_totals.get("vitc"),
            "serving_size": first.get("unit", "1 serving"),
        },
        "meal_totals": meal_totals,
        "source": "ai_estimate",
        "provider_used": provider_used,
        "model_used": model_used,
        "verified_by": detect.get("verified_by"),
        "items": flow_items,
    }

    if len(_RESULT_CACHE) >= _MAX_RESULT_CACHE:
        _RESULT_CACHE.pop(next(iter(_RESULT_CACHE)))
    _RESULT_CACHE[digest] = dict(out)
    return out


def rematch_item(
    name: str,
    nd_mod=None,
    grams: float | None = None,
    count: int | None = None,
    brand: str | None = None,
    variant: str | None = None,
    preparation: str | None = None,
    fetch_ai_if_unmatched: bool = True,
) -> dict:
    """Generate revised independent AI nutritional estimates when a user edits a scanned dish name."""
    clean_name = str(name or "").strip()[:120]
    if not clean_name:
        raise ValueError("Food name is required")

    raw_item = {
        "name": clean_name,
        "alternatives": [],
        "uncertain": False,
        "brand": brand,
        "variant": variant,
        "preparation": preparation,
        "serving_label": None,
        "unit_type": "g",
        "count": count,
        "grams": grams,
        "confidence": 0.85,
        "typical_serving_g": None,
        "per_100g": {},
    }

    if fetch_ai_if_unmatched:
        est = ai_providers.estimate_food_nutrition(clean_name)
        raw_item["per_100g"] = est["nutrition"]["per_100g"]
        raw_item["typical_serving_g"] = est["nutrition"].get("typical_serving_g")
        raw_item["serving_label"] = est["nutrition"].get("serving_label")
    return _ai_item_payload(raw_item)
