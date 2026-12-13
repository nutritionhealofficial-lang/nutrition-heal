"""
Multi-model & multi-key Gemini AI client with automatic failover for NutritionHeal.

Supports combining 2-3+ Gemini models and multiple API keys so that if any model
is deprecated/expired/overloaded or any API key expires/exhausts its quota, the
next available model/key automatically takes over.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Iterable

try:
    from google import genai
    from google.genai import errors as genai_errors
    from google.genai import types as genai_types
    _GENAI_AVAILABLE = True
except ImportError:
    genai = None
    genai_errors = None
    genai_types = None
    _GENAI_AVAILABLE = False


DEFAULT_GEMINI_MODELS: list[str] = [
    "gemini-3.8-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
]

_PLACEHOLDER_MARKERS = (
    "your-",
    "your_",
    "xxxx",
    "paste-",
    "replace-",
    "placeholder",
    "example",
)

# In-process failover memory so expired keys/models are bypassed immediately
# instead of adding latency to every subsequent request.
_DEAD_KEYS: dict[str, str] = {}
_DEAD_MODELS: dict[str, str] = {}
_COOLDOWN_KEYS: dict[str, tuple[float, str]] = {}
_COOLDOWN_PAIRS: dict[tuple[str, str], tuple[float, str]] = {}


@dataclass
class AttemptRecord:
    model: str
    key_label: str
    status: str
    reason: str = ""


@dataclass
class GeminiResult:
    ok: bool
    text: str = ""
    model_used: str = ""
    key_label: str = ""
    used_fallback: bool = False
    attempts: list[AttemptRecord] = field(default_factory=list)
    error: str = ""


def mask_key(api_key: str) -> str:
    """Safely mask an API key for UI display."""
    key = api_key.strip()
    if len(key) <= 10:
        return "***"
    return f"{key[:6]}...{key[-4:]}"


def _is_usable_key(value: str) -> bool:
    cleaned = value.strip()
    if not cleaned or len(cleaned) < 12:
        return False
    lowered = cleaned.lower()
    return not any(marker in lowered for marker in _PLACEHOLDER_MARKERS)


def get_configured_models(override_models: Iterable[str] | None = None) -> list[str]:
    """Return prioritized list of Gemini models from overrides, env, or defaults."""
    raw_items: list[str] = []
    if override_models:
        raw_items.extend(str(m).strip() for m in override_models if str(m).strip())
    else:
        env_models = os.getenv("GEMINI_MODELS", "").strip()
        if env_models:
            raw_items.extend(part.strip() for part in env_models.split(",") if part.strip())
        else:
            raw_items.extend(DEFAULT_GEMINI_MODELS)

    seen: set[str] = set()
    ordered: list[str] = []
    for model in raw_items:
        if model not in seen:
            seen.add(model)
            ordered.append(model)
    return ordered or list(DEFAULT_GEMINI_MODELS)


def get_configured_keys(extra_keys: Iterable[str] | None = None) -> list[tuple[str, str]]:
    """
    Collect API keys from session overrides and environment variables.

    Returns a list of (key_label, api_key) tuples in priority order.
    """
    candidates: list[str] = []

    if extra_keys:
        for k in extra_keys:
            if k and str(k).strip():
                candidates.append(str(k).strip())

    env_multi = os.getenv("GEMINI_API_KEYS", "").strip()
    if env_multi:
        candidates.extend(part.strip() for part in env_multi.split(",") if part.strip())

    for var_name in (
        "GEMINI_API_KEY",
        "GEMINI_API_KEY_1",
        "GEMINI_API_KEY_2",
        "GEMINI_API_KEY_3",
        "GEMINI_API_KEY_4",
        "GEMINI_API_KEY_5",
        "GOOGLE_API_KEY",
    ):
        val = os.getenv(var_name, "").strip()
        if val:
            candidates.append(val)

    seen: set[str] = set()
    keys: list[tuple[str, str]] = []
    for raw_key in candidates:
        if raw_key in seen or not _is_usable_key(raw_key):
            continue
        seen.add(raw_key)
        idx = len(keys) + 1
        keys.append((f"Key #{idx} ({mask_key(raw_key)})", raw_key))
    return keys


def reset_failover_cache() -> None:
    """Clear remembered expired/cooldown states so all keys and models are retried."""
    _DEAD_KEYS.clear()
    _DEAD_MODELS.clear()
    _COOLDOWN_KEYS.clear()
    _COOLDOWN_PAIRS.clear()


def get_failover_snapshot(
    override_models: Iterable[str] | None = None,
    extra_keys: Iterable[str] | None = None,
) -> dict:
    """Return current configuration & failover status for UI diagnostics."""
    now = time.time()
    models = get_configured_models(override_models)
    keys = get_configured_keys(extra_keys)

    model_states = []
    for m in models:
        if m in _DEAD_MODELS:
            state = f"unavailable ({_DEAD_MODELS[m]})"
        else:
            state = "ready"
        model_states.append({"model": m, "state": state})

    key_states = []
    for label, raw in keys:
        if raw in _DEAD_KEYS:
            state = f"expired/invalid ({_DEAD_KEYS[raw]})"
        elif raw in _COOLDOWN_KEYS and _COOLDOWN_KEYS[raw][0] > now:
            rem = int(_COOLDOWN_KEYS[raw][0] - now)
            state = f"cooldown {rem}s ({_COOLDOWN_KEYS[raw][1]})"
        else:
            state = "ready"
        key_states.append({"label": label, "state": state})

    return {
        "sdk_installed": _GENAI_AVAILABLE,
        "models": model_states,
        "keys": key_states,
    }


def _classify_error(exc: Exception) -> tuple[str, str]:
    """
    Classify a Gemini API error into a failover action:
      - 'key_dead': API key expired, invalid, revoked, or unauthorized
      - 'model_dead': Model deprecated, retired, not found, or unsupported
      - 'rate_limit': Quota / rate limit (429 / RESOURCE_EXHAUSTED)
      - 'transient': Temporary backend overload / network glitch (5xx, timeout)
    """
    status_code = getattr(exc, "code", None)
    raw_msg = str(getattr(exc, "message", "") or exc)
    msg = raw_msg.lower()

    if status_code in (401, 403):
        return "key_dead", f"HTTP {status_code}: API key unauthorized or expired"

    if any(
        tok in msg
        for tok in (
            "api key expired",
            "api_key_invalid",
            "api key not valid",
            "invalid api key",
            "permission_denied",
            "permission denied",
            "consumer_suspended",
        )
    ):
        return "key_dead", "API key expired or invalid"

    if status_code == 404 or any(
        tok in msg
        for tok in (
            "is not found for api version",
            "not supported for generatecontent",
            "model not found",
            "deprecated",
            "retired",
            "no longer available",
            "unsupported model",
        )
    ):
        return "model_dead", f"Model unavailable/expired (HTTP {status_code or '404'})"

    if status_code == 429 or any(
        tok in msg
        for tok in ("resource_exhausted", "quota", "rate limit", "too many requests")
    ):
        return "rate_limit", "Quota or rate limit reached (429)"

    if status_code in (500, 502, 503, 504) or any(
        tok in msg for tok in ("unavailable", "overloaded", "timed out", "timeout", "connection")
    ):
        return "transient", f"Temporary service issue (HTTP {status_code or 'network'})"

    if status_code == 400 and "key" in msg:
        return "key_dead", "Invalid API key (400)"

    return "transient", raw_msg[:180]


def generate_with_fallback(
    prompt: str,
    *,
    system_instruction: str | None = None,
    temperature: float = 0.6,
    max_output_tokens: int = 1600,
    models: Iterable[str] | None = None,
    extra_keys: Iterable[str] | None = None,
) -> GeminiResult:
    """
    Execute a Gemini prompt across configured API keys and 2-3+ Gemini models.

    If a model fails (deprecated, 404, overloaded, rate-limited), automatically
    falls back to the next Gemini model. If an API key is expired/invalid or all
    models under that key hit quota, automatically rotates to the next key.
    """
    if not _GENAI_AVAILABLE:
        return GeminiResult(
            ok=False,
            error=(
                "The `google-genai` package is not installed. "
                "Run `pip install -r requirements.txt` to enable Gemini AI."
            ),
        )

    model_list = get_configured_models(models)
    key_list = get_configured_keys(extra_keys)
    if not key_list:
        return GeminiResult(
            ok=False,
            error=(
                "No Gemini API keys are configured yet. Add `GEMINI_API_KEY_1`, "
                "`GEMINI_API_KEY_2`, `GEMINI_API_KEY_3` in `.env` or enter a key "
                "in the Gemini AI Settings panel below."
            ),
        )

    now = time.time()
    attempts: list[AttemptRecord] = []
    primary_model = model_list[0]
    primary_key_label = key_list[0][0]

    config = genai_types.GenerateContentConfig(
        temperature=temperature,
        max_output_tokens=max_output_tokens,
        system_instruction=system_instruction,
    )

    for key_label, api_key in key_list:
        if api_key in _DEAD_KEYS:
            attempts.append(AttemptRecord("*", key_label, "skipped", _DEAD_KEYS[api_key]))
            continue

        if api_key in _COOLDOWN_KEYS and _COOLDOWN_KEYS[api_key][0] > now:
            attempts.append(
                AttemptRecord("*", key_label, "skipped", f"Cooldown: {_COOLDOWN_KEYS[api_key][1]}")
            )
            continue

        client = genai.Client(api_key=api_key)
        key_rate_limited_count = 0
        eligible_models_for_key = 0

        for model_name in model_list:
            if model_name in _DEAD_MODELS:
                attempts.append(
                    AttemptRecord(model_name, key_label, "skipped", _DEAD_MODELS[model_name])
                )
                continue

            pair_key = (api_key, model_name)
            if pair_key in _COOLDOWN_PAIRS and _COOLDOWN_PAIRS[pair_key][0] > now:
                attempts.append(
                    AttemptRecord(
                        model_name,
                        key_label,
                        "skipped",
                        f"Cooldown: {_COOLDOWN_PAIRS[pair_key][1]}",
                    )
                )
                continue

            eligible_models_for_key += 1
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=config,
                )
                text = (getattr(response, "text", None) or "").strip()
                if not text:
                    attempts.append(
                        AttemptRecord(model_name, key_label, "failed", "Empty response returned")
                    )
                    continue

                attempts.append(AttemptRecord(model_name, key_label, "success"))
                used_fallback = (model_name != primary_model) or (key_label != primary_key_label)
                return GeminiResult(
                    ok=True,
                    text=text,
                    model_used=model_name,
                    key_label=key_label,
                    used_fallback=used_fallback,
                    attempts=attempts,
                )

            except Exception as exc:
                kind, reason = _classify_error(exc)
                attempts.append(AttemptRecord(model_name, key_label, "failed", reason))

                if kind == "key_dead":
                    _DEAD_KEYS[api_key] = reason
                    break  # Skip remaining models for this expired/invalid key
                elif kind == "model_dead":
                    _DEAD_MODELS[model_name] = reason
                elif kind == "rate_limit":
                    key_rate_limited_count += 1
                    _COOLDOWN_PAIRS[pair_key] = (time.time() + 45, reason)
                else:
                    _COOLDOWN_PAIRS[pair_key] = (time.time() + 15, reason)

        if eligible_models_for_key > 0 and key_rate_limited_count == eligible_models_for_key:
            _COOLDOWN_KEYS[api_key] = (time.time() + 90, "All models hit rate/quota limit")

    # Build a concise error summary without exposing secrets
    last_reasons = [
        f"{a.model} [{a.key_label}]: {a.reason}"
        for a in attempts
        if a.status == "failed"
    ][-4:]
    summary = " | ".join(last_reasons) if last_reasons else "All configured models and keys are currently in cooldown."
    return GeminiResult(
        ok=False,
        attempts=attempts,
        error=f"All Gemini models/keys failed or expired. Details: {summary}",
    )


# --------------------------------------------------------------------------
# NutritionHeal Domain Prompts
# --------------------------------------------------------------------------

_NUTRITION_SYSTEM_PROMPT = (
    "You are NutritionHeal AI, an empathetic, evidence-based holistic nutrition and "
    "wellness assistant grounded in ICMR-NIN dietary guidelines and whole-food nutrition. "
    "Tailor advice strictly to the user's biometrics, dietary preference, lifestyle, and goals. "
    "Use clear Markdown headings and bullet points. Never prescribe medications or diagnose "
    "medical conditions; keep recommendations practical and food-first."
)


def build_nutrition_context(profile: dict, needs: dict) -> str:
    """Format the user's profile and computed ICMR-NIN targets into prompt context."""
    micro_lines = ", ".join(f"{k}: {v}" for k, v in needs.get("micros", {}).items())
    return (
        f"User Profile:\n"
        f"- Name: {profile.get('name', 'User')}\n"
        f"- Gender: {profile.get('gender')} | Age: {profile.get('age')} yrs\n"
        f"- Height: {profile.get('height_cm')} cm | Weight: {profile.get('weight_kg')} kg\n"
        f"- BMI: {needs.get('bmi')} ({needs.get('bmi_category')})\n"
        f"- Activity Level: {profile.get('activity')}\n"
        f"- Primary Goal: {profile.get('goal')}\n"
        f"- Food Preference: {profile.get('food_pref')}\n"
        f"- Reproductive Status: {profile.get('reproductive', 'None')}\n"
        f"- Sleep: {profile.get('sleep', 7)} hrs/night | Sunlight: {profile.get('sunlight', '15-30 min')}\n"
        f"- Processed/Junk Food Frequency: {profile.get('junk', '1-2 times a week')}\n\n"
        f"Daily Targets:\n"
        f"- Calories: {needs.get('calories')} kcal\n"
        f"- Protein: {needs.get('protein_g')} g | Carbs: {needs.get('carbs_g')} g | Fats: {needs.get('fat_g')} g\n"
        f"- Fibre: {needs.get('fibre_g')} g | Water: {needs.get('water_l')} L\n"
        f"- Micronutrients: {micro_lines}"
    )


def generate_meal_plan(
    profile: dict,
    needs: dict,
    custom_notes: str = "",
    *,
    models: Iterable[str] | None = None,
    extra_keys: Iterable[str] | None = None,
) -> GeminiResult:
    """Generate a personalized 1-day meal plan aligned to macros and food preference."""
    context = build_nutrition_context(profile, needs)
    notes_block = f"\nAdditional User Preferences/Notes: {custom_notes.strip()}\n" if custom_notes.strip() else ""
    prompt = (
        f"{context}{notes_block}\n"
        "Create a realistic, delicious 1-day meal plan strictly matching their food preference "
        "and hitting their approximate calorie and protein targets.\n"
        "Include:\n"
        "1. **Early Morning / Hydration** (simple start)\n"
        "2. **Breakfast** (with approximate calories & protein)\n"
        "3. **Mid-Morning Snack**\n"
        "4. **Lunch** (balanced Indian/home-style or accessible whole foods)\n"
        "5. **Evening Snack**\n"
        "6. **Dinner** (light & restorative)\n"
        "7. **Quick Macro & Prep Summary** (why this plan supports their goal)"
    )
    return generate_with_fallback(
        prompt,
        system_instruction=_NUTRITION_SYSTEM_PROMPT,
        temperature=0.65,
        max_output_tokens=1800,
        models=models,
        extra_keys=extra_keys,
    )


def generate_ai_insights(
    profile: dict,
    needs: dict,
    *,
    models: Iterable[str] | None = None,
    extra_keys: Iterable[str] | None = None,
) -> GeminiResult:
    """Generate AI-enhanced micronutrient gap analysis and lifestyle recommendations."""
    context = build_nutrition_context(profile, needs)
    prompt = (
        f"{context}\n\n"
        "Provide a personalized Micronutrient & Lifestyle Intelligence Report:\n"
        "1. **Top 3 Nutrient Watchouts** based on their gender, diet type, sunlight, sleep, and junk food habits\n"
        "2. **Best Everyday Food Sources** (strictly matching their food preference) for Iron, Vitamin B12, Calcium, Vitamin D, and Magnesium\n"
        "3. **Nutrient Pairing Tips** (e.g., Vitamin C + Iron absorption, healthy fats + fat-soluble vitamins)\n"
        "4. **3 Actionable 7-Day Habits** tailored to their sleep, hydration, and fitness goal"
    )
    return generate_with_fallback(
        prompt,
        system_instruction=_NUTRITION_SYSTEM_PROMPT,
        temperature=0.5,
        max_output_tokens=1500,
        models=models,
        extra_keys=extra_keys,
    )


def ask_nutritionist(
    question: str,
    profile: dict,
    needs: dict,
    chat_history: list[dict] | None = None,
    *,
    models: Iterable[str] | None = None,
    extra_keys: Iterable[str] | None = None,
) -> GeminiResult:
    """Answer a user's nutrition question using their profile and recent chat history."""
    context = build_nutrition_context(profile, needs)
    history_lines = []
    for msg in (chat_history or [])[-8:]:
        role = "User" if msg.get("role") == "user" else "NutritionHeal AI"
        history_lines.append(f"{role}: {msg.get('content', '')}")
    history_text = "\n".join(history_lines) if history_lines else "None"

    prompt = (
        f"{context}\n\n"
        f"Recent Conversation:\n{history_text}\n\n"
        f"Current User Question: {question.strip()}\n\n"
        "Answer clearly, concisely, and practically, referencing their exact targets where helpful."
    )
    return generate_with_fallback(
        prompt,
        system_instruction=_NUTRITION_SYSTEM_PROMPT,
        temperature=0.6,
        max_output_tokens=1200,
        models=models,
        extra_keys=extra_keys,
    )
