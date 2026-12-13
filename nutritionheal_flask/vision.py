"""Food detection with 2-3 Gemini AI models + multi-key failover (stdlib urllib)
and deterministic offline demo fallback.

Keep the signature of detect() and return the same list shape:
  [{"key", "label", "confidence": 0..1, "items": [{"id": food_id, "qty": number}]}, ...]
sorted by confidence (highest first).
"""

import base64
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request

DEFAULT_GEMINI_MODELS = [
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
]

_PLACEHOLDER_MARKERS = ("your-", "your_", "xxxx", "paste-", "replace-", "placeholder", "example")

_DEAD_KEYS = {}       # api_key -> reason
_DEAD_MODELS = {}     # model -> reason
_COOLDOWN_KEYS = {}   # api_key -> (until_ts, reason)
_COOLDOWN_PAIRS = {}  # (api_key, model) -> (until_ts, reason)

COMBOS = [{"key": "roti_sabji_rice", "label": "Roti, Sabji and Rice",
           "items": [{"id": "roti", "qty": 2}, {"id": "sabji", "qty": 1}, {"id": "rice", "qty": 1}]}]
SINGLES = ["veg_pulao", "veg_biryani", "fried_rice", "dal_khichdi", "rajma_rice", "chole_rice",
           "dal_rice", "masala_dosa", "idli_sambar", "poha", "pav_bhaji", "misal_pav"]


def candidates(foods_by_id):
    out = list(COMBOS)
    for fid in SINGLES:
        f = foods_by_id[fid]
        out.append({"key": fid, "label": f["name"], "items": [{"id": fid, "qty": 1}]})
    return out


def _is_usable_key(val):
    cleaned = (val or "").strip()
    if len(cleaned) < 12:
        return False
    low = cleaned.lower()
    return not any(m in low for m in _PLACEHOLDER_MARKERS)


def get_gemini_models(override=None):
    raw = []
    if override:
        raw.extend(str(m).strip() for m in override if str(m).strip())
    else:
        env_val = os.environ.get("GEMINI_MODELS", "").strip()
        if env_val:
            raw.extend(p.strip() for p in env_val.split(",") if p.strip())
        else:
            raw.extend(DEFAULT_GEMINI_MODELS)
    seen, out = set(), []
    for m in raw:
        if m not in seen:
            seen.add(m)
            out.append(m)
    return out or list(DEFAULT_GEMINI_MODELS)


def get_gemini_keys(extra_keys=None):
    raw = []
    if extra_keys:
        raw.extend(str(k).strip() for k in extra_keys if k and str(k).strip())
    multi = os.environ.get("GEMINI_API_KEYS", "").strip()
    if multi:
        raw.extend(p.strip() for p in multi.split(",") if p.strip())
    for var in ("GEMINI_API_KEY", "GEMINI_API_KEY_1", "GEMINI_API_KEY_2", "GEMINI_API_KEY_3", "GOOGLE_API_KEY"):
        val = os.environ.get(var, "").strip()
        if val:
            raw.append(val)
    seen, keys = set(), []
    for k in raw:
        if k not in seen and _is_usable_key(k):
            seen.add(k)
            keys.append(k)
    return keys


def reset_failover_cache():
    _DEAD_KEYS.clear()
    _DEAD_MODELS.clear()
    _COOLDOWN_KEYS.clear()
    _COOLDOWN_PAIRS.clear()


def _detect_mime(image_bytes):
    if image_bytes[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if image_bytes[:4] == b"\x89PNG":
        return "image/png"
    if image_bytes[:4] == b"RIFF" and image_bytes[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def _classify_http_error(status_code, body_text):
    low = (body_text or "").lower()
    if status_code in (401, 403) or any(
        t in low for t in ("api key expired", "api_key_invalid", "api key not valid", "invalid api key", "permission denied")
    ):
        return "key_dead", f"HTTP {status_code}: API key expired or invalid"
    if status_code == 400 and "key" in low:
        return "key_dead", "HTTP 400: API key invalid"
    if status_code == 404 or any(
        t in low for t in ("not found", "deprecated", "retired", "no longer available", "not supported for generatecontent")
    ):
        return "model_dead", f"HTTP {status_code}: Model expired/unavailable"
    if status_code == 429 or any(t in low for t in ("resource_exhausted", "quota", "rate limit")):
        return "rate_limit", "HTTP 429: Quota or rate limit reached"
    return "transient", f"HTTP {status_code}: Service unavailable"


def _call_gemini_rest(api_key, model, contents, timeout=12):
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = json.dumps({
        "contents": contents,
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 600},
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    return "".join(p.get("text", "") for p in parts).strip()


def generate_with_failover(contents, models=None, extra_keys=None, timeout=12):
    """
    Call Gemini REST API across 2-3+ models and backup API keys.

    Returns dict: {"ok": bool, "text": str, "model": str, "key_index": int, "attempts": list, "error": str}
    """
    model_list = get_gemini_models(models)
    key_list = get_gemini_keys(extra_keys)
    if not key_list:
        return {"ok": False, "text": "", "model": "", "key_index": -1, "attempts": [],
                "error": "No Gemini API keys configured."}

    now = time.time()
    attempts = []

    for idx, api_key in enumerate(key_list, 1):
        if api_key in _DEAD_KEYS:
            attempts.append((f"key#{idx}", "*", "skipped", _DEAD_KEYS[api_key]))
            continue
        if api_key in _COOLDOWN_KEYS and _COOLDOWN_KEYS[api_key][0] > now:
            attempts.append((f"key#{idx}", "*", "skipped", _COOLDOWN_KEYS[api_key][1]))
            continue

        rate_limited = 0
        eligible = 0
        for model in model_list:
            if model in _DEAD_MODELS:
                attempts.append((f"key#{idx}", model, "skipped", _DEAD_MODELS[model]))
                continue
            pair = (api_key, model)
            if pair in _COOLDOWN_PAIRS and _COOLDOWN_PAIRS[pair][0] > now:
                attempts.append((f"key#{idx}", model, "skipped", _COOLDOWN_PAIRS[pair][1]))
                continue

            eligible += 1
            try:
                text = _call_gemini_rest(api_key, model, contents, timeout=timeout)
                if text:
                    attempts.append((f"key#{idx}", model, "success", ""))
                    return {"ok": True, "text": text, "model": model, "key_index": idx, "attempts": attempts, "error": ""}
                attempts.append((f"key#{idx}", model, "failed", "Empty response"))
            except urllib.error.HTTPError as exc:
                body = ""
                try:
                    body = exc.read().decode("utf-8", errors="ignore")
                except Exception:
                    pass
                kind, reason = _classify_http_error(exc.code, body)
                attempts.append((f"key#{idx}", model, "failed", reason))
                if kind == "key_dead":
                    _DEAD_KEYS[api_key] = reason
                    break
                if kind == "model_dead":
                    _DEAD_MODELS[model] = reason
                elif kind == "rate_limit":
                    rate_limited += 1
                    _COOLDOWN_PAIRS[pair] = (time.time() + 45, reason)
                else:
                    _COOLDOWN_PAIRS[pair] = (time.time() + 15, reason)
            except Exception as exc:
                attempts.append((f"key#{idx}", model, "failed", str(exc)[:120]))
                _COOLDOWN_PAIRS[pair] = (time.time() + 15, "Network/timeout error")

        if eligible > 0 and rate_limited == eligible:
            _COOLDOWN_KEYS[api_key] = (time.time() + 90, "All models hit quota/rate limit")

    return {"ok": False, "text": "", "model": "", "key_index": -1, "attempts": attempts,
            "error": "All Gemini models/keys failed or expired."}


def _parse_gemini_detections(raw_text, foods_by_id):
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text.strip(), flags=re.IGNORECASE | re.DOTALL)
    match = re.search(r"\[.*\]", cleaned, flags=re.DOTALL)
    if not match:
        return []
    parsed = json.loads(match.group(0))
    if not isinstance(parsed, list):
        return []

    out = []
    for entry in parsed:
        if not isinstance(entry, dict):
            continue
        items_in = entry.get("items") or []
        valid_items = []
        for it in items_in:
            if isinstance(it, dict) and it.get("id") in foods_by_id:
                try:
                    qty = max(0.5, min(10.0, float(it.get("qty", 1))))
                except (TypeError, ValueError):
                    qty = 1.0
                valid_items.append({"id": it["id"], "qty": int(qty) if qty.is_integer() else qty})
        if not valid_items:
            continue
        try:
            conf = max(0.05, min(0.99, float(entry.get("confidence", 0.5))))
        except (TypeError, ValueError):
            conf = 0.5
        label = str(entry.get("label") or foods_by_id[valid_items[0]["id"]]["name"])[:80]
        key = str(entry.get("key") or "_".join(i["id"] for i in valid_items))[:60]
        out.append({"key": key, "label": label, "confidence": round(conf, 2), "items": valid_items})
    out.sort(key=lambda x: x["confidence"], reverse=True)
    return out[:7]


def _gemini_detect(image_bytes, filename, foods_by_id):
    if os.environ.get("DEV_DISABLE_GEMINI") == "1" or not get_gemini_keys():
        return None
    menu = ", ".join(f"{fid} ({f['name']})" for fid, f in foods_by_id.items())
    prompt = (
        "Identify the Indian/Asian food dish(es) in this photo using ONLY food IDs from this catalog:\n"
        f"{menu}\n\n"
        "Return ONLY a JSON array of up to 5 ranked candidates sorted by confidence descending, each object having:\n"
        '{"key": "<short_key>", "label": "<Display Name>", "confidence": 0.0_to_1.0, '
        '"items": [{"id": "<catalog_id>", "qty": 1}]}'
    )
    b64 = base64.b64encode(image_bytes).decode("ascii")
    contents = [{
        "parts": [
            {"text": prompt},
            {"inline_data": {"mime_type": _detect_mime(image_bytes), "data": b64}},
        ]
    }]
    res = generate_with_failover(contents)
    if not res["ok"]:
        return None
    try:
        parsed = _parse_gemini_detections(res["text"], foods_by_id)
        return parsed or None
    except Exception:
        return None


def _demo_detect(image_bytes, filename, foods_by_id):
    cands = candidates(foods_by_id)
    tokens = set(re.sub(r"[^a-z]+", " ", (filename or "").lower()).split())
    for c in cands:  # handy for testing: a file named veg_pulao.jpg is detected as Vegetable Pulao
        if set(c["key"].split("_")) <= tokens:
            return [dict(c, confidence=0.93)] + [dict(x, confidence=0.3) for x in cands if x is not c][:6]
    h = int(hashlib.sha256(image_bytes).hexdigest(), 16)
    k = h % len(cands)
    ordered = cands[k:] + cands[:k]
    top = 0.55 + (h % 40) / 100.0
    return [dict(c, confidence=round(max(0.05, top - i * 0.09), 2)) for i, c in enumerate(ordered[:7])]


def detect(image_bytes, filename, foods_by_id):
    """Detect food items using 2-3 Gemini AI models with failover, falling back to deterministic demo stub."""
    ai_cands = _gemini_detect(image_bytes, filename, foods_by_id)
    if ai_cands:
        return ai_cands
    return _demo_detect(image_bytes, filename, foods_by_id)
