"""Groq Food Vision scanner and DB matching (exact -> aliases -> fuzzy).

Env vars:
  GROQ_API_KEY       - Groq API key (read exclusively on server from os.environ).
  GROQ_VISION_MODEL  - Vision model ID (default: qwen/qwen3.6-27b).
"""

import base64
import binascii
import json
import logging
import os
import re

import requests

from indic_search import CULINARY_SYNONYMS, norm_text, script_to_latin

logger = logging.getLogger(__name__)

GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"
DEFAULT_GROQ_VISION_MODEL = "qwen/qwen3.6-27b"
FALLBACK_VISION_MODELS = (
    "qwen/qwen3.8-27b",
    "meta-llama/llama-4-scout-17b-16e-instruct",
    "meta-llama/llama-4-maverick-17b-128e-instruct",
)
MAX_IMAGE_BYTES = 10 * 1024 * 1024

_DATA_URL_RE = re.compile(r"^data:image/[a-zA-Z0-9.+-]+;base64,([A-Za-z0-9+/=\s]+)$", re.IGNORECASE)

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


def get_groq_key():
    """Return GROQ_API_KEY from environment without exposing or logging it."""
    return os.environ.get("GROQ_API_KEY", "").strip().strip('"').strip("'").strip()


def get_groq_model():
    """Return configured Groq vision model ID."""
    return os.environ.get("GROQ_VISION_MODEL", "").strip() or DEFAULT_GROQ_VISION_MODEL


def _scrub_secret(text, api_key=""):
    out = re.sub(r"gsk_[A-Za-z0-9_-]+", "[REDACTED_KEY]", str(text or ""))
    if api_key and api_key in out:
        out = out.replace(api_key, "[REDACTED_KEY]")
    return out[:300]


def validate_data_url(data_url):
    """Validate a base64 data:image/ URL and return a cleaned data URL, or raise ValueError."""
    if not isinstance(data_url, str):
        raise ValueError("Image payload must be a data URL string")
    cleaned = data_url.strip()
    if not cleaned.lower().startswith("data:image/"):
        raise ValueError("Image must be a valid data:image/ URL")
    match = _DATA_URL_RE.match(cleaned)
    if not match:
        raise ValueError("Image must be a base64 data:image/ URL")
    b64_data = re.sub(r"\s+", "", match.group(1))
    try:
        raw_bytes = base64.b64decode(b64_data, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Invalid base64 image data") from exc
    if not raw_bytes:
        raise ValueError("Empty image data")
    if len(raw_bytes) > MAX_IMAGE_BYTES:
        raise ValueError("Image exceeds 10 MB limit")
    header = cleaned.split(",", 1)[0]
    return f"{header},{b64_data}"


def _extract_serving_grams(unit_str):
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:g|gm|grams|ml)\b", unit_str or "", re.I)
    return float(m.group(1)) if m else None


def _estimate_qty_from_portion(portion_str, unit_str):
    """Estimate serving multiplier cleanly from portion text such as '2 rotis' or '180g'."""
    txt = (portion_str or "").strip()
    if not txt:
        return 1.0
    m_g = re.search(r"(\d+(?:\.\d+)?)\s*(?:g|gm|grams|ml)\b", txt, re.I)
    srv_g = _extract_serving_grams(unit_str)
    if m_g and srv_g and srv_g > 0:
        stepped = round((float(m_g.group(1)) / srv_g) * 2.0) / 2.0
        return max(0.5, min(10.0, stepped))
    m_cnt = re.match(r"^\s*(\d+(?:\.\d+)?)\s+[a-zA-Z]", txt)
    if m_cnt and ("piece" in (unit_str or "").lower() or "roti" in (unit_str or "").lower() or "slice" in (unit_str or "").lower()):
        stepped = round(float(m_cnt.group(1)) * 2.0) / 2.0
        return max(0.5, min(10.0, stepped))
    return 1.0


def match_food_to_db(raw_name, nd_mod):
    """Match an identified food name against nd.FOODS: exact -> aliases -> fuzzy search."""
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
            f = nd_mod.FOODS_BY_ID[fid]
            return {"match_type": "alias", "food": f, "candidates": [f]}
    if q_norm in nd_mod.LEGACY_ALIAS_IDS:
        fid = nd_mod.LEGACY_ALIAS_IDS[q_norm]
        if fid in nd_mod.FOODS_BY_ID:
            f = nd_mod.FOODS_BY_ID[fid]
            return {"match_type": "alias", "food": f, "candidates": [f]}

    words = q_norm.split()
    mapped_words = [CULINARY_SYNONYMS.get(w, w).split()[0] for w in words]
    mapped_phrase = " ".join(mapped_words)
    if mapped_phrase in COMMON_DISH_ALIASES and COMMON_DISH_ALIASES[mapped_phrase] in nd_mod.FOODS_BY_ID:
        f = nd_mod.FOODS_BY_ID[COMMON_DISH_ALIASES[mapped_phrase]]
        return {"match_type": "alias", "food": f, "candidates": [f]}

    # 3. Fuzzy search across the full database
    hits, sugg = nd_mod.search_foods(nd_mod.FOODS, name)
    if hits:
        top = hits[0]
        top_norm = norm_text(top["name"])
        q_set, t_set = set(words), set(top_norm.split())
        exact_word_hit = q_norm in top_norm or top_norm in q_norm or (q_set and q_set <= t_set)
        if exact_word_hit:
            return {"match_type": "fuzzy", "food": top, "candidates": hits[:5]}
        return {"match_type": "uncertain", "food": top, "candidates": hits[:5]}

    return {"match_type": "none", "food": None, "candidates": sugg[:5]}


def _parse_json_content(raw_text):
    # Strip Qwen reasoning blocks (<think>...</think>) and markdown code fences before extracting JSON
    no_think = re.sub(r"(?is)<think>.*?</think>", "", raw_text or "").strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", no_think, flags=re.IGNORECASE | re.DOTALL)
    try:
        parsed = json.loads(cleaned)
    except Exception:
        m = re.search(r"(\{.*\})", cleaned, flags=re.DOTALL)
        if not m:
            raise ValueError("No JSON object in model response")
        parsed = json.loads(m.group(1))
    if not isinstance(parsed, dict):
        raise ValueError("Model response JSON root must be an object")
    return parsed


def _build_items(parsed, nd_mod):
    is_food = bool(parsed.get("is_food"))
    raw_items = parsed.get("items") or []
    if not is_food or not isinstance(raw_items, list) or not raw_items:
        return {"is_food": False, "items": [], "skipped_items": []}

    resolved = []
    skipped = []
    for entry in raw_items[:15]:
        if not isinstance(entry, dict):
            continue
        raw_name = str(entry.get("name") or "").strip()[:80]
        if not raw_name:
            continue
        try:
            conf = max(0.0, min(1.0, float(entry.get("confidence", 0.75))))
        except (TypeError, ValueError):
            conf = 0.75
        cuisine = str(entry.get("cuisine") or "").strip()[:50]
        portion = str(entry.get("estimated_portion") or "").strip()[:60]
        try:
            est_kcal = float(entry.get("estimated_calories", 0))
        except (TypeError, ValueError):
            est_kcal = -1.0

        m = match_food_to_db(raw_name, nd_mod)
        mtype = m["match_type"]
        cands = [{"id": x["id"], "name": x["name"], "unit": x["unit"], "kcal": round(x["kcal"])}
                 for x in m["candidates"][:4]]

        if mtype in ("exact", "alias", "fuzzy") and m["food"] is not None:
            f = m["food"]
            resolved.append({
                "source": "db",
                "id": f["id"],
                "qty": _estimate_qty_from_portion(portion, f["unit"]),
                "detected_name": raw_name,
                "confidence": round(conf, 2),
                "cuisine": cuisine,
                "estimated_portion": portion,
                "estimated_calories": round(max(0.0, est_kcal), 1) if est_kcal >= 0 else round(f["kcal"]),
                "match_type": mtype,
                "uncertain": False,
                "db_candidates": cands,
            })
            continue

        # Validate estimated calories for unmatched / uncertain AI estimates (no negative or impossible numbers)
        if est_kcal != est_kcal or est_kcal < 0.0 or est_kcal > 3000.0:
            skipped.append({"name": raw_name, "reason": "Unrealistic or missing calorie estimate", "db_candidates": cands})
            continue

        resolved.append({
            "source": "ai",
            "id": "ai_" + (re.sub(r"[^a-z0-9]+", "_", raw_name.lower()).strip("_") or "item"),
            "name": raw_name,
            "detected_name": raw_name,
            "qty": 1.0,
            "unit": portion or "1 serving",
            "estimated_portion": portion or "1 serving",
            "cuisine": cuisine,
            "confidence": round(conf, 2),
            "estimated_calories": round(est_kcal, 1),
            "kcal": round(est_kcal, 1),
            "protein": 0.0,
            "carbs": 0.0,
            "fats": 0.0,
            "fiber": 0.0,
            "vitc": 0.0,
            "calcium": 0.0,
            "iron": 0.0,
            "match_type": mtype,
            "uncertain": mtype == "uncertain",
            "source_label": "Approx. (AI estimate)",
            "db_candidates": cands,
        })

    if not resolved and not skipped:
        return {"is_food": False, "items": [], "skipped_items": []}
    return {"is_food": True, "items": resolved, "skipped_items": skipped}


def _candidate_models():
    primary = get_groq_model()
    seen = []
    for m in (primary, *FALLBACK_VISION_MODELS):
        if m and m not in seen:
            seen.append(m)
    return seen


def _call_groq_once(api_key, model, clean_url, prompt, use_json_mode=True):
    payload = {
        "model": model,
        "temperature": 0.2,
        "max_completion_tokens": 1024,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": clean_url}},
                ],
            }
        ],
    }
    if use_json_mode:
        payload["response_format"] = {"type": "json_object"}
    return requests.post(
        GROQ_CHAT_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json=payload,
        timeout=60,
    )


def _discover_vision_models(api_key):
    """Query Groq /models once when hardcoded vision IDs are rejected, preferring Qwen/Llama-4 vision models."""
    try:
        r = requests.get(
            "https://api.groq.com/openai/v1/models",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=15,
        )
        r.raise_for_status()
        data = r.json().get("data") or []
    except Exception:
        return []
    ids = [str(m.get("id") or "") for m in data if isinstance(m, dict) and m.get("active", True)]
    candidates = [
        mid for mid in ids
        if mid and any(k in mid.lower() for k in ("qwen3.8", "qwen3.6", "llama-4", "vision", "vl", "maverick", "scout"))
        and not any(bad in mid.lower() for bad in ("whisper", "tts", "guard", "embed"))
    ]
    return candidates[:4]


def scan_plate(image_data_url, nd_mod):
    """Identify foods on a plate using Groq Vision API (JSON output with safe fallback)."""
    clean_url = validate_data_url(image_data_url)
    api_key = get_groq_key()
    if not api_key:
        raise RuntimeError("GROQ_API_KEY is not configured")

    prompt = (
        "Identify all food items in this photo, with special attention to Indian dishes "
        "(dosa, idli, biryani, paneer dishes, dal, roti, poha, vada pav, sabzi, rice, chai, etc.). "
        "Return ONLY valid JSON matching this exact structure:\n"
        '{"is_food": true, "items": [{"name": "", "confidence": 0.0, "cuisine": "", '
        '"estimated_portion": "", "estimated_calories": 0}]}\n'
        "Rules: confidence must be between 0.0 and 1.0; estimated_calories must be a realistic "
        "non-negative integer for the visible portion. If there is no food in the photo, return "
        '{"is_food": false, "items": []}.'
    )

    last_exc = None
    tried = set()
    models_to_try = list(_candidate_models())
    discovered_done = False

    idx = 0
    while idx < len(models_to_try):
        model = models_to_try[idx]
        idx += 1
        if model in tried:
            continue
        tried.add(model)

        resp = _call_groq_once(api_key, model, clean_url, prompt, use_json_mode=True)
        # Check HTTP errors explicitly so retired/unsupported model IDs can cleanly fail over
        status = getattr(resp, "status_code", 200)
        if isinstance(status, int) and status >= 400:
            body_low = str(getattr(resp, "text", "") or "").lower()
            if status == 400 and any(k in body_low for k in ("response_format", "json_object", "json_validate")):
                logger.warning("Groq model=%s rejected json_object (%s); retrying without response_format", model, _scrub_secret(body_low, api_key))
                resp = _call_groq_once(api_key, model, clean_url, prompt, use_json_mode=False)
                status = getattr(resp, "status_code", 200)
            if isinstance(status, int) and status >= 400:
                body_txt = _scrub_secret(getattr(resp, "text", "") or "", api_key)
                logger.warning("Groq request failed model=%s status=%s body=%s", model, status, body_txt)
                if status in (401, 403, 429):
                    resp.raise_for_status()
                if status in (400, 404):
                    try:
                        resp.raise_for_status()
                    except Exception as exc:
                        last_exc = exc
                        if not discovered_done and idx >= len(models_to_try):
                            discovered_done = True
                            for dm in _discover_vision_models(api_key):
                                if dm not in tried:
                                    models_to_try.append(dm)
                        continue
                resp.raise_for_status()
        else:
            resp.raise_for_status()

        data = resp.json()
        content = (data.get("choices") or [{}])[0].get("message", {}).get("content", "")
        parsed = _parse_json_content(content)
        return _build_items(parsed, nd_mod)

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("No Groq vision model succeeded")
