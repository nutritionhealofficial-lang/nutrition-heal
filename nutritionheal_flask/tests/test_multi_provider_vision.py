import base64
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

import pytest

FLASK_DIR = Path(__file__).resolve().parents[1]
if str(FLASK_DIR) not in sys.path:
    sys.path.insert(0, str(FLASK_DIR))

import ai_providers  # noqa: E402
import db as nh_db  # noqa: E402
import vision  # noqa: E402

SAMPLE_IMG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x44" * 96).decode("ascii")


def _resp(status_code=200, text="", json_obj=None, headers=None):
    r = mock.MagicMock()
    r.status_code = status_code
    r.text = text or (json.dumps(json_obj) if json_obj is not None else "")
    r.headers = headers or {}
    if json_obj is not None:
        r.json.return_value = json_obj
    else:
        r.json.side_effect = ValueError("No JSON")
    return r


def _openai_ok(payload_dict, model="test-model", tokens=1600):
    return _resp(
        200,
        json_obj={
            "model": model,
            "usage": {"total_tokens": tokens},
            "choices": [{"message": {"content": json.dumps(payload_dict)}}],
        },
    )


def _sample_thali():
    return {
        "is_food": True,
        "rejection_reason": None,
        "items": [
            {
                "name": "Chapati", "alternatives": ["Phulka"], "uncertain": False,
                "is_packaged": False, "brand": None, "variant": None, "preparation": "roasted",
                "serving_label": "2 pcs", "portion_size": "medium", "scale_basis": "reference_cue",
                "estimate_basis": "category_based", "packet_net_weight_g": None,
                "count": 2, "grams": 70, "unit_type": "g", "density_g_per_ml": None,
                "confidence": 0.92, "typical_serving_g": 35,
                "per_100g": {
                    "calories": 297, "protein_g": 9.8, "carbs_g": 55.0, "fat_g": 3.7,
                    "fiber_g": 9.2, "sugar_g": 1.5, "added_sugar_g": 0.0,
                    "calcium_mg": 34, "iron_mg": 3.5, "vitamin_c_mg": None,
                },
            }
        ],
    }


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    qdb = str(tmp_path / "vision_quota_test.db")
    nh_db.init(qdb)
    tracker = ai_providers.QuotaTracker(db_target=qdb)
    monkeypatch.setattr(ai_providers, "quota_tracker", tracker)
    vision.reset_scan_caches()
    monkeypatch.setenv("GEMINI_API_KEY", "AQ.TestGeminiKey1234567890")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_TestGroqKey1234567890")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-TestOpenRouterKey1234567890")
    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-TestNvidiaTrialKey1234567890")
    monkeypatch.setenv("ENABLE_NVIDIA_NIM_PROTOTYPE", "0")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "cf_TestCloudflareToken1234567890")
    monkeypatch.setenv("CLOUDFLARE_ACCOUNT_ID", "acct1234567890abcdef")
    monkeypatch.delenv("GEMINI_MODELS", raising=False)
    monkeypatch.delenv("GROQ_MODELS", raising=False)
    monkeypatch.delenv("OPENROUTER_MODELS", raising=False)
    monkeypatch.delenv("CLOUDFLARE_MODELS", raising=False)
    yield qdb, tracker
    vision.reset_scan_caches()


def test_strict_provider_and_model_priority_with_nvidia_disabled_by_default(isolated_env):
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        model = (json or {}).get("model", "")
        calls.append((url, model))
        if "cloudflare.com" in url and model == "@cf/meta/llama-3.2-11b-vision-instruct":
            return _openai_ok(_sample_thali(), model=model)
        return _resp(503, text="service unavailable")

    with mock.patch("ai_providers.requests.post", side_effect=fake_post):
        res = ai_providers.analyze_food_image(SAMPLE_IMG, verify_uncertain=False)

    assert res["provider_used"] == "cloudflare"
    assert res["model_used"] == "@cf/meta/llama-3.2-11b-vision-instruct"

    # Verify exact deterministic chain: Gemini (3) -> Groq (1) -> OpenRouter :free (3) -> [NVIDIA skipped!] -> Cloudflare (2)
    expected_sequence = [
        ("gemini-3.6-flash:generateContent", ""),
        ("gemini-3.5-flash-lite:generateContent", ""),
        ("gemini-3.1-flash-lite:generateContent", ""),
        ("api.groq.com", "qwen/qwen3.8-27b"),
        ("openrouter.ai", "nvidia/nemotron-3.5-super-vl:free"),
        ("openrouter.ai", "google/gemma-4-31b-it:free"),
        ("openrouter.ai", "google/gemma-4-26b-a4b-it:free"),
        ("api.cloudflare.com", "@cf/meta/llama-4-scout-17b-16e-instruct"),
        ("api.cloudflare.com", "@cf/meta/llama-3.2-11b-vision-instruct"),
    ]
    assert len(calls) == len(expected_sequence)
    for (url, model), (exp_sub, exp_model) in zip(calls, expected_sequence):
        assert exp_sub in url
        assert model == exp_model
    # NVIDIA trial endpoint MUST NOT be called in production default config
    assert not any("integrate.api.nvidia.com" in u for u, _ in calls)


def test_openrouter_strictly_blocks_paid_models_and_auto_router(isolated_env, monkeypatch):
    monkeypatch.setenv("OPENROUTER_MODELS", "openai/gpt-4o,openrouter/free,google/gemma-4-31b-it:free")
    or_cfg = next(c for c in ai_providers.PROVIDER_CONFIG if c["id"] == "openrouter")
    models = ai_providers._get_provider_models(or_cfg)
    assert models == ["google/gemma-4-31b-it:free"]

    # If ONLY paid models are provided, falls back to verified :free defaults (NEVER paid!)
    monkeypatch.setenv("OPENROUTER_MODELS", "openai/gpt-4o-mini,anthropic/claude-3.5-sonnet")
    models2 = ai_providers._get_provider_models(or_cfg)
    assert all(m.endswith(":free") and m != "openrouter/free" for m in models2)


def test_90_percent_shared_neuron_quota_and_persistence_across_restart(isolated_env):
    qdb, tracker = isolated_env
    now = time.time()

    # Consume 9,000 of 10,000 daily Cloudflare Neurons (exact 90% threshold, spaced across minutes so RPM isn't limiting)
    for i in range(10):
        tracker.record_usage("cloudflare", "@cf/meta/llama-4-scout-17b-16e-instruct", tokens=2000, neurons=900, now=now - 120.0 - i)

    # BOTH Cloudflare models must be skipped (shared account-level Neuron quota!)
    elig1, reason1 = tracker.is_eligible("cloudflare", "@cf/meta/llama-4-scout-17b-16e-instruct", now=now)
    elig2, reason2 = tracker.is_eligible("cloudflare", "@cf/meta/llama-3.2-11b-vision-instruct", now=now)
    assert elig1 is False and "neurons_day" in reason1
    assert elig2 is False and "neurons_day" in reason2

    # Simulated Render restart: brand new QuotaTracker connected to the SAME database
    restarted_tracker = ai_providers.QuotaTracker(db_target=qdb)
    elig_after_restart, _ = restarted_tracker.is_eligible("cloudflare", "@cf/meta/llama-4-scout-17b-16e-instruct", now=now)
    assert elig_after_restart is False

    # Next UTC day (00:00 UTC reset) -> automatically restored!
    next_utc_day = now + 86405.0
    elig_reset, _ = restarted_tracker.is_eligible("cloudflare", "@cf/meta/llama-4-scout-17b-16e-instruct", now=next_utc_day)
    assert elig_reset is True


def test_concurrent_atomic_reservations_respect_90_percent_cap(isolated_env):
    _qdb, tracker = isolated_env
    now = time.time()
    # gemini-3.6-flash has RPM=10 -> 90% cap allows at most 9 requests/min
    results = []
    lock = threading.Lock()

    def worker():
        ok, _reason, _rid = tracker.reserve_slot("gemini", "gemini-3.6-flash", now=now)
        with lock:
            results.append(ok)

    threads = [threading.Thread(target=worker) for _ in range(14)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sum(1 for r in results if r) == 9
    assert sum(1 for r in results if not r) == 5


def test_nvidia_nim_prototype_opt_in_and_scrubbing(isolated_env, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "")
    monkeypatch.setenv("ENABLE_NVIDIA_NIM_PROTOTYPE", "1")

    seen = []

    def fake_post(url, headers=None, json=None, timeout=None):
        seen.append((url, (json or {}).get("model")))
        return _openai_ok(_sample_thali(), model="thinkingmachines/inkling-2-small")

    with mock.patch("ai_providers.requests.post", side_effect=fake_post):
        res = ai_providers.analyze_food_image(SAMPLE_IMG, verify_uncertain=False)

    assert res["provider_used"] == "nvidia"
    assert seen[0] == ("https://integrate.api.nvidia.com/v1/chat/completions", "thinkingmachines/inkling-2-small")
    assert "[REDACTED]" in ai_providers._scrub("failed with nvapi-SecretKey999999")


def test_openrouter_payload_enforces_zero_price_ceiling_and_no_fallback_models(isolated_env, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("GROQ_API_KEY", "")
    captured = []

    def fake_post(url, headers=None, json=None, timeout=None):
        captured.append((url, json))
        return _openai_ok(_sample_thali(), model="nvidia/nemotron-3.5-super-vl:free")

    with mock.patch("ai_providers.requests.post", side_effect=fake_post):
        res = ai_providers.analyze_food_image(SAMPLE_IMG, verify_uncertain=False)

    assert res["provider_used"] == "openrouter"
    url, body = captured[0]
    assert "openrouter.ai" in url
    assert body["model"].endswith(":free")
    assert body["provider"] == {"max_price": {"prompt": 0, "completion": 0}}
    assert "models" not in body
    assert "response_format" not in body


def test_postgres_reserve_slot_acquires_advisory_xact_lock():
    executed_sql = []

    class FakeCursor:
        def __init__(self, row):
            self._row = row

        def fetchone(self):
            return self._row

    class FakePgConn:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, sql, params=()):
            executed_sql.append((sql, params))
            if "COUNT(*)" in sql:
                return FakeCursor({"rpm": 0, "rpd": 0, "tpm": 0, "neurons_day": 0})
            return FakeCursor(None)

        def commit(self):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    with mock.patch.object(nh_db, "connect", return_value=FakePgConn()):
        tracker = ai_providers.QuotaTracker(db_target="postgresql://user:pass@ep-demo.us-west-2.aws.neon.tech/neondb")
        ok, reason, req_id = tracker.reserve_slot("gemini", "gemini-3.6-flash", now=time.time())

    assert ok is True and req_id is not None and reason.startswith("reserved(")
    assert any("pg_advisory_xact_lock(hashtext(CAST(? AS TEXT)))" in sql and params == ("vision_quota:gemini",) for sql, params in executed_sql)


def test_cloudflare_neuron_accounting_uses_official_rates_and_floor():
    # High token usage exceeds conservative floor
    high = ai_providers._estimate_neurons_used(
        "cloudflare",
        "@cf/meta/llama-4-scout-17b-16e-instruct",
        tokens_used=12000,
        data={"usage": {"prompt_tokens": 10000, "completion_tokens": 4000}},
    )
    # 10*24.545 + 4*77.273 = 245.45 + 309.092 = 554.542 -> ceil = 555 > 450 floor
    assert high == 555

    # Low token usage respects conservative floor (450 for llama-4-scout, 400 for llama-3.2)
    low = ai_providers._estimate_neurons_used(
        "cloudflare",
        "@cf/meta/llama-4-scout-17b-16e-instruct",
        tokens_used=500,
        data={"usage": {"prompt_tokens": 300, "completion_tokens": 200}},
    )
    assert low == 450


def test_http_402_triggers_provider_cooldown_and_all_exhausted_returns_friendly_error(isolated_env):
    def fake_post(url, headers=None, json=None, timeout=None):
        if "openrouter.ai" in url:
            return _resp(402, text="Payment Required")
        return _resp(429, text="daily limit exceeded")

    with mock.patch("ai_providers.requests.post", side_effect=fake_post):
        with pytest.raises(ai_providers.VisionScanError) as exc_info:
            ai_providers.analyze_food_image(SAMPLE_IMG, verify_uncertain=False)

    assert exc_info.value.code == "quota_exhausted"
    assert exc_info.value.http_status == 429
    snap = ai_providers.quota_tracker.status_snapshot()
    assert snap["openrouter"]["provider_cooldown_s"] > 0


def test_groq_retries_without_response_format_on_http_400(isolated_env, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "")
    seen_payloads = []

    def fake_post(url, headers=None, json=None, timeout=None):
        seen_payloads.append(dict(json or {}))
        if "response_format" in (json or {}):
            return _resp(400, text="response_format is not supported with vision")
        return _openai_ok(_sample_thali(), model="qwen/qwen3.8-27b")

    with mock.patch("ai_providers.requests.post", side_effect=fake_post):
        res = ai_providers.analyze_food_image(SAMPLE_IMG, verify_uncertain=False)

    assert res["provider_used"] == "groq"
    assert len(seen_payloads) == 2
    assert "response_format" in seen_payloads[0]
    assert "response_format" not in seen_payloads[1]


def test_cloudflare_license_403_falls_back_to_second_model_and_parses_dict_content(isolated_env, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    seen_models = []

    def fake_post(url, headers=None, json=None, timeout=None):
        model = (json or {}).get("model", "")
        seen_models.append(model)
        if model == "@cf/meta/llama-4-scout-17b-16e-instruct":
            return _resp(403, text='{"errors":[{"code":5016,"message":"Please agree to Meta Llama license"}]}')
        # Return parsed dict in message.content (Cloudflare quirk)
        return _resp(
            200,
            json_obj={
                "model": model,
                "usage": {"prompt_tokens": 1200, "completion_tokens": 400, "total_tokens": 1600},
                "choices": [{"message": {"content": _sample_thali()}}],
            },
        )

    with mock.patch("ai_providers.requests.post", side_effect=fake_post):
        res = ai_providers.analyze_food_image(SAMPLE_IMG, verify_uncertain=False)

    assert res["provider_used"] == "cloudflare"
    assert res["model_used"] == "@cf/meta/llama-3.2-11b-vision-instruct"
    assert seen_models == [
        "@cf/meta/llama-4-scout-17b-16e-instruct",
        "@cf/meta/llama-3.2-11b-vision-instruct",
    ]


def test_postgres_error_fails_closed_without_bypassing_quota():
    tracker = ai_providers.QuotaTracker(db_target="postgresql://user:pass@ep-demo.us-west-2.aws.neon.tech/neondb")
    tracker._use_db = True
    with mock.patch.object(nh_db, "connect", side_effect=RuntimeError("pg connection dropped")):
        ok, reason, req_id = tracker.reserve_slot("gemini", "gemini-3.6-flash", now=time.time())
        elig, elig_reason = tracker.is_eligible("gemini", "gemini-3.6-flash", now=time.time())
    assert ok is False and req_id is None and reason == "quota_db_error:gemini"
    assert elig is False and elig_reason == "quota_db_error:gemini"


def test_api_retry_accounts_for_both_calls_in_quota(isolated_env, monkeypatch):
    _qdb, tracker = isolated_env
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "")
    calls = {"n": 0}

    def fake_post(url, headers=None, json=None, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return _resp(400, text="response_format unsupported")
        return _openai_ok(_sample_thali(), model="qwen/qwen3.8-27b")

    with mock.patch("ai_providers.requests.post", side_effect=fake_post):
        res = ai_providers.analyze_food_image(SAMPLE_IMG, verify_uncertain=False)

    assert res["provider_used"] == "groq"
    assert calls["n"] == 2
    snap = tracker.status_snapshot()
    # 2 requests out of 20 RPM on qwen/qwen3.8-27b = 10.0%
    assert snap["groq"]["models"]["qwen/qwen3.8-27b"]["quota_used_pct"] == 10.0


def test_consecutive_gemini_timeouts_do_not_starve_groq_openrouter_cloudflare(isolated_env, monkeypatch):
    """Simulate exact PR #19 production failure: Gemini 3.8 + 3.6 timeout, 3.5-lite truncated MAX_TOKENS.
    Verify per-provider budget cap prevents starvation so Groq, OpenRouter, and Cloudflare are reached."""
    monkeypatch.setenv("GEMINI_MODELS", "gemini-3.8-flash,gemini-3.6-flash,gemini-3.5-flash-lite")
    fake_clock = [1000.0]
    called = []

    def fake_monotonic():
        return fake_clock[0]

    def fake_post(url, headers=None, json=None, timeout=None):
        model = (json or {}).get("model", "")
        called.append((url, model, timeout))
        if "gemini-3.8-flash" in url:
            fake_clock[0] += float(timeout or 10.0)
            raise ai_providers.requests.Timeout("gemini-3.8 timed out")
        if "gemini-3.6-flash" in url:
            fake_clock[0] += float(timeout or 10.0)
            raise ai_providers.requests.Timeout("gemini-3.6 timed out")
        if "gemini-3.5-flash-lite" in url:
            fake_clock[0] += 3.0
            return _resp(
                200,
                json_obj={
                    "candidates": [
                        {
                            "finishReason": "MAX_TOKENS",
                            "content": {"parts": [{"text": '{"is_food":true,"items":[{"name":"Chapati"'}]},
                        }
                    ]
                },
            )
        if "api.groq.com" in url:
            fake_clock[0] += 2.0
            return _resp(503, text="groq temporarily busy")
        if "openrouter.ai" in url:
            fake_clock[0] += 2.0
            return _resp(429, text="daily limit reached")
        if "api.cloudflare.com" in url:
            fake_clock[0] += 2.0
            return _openai_ok(_sample_thali(), model=model)
        return _resp(503, text="unexpected")

    with mock.patch("ai_providers.time.monotonic", side_effect=fake_monotonic):
        with mock.patch("ai_providers.requests.post", side_effect=fake_post):
            res = ai_providers.analyze_food_image(SAMPLE_IMG, verify_uncertain=False)

    assert res["provider_used"] == "cloudflare"
    urls = [u for u, _m, _t in called]
    assert any("gemini-3.8-flash" in u for u in urls)
    assert any("gemini-3.6-flash" in u for u in urls)
    assert any("api.groq.com" in u for u in urls)
    assert any("openrouter.ai" in u for u in urls)
    assert any("api.cloudflare.com" in u for u in urls)
    # Gemini 3.5-lite was NOT retried on MAX_TOKENS (at most 1 call, or skipped by 22s provider budget cap)
    assert sum(1 for u in urls if "gemini-3.5-flash-lite" in u) <= 1


def test_gemini_structured_schema_and_400_fallback_retry_quota(isolated_env, monkeypatch):
    _qdb, tracker = isolated_env
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "")
    payloads = []

    def fake_post(url, headers=None, json=None, timeout=None):
        payloads.append(json)
        if len(payloads) == 1:
            return _resp(400, text="Invalid argument: thinkingConfig is not supported for this model")
        return _resp(
            200,
            json_obj={
                "usageMetadata": {"totalTokenCount": 1400},
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {"parts": [{"text": json_lib.dumps(_sample_thali())}]},
                    }
                ],
            },
        )

    import json as json_lib

    with mock.patch("ai_providers.requests.post", side_effect=fake_post):
        res = ai_providers.analyze_food_image(SAMPLE_IMG, verify_uncertain=False)

    assert res["provider_used"] == "gemini"
    assert len(payloads) == 2
    gcfg1 = payloads[0]["generationConfig"]
    assert gcfg1["maxOutputTokens"] == 8192
    assert "responseSchema" in gcfg1
    assert gcfg1["thinkingConfig"] == {"thinkingLevel": "LOW"}
    gcfg2 = payloads[1]["generationConfig"]
    assert "responseSchema" not in gcfg2
    assert "thinkingConfig" not in gcfg2
    # Both calls accounted for in quota (2 / 10 RPM = 20.0%)
    snap = tracker.status_snapshot()
    assert snap["gemini"]["models"]["gemini-3.6-flash"]["quota_used_pct"] == 20.0


def test_complex_indian_thali_preserves_all_dishes_without_capping(isolated_env):
    dishes = [
        "Chapati", "Varan", "Steamed Rice", "Vangi Bhaji", "Methi Sabji",
        "Koshimbir Salad", "Mint Chutney", "Mango Pickle", "Roasted Papad",
        "Curd", "Gulab Jamun", "Buttermilk",
    ]
    thali_payload = {
        "is_food": True,
        "rejection_reason": None,
        "items": [
            {
                "name": d, "alternatives": [], "uncertain": False,
                "is_packaged": False, "brand": None, "variant": None, "preparation": None,
                "serving_label": "1 serving", "portion_size": "medium", "scale_basis": "reference_cue",
                "estimate_basis": "category_based", "packet_net_weight_g": None,
                "count": 1, "grams": 80, "unit_type": "g", "density_g_per_ml": None,
                "confidence": 0.9, "typical_serving_g": 80,
                "per_100g": {
                    "calories": 150, "protein_g": 5.0, "carbs_g": 20.0, "fat_g": 5.0,
                    "fiber_g": 3.0, "sugar_g": 2.0, "added_sugar_g": 0.0,
                    "calcium_mg": 40, "iron_mg": 1.5, "vitamin_c_mg": 5.0,
                },
            }
            for d in dishes
        ],
    }

    serialized_thali = json.dumps(thali_payload)

    def fake_post(url, headers=None, json=None, timeout=None):
        return _resp(
            200,
            json_obj={
                "usageMetadata": {"totalTokenCount": 3200},
                "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": serialized_thali}]}}],
            },
        )

    with mock.patch("ai_providers.requests.post", side_effect=fake_post):
        res = ai_providers.analyze_food_image(SAMPLE_IMG, verify_uncertain=False)

    assert res["provider_used"] == "gemini"
    assert len(res["items"]) == 12
    assert [it["name"] for it in res["items"]] == dishes


def test_pillow_image_optimization_resizes_transposes_exif_and_preserves_compact():
    import io
    from PIL import Image

    # Large 3200x2400 image with EXIF Orientation=6 (90 CW) -> should transpose & resize to 960x1280
    img = Image.new("RGB", (3200, 2400), (200, 150, 90))
    exif = img.getexif()
    exif[274] = 6
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95, exif=exif.tobytes())
    raw = buf.getvalue()

    opt_url, opt_mime, meta = ai_providers.optimize_image_for_vision(raw, "image/jpeg")
    assert opt_mime == "image/jpeg"
    assert meta["resized"] is True and meta["reencoded"] is True
    opt_raw = base64.b64decode(opt_url.split(",", 1)[1])
    with Image.open(io.BytesIO(opt_raw)) as out_im:
        assert out_im.size == (960, 1280)

    # Compact 800x600 image (< 450 KB) -> passed through untouched
    small = Image.new("RGB", (800, 600), (100, 140, 80))
    sbuf = io.BytesIO()
    small.save(sbuf, format="JPEG", quality=82)
    sraw = sbuf.getvalue()
    _u, _m, smeta = ai_providers.optimize_image_for_vision(sraw, "image/jpeg")
    assert smeta["resized"] is False and smeta["reencoded"] is False


def test_worst_case_upstream_budgets_still_reserve_time_for_cloudflare(isolated_env, monkeypatch):
    """Even when Gemini (20s), Groq (11s), and OpenRouter (11s) exhaust 100% of their budgets
    (42s total), Cloudflare still receives >= 9.5s within the 52s overall deadline and succeeds."""
    monkeypatch.setenv("GEMINI_MODELS", "gemini-3.8-flash,gemini-3.6-flash,gemini-3.5-flash-lite")
    fake_clock = [5000.0]
    cf_timeout_seen = []

    def fake_monotonic():
        return fake_clock[0]

    def fake_post(url, headers=None, json=None, timeout=None):
        model = (json or {}).get("model", "")
        if "generativelanguage.googleapis.com" in url:
            fake_clock[0] += float(timeout or 10.0)
            raise ai_providers.requests.Timeout("gemini slow")
        if "api.groq.com" in url:
            fake_clock[0] += float(timeout or 10.0)
            raise ai_providers.requests.Timeout("groq slow")
        if "openrouter.ai" in url:
            fake_clock[0] += float(timeout or 10.0)
            raise ai_providers.requests.Timeout("openrouter slow")
        if "api.cloudflare.com" in url:
            cf_timeout_seen.append(float(timeout or 0.0))
            fake_clock[0] += 3.0
            return _openai_ok(_sample_thali(), model=model)
        return _resp(503, text="unexpected")

    with mock.patch("ai_providers.time.monotonic", side_effect=fake_monotonic):
        with mock.patch("ai_providers.requests.post", side_effect=fake_post):
            res = ai_providers.analyze_food_image(SAMPLE_IMG, verify_uncertain=False)

    assert res["provider_used"] == "cloudflare"
    assert len(cf_timeout_seen) == 1
    assert cf_timeout_seen[0] >= 9.5
