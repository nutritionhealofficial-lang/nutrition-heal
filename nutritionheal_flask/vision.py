"""Food Vision orchestrator using ai_providers fallback chain and NutritionHeal DB matcher.

Flow:
  1. Call ai_providers.analyze_food_image(image_data_url) -> Gemini -> Grok -> OpenRouter Free -> Groq -> Mistral -> OpenRouter Paid.
  2. If is_food is False, return friendly no-food result.
  3. Match food_name (and alternatives if needed) against our dish DB via typo-tolerant search.
     - Good match -> return stored DB nutrition with source="database".
     - No match -> run ai_providers.estimate_food_nutrition(food_name) and return source="ai_estimate".
"""

from __future__ import annotations

import logging
import re
from difflib import SequenceMatcher

import ai_providers
from indic_search import CULINARY_SYNONYMS, norm_text, script_to_latin

logger = logging.getLogger(__name__)

# High-frequency Hindi / English / Indian dish aliases -> canonical DB dish IDs
COMMON_DISH_ALIASES = {
    "roti": "pb_pb_001",
    "chapati": "mh_mh_004",
    "phulka": "mh_mh_006",
    "fulka": "mh_mh_006",
    "poli": "mh_mh_004",
    "bhakri": "mh_kh_001",
    "jowar bhakri": "mh_mw_001",
    "bajra bhakri": "mh_kh_004",
    "paratha": "in_8",
    "aloo paratha": "pb_pb_019",
    "paneer paratha": "pb_pb_023",
    "rice": "in_1",
    "plain rice": "in_1",
    "steamed rice": "in_1",
    "boiled rice": "in_1",
    "white rice": "in_1",
    "chawal": "in_1",
    "bhaat": "in_1",
    "bhat": "in_1",
    "brown rice": "in_2",
    "jeera rice": "pb_pb_051",
    "dal": "in_14",
    "daal": "in_14",
    "toor dal": "in_14",
    "varan": "mh_mh_007",
    "dal rice": "pb_pb_068",
    "dal chawal": "pb_pb_068",
    "varan bhaat": "mh_mh_007",
    "sabji": "pb_pb_177",
    "sabzi": "pb_pb_177",
    "mixed veg": "pb_pb_177",
    "bhaji": "pb_pb_177",
    "banana": "in_32",
    "kela": "in_32",
    "kele": "in_32",
    "apple": "in_37",
    "seb": "in_37",
    "mango": "in_33",
    "aam": "in_33",
    "guava": "in_34",
    "peru": "mh_mh_141",
    "orange": "in_36",
    "curd": "in_23",
    "dahi": "in_23",
    "yogurt": "in_23",
    "buttermilk": "in_25",
    "chaas": "in_25",
    "taak": "in_25",
    "egg": "in_28",
    "boiled egg": "in_28",
    "anda": "in_28",
    "omelette": "pb_pb_338",
    "egg bhurji": "in_29",
    "paneer": "in_22",
    "tea": "in_48",
    "chai": "in_48",
    "coffee": "st_dr_005",
    "poha": "mh_mh_098",
    "kanda poha": "mh_mh_098",
    "upma": "mh_mh_102",
    "idli": "in_5",
    "dosa": "in_6",
    "masala dosa": "st_si_007",
    "sambar": "si_4",
    "vada pav": "mh_kh_036",
    "misal pav": "st_mu_013",
    "pav bhaji": "st_mu_007",
    "dhokla": "gj_gj_018",
    "thepla": "gj_gj_005",
    "khichdi": "mh_mh_014",
    "pulao": "pb_pb_050",
    "veg pulao": "pb_pb_050",
    "biryani": "si_403",
    "chicken biryani": "hy_dw_001",
    "rajma": "in_19",
    "rajma chawal": "pb_pb_065",
    "chole": "pb_mj_004",
    "chole chawal": "pb_pb_066",
    "samosa": "st_ni_001",
    "salad": "mh_mh_180",
    "sprouts": "in_21",
}

_RESULT_CACHE: dict[str, dict] = {}
_MAX_RESULT_CACHE = 128


def reset_scan_caches() -> None:
    """Clear cooldowns & caches across vision and ai_providers (used in tests)."""
    _RESULT_CACHE.clear()
    ai_providers.clear_vision_cache()
    ai_providers.reset_provider_cooldowns()


def validate_data_url(data_url: str) -> str:
    clean_url, _mime, _raw, _digest = ai_providers.normalize_image_input(data_url)
    return clean_url


def _db_nutrition_dict(food: dict) -> dict:
    vitc = round(float(food.get("vitc") or 0.0), 2)
    calc = round(float(food.get("calcium") or 0.0), 2)
    iron = round(float(food.get("iron") or 0.0), 2)
    return {
        "calories": round(float(food.get("kcal") or 0.0), 1),
        "protein_g": round(float(food.get("protein") or 0.0), 2),
        "carbs_g": round(float(food.get("carbs") or 0.0), 2),
        "fat_g": round(float(food.get("fats") or 0.0), 2),
        "fiber_g": round(float(food.get("fiber") or 0.0), 2),
        "vitamin_c_mg": vitc,
        "calcium_mg": calc,
        "iron_mg": iron,
        "key_vitamins_and_minerals": {
            "vitamin_c_mg": vitc,
            "calcium_mg": calc,
            "iron_mg": iron,
        },
        "serving_size": str(food.get("unit") or "1 serving"),
    }


def match_food_to_db(raw_name: str, nd_mod) -> dict:
    """Match an identified food name against nd.FOODS: exact -> aliases -> typo-tolerant fuzzy search."""
    name = (raw_name or "").strip()
    if not name:
        return {"match_type": "none", "food": None, "candidates": []}

    lat = script_to_latin(name)
    q_norm = norm_text(lat or name)
    q_raw_low = name.lower()

    # 1. Exact English or localized match
    for f in nd_mod.FOODS:
        if q_norm and norm_text(f["name"]) == q_norm:
            return {"match_type": "exact", "food": f, "candidates": [f]}
        for lk in ("name_hi", "name_mr", "name_gu"):
            if q_raw_low == (f.get(lk) or "").lower().strip():
                return {"match_type": "exact", "food": f, "candidates": [f]}

    # 2. Aliases & culinary synonyms
    if q_norm in COMMON_DISH_ALIASES:
        fid = COMMON_DISH_ALIASES[q_norm]
        if fid in nd_mod.FOODS_BY_ID:
            return {"match_type": "alias", "food": nd_mod.FOODS_BY_ID[fid], "candidates": [nd_mod.FOODS_BY_ID[fid]]}
    if q_norm in nd_mod.LEGACY_ALIAS_IDS:
        fid = nd_mod.LEGACY_ALIAS_IDS[q_norm]
        if fid in nd_mod.FOODS_BY_ID:
            return {"match_type": "alias", "food": nd_mod.FOODS_BY_ID[fid], "candidates": [nd_mod.FOODS_BY_ID[fid]]}

    words = q_norm.split()
    mapped_words = [CULINARY_SYNONYMS.get(w, w).split()[0] for w in words]
    mapped_phrase = " ".join(mapped_words)
    if mapped_phrase in COMMON_DISH_ALIASES and COMMON_DISH_ALIASES[mapped_phrase] in nd_mod.FOODS_BY_ID:
        f = nd_mod.FOODS_BY_ID[COMMON_DISH_ALIASES[mapped_phrase]]
        return {"match_type": "alias", "food": f, "candidates": [f]}

    # 3. Typo-tolerant search across full dish DB
    hits, sugg = nd_mod.search_foods(nd_mod.FOODS, name)
    if hits:
        top = hits[0]
        top_norm = norm_text(top["name"])
        q_set, t_set = set(words), set(top_norm.split())
        sim = SequenceMatcher(None, q_norm, top_norm).ratio()
        exact_word_hit = q_norm in top_norm or top_norm in q_norm or (q_set and q_set <= t_set)
        if exact_word_hit or sim >= 0.72:
            return {"match_type": "fuzzy", "food": top, "candidates": hits[:5]}
        # Require at least one high-similarity word match for single-phrase typo recovery (e.g. 'chiken biryani')
        if q_set and t_set and all(any(SequenceMatcher(None, qw, tw).ratio() >= 0.75 for tw in t_set) for qw in q_set):
            return {"match_type": "fuzzy", "food": top, "candidates": hits[:5]}
        return {"match_type": "uncertain", "food": top, "candidates": hits[:5]}

    return {"match_type": "none", "food": None, "candidates": sugg[:5]}


def _match_with_alternatives(food_name: str, alternatives: list[str], nd_mod) -> dict:
    """Try primary food_name first, then each alternative for a good DB match."""
    primary = match_food_to_db(food_name, nd_mod)
    if primary["match_type"] in ("exact", "alias", "fuzzy") and primary["food"] is not None:
        return primary
    for alt in (alternatives or []):
        cand = match_food_to_db(alt, nd_mod)
        if cand["match_type"] in ("exact", "alias", "fuzzy") and cand["food"] is not None:
            return cand
    return primary


def scan_plate(image_data_url: str, nd_mod) -> dict:
    """Analyze a plate photo via multi-provider fallback, match DB or estimate via AI, and cache by hash."""
    clean_url, _mime, _raw, digest = ai_providers.normalize_image_input(image_data_url)
    if digest in _RESULT_CACHE:
        logger.info("Full plate scan cache hit: sha256=%s", digest[:12])
        return dict(_RESULT_CACHE[digest])

    detect = ai_providers.analyze_food_image(clean_url)
    provider_used = detect["provider_used"]

    if not detect["is_food"]:
        out = {
            "is_food": False,
            "food_name": "",
            "confidence": detect["confidence"],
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

    food_name = detect["food_name"]
    confidence = detect["confidence"]
    alternatives = detect.get("alternatives") or []

    match = _match_with_alternatives(food_name, alternatives, nd_mod)
    cands = [
        {"id": x["id"], "name": x["name"], "unit": x["unit"], "kcal": round(x["kcal"])}
        for x in (match.get("candidates") or [])[:4]
    ]

    if match["match_type"] in ("exact", "alias", "fuzzy") and match["food"] is not None:
        f = match["food"]
        nut = _db_nutrition_dict(f)
        flow_item = {
            "source": "db",
            "id": f["id"],
            "qty": 1.0,
            "detected_name": food_name,
            "confidence": confidence,
            "low_confidence": confidence < 0.7,
            "estimated_portion": nut["serving_size"],
            "estimated_calories": nut["calories"],
            "match_type": match["match_type"],
            "uncertain": False,
            "db_candidates": cands,
        }
        out = {
            "is_food": True,
            "food_name": f["name"],
            "confidence": confidence,
            "alternatives": alternatives,
            "nutrition": nut,
            "source": "database",
            "provider_used": provider_used,
            "items": [flow_item],
        }
    else:
        # Second text call through the same fallback chain for unmatched foods
        est = ai_providers.estimate_food_nutrition(food_name)
        nut = est["nutrition"]
        provider_used = est["provider_used"]
        flow_item = {
            "source": "ai",
            "id": "ai_" + (re.sub(r"[^a-z0-9]+", "_", food_name.lower()).strip("_") or "item"),
            "name": food_name,
            "detected_name": food_name,
            "qty": 1.0,
            "unit": nut["serving_size"],
            "estimated_portion": nut["serving_size"],
            "confidence": confidence,
            "low_confidence": confidence < 0.7,
            "estimated_calories": nut["calories"],
            "kcal": nut["kcal"],
            "protein": nut["protein"],
            "carbs": nut["carbs"],
            "fats": nut["fats"],
            "fiber": nut["fiber"],
            "vitc": nut["vitc"],
            "calcium": nut["calcium"],
            "iron": nut["iron"],
            "match_type": match["match_type"],
            "uncertain": bool(cands),
            "source_label": "Estimated by AI",
            "db_candidates": cands,
        }
        out = {
            "is_food": True,
            "food_name": food_name,
            "confidence": confidence,
            "alternatives": alternatives,
            "nutrition": nut,
            "source": "ai_estimate",
            "provider_used": provider_used,
            "items": [flow_item],
        }

    if len(_RESULT_CACHE) >= _MAX_RESULT_CACHE:
        _RESULT_CACHE.pop(next(iter(_RESULT_CACHE)))
    _RESULT_CACHE[digest] = dict(out)
    return out
