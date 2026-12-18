"""Single-request Gemini Food Vision scanner, DB matching (exact -> aliases -> fuzzy),
and sanity-checked AI nutrition estimates ("Approx. (AI estimate)") kept separate from DB.

Env vars:
  GEMINI_API_KEY      - Single Google AI Studio Auth Key (AQ....), sent via x-goog-api-key header.
  GEMINI_MODEL        - Free-tier multimodal model ID (default: gemini-3.8-flash).
  DEV_DISABLE_GEMINI  - Set "1" in offline tests to use deterministic stub instead of network.
"""

import base64
import hashlib
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.request

from indic_search import norm_text, script_to_latin, CULINARY_SYNONYMS

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)
try:
    from gemini_ai import get_configured_keys as _gai_keys, mask_key as _gai_mask
except Exception:
    _gai_keys = None
    _gai_mask = lambda k: "***"  # noqa: E731

logger = logging.getLogger("vision")

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
FALLBACK_VISION_MODELS = ["gemini-2.5-flash", "gemini-2.0-flash", "gemini-2.5-flash-lite"]
_DISCOVERED_MODELS = None
NUT_KEYS = ("kcal", "protein", "carbs", "fats", "fiber", "vitc", "calcium", "iron")

_PLACEHOLDER_MARKERS = ("your-", "your_", "xxxx", "paste-", "replace-", "placeholder", "example")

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

COMBOS = [{"key": "roti_sabji_rice", "label": "Roti, Sabji and Rice",
           "items": [{"id": "roti", "qty": 2}, {"id": "sabji", "qty": 1}, {"id": "rice", "qty": 1}]}]
SINGLES = ["veg_pulao", "veg_biryani", "fried_rice", "dal_khichdi", "rajma_rice", "chole_rice",
           "dal_rice", "masala_dosa", "idli_sambar", "poha", "pav_bhaji", "misal_pav"]


def candidates(foods_by_id):
    out = list(COMBOS)
    for fid in SINGLES:
        if fid in foods_by_id:
            f = foods_by_id[fid]
            out.append({"key": fid, "label": f["name"], "items": [{"id": fid, "qty": 1}]})
    return out


def _is_usable_key(val):
    cleaned = (val or "").strip()
    if len(cleaned) < 12:
        return False
    low = cleaned.lower()
    return not any(m in low for m in _PLACEHOLDER_MARKERS)


def get_gemini_key():
    """Return the configured primary GEMINI_API_KEY."""
    val = os.environ.get("GEMINI_API_KEY", "").strip()
    return val if _is_usable_key(val) else ""


def get_gemini_keys():
    """Collect configured Gemini API keys via gemini_ai.py failover helper + GEMINI_API_KEY."""
    keys = []
    seen = set()
    primary = get_gemini_key()
    if primary:
        seen.add(primary)
        keys.append(primary)
    if _gai_keys:
        for _lbl, k in _gai_keys():
            if k not in seen and _is_usable_key(k):
                seen.add(k)
                keys.append(k)
    return keys


def get_gemini_model():
    m = os.environ.get("GEMINI_MODEL", "").strip()
    return m or DEFAULT_GEMINI_MODEL


def _scrub_keys(text):
    return re.sub(r"(?:AIza[0-9A-Za-z_\-]{10,}|AQ\.[0-9A-Za-z_\-]{10,})", "***", str(text or ""))


def discover_vision_models(api_key, ignore_env=False):
    """Query available Gemini models once and pick valid free-tier vision models."""
    global _DISCOVERED_MODELS
    explicit = "" if ignore_env else os.environ.get("GEMINI_MODEL", "").strip()
    if explicit:
        return [explicit]
    if _DISCOVERED_MODELS is not None:
        return list(_DISCOVERED_MODELS)
    t0 = time.monotonic()
    try:
        req = urllib.request.Request(
            "https://generativelanguage.googleapis.com/v1beta/models",
            headers={"x-goog-api-key": api_key},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        avail = []
        for m in data.get("models") or []:
            methods = m.get("supportedGenerationMethods") or []
            if "generateContent" not in methods:
                continue
            mid = (m.get("name") or "").replace("models/", "")
            low = mid.lower()
            if "flash" in low and "thinking" not in low and "tts" not in low and "audio" not in low and "image" not in low:
                avail.append(mid)
        preferred = [m for m in FALLBACK_VISION_MODELS if m in avail]
        for m in avail:
            if m not in preferred:
                preferred.append(m)
        _DISCOVERED_MODELS = preferred[:3] if preferred else list(FALLBACK_VISION_MODELS)
        logger.info("[scan] model_discovery ms=%d models=%s", int((time.monotonic() - t0) * 1000), _DISCOVERED_MODELS)
    except Exception as exc:
        logger.warning("[scan] model_discovery failed ms=%d err=%s", int((time.monotonic() - t0) * 1000), type(exc).__name__)
        _DISCOVERED_MODELS = list(FALLBACK_VISION_MODELS)
    return list(_DISCOVERED_MODELS)


def _detect_mime(image_bytes):
    if image_bytes[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if image_bytes[:4] == b"\x89PNG":
        return "image/png"
    if image_bytes[:4] == b"RIFF" and image_bytes[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def _call_gemini_once(api_key, model, contents, timeout=15):
    """Make strictly ONE REST call using x-goog-api-key header (no URL query key, no search grounding)."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = json.dumps({
        "contents": contents,
        "generationConfig": {
            "temperature": 0.2,
            "maxOutputTokens": 1500,
            "responseMimeType": "application/json",
        },
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    return "".join(p.get("text", "") for p in parts).strip()


def validate_per_100g(raw_dict):
    """Validate approximate per-100g nutrition dict. Accepts calories/fat/vitamin_c aliases and null unknowns."""
    if not isinstance(raw_dict, dict):
        return None
    normalized = dict(raw_dict)
    if "kcal" not in normalized and "calories" in normalized:
        normalized["kcal"] = normalized["calories"]
    if "fats" not in normalized and "fat" in normalized:
        normalized["fats"] = normalized["fat"]
    if "vitc" not in normalized and "vitamin_c" in normalized:
        normalized["vitc"] = normalized["vitamin_c"]

    clean = {}
    bounds = {
        "kcal": (0.0, 900.0),
        "protein": (0.0, 100.0),
        "carbs": (0.0, 100.0),
        "fats": (0.0, 100.0),
        "fiber": (0.0, 60.0),
        "vitc": (0.0, 500.0),
        "calcium": (0.0, 1500.0),
        "iron": (0.0, 60.0),
    }
    optional_null = {"fiber", "vitc", "calcium", "iron"}
    for k in NUT_KEYS:
        val = normalized.get(k)
        if val is None:
            if k in optional_null:
                clean[k] = None
                continue
            val = 0.0
        try:
            v = float(val)
        except (TypeError, ValueError):
            return None
        lo, hi = bounds[k]
        if v < lo or v > hi or v != v:  # catches negative, above-physical-max, NaN
            return None
        clean[k] = round(v, 2)

    macro_mass = clean["protein"] + clean["carbs"] + clean["fats"]
    if macro_mass > 105.0:
        return None
    macro_kcal = clean["protein"] * 4.0 + clean["carbs"] * 4.0 + clean["fats"] * 9.0
    if clean["kcal"] <= 0.0 and macro_mass > 2.0:
        return None
    if clean["kcal"] > 0.0 and macro_kcal > 0.0:
        if abs(macro_kcal - clean["kcal"]) > max(180.0, 0.75 * max(clean["kcal"], macro_kcal)):
            return None
    return clean


def scale_per_100g(per_100g, grams):
    factor = max(5.0, min(1500.0, float(grams))) / 100.0
    return {k: round((per_100g.get(k) or 0.0) * factor, 2) for k in NUT_KEYS}


def _extract_serving_grams(unit_str):
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:g|gm|grams|ml)\b", unit_str or "", re.I)
    return float(m.group(1)) if m else None


def _estimate_db_qty(estimated_grams, unit_str):
    if not estimated_grams or estimated_grams <= 0:
        return 1.0
    srv_g = _extract_serving_grams(unit_str)
    if not srv_g or srv_g <= 0:
        return 1.0
    raw = estimated_grams / srv_g
    stepped = round(raw * 2.0) / 2.0
    return max(0.5, min(10.0, stepped))


def match_food_to_db(raw_name, nd_mod):
    """
    Match an identified food name against nd.FOODS:
      1) Exact English or HI/MR/GU localized name match
      2) Known dish aliases (COMMON_DISH_ALIASES / CULINARY_SYNONYMS / LEGACY_ALIAS_IDS)
      3) Fuzzy search via nd.search_foods()
    Returns: {"match_type": "exact"|"alias"|"fuzzy"|"uncertain"|"none", "food": dict|None, "candidates": list}
    """
    name = (raw_name or "").strip()
    if not name:
        return {"match_type": "none", "food": None, "candidates": []}

    lat = script_to_latin(name)
    q_norm = norm_text(lat or name)
    q_raw_low = name.lower()

    # 1. Exact English / localized match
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

    # Expand multi-word alias lookup cleanly
    words = q_norm.split()
    mapped_words = [CULINARY_SYNONYMS.get(w, w).split()[0] for w in words]
    mapped_phrase = " ".join(mapped_words)
    if mapped_phrase in COMMON_DISH_ALIASES and COMMON_DISH_ALIASES[mapped_phrase] in nd_mod.FOODS_BY_ID:
        f = nd_mod.FOODS_BY_ID[COMMON_DISH_ALIASES[mapped_phrase]]
        return {"match_type": "alias", "food": f, "candidates": [f]}

    # 3. Fuzzy search across all 4,499 dishes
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


def _parse_gemini_json(raw_text):
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw_text or "").strip(), flags=re.IGNORECASE | re.DOTALL)
    # Try object first, then legacy array
    try:
        parsed = json.loads(cleaned)
    except Exception:
        m = re.search(r"(\{.*\}|\[.*\])", cleaned, flags=re.DOTALL)
        if not m:
            raise ValueError("No JSON object or array in Gemini response")
        parsed = json.loads(m.group(1))
    return parsed


def _build_detected_items_from_parsed(parsed, nd_mod):
    if isinstance(parsed, list):
        # Support array format gracefully
        status = "ok"
        reason = ""
        raw_items = parsed
    elif isinstance(parsed, dict):
        status = str(parsed.get("status", "ok")).strip().lower()
        reason = str(parsed.get("reason", "")).strip()
        raw_items = parsed.get("items") or []
    else:
        raise ValueError("Unexpected JSON root type")

    if status in ("blurry", "not_food", "unclear", "none") or not raw_items:
        return {"ok": False, "code": "no_food", "reason": reason or "No clear food item detected in the photo.",
                "items": [], "skipped_items": []}

    resolved = []
    skipped = []
    for entry in raw_items[:15]:
        if not isinstance(entry, dict):
            continue
        raw_name = str(entry.get("name") or entry.get("label") or "").strip()[:80]
        if not raw_name:
            continue
        closest_ds = str(entry.get("closest_dataset_name") or "").strip()[:80]
        try:
            est_g = float(entry.get("estimated_grams") or entry.get("grams") or 100.0)
        except (TypeError, ValueError):
            est_g = 100.0
        est_g = max(5.0, min(1500.0, est_g))
        try:
            conf = max(0.05, min(0.99, float(entry.get("confidence", 0.75))))
        except (TypeError, ValueError):
            conf = 0.75

        m = match_food_to_db(closest_ds, nd_mod) if closest_ds else {"match_type": "none", "food": None, "candidates": []}
        if m["match_type"] not in ("exact", "alias", "fuzzy") or m["food"] is None:
            m = match_food_to_db(raw_name, nd_mod)
        mtype = m["match_type"]
        if mtype in ("exact", "alias", "fuzzy") and m["food"] is not None:
            f = m["food"]
            resolved.append({
                "source": "db",
                "id": f["id"],
                "qty": _estimate_db_qty(est_g, f["unit"]),
                "detected_name": raw_name,
                "confidence": round(conf, 2),
                "low_confidence": conf < 0.7,
                "match_type": mtype,
                "uncertain": False,
                "db_candidates": [{"id": x["id"], "name": x["name"], "unit": x["unit"], "kcal": round(x["kcal"])}
                                  for x in m["candidates"][:4]],
            })
            continue

        # Uncertain match OR not found in DB: validate AI per_100g carefully
        per100 = validate_per_100g(entry.get("per_100g"))
        if per100 is not None:
            serv = scale_per_100g(per100, est_g)
            item = {
                "source": "ai",
                "id": "ai_" + (re.sub(r"[^a-z0-9]+", "_", raw_name.lower()).strip("_") or "item"),
                "name": raw_name,
                "detected_name": raw_name,
                "qty": 1.0,
                "grams": round(est_g, 1),
                "unit": f"~{int(round(est_g))} g",
                "per_100g": per100,
                "confidence": round(conf, 2),
                "low_confidence": conf < 0.7,
                "match_type": mtype,
                "uncertain": mtype == "uncertain",
                "source_label": "Approx. (AI estimate)",
                "db_candidates": [{"id": x["id"], "name": x["name"], "unit": x["unit"], "kcal": round(x["kcal"])}
                                  for x in m["candidates"][:4]],
            }
            item.update(serv)
            resolved.append(item)
        else:
            skipped.append({"name": raw_name, "reason": "Unrealistic or missing nutrition estimate",
                            "db_candidates": [{"id": x["id"], "name": x["name"], "unit": x["unit"]}
                                              for x in m["candidates"][:4]]})

    if not resolved and not skipped:
        return {"ok": False, "code": "no_food", "reason": "No clear food detected.", "items": [], "skipped_items": []}
    return {"ok": True, "code": "ok", "items": resolved, "skipped_items": skipped}


def _demo_detect(image_bytes, filename, foods_by_id):
    cands = candidates(foods_by_id)
    tokens = set(re.sub(r"[^a-z]+", " ", (filename or "").lower()).split())
    for c in cands:
        if set(c["key"].split("_")) <= tokens:
            return [dict(c, confidence=0.93)] + [dict(x, confidence=0.3) for x in cands if x is not c][:6]
    h = int(hashlib.sha256(image_bytes).hexdigest(), 16)
    k = h % len(cands)
    ordered = cands[k:] + cands[:k]
    top = 0.55 + (h % 40) / 100.0
    return [dict(c, confidence=round(max(0.05, top - i * 0.09), 2)) for i, c in enumerate(ordered[:7])]


def _dataset_hints(nd_mod, max_names=120):
    seen = set()
    names = []
    for k in COMMON_DISH_ALIASES:
        if k not in seen:
            seen.add(k)
            names.append(k)
    for f in getattr(nd_mod, "FOODS", [])[:400]:
        nm = (f.get("name") or "").strip()
        if nm and nm.lower() not in seen:
            seen.add(nm.lower())
            names.append(nm)
        if len(names) >= max_names:
            break
    return ", ".join(names)


def scan_plate(image_bytes, filename, nd_mod):
    """
    Scan a food plate with JSON-only Gemini call (15s per-call timeout, max 1 retry, no search grounding).
    Returns:
      {"mode": "ai"|"demo"|"error", "ok": bool, "code": str, "status_http": int,
       "message": str, "items": list, "skipped_items": list, "demo_cands": list}
    """
    t0 = time.monotonic()
    keys = get_gemini_keys()
    if os.environ.get("DEV_DISABLE_GEMINI") == "1" or not keys:
        cands = _demo_detect(image_bytes, filename, nd_mod.FOODS_BY_ID)
        logger.info("[scan] demo_mode ms=%d", int((time.monotonic() - t0) * 1000))
        return {"mode": "demo", "ok": True, "code": "ok", "status_http": 200, "message": "",
                "items": [{"source": "db", "id": it["id"], "qty": it["qty"], "uncertain": False} for it in cands[0]["items"]],
                "skipped_items": [], "demo_cands": cands}

    dish_hints = _dataset_hints(nd_mod)
    prompt = (
        "Analyze this meal/food image carefully.\n"
        "If the image is too blurry to identify, unreadable, or contains NO food or drink, respond with:\n"
        '{"status":"blurry","reason":"short explanation","items":[]} or {"status":"not_food","reason":"short explanation","items":[]}.\n\n'
        "Otherwise identify EVERY distinct food or beverage item on the plate/table (e.g. every bowl/bread/side in a thali) and return ONLY valid JSON matching:\n"
        "{\n"
        '  "status": "ok",\n'
        '  "items": [\n'
        "    {\n"
        '      "name": "common dish name (e.g. Roti, Paneer Bhurji, Banana, Dal)",\n'
        '      "closest_dataset_name": "best matching name from known dishes list or null",\n'
        '      "estimated_grams": 120,\n'
        '      "confidence": 0.9,\n'
        '      "per_100g": {\n'
        '        "calories": 150, "protein": 6.0, "carbs": 20.0, "fat": 5.0,\n'
        '        "fiber": 2.0, "calcium": 40.0, "iron": 1.2, "vitamin_c": 5.0\n'
        "      }\n"
        "    }\n"
        "  ]\n"
        "}\n"
        f"Known Indian/common dataset dish names: {dish_hints}.\n"
        "Rules: use null for unknown micronutrients (never guess 0 when unknown), realistic positive values per 100g (calories <= 900, protein+carbs+fat <= 100g), single-plate estimated_grams."
    )
    b64 = base64.b64encode(image_bytes).decode("ascii")
    contents = [{
        "parts": [
            {"text": prompt},
            {"inline_data": {"mime_type": _detect_mime(image_bytes), "data": b64}},
        ]
    }]

    models = discover_vision_models(keys[0])
    # Max 1 retry (2 attempts total), 15s per Gemini call, <= 55s total server wait
    attempts = [(keys[0], models[0])]
    if len(keys) > 1:
        attempts.append((keys[1], models[0]))
    elif len(models) > 1:
        attempts.append((keys[0], models[1]))
    else:
        attempts.append((keys[0], models[0]))

    raw_text = ""
    last_err = None
    attempt_idx = 0
    tried = set()
    while attempt_idx < 2 and (time.monotonic() - t0 <= 50.0):
        api_key, model = attempts[min(attempt_idx, len(attempts) - 1)]
        tried.add((api_key, model))
        attempt_idx += 1
        t_call = time.monotonic()
        try:
            raw_text = _call_gemini_once(api_key, model, contents, timeout=15)
            logger.info("[scan] gemini_ok attempt=%d model=%s key=%s ms=%d", attempt_idx, model, _gai_mask(api_key), int((time.monotonic() - t_call) * 1000))
            last_err = None
            break
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", errors="ignore")
            except Exception:
                pass
            safe_body = _scrub_keys(body)[:400]
            low = body.lower()
            logger.warning("[scan] gemini_http_err attempt=%d model=%s exc=%s status=%s body=%s ms=%d",
                           attempt_idx, model, type(exc).__name__, exc.code, safe_body, int((time.monotonic() - t_call) * 1000))
            if exc.code == 429 or any(k in low for k in ("resource_exhausted", "quota", "rate limit")):
                last_err = {"mode": "error", "ok": False, "code": "quota", "status_http": 429,
                            "detail": f"HTTP {exc.code}: {safe_body}",
                            "message": "Scan limit reached, try later", "items": [], "skipped_items": [], "demo_cands": []}
                if len(keys) > 1 and attempt_idx == 1:
                    continue
                return last_err
            if exc.code in (401, 403) or ("key" in low and exc.code == 400):
                last_err = {"mode": "error", "ok": False, "code": "auth", "status_http": 502,
                            "detail": f"HTTP {exc.code}: {safe_body}",
                            "message": "Food scanner is unavailable right now. Please search for your dish manually.",
                            "items": [], "skipped_items": [], "demo_cands": []}
                if len(keys) > 1 and attempt_idx == 1:
                    continue
                return last_err
            if exc.code == 404 or any(k in low for k in ("not found", "not supported for generatecontent", "deprecated")):
                last_err = {"mode": "error", "ok": False, "code": "model_not_found", "status_http": 502,
                            "detail": f"HTTP {exc.code} model={model}: {safe_body}",
                            "message": "Could not scan photo right now. Please try again or search manually.",
                            "items": [], "skipped_items": [], "demo_cands": []}
                if attempt_idx == 1:
                    disc = discover_vision_models(api_key, ignore_env=True)
                    alt = next((m for m in disc if (api_key, m) not in tried), None)
                    if alt:
                        attempts = [(api_key, model), (api_key, alt)]
                        continue
                return last_err
            last_err = {"mode": "error", "ok": False, "code": "http", "status_http": 502,
                        "detail": f"HTTP {exc.code}: {safe_body}",
                        "message": "Could not scan photo right now. Please try again or search manually.",
                        "items": [], "skipped_items": [], "demo_cands": []}
            if exc.code >= 500 and attempt_idx == 1:
                continue
            return last_err
        except (TimeoutError, urllib.error.URLError) as exc:
            reason = _scrub_keys(getattr(exc, "reason", exc))
            low_r = reason.lower()
            is_to = isinstance(exc, TimeoutError) or "timed out" in low_r or "timeout" in low_r
            logger.warning("[scan] gemini_net_err attempt=%d model=%s exc=%s timeout=%s reason=%s ms=%d",
                           attempt_idx, model, type(exc).__name__, is_to, reason[:300], int((time.monotonic() - t_call) * 1000))
            if is_to:
                last_err = {"mode": "error", "ok": False, "code": "timeout", "status_http": 504,
                            "detail": f"{type(exc).__name__}: {reason[:300]}",
                            "message": "Scan timed out. Please try again or search manually.",
                            "items": [], "skipped_items": [], "demo_cands": []}
            else:
                last_err = {"mode": "error", "ok": False, "code": "network", "status_http": 502,
                            "detail": f"{type(exc).__name__}: {reason[:300]}",
                            "message": "Network error while scanning photo. Please try again.",
                            "items": [], "skipped_items": [], "demo_cands": []}
            if attempt_idx == 1:
                continue
            return last_err
        except Exception as exc:
            err_txt = _scrub_keys(exc)[:300]
            logger.warning("[scan] gemini_err attempt=%d model=%s exc=%s msg=%s", attempt_idx, model, type(exc).__name__, err_txt)
            last_err = {"mode": "error", "ok": False, "code": "network", "status_http": 502,
                        "detail": f"{type(exc).__name__}: {err_txt}",
                        "message": "Could not scan photo right now. Please try again.",
                        "items": [], "skipped_items": [], "demo_cands": []}
            return last_err

    if last_err is not None:
        return last_err

    try:
        t_parse = time.monotonic()
        parsed = _parse_gemini_json(raw_text)
        res = _build_detected_items_from_parsed(parsed, nd_mod)
        logger.info("[scan] parse_match ms=%d total_ms=%d", int((time.monotonic() - t_parse) * 1000), int((time.monotonic() - t0) * 1000))
    except Exception:
        return {"mode": "error", "ok": False, "code": "bad_json", "status_http": 502,
                "message": "Could not read scan result. Please Scan Again or search for your dish.",
                "items": [], "skipped_items": [], "demo_cands": []}

    if not res["ok"]:
        return {"mode": "ai", "ok": False, "code": "no_food", "status_http": 200,
                "message": res["reason"], "items": [], "skipped_items": res["skipped_items"], "demo_cands": []}

    return {"mode": "ai", "ok": True, "code": "ok", "status_http": 200, "message": "",
            "items": res["items"], "skipped_items": res["skipped_items"], "demo_cands": []}
