"""Multi-provider Vision & Nutrition AI pipeline with automatic silent fallback.

Fallback order:
  A. Google Gemini Flash (GEMINI_API_KEY) - reuses helpers from gemini_ai.py
  B. xAI Grok (XAI_API_KEY / GROK_API_KEY)
  C. OpenRouter Free models array (OPENROUTER_API_KEY)
  D. Groq Vision (GROQ_API_KEY)
  E. Mistral Vision (MISTRAL_API_KEY)
  F. OpenRouter Paid model (OPENROUTER_API_KEY + OPENROUTER_PAID_MODEL)

All network calls use plain ``requests`` with a strict 15-second timeout.
A 429 from any provider places that provider on a 60-second cooldown and jumps
immediately to the next provider without extra retries or user-facing notices.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
import re
import sys
import time

import requests

logger = logging.getLogger(__name__)

# Allow reusing root-level gemini_ai.py when running inside nutritionheal_flask/
_FLASK_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(_FLASK_DIR)
if _REPO_ROOT not in sys.path:
    sys.path.append(_REPO_ROOT)

try:
    import gemini_ai as _gemini_helpers  # type: ignore
except Exception:  # pragma: no cover - optional helper import
    _gemini_helpers = None

REQUEST_TIMEOUT_SECONDS = 15
RATE_LIMIT_COOLDOWN_SECONDS = 60.0
MAX_IMAGE_BYTES = 10 * 1024 * 1024
_MAX_CACHE_ENTRIES = 128

DETECTION_PROMPT = (
    'Look at this photo and identify the food item. Reply ONLY as JSON, no extra text: '
    '{"food_name": "", "confidence": 0-1, "is_food": true/false, "alternatives": ["", ""]}. '
    'Use common Indian dish names where applicable. If the image is not food, set is_food to false.'
)

ESTIMATE_NUTRITION_PROMPT = (
    "Estimate nutrition for one standard serving of {food_name} (Indian context). "
    "Reply ONLY as JSON with the same fields as our database: "
    "calories, protein_g, carbs_g, fat_g, fiber_g, key vitamins and minerals, serving_size."
)

# Central model & provider configuration list (edit model IDs here)
OPENROUTER_FREE_MODELS = [
    "nvidia/nemotron-3.5-super-vl:free",
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
]

PROVIDER_CONFIG = [
    {
        "id": "gemini",
        "env_key": "GEMINI_API_KEY",
        "endpoint": "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        "models": ["gemini-3.5-flash-lite", "gemini-3.6-flash", "gemini-3.8-flash"],
    },
    {
        "id": "grok",
        "env_key": "XAI_API_KEY",
        "alt_env_keys": ("GROK_API_KEY",),
        "endpoint": "https://api.x.ai/v1/chat/completions",
        "models": ["grok-2-vision-1212"],
    },
    {
        "id": "openrouter_free",
        "env_key": "OPENROUTER_API_KEY",
        "endpoint": "https://openrouter.ai/api/v1/chat/completions",
        "models": list(OPENROUTER_FREE_MODELS),
    },
    {
        "id": "groq",
        "env_key": "GROQ_API_KEY",
        "endpoint": "https://api.groq.com/openai/v1/chat/completions",
        "models": ["qwen/qwen3.8-27b"],
    },
    {
        "id": "mistral",
        "env_key": "MISTRAL_API_KEY",
        "endpoint": "https://api.mistral.ai/v1/chat/completions",
        "models": ["mistral-small-latest"],
    },
    {
        "id": "openrouter_paid",
        "env_key": "OPENROUTER_API_KEY",
        "model_env": "OPENROUTER_PAID_MODEL",
        "endpoint": "https://openrouter.ai/api/v1/chat/completions",
        "models": [],
    },
]

_PLACEHOLDER_MARKERS = ("your-", "your_", "xxxx", "paste-", "replace-", "placeholder", "example")
_DATA_URL_RE = re.compile(r"^data:(image/[a-zA-Z0-9.+-]+);base64,([A-Za-z0-9+/=\s]+)$", re.IGNORECASE)

_PROVIDER_COOLDOWNS: dict[str, float] = {}
_VISION_CACHE: dict[str, dict] = {}
_NUTRITION_CACHE: dict[str, dict] = {}


def reset_provider_cooldowns() -> None:
    """Reset per-provider cooldown timestamps (used by unit tests)."""
    _PROVIDER_COOLDOWNS.clear()


def clear_vision_cache() -> None:
    """Clear in-memory image & nutrition caches (used by unit tests)."""
    _VISION_CACHE.clear()
    _NUTRITION_CACHE.clear()


def _is_usable_key(val: str) -> bool:
    cleaned = (val or "").strip().strip('"').strip("'")
    if _gemini_helpers is not None:
        try:
            if not _gemini_helpers._is_usable_key(cleaned):
                return False
        except Exception:
            pass
    if len(cleaned) < 8:
        return False
    low = cleaned.lower()
    return not any(m in low for m in _PLACEHOLDER_MARKERS)


def _get_provider_key(cfg: dict) -> str:
    keys_to_check = (cfg["env_key"],) + tuple(cfg.get("alt_env_keys") or ())
    for env_name in keys_to_check:
        raw = os.environ.get(env_name, "").strip().strip('"').strip("'")
        if _is_usable_key(raw):
            return raw
    return ""


def _get_provider_models(cfg: dict) -> list[str]:
    if cfg["id"] == "gemini":
        raw = os.environ.get("GEMINI_MODELS", "").strip().strip('"').strip("'")
        if raw:
            models = [m.strip() for m in raw.split(",") if m.strip()]
            if models:
                return models
    model_env = cfg.get("model_env")
    if model_env:
        val = os.environ.get(model_env, "").strip().strip('"').strip("'")
        return [val] if val else []
    if cfg["id"] == "openrouter_free":
        return list(OPENROUTER_FREE_MODELS)
    return [m for m in cfg.get("models", []) if m]


def normalize_image_input(image_base64: str) -> tuple[str, str, bytes, str]:
    """Validate base64/data-URL image and return (data_url, mime_type, raw_bytes, sha256_hex)."""
    if not isinstance(image_base64, str) or not image_base64.strip():
        raise ValueError("Image data is required")
    cleaned = image_base64.strip()
    mime = "image/jpeg"
    b64_part = ""

    m = _DATA_URL_RE.match(cleaned)
    if m:
        mime = m.group(1).lower()
        b64_part = re.sub(r"\s+", "", m.group(2))
    elif cleaned.lower().startswith("data:"):
        raise ValueError("Image must be a base64 data:image/ URL")
    else:
        b64_part = re.sub(r"\s+", "", cleaned)

    try:
        raw = base64.b64decode(b64_part, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Invalid base64 image payload") from exc

    if not raw:
        raise ValueError("Empty image payload")
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("Image exceeds 10 MB limit")

    if not m:
        if raw[:4] == b"\x89PNG":
            mime = "image/png"
        elif raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            mime = "image/webp"
        else:
            mime = "image/jpeg"

    clean_data_url = f"data:{mime};base64,{b64_part}"
    digest = hashlib.sha256(raw).hexdigest()
    return clean_data_url, mime, raw, digest


def _extract_json_object(raw_text: str) -> dict:
    if not raw_text or not str(raw_text).strip():
        raise ValueError("Empty model response")
    no_think = re.sub(r"(?is)<think>.*?</think>", "", str(raw_text)).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", no_think, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        parsed = json.loads(cleaned)
    except Exception:
        m = re.search(r"(\{.*\})", cleaned, flags=re.DOTALL)
        if not m:
            raise ValueError("Response does not contain valid JSON object")
        parsed = json.loads(m.group(1))
    if not isinstance(parsed, dict):
        raise ValueError("JSON root must be an object")
    return parsed


def _parse_detection_payload(parsed: dict) -> dict:
    if "is_food" in parsed:
        is_food = parsed["is_food"]
        if isinstance(is_food, str):
            is_food = is_food.strip().lower() not in ("false", "0", "no", "")
        else:
            is_food = bool(is_food)
    else:
        # Infer from presence of food_name if omitted
        is_food = bool(str(parsed.get("food_name") or "").strip())

    raw_name = str(parsed.get("food_name") or "").strip()[:100]
    try:
        conf = max(0.0, min(1.0, float(parsed.get("confidence", 0.0 if not is_food else 0.75))))
    except (TypeError, ValueError):
        conf = 0.0 if not is_food else 0.75

    raw_alts = parsed.get("alternatives") or []
    alts: list[str] = []
    if isinstance(raw_alts, list):
        for a in raw_alts:
            s = str(a or "").strip()[:100]
            if s and s.lower() != raw_name.lower() and s not in alts:
                alts.append(s)

    if is_food and not raw_name:
        raise ValueError("Model indicated food present without food_name")

    if not is_food:
        return {
            "food_name": "",
            "confidence": round(conf, 2),
            "is_food": False,
            "alternatives": [],
        }

    return {
        "food_name": raw_name,
        "confidence": round(conf, 2),
        "is_food": True,
        "alternatives": alts[:4],
    }


def _num_or_zero(val, upper=5000.0) -> float:
    if val is None or isinstance(val, bool):
        return 0.0
    if isinstance(val, (int, float)):
        f = float(val)
    else:
        m = re.search(r"-?\d+(?:\.\d+)?", str(val))
        if not m:
            return 0.0
        f = float(m.group(0))
    if f != f or f < 0.0 or f > upper:
        raise ValueError("Unrealistic numeric nutrition field")
    return round(f, 2)


def _find_micro(parsed: dict, candidates: tuple[str, ...]) -> float:
    for k in candidates:
        if k in parsed and parsed[k] is not None:
            return _num_or_zero(parsed[k], upper=3000.0)
    for bucket_key in ("vitamins", "minerals", "key_vitamins_and_minerals", "micronutrients"):
        bucket = parsed.get(bucket_key)
        if isinstance(bucket, dict):
            lower_map = {str(bk).lower(): bv for bk, bv in bucket.items()}
            for k in candidates:
                if k in lower_map and lower_map[k] is not None:
                    return _num_or_zero(lower_map[k], upper=3000.0)
    return 0.0


def _parse_nutrition_payload(parsed: dict, food_name: str) -> dict:
    if "calories" not in parsed and "kcal" not in parsed and "energy_kcal" not in parsed:
        raise ValueError("Missing calories in estimated nutrition JSON")
    cal = _num_or_zero(parsed.get("calories", parsed.get("kcal", parsed.get("energy_kcal"))), upper=3500.0)
    pro = _num_or_zero(parsed.get("protein_g", parsed.get("protein")), upper=300.0)
    carbs = _num_or_zero(parsed.get("carbs_g", parsed.get("carbs", parsed.get("carbohydrates_g"))), upper=500.0)
    fat = _num_or_zero(parsed.get("fat_g", parsed.get("fats", parsed.get("fat"))), upper=300.0)
    fiber = _num_or_zero(parsed.get("fiber_g", parsed.get("fiber", parsed.get("fibre_g"))), upper=150.0)

    vitc = _find_micro(parsed, ("vitamin_c_mg", "vitamin_c", "vitc", "vit_c"))
    calc = _find_micro(parsed, ("calcium_mg", "calcium", "ca"))
    iron = _find_micro(parsed, ("iron_mg", "iron", "fe"))
    serving = str(parsed.get("serving_size") or parsed.get("serving") or "1 standard serving").strip()[:80] or "1 standard serving"

    extra_vitamins = parsed.get("key vitamins and minerals") or parsed.get("key_vitamins_and_minerals")
    if isinstance(extra_vitamins, dict):
        micro_summary = extra_vitamins
    else:
        micro_summary = {"vitamin_c_mg": vitc, "calcium_mg": calc, "iron_mg": iron}

    return {
        "calories": cal,
        "protein_g": pro,
        "carbs_g": carbs,
        "fat_g": fat,
        "fiber_g": fiber,
        "vitamin_c_mg": vitc,
        "calcium_mg": calc,
        "iron_mg": iron,
        "key_vitamins_and_minerals": micro_summary,
        "serving_size": serving,
        # Internal nutrition_data.py compatibility keys
        "kcal": cal,
        "protein": pro,
        "carbs": carbs,
        "fats": fat,
        "fiber": fiber,
        "vitc": vitc,
        "calcium": calc,
        "iron": iron,
        "unit": serving,
        "food_name": food_name,
    }


def _scrub(text: str, api_key: str) -> str:
    cleaned = re.sub(r"(?:AIza[0-9A-Za-z_-]+|AQ\.[0-9A-Za-z._-]+|gsk_[0-9A-Za-z_-]+|xai-[0-9A-Za-z_-]+|sk-or-[0-9A-Za-z_-]+)", "[REDACTED]", str(text or ""))
    if api_key and api_key in cleaned:
        cleaned = cleaned.replace(api_key, "[REDACTED]")
    return cleaned[:240]


def _is_openrouter_image_or_model_skip(status_code: int, body_text: str) -> bool:
    if status_code == 404:
        return True
    if status_code in (400, 422):
        low = (body_text or "").lower()
        return any(tok in low for tok in ("image", "vision", "modality", "multimodal", "not a valid model", "not found", "no endpoints"))
    return False


def _invoke_single_call(
    cfg: dict,
    api_key: str,
    model: str,
    prompt: str,
    image_data_url: str | None = None,
    mime_type: str = "image/jpeg",
    openrouter_models_list: list[str] | None = None,
) -> requests.Response:
    pid = cfg["id"]
    endpoint = cfg["endpoint"].format(model=model)

    if pid == "gemini":
        parts: list[dict] = [{"text": prompt}]
        if image_data_url:
            b64_only = image_data_url.split(",", 1)[1]
            parts.append({"inline_data": {"mime_type": mime_type, "data": b64_only}})
        payload = {
            "contents": [{"parts": parts}],
            "generationConfig": {"temperature": 0.2},
        }
        return requests.post(
            endpoint,
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
            json=payload,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )

    # OpenAI-compatible payload for Grok, OpenRouter, Groq, Mistral
    content: list[dict] | str
    if image_data_url:
        if pid == "mistral":
            img_part = {"type": "image_url", "image_url": image_data_url}
        else:
            img_part = {"type": "image_url", "image_url": {"url": image_data_url}}
        content = [{"type": "text", "text": prompt}, img_part]
    else:
        content = prompt

    payload = {
        "model": model,
        "temperature": 0.2,
        "messages": [{"role": "user", "content": content}],
    }
    if openrouter_models_list:
        payload["models"] = list(openrouter_models_list)

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    if pid.startswith("openrouter"):
        headers["HTTP-Referer"] = "https://nutritionheal.onrender.com"
        headers["X-Title"] = "NutritionHeal"

    return requests.post(endpoint, headers=headers, json=payload, timeout=REQUEST_TIMEOUT_SECONDS)


def _extract_response_text(pid: str, data: dict) -> str:
    if pid == "gemini":
        cands = data.get("candidates") or []
        parts = (cands[0].get("content", {}) if cands else {}).get("parts") or []
        return "".join(str(p.get("text") or "") for p in parts).strip()
    choices = data.get("choices") or []
    msg = (choices[0].get("message") or {}) if choices else {}
    content = msg.get("content", "")
    if isinstance(content, list):
        return "".join(str(c.get("text") or "") for c in content if isinstance(c, dict)).strip()
    return str(content or "").strip()


def _run_provider_chain(
    prompt: str,
    parser_fn,
    image_data_url: str | None = None,
    mime_type: str = "image/jpeg",
) -> tuple[dict, str, str]:
    now = time.time()
    for cfg in PROVIDER_CONFIG:
        pid = cfg["id"]
        if _PROVIDER_COOLDOWNS.get(pid, 0.0) > now:
            logger.debug("Skipping provider=%s (cooldown active)", pid)
            continue

        api_key = _get_provider_key(cfg)
        models = _get_provider_models(cfg)
        if not api_key or not models:
            continue

        # On 429 or any non-OpenRouter-skip failure, exit this provider loop immediately
        for idx, model_id in enumerate(models):
            remaining_models = models[idx:] if pid == "openrouter_free" else None
            try:
                resp = _invoke_single_call(
                    cfg,
                    api_key,
                    model_id,
                    prompt,
                    image_data_url=image_data_url,
                    mime_type=mime_type,
                    openrouter_models_list=remaining_models,
                )
            except requests.Timeout:
                logger.warning("Provider timeout (15s): provider=%s model=%s", pid, model_id)
                break
            except Exception as exc:
                logger.warning("Provider network/request error: provider=%s model=%s err=%s", pid, model_id, _scrub(str(exc), api_key))
                break

            status = getattr(resp, "status_code", 200)
            body_text = getattr(resp, "text", "") or ""
            if status == 429:
                _PROVIDER_COOLDOWNS[pid] = time.time() + RATE_LIMIT_COOLDOWN_SECONDS
                logger.warning("Provider 429 rate-limit -> 60s cooldown: provider=%s model=%s", pid, model_id)
                break

            if isinstance(status, int) and status >= 400:
                if pid == "openrouter_free" and _is_openrouter_image_or_model_skip(status, body_text):
                    logger.warning("OpenRouter free model skipped (%s): model=%s", status, model_id)
                    continue
                if pid == "gemini" and _gemini_helpers is not None:
                    try:
                        kind, reason = _gemini_helpers._classify_error(Exception(f"HTTP {status}: {body_text[:120]}"))
                        if kind == "rate_limit":
                            _PROVIDER_COOLDOWNS[pid] = time.time() + RATE_LIMIT_COOLDOWN_SECONDS
                        logger.warning("Gemini provider fallback (%s): %s", kind, _scrub(reason, api_key))
                    except Exception:
                        pass
                else:
                    logger.warning("Provider HTTP %s: provider=%s model=%s detail=%s", status, pid, model_id, _scrub(body_text, api_key))
                break

            try:
                data = resp.json()
                actual_model = str(data.get("model") or model_id)
                text = _extract_response_text(pid, data)
                parsed = _extract_json_object(text)
                normalized = parser_fn(parsed)
                logger.info("AI provider answered: provider=%s model=%s", pid, actual_model)
                return normalized, pid, actual_model
            except Exception as exc:
                logger.warning("Invalid/empty response JSON: provider=%s model=%s err=%s", pid, model_id, _scrub(str(exc), api_key))
                break

    raise RuntimeError("All AI providers failed or are unavailable")


def analyze_food_image(image_base64: str) -> dict:
    """Identify food in a base64 image across Gemini -> Grok -> OpenRouter Free -> Groq -> Mistral -> OpenRouter Paid."""
    clean_url, mime, _raw, digest = normalize_image_input(image_base64)
    if digest in _VISION_CACHE:
        cached = dict(_VISION_CACHE[digest])
        logger.info("Vision cache hit: sha256=%s provider=%s", digest[:12], cached.get("provider_used"))
        return cached

    result, provider_used, model_used = _run_provider_chain(
        DETECTION_PROMPT,
        _parse_detection_payload,
        image_data_url=clean_url,
        mime_type=mime,
    )
    out = dict(result, provider_used=provider_used, model_used=model_used, image_hash=digest)
    if len(_VISION_CACHE) >= _MAX_CACHE_ENTRIES:
        _VISION_CACHE.pop(next(iter(_VISION_CACHE)))
    _VISION_CACHE[digest] = dict(out)
    return out


def estimate_food_nutrition(food_name: str) -> dict:
    """Estimate nutrition for an unmatched dish through the same AI fallback chain."""
    clean_name = str(food_name or "").strip()[:100]
    if not clean_name:
        raise ValueError("food_name is required")
    cache_key = clean_name.lower()
    if cache_key in _NUTRITION_CACHE:
        return dict(_NUTRITION_CACHE[cache_key])

    prompt = ESTIMATE_NUTRITION_PROMPT.format(food_name=clean_name)
    nut, provider_used, model_used = _run_provider_chain(
        prompt,
        lambda parsed: _parse_nutrition_payload(parsed, clean_name),
        image_data_url=None,
    )
    out = {
        "nutrition": nut,
        "provider_used": provider_used,
        "model_used": model_used,
    }
    if len(_NUTRITION_CACHE) >= _MAX_CACHE_ENTRIES:
        _NUTRITION_CACHE.pop(next(iter(_NUTRITION_CACHE)))
    _NUTRITION_CACHE[cache_key] = dict(out)
    return out
