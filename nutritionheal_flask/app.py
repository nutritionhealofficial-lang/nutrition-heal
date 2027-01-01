"""NutritionHeal - Flask backend + server-rendered pages. Run: python app.py"""
import hashlib
import json
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from functools import wraps
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import base64
import requests

from flask import (Flask, g, has_request_context, jsonify, redirect, render_template, request, session, url_for)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

import db
import meal_config as mc
import nutristreak
import nutrition_data as nd
import recipe_catalog as rc
import vision
from i18n import LANGS, TEXT as I18N_TEXT, t as translate


def _load_local_env():
    """Load key=value pairs from .env without requiring external packages."""
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.isfile(env_path):
        return
    with open(env_path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_local_env()

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
PROD = os.environ.get("FLASK_ENV") == "production"
if PROD and not os.environ.get("SECRET_KEY"):
    raise RuntimeError("Set SECRET_KEY in production")
app.config.update(
    SECRET_KEY=os.environ.get("SECRET_KEY", "dev-only-secret-change-me"),
    MAX_CONTENT_LENGTH=10 * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=PROD,
    PERMANENT_SESSION_LIFETIME=timedelta(days=30))


@app.errorhandler(413)
def handle_large_file(_err):
    return jsonify(error="Image file is too large (max 10 MB). Please choose a smaller photo."), 413

@app.errorhandler(500)
def handle_server_error(err):
    app.logger.exception("Unhandled 500 error on %s: %s", request.path, err)
    if request.path.startswith("/api/"):
        msg = translate("scan_failed_err", session.get("lang", "en")) if request.path == "/api/scan" else "Internal server error"
        return jsonify(status="error", error=msg, message=msg), 500
    return err
DB_PATH = os.environ.get("DATABASE_PATH", os.path.join(app.instance_path, "nutritionheal.db"))
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
DB_TARGET = DATABASE_URL or DB_PATH
if PROD and not db.is_persistent(DB_TARGET):
    if os.environ.get("REQUIRE_PERSISTENT_DB", "0") == "1":
        raise RuntimeError(
            "Refusing to start in production with ephemeral storage. Configure DATABASE_URL for persistent PostgreSQL."
        )
    app.logger.warning(
        "[db] WARNING: Running in production with ephemeral SQLite (%s). "
        "Accounts will be wiped on Render spin-down/redeploy until DATABASE_URL is configured.",
        DB_TARGET,
    )
SHOW_OTP = os.environ.get("DEV_SHOW_OTP", "0" if PROD else "1") == "1"
CONTACT_EMAIL = os.environ.get("CONTACT_EMAIL", "nutritionheal.team@gmail.com")
AUTH_API_URL = os.environ.get("AUTH_API_URL", "").strip().rstrip("/")
db.init(DB_TARGET)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_AUTH_RATE = {}


# ---------------------------------------------------------------- helpers
def conn():
    if "db" not in g:
        target = DATABASE_URL or DB_PATH
        g.db = db.connect(target)
    return g.db


@app.teardown_appcontext
def close_db(_):
    c = g.pop("db", None)
    if c:
        c.close()


def q(sql, args=()):
    return conn().execute(sql, args).fetchall()


def q1(sql, args=()):
    return conn().execute(sql, args).fetchone()


def run(sql, args=()):
    c = conn()
    try:
        cur = c.execute(sql, args)
        c.commit()
        return cur
    except Exception:
        try:
            c.rollback()
        except Exception:
            pass
        raise


def _user_initials(name, email, is_guest):
    if is_guest:
        return "G"
    src = str(name or "").strip()
    if src:
        parts = [p for p in re.split(r"\s+", src) if p]
        if len(parts) >= 2:
            return (parts[0][0] + parts[-1][0]).upper()
        return src[:2].upper() if len(src) >= 2 else src[0].upper()
    em = str(email or "").strip()
    return em[0].upper() if em else "U"


GUEST_TTL_SECONDS = 24 * 3600  # Strict 24-hour maximum TTL for temporary guest sessions


def _purge_expired_guests():
    """Remove expired temporary guest sessions automatically (never relying on browser-close events)."""
    try:
        conn().execute("DELETE FROM guest_sessions WHERE expires_at <= ?", (time.time(),))
        conn().commit()
    except Exception:
        pass


def _guest_default_blob():
    return {
        "profile": {
            "name": "", "age": None, "gender": None, "height": None, "weight": None,
            "target_weight": None, "goal": None, "diet": ["Vegetarian"], "activity": None,
            "water": None, "allergies": "", "notes": "", "targets_json": None,
            "meal_routine": None, "tz": DEFAULT_TZ, "onboarded": 0,
        },
        "meals": [],
        "day_plans": {},
        "next_meal_id": 1,
    }


def _guest_create():
    _purge_expired_guests()
    sid = secrets.token_hex(16)
    now = time.time()
    exp = now + GUEST_TTL_SECONDS
    run(
        "INSERT INTO guest_sessions(sid, data_json, created_at, expires_at) VALUES(?,?,?,?)",
        (sid, json.dumps(_guest_default_blob()), now, exp),
    )
    return sid, exp


def _guest_load(sid):
    if not sid:
        return None
    _purge_expired_guests()
    row = q1("SELECT data_json, created_at, expires_at FROM guest_sessions WHERE sid=?", (sid,))
    if not row or float(row["expires_at"]) <= time.time():
        if row:
            run("DELETE FROM guest_sessions WHERE sid=?", (sid,))
        return None
    try:
        blob = json.loads(row["data_json"])
        if not isinstance(blob, dict):
            return None
        blob.setdefault("profile", _guest_default_blob()["profile"])
        blob.setdefault("meals", [])
        blob.setdefault("day_plans", {})
        blob.setdefault("next_meal_id", 1)
        blob["_created_at"] = float(row["created_at"])
        blob["_expires_at"] = float(row["expires_at"])
        return blob
    except Exception:
        return None


def _guest_save(sid, blob):
    if not sid or not isinstance(blob, dict):
        return
    clean = {k: v for k, v in blob.items() if not str(k).startswith("_")}
    run("UPDATE guest_sessions SET data_json=? WHERE sid=?", (json.dumps(clean), sid))


def _guest_delete(sid):
    if sid:
        run("DELETE FROM guest_sessions WHERE sid=?", (sid,))


def _is_ephemeral_guest(u):
    return bool(isinstance(u, dict) and u.get("is_guest") and u.get("guest_sid"))


def _safe_return_path(raw_path, default="/dashboard"):
    """Validate internal return path strictly to prevent open/external redirects."""
    if not raw_path or not isinstance(raw_path, str):
        return default
    p = raw_path.strip()
    if not p.startswith("/") or p.startswith("//") or "\\" in p or "\r" in p or "\n" in p:
        return default
    if "://" in p or p.startswith("/auth") or p.startswith("/logout") or p.startswith("/login") or p.startswith("/signup"):
        return default
    return p[:300]


def me():
    if "user" not in g:
        g.user = None
        gsid = session.get("guest_sid")
        if gsid:
            blob = _guest_load(gsid)
            if blob:
                p = dict(blob.get("profile") or {})
                d_user = {
                    "id": 0,
                    "guest_sid": gsid,
                    "guest_expires_at": blob.get("_expires_at"),
                    "email": None,
                    "is_guest": 1,
                    "session_version": 1,
                    "name": p.get("name") or "",
                    "age": p.get("age"),
                    "gender": p.get("gender"),
                    "height": p.get("height"),
                    "weight": p.get("weight"),
                    "target_weight": p.get("target_weight"),
                    "goal": p.get("goal"),
                    "diet": nd.parse_diets(p.get("diet")) or ["Vegetarian"],
                    "activity": p.get("activity"),
                    "water": p.get("water"),
                    "allergies": p.get("allergies") or "",
                    "notes": p.get("notes") or "",
                    "targets_json": p.get("targets_json"),
                    "meal_routine": p.get("meal_routine"),
                    "tz": p.get("tz") or session.get("tz") or DEFAULT_TZ,
                    "onboarded": int(bool(p.get("onboarded"))),
                }
                d_user["diet_label"] = ", ".join(d_user["diet"])
                d_user["initials"] = "G"
                saved_rt = mc.parse_routine(d_user.get("meal_routine"))
                d_user["saved_routine"] = saved_rt
                d_user["has_meal_routine"] = bool(saved_rt)
                d_user["meal_routine"] = saved_rt or list(mc.DEFAULT_ROUTINE)
                d_user["needs_routine_setup"] = bool(d_user.get("onboarded")) and not saved_rt
                g.user = d_user
            else:
                session.pop("guest_sid", None)
                session.pop("guest_exp", None)
                g.user = None
        elif session.get("uid"):
            r = q1("SELECT u.id, u.email, u.is_guest, COALESCE(u.session_version, 1) AS session_version, "
                   "p.name, p.age, p.gender, p.height, p.weight, "
                   "p.target_weight, p.goal, p.diet, p.activity, p.water, p.allergies, p.notes, "
                   "p.targets_json, p.meal_routine, p.tz, p.onboarded "
                   "FROM users u LEFT JOIN profiles p ON p.user_id = u.id WHERE u.id = ?", (session["uid"],))
            if r:
                sess_sv = session.get("sv")
                if sess_sv is not None and int(sess_sv) != int(r["session_version"]):
                    session.clear()
                    g.user = None
                    return None
                d_user = dict(r)
                d_user["diet"] = nd.parse_diets(d_user.get("diet")) or ["Vegetarian"]
                d_user["diet_label"] = ", ".join(d_user["diet"])
                d_user["initials"] = _user_initials(d_user.get("name"), d_user.get("email"), d_user.get("is_guest"))
                saved_rt = mc.parse_routine(d_user.get("meal_routine"))
                d_user["saved_routine"] = saved_rt
                d_user["has_meal_routine"] = bool(saved_rt)
                d_user["meal_routine"] = saved_rt or list(mc.DEFAULT_ROUTINE)
                d_user["needs_routine_setup"] = bool(d_user.get("onboarded")) and not saved_rt
                g.user = d_user
            else:
                g.user = None
    return g.user


def login_required(onboarded=True):
    def deco(f):
        @wraps(f)
        def inner(*a, **kw):
            u = me()
            if not u:
                if request.path.startswith("/api/"):
                    return jsonify(error="Please log in"), 401
                return redirect(url_for("auth_page"))
            if onboarded and not u["onboarded"] and not request.path.startswith("/api/"):
                return redirect(url_for("onboarding"))
            return f(*a, **kw)
        return inner
    return deco


@app.before_request
def csrf_guard():
    session.setdefault("csrf", secrets.token_hex(16))
    if request.method in ("POST", "PUT", "DELETE"):
        expected = str(session.get("csrf") or "")
        provided = request.headers.get("X-CSRF-Token")
        if not provided and not request.path.startswith("/api/"):
            provided = request.form.get("csrf_token")
        if not expected or not provided or not secrets.compare_digest(str(provided), expected):
            if request.path.startswith("/api/") or request.is_json or "application/json" in (request.headers.get("Accept") or ""):
                return jsonify(error="Session expired, please refresh the page"), 400
            # Graceful HTML handling for browser form POST when session/CSRF expired (never raw JSON)
            back = _safe_return_path(request.form.get("back") or "/recipes", default="/recipes")
            return (
                f'<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                f'<title>Session Expired - NutritionHeal</title>'
                f'<style>body{{font-family:Poppins,system-ui,sans-serif;display:grid;place-items:center;min-height:100vh;margin:0;background:#f4fbf6;color:#0f2417;padding:1rem}}'
                f'.box{{max-width:420px;background:#fff;border:1px solid #d1fae5;border-radius:18px;padding:1.6rem;text-align:center;box-shadow:0 10px 28px rgba(15,35,23,.08)}}'
                f'a{{display:inline-block;margin-top:1rem;padding:.7rem 1.4rem;border-radius:999px;background:#188a1c;color:#fff;text-decoration:none;font-weight:700}}</style>'
                f'</head><body><div class="box"><h2>Session Expired</h2>'
                f'<p>Your session refreshed for security. Please return and try again.</p>'
                f'<a href="{back}">Go Back &amp; Refresh &rarr;</a></div></body></html>',
                400,
                {"Content-Type": "text/html; charset=utf-8"},
            )


_STATIC_IMG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "img")


_REVERSE_ALIAS_IMG = {target: alias for alias, target in nd.LEGACY_ALIAS_IDS.items()}


def food_img(food_id):
    candidates = [food_id]
    if food_id in nd.LEGACY_ALIAS_IDS:
        candidates.append(nd.LEGACY_ALIAS_IDS[food_id])
    if food_id in _REVERSE_ALIAS_IMG:
        candidates.append(_REVERSE_ALIAS_IMG[food_id])
    for cid in candidates:
        jpg = os.path.join(_STATIC_IMG, "foods", f"{cid}.jpg")
        if os.path.isfile(jpg):
            return url_for("static", filename=f"img/foods/{cid}.jpg")
        svg = os.path.join(_STATIC_IMG, "foods", f"{cid}.svg")
        if os.path.isfile(svg):
            return url_for("static", filename=f"img/foods/{cid}.svg")
    return url_for("static", filename="img/foods/default_dish.svg")


def cuisine_img(name):
    slug = re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_") or "other"
    if slug in ("other", "others"):
        return url_for("static", filename="img/cuisines/other.svg", v="3")
    if slug == "north_indian":
        slug = "punjabi"
    for ext in ("webp", "png", "jpg"):
        p = os.path.join(_STATIC_IMG, "cuisines", f"{slug}.{ext}")
        if os.path.isfile(p):
            return url_for("static", filename=f"img/cuisines/{slug}.{ext}", v="3")
    return url_for("static", filename=f"img/cuisines/{slug}.svg", v="3")


def cuisine_landmark(name):
    slug = re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_") or "other"
    if slug in ("other", "others"):
        return None
    if slug == "north_indian":
        slug = "punjabi"
    p = os.path.join(_STATIC_IMG, "landmarks", f"{slug}.svg")
    if os.path.isfile(p):
        return url_for("static", filename=f"img/landmarks/{slug}.svg", v="2")
    return None


def meal_img(meal_id):
    fallback_map = {"em": "b", "ms": "s", "bs": "n"}
    for cid in (meal_id, fallback_map.get(meal_id), "o"):
        if not cid:
            continue
        for ext in ("webp", "png", "jpg", "svg"):
            p = os.path.join(_STATIC_IMG, "meals", f"{cid}.{ext}")
            if os.path.isfile(p):
                return url_for("static", filename=f"img/meals/{cid}.{ext}", v="3")
    return url_for("static", filename="img/meals/o.svg", v="3")


def meal_label_i18n(meal_id, lang=None):
    lg = lang or (session.get("lang", "en") if has_request_context() else "en")
    k = f"meal_{meal_id}"
    tr = translate(k, lg)
    if tr and tr != k:
        return tr
    return mc.label(meal_id)


@app.context_processor
def inject():
    lang = session.get("lang", "en")
    u = me()
    tz_name = user_tz(u)
    return dict(t=lambda k: translate(k, lang), lang=lang, langs=LANGS, csrf_token=session.get("csrf", ""),
                user=u, contact_email=CONTACT_EMAIL, auth_api_url=AUTH_API_URL, nd=nd, mc=mc,
                meal_label=lambda mid: meal_label_i18n(mid, lang),
                user_tz=tz_name, local_today=local_today(tz_name, u),
                food_img=food_img, cuisine_img=cuisine_img, cuisine_landmark=cuisine_landmark, meal_img=meal_img)


@app.after_request
def headers(r):
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["X-Frame-Options"] = "DENY"
    r.headers["Referrer-Policy"] = "same-origin"
    if request.path.startswith("/api/") or request.path in (
        "/dashboard", "/my-dashboard", "/goals", "/history",
        "/analysis/overview", "/analysis/gap", "/analysis/recommendations",
    ):
        r.headers["Cache-Control"] = "no-store"
    return r


def r1(x):
    return round(float(x), 1)


DEFAULT_TZ = "Asia/Kolkata"


def valid_tz(name):
    if not name or not isinstance(name, str):
        return None
    s = name.strip()[:64]
    try:
        ZoneInfo(s)
        return s
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return None


def utc_now():
    """Server-generated UTC timestamp (monkeypatchable for midnight/timezone tests)."""
    return datetime.now(timezone.utc)


def user_tz(u=None, explicit=None):
    for cand in (
        explicit,
        (request.headers.get("X-User-Timezone") if has_request_context() else None),
        (request.args.get("tz") if has_request_context() else None),
        (session.get("tz") if has_request_context() else None),
        (u.get("tz") if isinstance(u, dict) else None),
        DEFAULT_TZ,
    ):
        tz_ok = valid_tz(cand)
        if tz_ok:
            return tz_ok
    return "UTC"


def local_today(tz_name=None, u=None):
    tz_ok = valid_tz(tz_name) or user_tz(u)
    return utc_now().astimezone(ZoneInfo(tz_ok)).date().isoformat()


def today():
    return local_today(u=me() if has_request_context() else None)


def parse_iso_date(val):
    if not val or not isinstance(val, str):
        return None
    try:
        return date.fromisoformat(val.strip()[:10]).isoformat()
    except ValueError:
        return None


def format_local_time(utc_iso, tz_name):
    if not utc_iso:
        return ""
    tz_ok = valid_tz(tz_name) or DEFAULT_TZ
    try:
        dt = datetime.fromisoformat(str(utc_iso).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        loc = dt.astimezone(ZoneInfo(tz_ok))
        hr = loc.hour % 12 or 12
        ampm = "AM" if loc.hour < 12 else "PM"
        return f"{hr}:{loc.minute:02d} {ampm}"
    except Exception:
        return ""


def format_display_day_time(day_str, utc_iso, tz_name, cur_today):
    tm = format_local_time(utc_iso, tz_name)
    if day_str == cur_today:
        return f"Today, {tm}" if tm else "Today"
    try:
        d_obj = date.fromisoformat(day_str)
        t_obj = date.fromisoformat(cur_today)
        if (t_obj - d_obj).days == 1:
            return f"Yesterday, {tm}" if tm else "Yesterday"
        lbl = d_obj.strftime("%d %b")
        return f"{lbl}, {tm}" if tm else lbl
    except Exception:
        return f"{day_str} {tm}".strip()


def flow():
    return session.setdefault("flow", {})


def save_flow():
    session.modified = True


def items_valid(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 60:
        return None
    out = []
    for it in items:
        if not isinstance(it, dict):
            return None
        try:
            qty = float(it["qty"])
        except (KeyError, TypeError, ValueError):
            return None
        if not 0.1 <= qty <= 20.0:
            return None
        if it.get("source") == "ai":
            name = str(it.get("name") or "").strip()[:120]
            if not name:
                return None
            # Optional grams & count
            grams_val = None
            if it.get("grams") is not None and str(it.get("grams")).strip() != "":
                try:
                    gv = float(it["grams"])
                except (TypeError, ValueError):
                    return None
                if gv != gv or not 0.1 <= gv <= 5000.0:
                    return None
                grams_val = round(gv, 1)
            count_val = None
            if it.get("count") is not None and str(it.get("count")).strip() != "":
                try:
                    cv = int(it["count"])
                except (TypeError, ValueError):
                    return None
                if not 1 <= cv <= 100:
                    return None
                count_val = cv
            per_100g_raw = it.get("per_100g") if isinstance(it.get("per_100g"), dict) else None
            per_100g_clean = None
            if per_100g_raw is not None:
                per_100g_clean = {}
                for mk in (*nd.NUT, "sugar", "added_sugar"):
                    rv = per_100g_raw.get(mk)
                    if rv is None or str(rv).strip() == "":
                        per_100g_clean[mk] = None
                    else:
                        try:
                            fv = float(rv)
                        except (TypeError, ValueError):
                            return None
                        if fv != fv or not 0.0 <= fv <= (1200.0 if mk == "kcal" else 3000.0):
                            return None
                        per_100g_clean[mk] = round(fv, 2)
            # Compute item nutrients: keep None as None (NEVER coerce missing to 0)
            clean_ai = {
                "source": "ai",
                "id": str(it.get("id") or "ai_item")[:60],
                "name": name,
                "qty": qty,
                "grams": grams_val,
                "count": count_val,
                "unit": str(it.get("unit") or it.get("estimated_portion") or (f"~{int(round(grams_val))} g" if grams_val else "1 serving")).strip()[:60] or "1 serving",
                "estimated_portion": str(it.get("estimated_portion") or it.get("unit") or "1 serving").strip()[:60],
                "cuisine": str(it.get("cuisine") or "").strip()[:50],
                "source_label": "Estimated by AI",
            }
            if per_100g_clean is not None:
                clean_ai["per_100g"] = per_100g_clean
            for mk in (*nd.NUT, "sugar", "added_sugar"):
                raw_mv = it.get(mk, it.get("estimated_calories") if mk == "kcal" else None)
                if raw_mv is None or str(raw_mv).strip() == "":
                    if per_100g_clean is not None and per_100g_clean.get(mk) is not None and grams_val is not None:
                        clean_ai[mk] = round(per_100g_clean[mk] * (grams_val / 100.0), 2)
                    else:
                        clean_ai[mk] = None
                else:
                    try:
                        mv = float(raw_mv)
                    except (TypeError, ValueError):
                        return None
                    cap = 3500.0 if mk == "kcal" else 3000.0
                    if mv != mv or not 0.0 <= mv <= cap:
                        return None
                    clean_ai[mk] = round(mv, 2)
            clean_ai["estimated_calories"] = clean_ai.get("kcal")
            out.append(clean_ai)
        else:
            fid = it.get("id")
            if fid not in nd.FOODS_BY_ID:
                return None
            rec = {"id": fid, "qty": qty, "source": "db"}
            if it.get("custom_name"):
                rec["custom_name"] = str(it["custom_name"]).strip()[:80]
            out.append(rec)
    return out


def consumed(uid, day=None, meal_time=None, u=None):
    day_str = day or today()
    cur_u = u or (me() if has_request_context() else None)
    if _is_ephemeral_guest(cur_u) and (uid == 0 or uid is None):
        blob = _guest_load(cur_u["guest_sid"]) or _guest_default_blob()
        tot = {k: 0.0 for k in nd.NUT}
        for m in blob.get("meals", []):
            if m.get("day") != day_str:
                continue
            if meal_time and m.get("meal_time") != meal_time:
                continue
            for k in nd.NUT:
                tot[k] += float(m.get(k) or 0.0)
        return tot
    if meal_time:
        row = q1("SELECT " + ",".join("COALESCE(SUM(%s),0) AS %s" % (k, k) for k in nd.NUT) +
                 " FROM meals WHERE user_id=? AND day=? AND meal_time=?", (uid, day_str, meal_time))
    else:
        row = q1("SELECT " + ",".join("COALESCE(SUM(%s),0) AS %s" % (k, k) for k in nd.NUT) +
                 " FROM meals WHERE user_id=? AND day=?", (uid, day_str))
    return {k: float(row[k]) for k in nd.NUT}


def effective_routine(u):
    if not u:
        return list(mc.DEFAULT_ROUTINE)
    rt = u.get("meal_routine")
    if isinstance(rt, list) and rt:
        return mc.sort_meals(rt)
    parsed = mc.parse_routine(rt)
    return parsed or list(mc.DEFAULT_ROUTINE)


def get_day_plan(u, day_str=None, tz_name=None, create_if_missing=False):
    """Return authoritative daily & meal-wise targets for (user, local_day).

    Preserves historical target snapshots in `day_plans`. Only creates a snapshot when
    `create_if_missing=True` (e.g. when a meal is confirmed or the user adjusts today's plan).
    """
    tz_ok = valid_tz(tz_name) or user_tz(u)
    d_str = parse_iso_date(day_str) or local_today(tz_ok, u)
    if _is_ephemeral_guest(u):
        blob = _guest_load(u["guest_sid"]) or _guest_default_blob()
        existing = (blob.get("day_plans") or {}).get(d_str)
        if existing:
            return {
                "day": d_str,
                "tz": existing.get("tz") or tz_ok,
                "targets": dict(existing["targets"]),
                "meal_targets": dict(existing["meal_targets"]),
                "routine": list(existing["routine"]),
                "water_l": existing.get("water_l"),
                "source": existing.get("source") or "snapshot",
                "is_snapshot": True,
            }
        daily = mc.round_targets(nd.targets(u))
        rt = effective_routine(u)
        mt = mc.distribute(daily, rt)
        plan = {
            "day": d_str,
            "tz": tz_ok,
            "targets": daily,
            "meal_targets": mt,
            "routine": rt,
            "water_l": None,
            "source": "live",
            "is_snapshot": False,
        }
        if create_if_missing:
            blob.setdefault("day_plans", {})[d_str] = {
                "day": d_str, "tz": tz_ok, "targets": daily, "meal_targets": mt,
                "routine": rt, "water_l": None, "source": "snapshot",
            }
            _guest_save(u["guest_sid"], blob)
            plan["is_snapshot"] = True
            plan["source"] = "snapshot"
        return plan
    row = q1("SELECT day, tz, targets_json, meal_targets_json, routine_json, water_l, source "
             "FROM day_plans WHERE user_id=? AND day=?", (u["id"], d_str))
    if row:
        try:
            tg = json.loads(row["targets_json"])
            mt = json.loads(row["meal_targets_json"])
            rt = mc.parse_routine(row["routine_json"]) or list(mc.DEFAULT_ROUTINE)
            return {
                "day": row["day"],
                "tz": row["tz"] or tz_ok,
                "targets": tg,
                "meal_targets": mt,
                "routine": rt,
                "water_l": row["water_l"],
                "source": row["source"] or "snapshot",
                "is_snapshot": True,
            }
        except Exception:
            pass

    daily = mc.round_targets(nd.targets(u))
    rt = effective_routine(u)
    mt = mc.distribute(daily, rt)
    plan = {
        "day": d_str,
        "tz": tz_ok,
        "targets": daily,
        "meal_targets": mt,
        "routine": rt,
        "water_l": None,
        "source": "live",
        "is_snapshot": False,
    }
    if create_if_missing:
        now_iso = utc_now().isoformat()
        conn().execute(
            "INSERT INTO day_plans(user_id, day, tz, targets_json, meal_targets_json, routine_json, water_l, source, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(user_id, day) DO NOTHING",
            (u["id"], d_str, tz_ok, json.dumps(daily), json.dumps(mt), json.dumps(rt), None, "snapshot", now_iso),
        )
        conn().commit()
        plan["is_snapshot"] = True
        plan["source"] = "snapshot"
    return plan


def _expand_meal_items(raw_items, lang="en"):
    dishes = []
    for it in (raw_items or []):
        if not isinstance(it, dict):
            continue
        qty = float(it.get("qty") or 1.0)
        if it.get("source") == "ai":
            name = str(it.get("name") or "Estimated dish").strip()
            nut = {k: (round(float(it[k]) * qty, 1) if it.get(k) is not None else None) for k in nd.NUT}
            nut["sugar"] = round(float(it["sugar"]) * qty, 1) if it.get("sugar") is not None else None
            nut["added_sugar"] = round(float(it["added_sugar"]) * qty, 1) if it.get("added_sugar") is not None else None
            dishes.append({
                "id": it.get("id") or "ai_item",
                "name": name,
                "qty": qty,
                "unit": it.get("unit") or "1 serving",
                "source": "ai",
                "nutrition": nut,
            })
        else:
            fid = it.get("id")
            f = nd.FOODS_BY_ID.get(fid)
            if not f:
                continue
            name = it.get("custom_name") or nd.localized_name(f, lang)
            nut = {k: (round(float(f[k]) * qty, 1) if f.get(k) is not None else None) for k in nd.NUT}
            nut["sugar"] = round(float(f["sugar"]) * qty, 1) if f.get("sugar") is not None else None
            nut["added_sugar"] = round(float(f["added_sugar"]) * qty, 1) if f.get("added_sugar") is not None else None
            dishes.append({
                "id": fid,
                "name": name,
                "qty": qty,
                "unit": f.get("unit") or "1 serving",
                "source": "db",
                "nutrition": nut,
            })
    return dishes


def recent_confirmed_meals(u, limit=3, tz_name=None, lang="en"):
    tz_ok = valid_tz(tz_name) or user_tz(u)
    cur_today = local_today(tz_ok, u)
    if _is_ephemeral_guest(u):
        blob = _guest_load(u["guest_sid"]) or _guest_default_blob()
        rows = sorted(
            blob.get("meals", []),
            key=lambda m: (m.get("day") or "", m.get("logged_at_utc") or m.get("created_at") or "", int(m.get("id") or 0)),
            reverse=True,
        )[:30]
    else:
        rows = q(
            "SELECT id, day, meal_time, name, kcal, logged_at_utc, created_at, tz FROM meals "
            "WHERE user_id=? ORDER BY day DESC, COALESCE(logged_at_utc, created_at) DESC, id DESC LIMIT 30",
            (u["id"],),
        )
    # Group consecutive/same-(day, meal_time) confirmed entries into meal sessions, newest first
    seen = {}
    ordered_keys = []
    for r in rows:
        key = (r["day"], r["meal_time"])
        if key not in seen:
            seen[key] = {
                "id": r["id"],
                "day": r["day"],
                "meal_time": r["meal_time"],
                "meal_label": meal_label_i18n(r["meal_time"], lang),
                "meal_icon": mc.icon(r["meal_time"]),
                "kcal": float(r["kcal"] or 0.0),
                "logged_at_utc": r["logged_at_utc"] or r["created_at"],
                "tz": r["tz"] or tz_ok,
                "count": 1,
            }
            ordered_keys.append(key)
        else:
            seen[key]["kcal"] += float(r["kcal"] or 0.0)
            seen[key]["count"] += 1
        if len(ordered_keys) >= limit:
            # Continue summing if remaining rows belong to an already-seen key
            pass
    out = []
    for key in ordered_keys[:limit]:
        item = seen[key]
        item["kcal"] = round(item["kcal"])
        item["logged_time"] = format_local_time(item["logged_at_utc"], item["tz"])
        item["display_time"] = format_display_day_time(item["day"], item["logged_at_utc"], item["tz"], cur_today)
        item["detail_url"] = f"/history?day={item['day']}&meal={item['meal_time']}"
        out.append(item)
    return out


def summary(u, day=None, tz_name=None):
    tz_ok = valid_tz(tz_name) or user_tz(u)
    day_str = parse_iso_date(day) or local_today(tz_ok, u)
    lang = session.get("lang", "en") if has_request_context() else "en"
    plan = get_day_plan(u, day_str, tz_ok)
    tg = plan["targets"]
    c = consumed(u["id"], day_str)
    pct = {k: min(100, round(c[k] / tg[k] * 100)) if tg.get(k) else 0 for k in nd.NUT}
    left_raw = {k: max(0.0, float(tg.get(k, 0.0)) - c[k]) for k in nd.NUT}
    left = {k: r1(left_raw[k]) for k in nd.NUT}
    pend_pct = {k: round(left_raw[k] / tg[k] * 100, 1) if tg.get(k) else 0.0 for k in nd.CORE_TRACKED}
    goal_completed = all((left_raw[k] / tg[k] <= 0.05) if tg.get(k) else True for k in nd.CORE_TRACKED)
    active_gaps = sorted([k for k in nd.CORE_TRACKED if tg.get(k) and left_raw[k] / tg[k] > 0.05], key=lambda k: -(left_raw[k] / tg[k]))
    primary_gap = active_gaps[0] if active_gaps else max(nd.CORE_TRACKED, key=lambda k: (left_raw[k] / tg[k]) if tg.get(k) else 0.0)
    pending_rows = [
        {"key": k, "label": nd.LABEL[k], "unit": nd.UNIT[k], "gap": left[k], "gap_raw": left_raw[k],
         "pend_pct": pend_pct[k], "target": r1(tg.get(k, 0.0)), "consumed": r1(c[k])}
        for k in nd.CORE_TRACKED
    ]
    if _is_ephemeral_guest(u):
        blob = _guest_load(u["guest_sid"]) or _guest_default_blob()
        rows = sorted(
            [m for m in blob.get("meals", []) if m.get("day") == day_str],
            key=lambda m: int(m.get("id") or 0),
            reverse=True,
        )
    else:
        rows = q("SELECT id, name, meal_time, items, kcal, protein, carbs, fats, fiber, "
                 "sugar_g, added_sugar_g, sugar_known_count, added_sugar_known_count, sugar_item_count, "
                 "logged_at_utc, created_at, tz FROM meals "
                 "WHERE user_id=? AND day=? ORDER BY id DESC", (u["id"], day_str))
    today_meals = []
    any_ai = False
    day_sugar_sum = 0.0
    day_added_sum = 0.0
    day_sugar_known_items = 0
    day_added_known_items = 0
    day_total_items = 0
    for raw_r in rows:
        r = dict(raw_r)
        try:
            raw_items = json.loads(r["items"] or "[]")
        except Exception:
            raw_items = []
        has_ai = any(isinstance(it, dict) and it.get("source") == "ai" for it in raw_items)
        if has_ai:
            any_ai = True
        # Use stored snapshot if present; else compute from logged items for legacy rows
        if r["sugar_item_count"] is not None:
            m_sug = r["sugar_g"]
            m_asug = r["added_sugar_g"]
            m_sk = int(r["sugar_known_count"] or 0)
            m_ak = int(r["added_sugar_known_count"] or 0)
            m_ic = int(r["sugar_item_count"] or 0)
        else:
            st_calc = nd.sugar_totals(raw_items)
            m_sug = st_calc["sugar"]
            m_asug = st_calc["added_sugar"]
            m_sk = st_calc["sugar_known"]
            m_ak = st_calc["added_sugar_known"]
            m_ic = st_calc["total_items"]
        if m_sug is not None:
            day_sugar_sum += float(m_sug)
        if m_asug is not None:
            day_added_sum += float(m_asug)
        day_sugar_known_items += m_sk
        day_added_known_items += m_ak
        day_total_items += m_ic
        today_meals.append({
            "id": r["id"],
            "name": r["name"],
            "meal_time_id": r["meal_time"],
            "meal_time": meal_label_i18n(r["meal_time"], lang),
            "meal_icon": mc.icon(r["meal_time"]),
            "logged_time": format_local_time(r["logged_at_utc"] or r["created_at"], r["tz"] or tz_ok),
            "kcal": round(r["kcal"]),
            "protein": r1(r["protein"]),
            "carbs": r1(r["carbs"]),
            "fats": r1(r["fats"]),
            "fiber": r1(r["fiber"]),
            "sugar": r1(m_sug) if m_sug is not None else None,
            "added_sugar": r1(m_asug) if m_asug is not None else None,
            "sugar_complete": (m_ic > 0 and m_sk == m_ic),
            "added_sugar_complete": (m_ic > 0 and m_ak == m_ic),
            "has_ai_estimate": has_ai,
        })
    # AHA added-sugar upper guidance (g/day): 36 g for men, 25 g for women/other (NOT a deficiency/goal target)
    added_sugar_limit = 36 if str(u.get("gender") or "").lower() == "male" else 25
    sugar_summary = {
        "sugar": r1(day_sugar_sum) if day_sugar_known_items > 0 else None,
        "added_sugar": r1(day_added_sum) if day_added_known_items > 0 else None,
        "sugar_known_items": day_sugar_known_items,
        "added_sugar_known_items": day_added_known_items,
        "sugar_known_count": day_sugar_known_items,
        "added_sugar_known_count": day_added_known_items,
        "total_items": day_total_items,
        "item_count": day_total_items,
        "sugar_complete": (day_total_items > 0 and day_sugar_known_items == day_total_items),
        "added_sugar_complete": (day_total_items > 0 and day_added_known_items == day_total_items),
        "added_sugar_limit_g": added_sugar_limit,
        "aha_added_limit_g": added_sugar_limit,
        "added_sugar_pct": min(100, round(day_added_sum / added_sugar_limit * 100)) if day_added_known_items > 0 else 0,
    }
    water_target = round(float(tg.get("water") or 2.3), 2)
    water_cur = round(float(plan["water_l"]), 2) if plan.get("water_l") is not None else round(float(nd.WATER_MID_L.get(u.get("water"), 1.5)), 2)
    water_left = round(max(0.0, water_target - water_cur), 2)
    water_pct = min(100, round(water_cur / water_target * 100)) if water_target > 0 else 0
    return {
        "day": day_str,
        "local_date": day_str,
        "tz": tz_ok,
        "targets": {k: r1(v) for k, v in tg.items()},
        "meal_targets": plan["meal_targets"],
        "routine": plan["routine"],
        "consumed": {k: r1(v) for k, v in c.items()},
        "pct": pct,
        "left": left,
        "left_raw": left_raw,
        "covered": pct["kcal"],
        "goal_completed": goal_completed,
        "primary_gap": primary_gap,
        "active_gaps": active_gaps,
        "pending_rows": pending_rows,
        "has_ai_estimate": any_ai,
        "water_target": water_target,
        "water_current": water_cur,
        "water_left": water_left,
        "water_pct": water_pct,
        "meals_today": len(today_meals),
        "today_meals": today_meals,
        "recent_meals": recent_confirmed_meals(u, limit=3, tz_name=tz_ok, lang=lang),
        "sugar_summary": sugar_summary,
        "needs_routine_setup": bool(u.get("needs_routine_setup")),
    }


def meal_analysis(u, meal_time, day_str=None, tz_name=None):
    """Authoritative nutrition analysis for ONE selected meal on ONE local date only.

    - Sums ONLY confirmed records for (user_id, day, meal_time).
    - Uses that meal's target from the day's plan (never full-day, never other meals).
    - Pending nutrient = max(0, meal_target - meal_consumed) (never negative).
    """
    tz_ok = valid_tz(tz_name) or user_tz(u)
    d_str = parse_iso_date(day_str) or local_today(tz_ok, u)
    lang = session.get("lang", "en") if has_request_context() else "en"
    mt = meal_time if (mc.is_valid(meal_time) or meal_time in mc.LEGACY_LABEL) else (effective_routine(u)[0])
    plan = get_day_plan(u, d_str, tz_ok)
    in_routine = mt in plan["meal_targets"]
    if in_routine:
        mt_target = dict(plan["meal_targets"][mt])
    else:
        # Unselected / occasional meal: do not allocate silently to daily plan.
        # Compute a preview reference target only for display, while offering explicit plan adjustment.
        preview_dist = mc.distribute(plan["targets"], mc.sort_meals(plan["routine"] + [mt])) if mc.is_valid(mt) else {}
        mt_target = dict(preview_dist.get(mt, {k: 0.0 for k in nd.NUT}))

    if _is_ephemeral_guest(u):
        blob = _guest_load(u["guest_sid"]) or _guest_default_blob()
        rows_db = sorted(
            [m for m in blob.get("meals", []) if m.get("day") == d_str and m.get("meal_time") == mt],
            key=lambda m: int(m.get("id") or 0),
        )
    else:
        rows_db = q(
            "SELECT id, name, items, kcal, protein, carbs, fats, fiber, vitc, calcium, iron, logged_at_utc, created_at, tz, source "
            "FROM meals WHERE user_id=? AND day=? AND meal_time=? ORDER BY id ASC",
            (u["id"], d_str, mt),
        )
    cons = {k: 0.0 for k in nd.NUT}
    dishes = []
    meal_names = []
    has_ai = False
    latest_id = None
    for r in rows_db:
        latest_id = r["id"]
        if r["name"]:
            meal_names.append(r["name"])
        for k in nd.NUT:
            cons[k] += float(r[k] or 0.0)
        try:
            raw_items = json.loads(r["items"] or "[]")
        except Exception:
            raw_items = []
        if any(isinstance(it, dict) and it.get("source") == "ai" for it in raw_items):
            has_ai = True
        tm_str = format_local_time(r["logged_at_utc"] or r["created_at"], r["tz"] or tz_ok)
        for d_item in _expand_meal_items(raw_items, lang):
            d_item["meal_record_id"] = r["id"]
            d_item["logged_time"] = tm_str
            dishes.append(d_item)

    rows = []
    pending_map = {}
    for k in nd.NUT:
        t_val = float(mt_target.get(k, 0.0))
        c_val = float(cons[k])
        gap_val = max(0.0, t_val - c_val)
        pct_val = min(100, round(c_val / t_val * 100)) if t_val > 0 else (100 if c_val > 0 else 0)
        pending_map[k] = r1(gap_val)
        rows.append({
            "key": k,
            "label": nd.LABEL[k],
            "short_label": "Carbs" if k == "carbs" else nd.LABEL[k],
            "unit": nd.UNIT[k],
            "got": r1(c_val),
            "target": r1(t_val),
            "pct": pct_val,
            "covered": gap_val <= (t_val * 0.05 if t_val > 0 else 0.0),
            "exceeded": t_val > 0 and c_val > t_val,
            "gap": r1(gap_val),
        })

    kcal_row = rows[0]
    active_gaps = sorted(
        [r["key"] for r in rows if r["key"] in nd.CORE_TRACKED and r["target"] > 0 and r["gap"] / r["target"] > 0.05],
        key=lambda k: -(pending_map[k] / max(mt_target.get(k, 1.0), 1e-6)),
    )
    primary_gap = active_gaps[0] if active_gaps else "kcal"
    meal_completed = bool(rows_db) and all(r["covered"] for r in rows if r["key"] in nd.CORE_TRACKED)
    lbl = meal_label_i18n(mt, lang)
    dish_names = list(dict.fromkeys(d["name"] for d in dishes if d.get("name")))
    if not dish_names and meal_names:
        dish_names = [p.strip() for p in meal_names[-1].split(",") if p.strip()]
    return {
        "id": latest_id,
        "day": d_str,
        "tz": tz_ok,
        "meal_time": mt,
        "meal_label": lbl,
        "meal_icon": mc.icon(mt),
        "time_range": mc.MEAL_TIME_RANGE.get(mt, ""),
        "in_routine": in_routine,
        "outside_routine": not in_routine and mc.is_valid(mt),
        "has_confirmed_meals": bool(rows_db),
        "name": ", ".join(dish_names) or (meal_names[-1] if meal_names else lbl),
        "dish_names": dish_names,
        "dishes": dishes,
        "has_ai_estimate": has_ai,
        "target": {k: r1(mt_target.get(k, 0.0)) for k in nd.NUT},
        "consumed": {k: r1(cons[k]) for k in nd.NUT},
        "pending": pending_map,
        "gap": pending_map,
        "rows": rows,
        "core_rows": rows[:4],
        "extra_rows": rows[4:],
        "calorie_pct": kcal_row["pct"],
        "overall": kcal_row["pct"],
        "primary_gap": primary_gap,
        "active_gaps": active_gaps,
        "meal_completed": meal_completed,
        "whats_pending_title": translate("whats_pending_for", lang).replace("{meal}", lbl),
        "fill_gap_label": translate("fill_meal_gap", lang).replace("{meal}", lbl),
    }


def meal_overview(u, m):
    """Backward-compatible wrapper around meal_analysis for a saved meal record."""
    return meal_analysis(u, m["meal_time"], day_str=m["day"])


def current_meal(u):
    mid = flow().get("meal_id")
    m = q1("SELECT * FROM meals WHERE id=? AND user_id=?", (mid, u["id"])) if mid else None
    return m


def recommend(u, gap_ignored, group, budget, prefs, target_override=None, cons_override=None):
    favs = {r["food_id"] for r in q("SELECT food_id FROM favorites WHERE user_id=?", (u["id"],))}
    lang = session.get("lang", "en")
    c_use = cons_override if cons_override is not None else consumed(u["id"])
    res = nd.analyze_gap(u, c_use, cuisine_group=group, budget=budget, prefs=prefs,
                         fav_ids=favs, lang=lang, food_img_fn=food_img)
    return res["foods"], res["note"], res


def _post_json(url, payload, headers=None):
    hdrs = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "NutritionHeal/1.0"}
    if headers:
        hdrs.update(headers)
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=hdrs, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body_txt = resp.read().decode("utf-8", errors="replace")
            if "<html" in body_txt.lower():
                if "accounts.google.com" in body_txt.lower():
                    raise RuntimeError("Webhook requires Google login: redeploy Apps Script with 'Who has access: Anyone'.")
                stripped = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", body_txt)
                clean_html = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", stripped)).strip()[:220]
                raise RuntimeError(f"Webhook returned HTML error: {clean_html}")
            return resp.status, body_txt
    except urllib.error.HTTPError as exc:
        err_txt = exc.read().decode("utf-8", errors="replace")[:200]
        if exc.code == 403 and "<html" in err_txt.lower():
            raise RuntimeError(
                "Email webhook returned HTTP 403: set Apps Script Web App 'Who has access' to 'Anyone' and use the '/exec' URL."
            ) from exc
        clean_err = re.sub(r"<[^>]+>", " ", err_txt).strip()[:140]
        raise RuntimeError(f"HTTPS Email API HTTP {exc.code}: {clean_err}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"HTTPS Email API network error: {exc.reason}") from exc


def send_otp_email(email, code, title="Verify your email"):
    subject = f"NutritionHeal - {title}"
    text = f"Your NutritionHeal OTP is {code}. It expires in 10 minutes. Do not share it with anyone."
    html = (
        '<div style="font-family:Arial,sans-serif;max-width:420px;margin:auto;padding:24px;border:1px solid #e0e0e0;border-radius:12px">'
        '<h2 style="color:#188a1c;margin:0 0 8px">NutritionHeal</h2>'
        f'<p style="margin:0 0 16px;color:#333">{title}</p>'
        '<p style="margin:0 0 8px;color:#333">Your OTP is:</p>'
        f'<div style="font-size:32px;font-weight:bold;letter-spacing:8px;color:#188a1c;margin-bottom:16px">{code}</div>'
        '<p style="color:#666;font-size:13px">Valid for 10 minutes. Do not share this OTP with anyone.</p></div>'
    )
    sender = os.environ.get("SMTP_FROM") or os.environ.get("EMAIL_FROM") or os.environ.get("SMTP_USER") or "NutritionHeal <no-reply@example.com>"

    # 1. HTTPS Webhook (e.g. Google Apps Script Web App) - works over port 443 on Render Free Tier
    webhook = os.environ.get("EMAIL_WEBHOOK_URL", "").strip()
    if webhook:
        _, body_txt = _post_json(webhook, {"to": email, "subject": subject, "text": text, "html": html})
        try:
            res = json.loads(body_txt)
        except Exception:
            res = {}
        if isinstance(res, dict) and res.get("error"):
            raise RuntimeError(f"Email webhook error: {res['error']}")
        if not (isinstance(res, dict) and res.get("ok") is True):
            raise RuntimeError(f"Email webhook unexpected reply: {body_txt.strip()[:140]}")
        return

    # 2. Brevo HTTPS API (300 free/day over port 443)
    brevo_key = os.environ.get("BREVO_API_KEY", "").strip()
    if brevo_key:
        from_email = os.environ.get("SMTP_USER") or "teamnutritionheal@gmail.com"
        _post_json("https://api.brevo.com/v3/smtp/email", {
            "sender": {"name": "NutritionHeal", "email": from_email},
            "to": [{"email": email}],
            "subject": subject,
            "textContent": text,
            "htmlContent": html,
        }, {"api-key": brevo_key})
        return

    # 3. Resend HTTPS API (over port 443)
    resend_key = os.environ.get("RESEND_API_KEY", "").strip()
    if resend_key:
        _post_json("https://api.resend.com/emails", {
            "from": sender, "to": [email], "subject": subject, "text": text, "html": html,
        }, {"Authorization": f"Bearer {resend_key}"})
        return

    # 4. Standard SMTP (local / paid plans; Render Free Tier blocks ports 465 and 587)
    host = os.environ.get("SMTP_HOST", "").strip()
    user = os.environ.get("SMTP_USER", "").strip()
    pw = (os.environ.get("SMTP_PASSWORD") or os.environ.get("SMTP_PASS") or "").replace(" ", "").strip()
    if not host or not user or not pw:
        if SHOW_OTP:
            app.logger.warning("Email provider not configured; OTP generated for %s (code withheld from logs)", email)
            return
        raise RuntimeError("Email not configured. Set EMAIL_WEBHOOK_URL or BREVO_API_KEY (HTTPS) on Render Free Tier.")

    msg = EmailMessage()
    msg["Subject"], msg["To"], msg["From"] = subject, email, sender
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    port = int(os.environ.get("SMTP_PORT", 587))
    ctx = ssl.create_default_context()
    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, context=ctx, timeout=8) as s:
                s.login(user, pw)
                s.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=8) as s:
                s.ehlo()
                s.starttls(context=ctx)
                s.ehlo()
                s.login(user, pw)
                s.send_message(msg)
    except (OSError, smtplib.SMTPException) as exc:
        raise RuntimeError(
            f"SMTP unavailable ({type(exc).__name__}). Render Free Tier blocks ports 587/465: set EMAIL_WEBHOOK_URL, BREVO_API_KEY, or DEV_SHOW_OTP=1 in Render Environment."
        ) from exc


def _norm_email(val):
    return str(val or "").strip().lower()


def _password_valid(pw):
    s = str(pw or "")
    if len(s) < 8:
        return False, "Password must be at least 8 characters"
    if not (any(c.isalpha() for c in s) and any(c.isdigit() for c in s)):
        return False, "Password must include at least one letter and one number"
    return True, ""


def _auth_rate_ok(bucket, limit=20, window=300):
    ip = (request.remote_addr or "local") if has_request_context() else "local"
    key = (ip, bucket)
    now = time.time()
    hits = [t for t in _AUTH_RATE.get(key, []) if now - t < window]
    if len(hits) >= limit:
        _AUTH_RATE[key] = hits
        return False
    hits.append(now)
    _AUTH_RATE[key] = hits
    return True


def _auth_sid():
    sid = session.get("auth_sid")
    if not sid:
        sid = secrets.token_hex(16)
        session["auth_sid"] = sid
    return sid


def hash_code(email, code, purpose="register"):
    return hashlib.sha256((app.config["SECRET_KEY"] + "|" + purpose + "|" + email + "|" + code).encode()).hexdigest()


def _issue_otp(email, purpose):
    code = "%06d" % secrets.randbelow(10 ** 6)
    now = time.time()
    run(
        "INSERT INTO auth_otps(email, purpose, code_hash, expires_at, sent_at, attempts, "
        "verified_token_hash, verified_session_id, verified_expires_at) "
        "VALUES(?,?,?,?,?,0,NULL,NULL,NULL) "
        "ON CONFLICT(email, purpose) DO UPDATE SET "
        "code_hash=excluded.code_hash, expires_at=excluded.expires_at, sent_at=excluded.sent_at, "
        "attempts=0, verified_token_hash=NULL, verified_session_id=NULL, verified_expires_at=NULL",
        (email, purpose, hash_code(email, code, purpose), now + 600, now),
    )
    return code


def _verify_otp_code(email, purpose, code):
    row = q1("SELECT * FROM auth_otps WHERE email=? AND purpose=?", (email, purpose))
    now = time.time()
    if not row or not row["code_hash"]:
        return False, "", "Invalid or expired verification code. Please request a new OTP."
    if row["expires_at"] < now:
        return False, "", "Verification code has expired. Please request a new OTP."
    if row["attempts"] >= 5:
        return False, "", "Too many incorrect attempts. Please request a new OTP."
    run("UPDATE auth_otps SET attempts=attempts+1 WHERE email=? AND purpose=?", (email, purpose))
    if not secrets.compare_digest(row["code_hash"], hash_code(email, str(code or "").strip(), purpose)):
        return False, "", "Incorrect verification code. Please try again."
    tok = secrets.token_urlsafe(24)
    sid = _auth_sid()
    tok_hash = hash_code(email, tok, f"{purpose}:verified")
    run(
        "UPDATE auth_otps SET code_hash=NULL, verified_token_hash=?, verified_session_id=?, verified_expires_at=? "
        "WHERE email=? AND purpose=?",
        (tok_hash, sid, now + 600, email, purpose),
    )
    return True, tok, ""


def _consume_verified_or_otp(email, purpose, verification_token="", otp=""):
    now = time.time()
    row = q1("SELECT * FROM auth_otps WHERE email=? AND purpose=?", (email, purpose))
    if not row:
        return False, "Please verify your email with an OTP first."
    tok = str(verification_token or "").strip()
    if tok and row["verified_token_hash"]:
        if (row["verified_expires_at"] or 0) < now:
            run("DELETE FROM auth_otps WHERE email=? AND purpose=?", (email, purpose))
            return False, "Verification expired. Please request a new OTP."
        sid = session.get("auth_sid", "")
        if row["verified_session_id"] and not secrets.compare_digest(row["verified_session_id"], sid):
            return False, "Verification session mismatch. Please verify your email again."
        expected = hash_code(email, tok, f"{purpose}:verified")
        if secrets.compare_digest(row["verified_token_hash"], expected):
            run("DELETE FROM auth_otps WHERE email=? AND purpose=?", (email, purpose))
            return True, ""
        return False, "Invalid email verification. Please verify your email again."
    raw_otp = str(otp or "").strip()
    if raw_otp and row["code_hash"]:
        if row["expires_at"] < now:
            return False, "Verification code has expired. Please request a new OTP."
        if row["attempts"] >= 5:
            return False, "Too many incorrect attempts. Please request a new OTP."
        run("UPDATE auth_otps SET attempts=attempts+1 WHERE email=? AND purpose=?", (email, purpose))
        if secrets.compare_digest(row["code_hash"], hash_code(email, raw_otp, purpose)):
            run("DELETE FROM auth_otps WHERE email=? AND purpose=?", (email, purpose))
            return True, ""
        return False, "Incorrect verification code. Please try again."
    return False, "Please verify your email with an OTP first."


def start_session(uid, remember=True):
    row = q1(
        "SELECT COALESCE(u.session_version, 1) AS sv, p.lang "
        "FROM users u LEFT JOIN profiles p ON p.user_id=u.id WHERE u.id=?",
        (uid,),
    )
    sv = int(row["sv"]) if row else 1
    saved_lang = (row["lang"] if row else None) or ""
    prev_lang = session.get("lang")
    session.clear()
    session["uid"] = uid
    session["sv"] = sv
    session["csrf"] = secrets.token_hex(16)
    if saved_lang in dict(LANGS):
        session["lang"] = saved_lang
    elif prev_lang in dict(LANGS):
        session["lang"] = prev_lang
    session.permanent = bool(remember)
    g.pop("user", None)


def new_user(email=None, pw=None, guest=0, verified=0):
    norm_em = _norm_email(email) if email else None
    c = conn()
    try:
        cur = c.execute(
            "INSERT INTO users(email, password_hash, is_guest, email_verified) VALUES(?,?,?,?)",
            (norm_em, generate_password_hash(pw) if pw else None, guest, 1 if (verified and not guest) else 0),
        )
        uid = cur.lastrowid
        c.execute("INSERT INTO profiles(user_id) VALUES(?)", (uid,))
        c.commit()
        return uid
    except Exception:
        try:
            c.rollback()
        except Exception:
            pass
        raise


def body():
    return request.get_json(silent=True) or {}


# ---------------------------------------------------------------- public pages
@app.get("/")
def landing():
    return render_template("landing.html")


@app.get("/auth")
def auth_page():
    u = me()
    if u and not u.get("is_guest"):
        return redirect(url_for("dashboard"))
    save_mode = request.args.get("save") == "1"
    safe_next = _safe_return_path(request.args.get("next"), default="/dashboard")
    return render_template("auth.html", mode=request.args.get("mode", "login"), save_mode=save_mode, safe_next=safe_next)


@app.get("/logout")
def logout():
    gsid = session.get("guest_sid")
    if gsid:
        _guest_delete(gsid)
    session.clear()
    if request.args.get("next") == "auth":
        return redirect(url_for("auth_page"))
    return redirect(url_for("landing"))


@app.get("/healthz")
def healthz():
    target = DATABASE_URL or DB_PATH
    return jsonify(ok=True, db_backend=db.backend_name(target), persistent=db.is_persistent(target))


@app.get("/demo")
def demo():
    uid = new_user(guest=1)
    run("UPDATE profiles SET name='Aryan', age=26, gender='Male', height=175, weight=70, target_weight=NULL, "
        "goal='Maintain Health', diet='[\"Vegetarian\"]', activity='Moderately Active', water='2 - 3 L', "
        "allergies='', notes='', meal_routine=?, tz=?, onboarded=1 WHERE user_id=?",
        (json.dumps(mc.DEFAULT_ROUTINE), DEFAULT_TZ, uid))
    for mt, items in (("b", [{"id": "poha", "qty": 1}]), ("l", [{"id": "dal_rice", "qty": 1}])):
        _save_meal(uid, mt, items, tz_name=DEFAULT_TZ, source="demo")
    start_session(uid)
    session["tz"] = DEFAULT_TZ
    return redirect(url_for("dashboard"))


# ---------------------------------------------------------------- auth API
@app.post("/api/auth/send-otp")
def send_otp():
    if not _auth_rate_ok("send_otp", limit=15, window=300):
        msg = "Too many OTP requests. Please wait a few minutes and try again."
        return jsonify(success=False, error=msg, message=msg), 429
    email = _norm_email(body().get("email", ""))
    if not EMAIL_RE.match(email):
        return jsonify(success=False, error="Enter a valid email address", message="Enter a valid email address"), 400
    # Check DB BEFORE generating or sending any OTP
    if q1("SELECT 1 FROM users WHERE LOWER(TRIM(email))=?", (email,)):
        msg = "This email address is already registered. Please try logging in."
        return jsonify(success=False, already_registered=True, error=msg, message=msg), 409
    row = q1("SELECT sent_at FROM auth_otps WHERE email=? AND purpose='register'", (email,))
    if row and time.time() - row["sent_at"] < 30:
        msg = "Please wait 30 seconds before requesting another code"
        return jsonify(success=False, error=msg, message=msg), 429
    code = _issue_otp(email, "register")
    try:
        send_otp_email(email, code, "Verify your email")
    except Exception as exc:  # noqa: BLE001
        app.logger.error("OTP email failed: %s", exc)
        if SHOW_OTP:
            return jsonify(ok=True, success=True, message=f"Verification code generated for {email}.", dev_otp=code)
        msg = str(exc) if isinstance(exc, RuntimeError) else "Could not send the email. Try again later."
        return jsonify(success=False, error=msg, message=msg), 502
    resp = {"ok": True, "success": True, "message": f"OTP sent to {email}. It is valid for 10 minutes."}
    if SHOW_OTP:
        resp["dev_otp"] = code
    return jsonify(resp)


@app.post("/api/auth/verify-otp")
def verify_otp():
    if not _auth_rate_ok("verify_otp", limit=25, window=300):
        msg = "Too many verification attempts. Please wait a few minutes."
        return jsonify(success=False, error=msg, message=msg), 429
    d = body()
    email = _norm_email(d.get("email", ""))
    purpose = str(d.get("purpose", "register")).strip().lower()
    if purpose not in ("register", "reset"):
        return jsonify(success=False, error="Invalid verification purpose", message="Invalid verification purpose"), 400
    if not EMAIL_RE.match(email):
        return jsonify(success=False, error="Enter a valid email address", message="Enter a valid email address"), 400
    otp_code = str(d.get("otp", "")).strip()
    if not otp_code:
        msg = "Please enter the 6-digit OTP"
        return jsonify(success=False, error=msg, message=msg), 400
    ok, tok, err_msg = _verify_otp_code(email, purpose, otp_code)
    if not ok:
        return jsonify(success=False, verified=False, error=err_msg, message=err_msg), 400
    return jsonify(ok=True, success=True, verified=True, verification_token=tok, message="Email verified successfully.")


@app.post("/api/auth/signup")
def signup():
    d = body()
    email, pw = _norm_email(d.get("email", "")), str(d.get("password", ""))
    conf = d.get("confirmPassword") if "confirmPassword" in d else d.get("confirm")
    rem = d.get("rememberMe") if "rememberMe" in d else d.get("remember", True)
    if not EMAIL_RE.match(email):
        return jsonify(success=False, error="Enter a valid email address", message="Enter a valid email address"), 400
    pw_ok, pw_err = _password_valid(pw)
    if not pw_ok:
        return jsonify(success=False, error=pw_err, message=pw_err), 400
    if pw != conf:
        return jsonify(success=False, error="Passwords do not match", message="Passwords do not match"), 400
    if q1("SELECT 1 FROM users WHERE LOWER(TRIM(email))=?", (email,)):
        msg = "This email address is already registered. Please try logging in."
        return jsonify(success=False, already_registered=True, error=msg, message=msg), 409
    ok, v_err = _consume_verified_or_otp(
        email,
        "register",
        verification_token=d.get("verificationToken", ""),
        otp=d.get("otp", ""),
    )
    if not ok:
        return jsonify(success=False, error=v_err, message=v_err), 400
    try:
        uid = new_user(email, pw, verified=1)
    except Exception as exc:
        if db.is_unique_violation(exc):
            msg = "This email address is already registered. Please try logging in."
            return jsonify(success=False, already_registered=True, error=msg, message=msg), 409
        app.logger.error("[auth] signup database persistence failed: %s", type(exc).__name__)
        msg = "Unable to save your account right now. Please try again."
        return jsonify(success=False, error=msg, message=msg), 500
    # Confirm durable write succeeded before granting session
    saved = q1("SELECT id, email FROM users WHERE id=?", (uid,))
    if not saved:
        msg = "Unable to confirm account registration. Please try again."
        return jsonify(success=False, error=msg, message=msg), 500
    prev_guest_sid = session.get("guest_sid")
    start_session(uid, rem)
    if prev_guest_sid:
        session["pending_guest_sid"] = prev_guest_sid
    return jsonify(ok=True, success=True, message="Account created successfully.",
                   csrf_token=session["csrf"],
                   user={"id": uid, "email": email, "emailVerified": True, "profileCompleted": False},
                   next=url_for("onboarding"))


@app.post("/api/auth/login")
def login():
    d = body()
    email = _norm_email(d.get("email", ""))
    rem = d.get("rememberMe") if "rememberMe" in d else d.get("remember", True)
    u = q1("SELECT u.id, u.email, u.password_hash, p.onboarded FROM users u LEFT JOIN profiles p ON p.user_id=u.id WHERE LOWER(TRIM(u.email))=?", (email,))
    if not u or not check_password_hash(u["password_hash"] or "", str(d.get("password", ""))):
        msg = "Incorrect email or password"
        return jsonify(success=False, error=msg, message=msg), 401
    prev_guest_sid = session.get("guest_sid")
    start_session(u["id"], rem)
    if prev_guest_sid:
        session["pending_guest_sid"] = prev_guest_sid
    prof_done = bool(u["onboarded"])
    return jsonify(ok=True, success=True, message="Login successful.",
                   csrf_token=session["csrf"],
                   user={"id": u["id"], "email": u["email"], "profileCompleted": prof_done},
                   next=url_for("dashboard") if prof_done else url_for("onboarding"))


@app.post("/api/auth/logout")
def api_logout():
    gsid = session.get("guest_sid")
    if gsid:
        _guest_delete(gsid)
    session.clear()
    g.pop("user", None)
    return jsonify(ok=True, success=True, message="Logged out successfully.")


@app.get("/api/auth/me")
def api_me():
    u = me()
    if not u:
        return jsonify(success=False, message="Not logged in. Please login first."), 401
    return jsonify(success=True, user={"id": u["id"], "email": u["email"], "name": u.get("name") or "", "isGuest": bool(u.get("is_guest")), "profileCompleted": bool(u["onboarded"])})


@app.post("/api/auth/forgot-password")
def forgot_password():
    lang = session.get("lang", "en")
    if not _auth_rate_ok("forgot_password", limit=15, window=300):
        msg = "Too many password reset requests. Please wait a few minutes."
        return jsonify(success=False, error=msg, message=msg), 429
    email = _norm_email(body().get("email", ""))
    if not EMAIL_RE.match(email):
        return jsonify(success=False, error="Enter a valid email address", message="Enter a valid email address"), 400
    # Enforce backend registration validation before generating or dispatching any OTP
    if not q1("SELECT 1 FROM users WHERE LOWER(TRIM(email))=? AND COALESCE(is_guest,0)=0", (email,)):
        msg = translate("email_not_registered", lang)
        return jsonify(ok=False, success=False, not_registered=True, error=msg, message=msg), 404
    row = q1("SELECT sent_at FROM auth_otps WHERE email=? AND purpose='reset'", (email,))
    if row and time.time() - row["sent_at"] < 30:
        msg = "Please wait 30 seconds before requesting another code"
        return jsonify(success=False, error=msg, message=msg), 429
    code = _issue_otp(email, "reset")
    try:
        send_otp_email(email, code, "Reset your password")
    except Exception as exc:  # noqa: BLE001
        app.logger.error("Reset email failed: %s", exc)
        if not SHOW_OTP:
            run("DELETE FROM auth_otps WHERE email=? AND purpose='reset'", (email,))
            msg = str(exc) if isinstance(exc, RuntimeError) else "Could not send reset email. Please try again."
            return jsonify(ok=False, success=False, error=msg, message=msg), 502
    ok_msg = translate("reset_otp_sent_ok", lang)
    resp = {"ok": True, "success": True, "message": ok_msg}
    if SHOW_OTP:
        resp["dev_otp"] = code
    return jsonify(resp)


@app.post("/api/auth/bridge")
def auth_bridge():
    d = body()
    email = _norm_email(d.get("email", ""))
    if not EMAIL_RE.match(email):
        return jsonify(error="Invalid email"), 400
    u = q1("SELECT id FROM users WHERE LOWER(TRIM(email))=?", (email,))
    if u:
        uid = u["id"]
    else:
        uid = new_user(email=email, pw=None, guest=0)
    prof_ok = bool(d.get("profileCompleted"))
    if prof_ok:
        run("UPDATE profiles SET onboarded=1 WHERE user_id=?", (uid,))
    p = q1("SELECT onboarded FROM profiles WHERE user_id=?", (uid,))
    is_onboarded = bool(p and p["onboarded"]) and prof_ok
    prev_guest_sid = session.get("guest_sid")
    start_session(uid, d.get("rememberMe", True))
    if prev_guest_sid:
        session["pending_guest_sid"] = prev_guest_sid
    nxt = url_for("dashboard") if is_onboarded else url_for("onboarding")
    return jsonify(ok=True, csrf_token=session["csrf"], next=nxt)


@app.post("/api/auth/guest")
def guest():
    # Reuse existing unexpired guest session unless explicitly reset, so "Continue as Guest"
    # preserves all previously entered onboarding answers, meals, history and streaks.
    d = body()
    existing_sid = session.get("guest_sid")
    if existing_sid and not d.get("force_new"):
        blob = _guest_load(existing_sid)
        if blob:
            prof = blob.get("profile") or {}
            nxt = url_for("dashboard") if prof.get("onboarded") else url_for("onboarding")
            return jsonify(
                ok=True, is_guest=True, guest_sid=existing_sid,
                expires_at=blob.get("_expires_at"), csrf_token=session.get("csrf", ""), next=nxt,
            )
    # Temporary signed Flask session identifier (non-persistent cookie) + 24h ephemeral store;
    # zero permanent rows written to users, profiles, meals, or day_plans.
    gsid, exp = _guest_create()
    lang_keep = session.get("lang")
    session.clear()
    if lang_keep:
        session["lang"] = lang_keep
    session["guest_sid"] = gsid
    session["guest_exp"] = exp
    session["csrf"] = secrets.token_hex(16)
    session.permanent = False
    g.pop("user", None)
    return jsonify(ok=True, is_guest=True, guest_sid=gsid, expires_at=exp,
                   csrf_token=session["csrf"], next=url_for("onboarding"))


@app.post("/api/auth/reset")
@app.post("/api/auth/reset-password")
def reset_password():
    d = body()
    email = _norm_email(d.get("email", ""))
    pw = str(d.get("newPassword") if "newPassword" in d else d.get("password", ""))
    if "confirmPassword" in d and pw != d.get("confirmPassword"):
        return jsonify(success=False, error="Passwords do not match", message="Passwords do not match"), 400
    pw_ok, pw_err = _password_valid(pw)
    if not pw_ok:
        return jsonify(success=False, error=pw_err, message=pw_err), 400
    user_row = q1("SELECT id FROM users WHERE LOWER(TRIM(email))=? AND COALESCE(is_guest,0)=0", (email,))
    ok, v_err = _consume_verified_or_otp(
        email,
        "reset",
        verification_token=d.get("verificationToken", ""),
        otp=d.get("otp", ""),
    )
    if not user_row or not ok:
        msg = v_err if not ok else "Invalid or expired verification code"
        return jsonify(success=False, error=msg, message=msg), 400
    run(
        "UPDATE users SET password_hash=?, session_version=COALESCE(session_version, 1)+1 WHERE id=?",
        (generate_password_hash(pw), user_row["id"]),
    )
    session.clear()
    g.pop("user", None)
    return jsonify(ok=True, success=True, message="Your password has been reset successfully. Please log in.")


@app.post("/api/auth/change-password")
@login_required(onboarded=False)
def change_password():
    u = me()
    if u.get("is_guest") or not u.get("email"):
        msg = "Guest accounts cannot change a password. Please sign up first."
        return jsonify(success=False, error=msg, message=msg), 400
    d = body()
    cur_pw = str(d.get("currentPassword", ""))
    new_pw = str(d.get("newPassword", ""))
    conf_pw = str(d.get("confirmPassword", ""))
    row = q1("SELECT password_hash, COALESCE(session_version, 1) AS sv FROM users WHERE id=?", (u["id"],))
    if not row or not check_password_hash(row["password_hash"] or "", cur_pw):
        msg = "Current password is incorrect"
        return jsonify(success=False, error=msg, message=msg), 401
    pw_ok, pw_err = _password_valid(new_pw)
    if not pw_ok:
        return jsonify(success=False, error=pw_err, message=pw_err), 400
    if new_pw != conf_pw:
        return jsonify(success=False, error="Passwords do not match", message="Passwords do not match"), 400
    new_sv = int(row["sv"]) + 1
    run("UPDATE users SET password_hash=?, session_version=? WHERE id=?", (generate_password_hash(new_pw), new_sv, u["id"]))
    session["sv"] = new_sv
    return jsonify(ok=True, success=True, message="Password updated successfully.")


@app.post("/api/account/reset-nutrition")
@login_required(onboarded=False)
def api_reset_nutrition_data():
    """Atomically clear all nutrition history, meals, NutriStreak records, and Smart Nutrition Tools data
    for the authenticated registered user while strictly preserving account credentials & profile preferences."""
    lang = session.get("lang", "en")
    u = me()
    if not u or u.get("is_guest"):
        msg = "Only registered accounts can reset nutrition data."
        return jsonify(ok=False, success=False, error=msg, message=msg), 403
    if not _auth_rate_ok(f"reset_nut:{u['id']}", limit=6, window=60):
        msg = "Please wait a moment before trying again."
        return jsonify(ok=False, success=False, error=msg, message=msg), 429
    d = body()
    if d.get("confirm") is not True:
        msg = "Explicit confirmation is required to reset nutrition data."
        return jsonify(ok=False, success=False, error=msg, message=msg), 400

    uid = u["id"]
    c = conn()
    try:
        with c:
            c.execute("DELETE FROM meals WHERE user_id=?", (uid,))
            c.execute("DELETE FROM fasts WHERE user_id=?", (uid,))
            c.execute("DELETE FROM favorites WHERE user_id=?", (uid,))
            c.execute("DELETE FROM day_plans WHERE user_id=?", (uid,))
            c.execute("DELETE FROM guest_transfers WHERE user_id=?", (uid,))
            c.execute("DELETE FROM recipe_selections WHERE user_id=?", (uid,))
    except Exception:
        app.logger.exception("Failed to reset nutrition data for user_id=%s", uid)
        msg = "Could not reset nutrition data right now. Please try again."
        return jsonify(ok=False, success=False, error=msg, message=msg), 500

    # Clear transient nutrition flow state while preserving authenticated session & preferences
    for fk in ("flow", "flow_items", "last_scan", "gap_state", "guest_recipe_selections"):
        session.pop(fk, None)
    g.pop("user", None)
    ok_msg = translate("reset_nutrition_success", lang)
    return jsonify(ok=True, success=True, message=ok_msg, next=url_for("dashboard"))


@app.post("/api/account/delete/send-otp")
@login_required(onboarded=False)
def api_delete_account_send_otp():
    """Send a deletion verification OTP to the authenticated registered user's own email."""
    lang = session.get("lang", "en")
    u = me()
    if not u or u.get("is_guest") or not u.get("email"):
        msg = "Only registered accounts can request a deletion verification code."
        return jsonify(ok=False, success=False, error=msg, message=msg), 403
    email = _norm_email(u["email"])
    if not _auth_rate_ok(f"del_otp:{u['id']}", limit=5, window=300):
        msg = "Too many verification requests. Please wait a few minutes."
        return jsonify(ok=False, success=False, error=msg, message=msg), 429
    row = q1("SELECT sent_at FROM auth_otps WHERE email=? AND purpose='delete_account'", (email,))
    if row and time.time() - float(row["sent_at"]) < 30:
        msg = "Please wait 30 seconds before requesting another code."
        return jsonify(ok=False, success=False, error=msg, message=msg), 429
    code = _issue_otp(email, "delete_account")
    try:
        send_otp_email(email, code, "Confirm permanent account deletion")
    except Exception as exc:  # noqa: BLE001
        app.logger.error("Delete-account OTP email failed for user_id=%s: %s", u["id"], type(exc).__name__)
        if not SHOW_OTP:
            run("DELETE FROM auth_otps WHERE email=? AND purpose='delete_account'", (email,))
            msg = "Could not send verification email. Please verify using your password or try again."
            return jsonify(ok=False, success=False, error=msg, message=msg), 502
    ok_msg = translate("delete_otp_sent", lang)
    resp = {"ok": True, "success": True, "message": ok_msg}
    if SHOW_OTP:
        resp["dev_otp"] = code
    return jsonify(resp)


@app.post("/api/account/delete")
@login_required(onboarded=False)
def api_delete_account():
    """Permanently delete the authenticated registered user and all associated records
    after verifying password or email OTP, inside a single atomic transaction."""
    lang = session.get("lang", "en")
    u = me()
    if not u or u.get("is_guest"):
        msg = "Only registered accounts can be deleted."
        return jsonify(ok=False, success=False, error=msg, message=msg), 403
    if not _auth_rate_ok(f"del_acct:{u['id']}", limit=8, window=300):
        msg = "Too many attempts. Please wait a few minutes."
        return jsonify(ok=False, success=False, error=msg, message=msg), 429
    d = body()
    if d.get("confirm") is not True:
        msg = "Explicit confirmation is required to delete your account."
        return jsonify(ok=False, success=False, error=msg, message=msg), 400

    uid = u["id"]
    email = _norm_email(u.get("email") or "")
    row = q1("SELECT id, email, password_hash FROM users WHERE id=? AND COALESCE(is_guest,0)=0", (uid,))
    if not row:
        msg = "Account not found."
        return jsonify(ok=False, success=False, error=msg, message=msg), 404

    pw = str(d.get("password") or "")
    otp_code = str(d.get("otp") or "").strip()
    verified = False
    if pw:
        if row["password_hash"] and check_password_hash(row["password_hash"], pw):
            verified = True
        else:
            msg = "Incorrect password. Account was not deleted."
            return jsonify(ok=False, success=False, error=msg, message=msg), 401
    elif otp_code and email:
        ok_otp, otp_err = _consume_verified_or_otp(email, "delete_account", otp=otp_code)
        if ok_otp:
            verified = True
        else:
            msg = otp_err or "Invalid or expired verification code."
            return jsonify(ok=False, success=False, error=msg, message=msg), 401
    else:
        msg = "Please verify your password or email OTP to permanently delete your account."
        return jsonify(ok=False, success=False, error=msg, message=msg), 401

    if not verified:
        msg = "Reauthentication failed."
        return jsonify(ok=False, success=False, error=msg, message=msg), 401

    c = conn()
    try:
        with c:
            c.execute("DELETE FROM meals WHERE user_id=?", (uid,))
            c.execute("DELETE FROM fasts WHERE user_id=?", (uid,))
            c.execute("DELETE FROM favorites WHERE user_id=?", (uid,))
            c.execute("DELETE FROM day_plans WHERE user_id=?", (uid,))
            c.execute("DELETE FROM guest_transfers WHERE user_id=?", (uid,))
            c.execute("DELETE FROM recipe_selections WHERE user_id=?", (uid,))
            c.execute("DELETE FROM profiles WHERE user_id=?", (uid,))
            if email:
                c.execute("DELETE FROM otps WHERE LOWER(TRIM(email))=?", (email,))
                c.execute("DELETE FROM auth_otps WHERE LOWER(TRIM(email))=?", (email,))
            c.execute("DELETE FROM users WHERE id=?", (uid,))
    except Exception:
        app.logger.exception("Failed to permanently delete account user_id=%s", uid)
        msg = "Could not delete your account right now. Please try again."
        return jsonify(ok=False, success=False, error=msg, message=msg), 500

    gsid = session.get("guest_sid")
    if gsid:
        _guest_delete(gsid)
    keep_lang = session.get("lang", "en")
    session.clear()
    session["lang"] = keep_lang
    g.pop("user", None)
    ok_msg = translate("delete_account_success", lang)
    return jsonify(ok=True, success=True, message=ok_msg, next=url_for("auth_page"))


@app.post("/api/lang")
def set_lang():
    lang = body().get("lang")
    if lang not in dict(LANGS):
        return jsonify(error="Unsupported language"), 400
    session["lang"] = lang
    u = me()
    if u:
        if _is_ephemeral_guest(u):
            blob = _guest_load(u["guest_sid"])
            if blob:
                blob.setdefault("profile", {})["lang"] = lang
                _guest_save(u["guest_sid"], blob)
        else:
            run("UPDATE profiles SET lang=? WHERE user_id=?", (lang, u["id"]))
    return jsonify(ok=True, lang=lang)


@app.post("/api/timezone")
def set_timezone():
    d = body()
    tz_ok = valid_tz(d.get("tz"))
    if not tz_ok:
        return jsonify(error="Invalid IANA timezone"), 400
    session["tz"] = tz_ok
    u = me()
    if u:
        if _is_ephemeral_guest(u):
            blob = _guest_load(u["guest_sid"])
            if blob:
                blob["profile"]["tz"] = tz_ok
                _guest_save(u["guest_sid"], blob)
        else:
            run("UPDATE profiles SET tz=? WHERE user_id=?", (tz_ok, u["id"]))
        g.pop("user", None)
    now_u = utc_now()
    return jsonify(ok=True, tz=tz_ok, local_date=local_today(tz_ok, u), server_utc=now_u.isoformat())


@app.post("/api/account/delete")
@login_required(onboarded=False)
def delete_account():
    u = me()
    if _is_ephemeral_guest(u):
        _guest_delete(u["guest_sid"])
        session.clear()
        return jsonify(ok=True, next=url_for("landing"))
    uid = u["id"]
    for tbl, col in (("meals", "user_id"), ("day_plans", "user_id"), ("favorites", "user_id"),
                     ("fasts", "user_id"), ("profiles", "user_id"), ("users", "id")):
        run("DELETE FROM %s WHERE %s=?" % (tbl, col), (uid,))
    session.clear()
    return jsonify(ok=True, next=url_for("landing"))


# ---------------------------------------------------------------- profile / onboarding
@app.get("/onboarding")
@login_required(onboarded=False)
def onboarding():
    return render_template("onboarding.html", p=me())


@app.get("/api/profile")
@login_required(onboarded=False)
def get_profile():
    return jsonify(profile=me())


def _parse_num(val, lo, hi, label, as_int=False):
    try:
        v = int(float(val)) if as_int else round(float(val), 1)
    except (TypeError, ValueError):
        return None, f"Please enter a valid {label}"
    if not lo <= v <= hi:
        return None, f"{label} must be between {lo} and {hi}"
    return v, None


@app.route("/api/profile", methods=["POST", "PUT"])
@login_required(onboarded=False)
def save_profile():
    d = body()
    name = str(d.get("name", "")).strip()[:60]
    if not name:
        return jsonify(error="Please enter your name"), 400
    age, err = _parse_num(d.get("age"), 10, 120, "age", as_int=True)
    if err:
        return jsonify(error=err), 400
    gender = d.get("gender")
    if gender not in nd.GENDERS:
        return jsonify(error="Please choose a valid option for gender"), 400
    height, err = _parse_num(d.get("height"), 80, 250, "height (cm)")
    if err:
        return jsonify(error=err), 400
    weight, err = _parse_num(d.get("weight"), 20, 300, "current weight (kg)")
    if err:
        return jsonify(error=err), 400

    checks = (("goal", nd.GOALS), ("activity", nd.ACTIVITY), ("water", nd.WATER))
    vals = {}
    for key, allowed in checks:
        v = d.get(key)
        if v not in allowed:
            return jsonify(error="Please choose a valid option for %s" % key), 400
        vals[key] = v

    raw_diet = nd._raw_diets(d.get("diet"))
    if not raw_diet:
        return jsonify(error="Please choose at least one food type"), 400
    diet_conflicts = nd.detect_diet_conflicts(raw_diet)
    if diet_conflicts and not bool(d.get("diet_conflict_confirmed") or d.get("conflict_confirmed")):
        return jsonify(
            ok=False,
            conflict=True,
            conflicts=[[a, b] for a, b in diet_conflicts],
            error=nd.format_diet_conflict_message(raw_diet),
        ), 400
    diet_list = nd.parse_diets(raw_diet)
    vals["diet"] = diet_list

    tw = None
    if vals["goal"] in ("Weight Loss", "Weight Gain"):
        tw, err = _parse_num(d.get("target_weight"), 20, 300, "target weight (kg)")
        if err:
            return jsonify(error=err), 400
        if vals["goal"] == "Weight Loss" and tw >= weight:
            return jsonify(error="Target weight should be less than your current weight for weight loss"), 400
        if vals["goal"] == "Weight Gain" and tw <= weight:
            return jsonify(error="Target weight should be greater than your current weight for weight gain"), 400

    cur_user = me()
    routine_raw = d.get("meal_routine")
    if routine_raw is not None:
        routine_list = mc.parse_routine(routine_raw)
        if not routine_list:
            return jsonify(error="Please select at least one meal for your daily routine"), 400
        routine_json = json.dumps(routine_list)
    else:
        routine_json = json.dumps(cur_user["saved_routine"]) if cur_user and cur_user.get("saved_routine") else None

    tz_ok = valid_tz(d.get("tz")) or user_tz(cur_user)
    session["tz"] = tz_ok

    tg_dict = mc.round_targets(nd.targets({
        "age": age, "gender": gender, "height": height, "weight": weight, "target_weight": tw,
        "goal": vals["goal"], "diet": vals["diet"], "activity": vals["activity"], "notes": str(d.get("notes", ""))[:300],
    }))
    if _is_ephemeral_guest(cur_user):
        blob = _guest_load(cur_user["guest_sid"]) or _guest_default_blob()
        blob["profile"].update({
            "name": name, "age": age, "gender": gender, "height": height, "weight": weight,
            "target_weight": tw, "goal": vals["goal"], "diet": vals["diet"],
            "activity": vals["activity"], "water": vals["water"],
            "allergies": str(d.get("allergies", ""))[:200], "notes": str(d.get("notes", ""))[:300],
            "targets_json": json.dumps(tg_dict), "meal_routine": routine_json, "tz": tz_ok, "onboarded": 1,
        })
        _guest_save(cur_user["guest_sid"], blob)
    else:
        run("UPDATE profiles SET name=?, age=?, gender=?, height=?, weight=?, target_weight=?, "
            "goal=?, diet=?, activity=?, water=?, allergies=?, notes=?, targets_json=?, meal_routine=?, tz=?, onboarded=1 WHERE user_id=?",
            (name, age, gender, height, weight, tw, vals["goal"], json.dumps(vals["diet"]), vals["activity"], vals["water"],
             str(d.get("allergies", ""))[:200], str(d.get("notes", ""))[:300], json.dumps(tg_dict), routine_json, tz_ok, cur_user["id"]))
    g.pop("user", None)
    return jsonify(ok=True, profile=me(), summary=summary(me()), next=url_for("dashboard"))


@app.route("/api/routine", methods=["POST", "PUT"])
@login_required()
def save_routine():
    u = me()
    d = body()
    rt = mc.parse_routine(d.get("routine") if "routine" in d else d.get("meal_routine"))
    if not rt:
        return jsonify(error="Please select at least one meal"), 400
    apply_today = bool(d.get("apply_today", False))
    tz_ok = user_tz(u, d.get("tz"))
    today_str = local_today(tz_ok, u)

    if _is_ephemeral_guest(u):
        blob = _guest_load(u["guest_sid"]) or _guest_default_blob()
        blob["profile"]["meal_routine"] = json.dumps(rt)
        blob["profile"]["tz"] = tz_ok
        _guest_save(u["guest_sid"], blob)
    else:
        run("UPDATE profiles SET meal_routine=?, tz=? WHERE user_id=?", (json.dumps(rt), tz_ok, u["id"]))
    g.pop("user", None)
    u = me()

    daily = mc.round_targets(nd.targets(u))
    mt = mc.distribute(daily, rt)
    if apply_today:
        if _is_ephemeral_guest(u):
            blob = _guest_load(u["guest_sid"]) or _guest_default_blob()
            prev_dp = (blob.get("day_plans") or {}).get(today_str) or {}
            blob.setdefault("day_plans", {})[today_str] = {
                "day": today_str, "tz": tz_ok, "targets": daily, "meal_targets": mt,
                "routine": rt, "water_l": prev_dp.get("water_l"), "source": "edited",
            }
            _guest_save(u["guest_sid"], blob)
        else:
            existing = q1("SELECT water_l FROM day_plans WHERE user_id=? AND day=?", (u["id"], today_str))
            water_l = existing["water_l"] if existing else None
            now_iso = utc_now().isoformat()
            conn().execute(
                "INSERT INTO day_plans(user_id, day, tz, targets_json, meal_targets_json, routine_json, water_l, source, updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(user_id, day) DO UPDATE SET targets_json=excluded.targets_json, "
                "meal_targets_json=excluded.meal_targets_json, routine_json=excluded.routine_json, "
                "source='edited', updated_at=excluded.updated_at",
                (u["id"], today_str, tz_ok, json.dumps(daily), json.dumps(mt), json.dumps(rt), water_l, "edited", now_iso),
            )
            conn().commit()

    return jsonify(ok=True, routine=rt, targets=daily, meal_targets=mt,
                   apply_today=apply_today, summary=summary(u, day=today_str, tz_name=tz_ok))


@app.post("/api/day-plan/adjust")
@login_required()
def adjust_day_plan():
    """Explicitly include an occasional meal in a specific day's plan without increasing daily targets."""
    u = me()
    d = body()
    mt = str(d.get("meal_time") or "").strip()
    if not mc.is_valid(mt):
        return jsonify(error="Invalid meal type"), 400
    tz_ok = user_tz(u, d.get("tz"))
    today_str = local_today(tz_ok, u)
    day_str = parse_iso_date(d.get("day")) or today_str
    if day_str > today_str:
        return jsonify(error="Cannot adjust a future date"), 400
    plan = get_day_plan(u, day_str, tz_ok, create_if_missing=True)
    new_rt = mc.sort_meals(list(plan["routine"]) + [mt])
    new_mt = mc.distribute(plan["targets"], new_rt)
    if _is_ephemeral_guest(u):
        blob = _guest_load(u["guest_sid"]) or _guest_default_blob()
        dp = blob.setdefault("day_plans", {}).setdefault(day_str, {
            "day": day_str, "tz": tz_ok, "targets": plan["targets"], "water_l": plan.get("water_l"),
        })
        dp["meal_targets"] = new_mt
        dp["routine"] = new_rt
        dp["source"] = "adjusted"
        _guest_save(u["guest_sid"], blob)
    else:
        now_iso = utc_now().isoformat()
        conn().execute(
            "UPDATE day_plans SET meal_targets_json=?, routine_json=?, source='adjusted', updated_at=? "
            "WHERE user_id=? AND day=?",
            (json.dumps(new_mt), json.dumps(new_rt), now_iso, u["id"], day_str),
        )
        conn().commit()
    return jsonify(ok=True, day=day_str, routine=new_rt, targets=plan["targets"],
                   meal_targets=new_mt, meal_analysis=meal_analysis(u, mt, day_str, tz_ok))


@app.post("/api/water")
@login_required()
def api_water():
    u = me()
    d = body()
    tz_ok = user_tz(u, d.get("tz"))
    day_str = parse_iso_date(d.get("day")) or local_today(tz_ok, u)
    plan = get_day_plan(u, day_str, tz_ok, create_if_missing=True)
    cur_val = float(plan["water_l"]) if plan.get("water_l") is not None else float(nd.WATER_MID_L.get(u.get("water"), 1.5))
    if "delta" in d:
        try:
            new_val = round(max(0.0, min(10.0, cur_val + float(d["delta"]))), 2)
        except (TypeError, ValueError):
            return jsonify(error="Invalid water delta"), 400
    else:
        try:
            new_val = round(max(0.0, min(10.0, float(d.get("water_l", cur_val)))), 2)
        except (TypeError, ValueError):
            return jsonify(error="Invalid water value"), 400
    if _is_ephemeral_guest(u):
        blob = _guest_load(u["guest_sid"]) or _guest_default_blob()
        dp = blob.setdefault("day_plans", {}).setdefault(day_str, {
            "day": day_str, "tz": tz_ok, "targets": plan["targets"],
            "meal_targets": plan["meal_targets"], "routine": plan["routine"], "source": "snapshot",
        })
        dp["water_l"] = new_val
        _guest_save(u["guest_sid"], blob)
    else:
        conn().execute("UPDATE day_plans SET water_l=?, updated_at=? WHERE user_id=? AND day=?",
                       (new_val, utc_now().isoformat(), u["id"], day_str))
        conn().commit()
    return jsonify(ok=True, summary=summary(u, day=day_str, tz_name=tz_ok))


@app.route("/api/meals/<int:mid>", methods=["DELETE"])
@app.post("/api/meals/<int:mid>/delete")
@login_required()
def delete_meal(mid):
    u = me()
    if _is_ephemeral_guest(u):
        blob = _guest_load(u["guest_sid"]) or _guest_default_blob()
        blob["meals"] = [m for m in blob.get("meals", []) if int(m.get("id") or 0) != int(mid)]
        _guest_save(u["guest_sid"], blob)
    else:
        run("DELETE FROM meals WHERE id=? AND user_id=?", (mid, u["id"]))
    return jsonify(ok=True, summary=summary(me()))


@app.get("/settings")
@login_required()
def settings():
    u = me()
    return render_template("settings.html", p=u, t_info=nd.targets(u), active="settings")


# ---------------------------------------------------------------- app pages
@app.get("/dashboard")
@login_required()
def dashboard():
    return render_template("home.html", s=summary(me()), active="dashboard")


@app.get("/api/summary")
@login_required()
def api_summary():
    return jsonify(summary(me()))


@app.get("/my-dashboard")
@login_required()
def my_dashboard():
    return render_template("mydash.html", s=summary(me()), active="my_dashboard")


def _nutristreak_for_user(u, selected_day=None):
    tz_ok = user_tz(u)
    sel_day = parse_iso_date(selected_day) if selected_day else None
    if _is_ephemeral_guest(u):
        blob = _guest_load(u["guest_sid"]) or _guest_default_blob()
        all_rows = list(blob.get("meals") or [])
        dp_map = dict(blob.get("day_plans") or {})
    else:
        all_rows = q(
            "SELECT id, day, meal_time, name, items, kcal, protein, carbs, fats, "
            "logged_at_utc, created_at, tz FROM meals WHERE user_id=? ORDER BY day ASC, id ASC",
            (u["id"],),
        )
        dp_rows = q(
            "SELECT day, targets_json FROM day_plans WHERE user_id=?",
            (u["id"],),
        )
        dp_map = {}
        for r in dp_rows:
            try:
                dp_map[r["day"]] = {"targets": json.loads(r["targets_json"])}
            except Exception:
                pass
    return nutristreak.build_nutristreak_payload(u, all_rows, dp_map, tz_ok, selected_day=sel_day)


@app.get("/nutristreak")
@login_required()
def nutristreak_page():
    u = me()
    req_day = request.args.get("day", "").strip()
    ns = _nutristreak_for_user(u, selected_day=req_day or None)
    return render_template("nutristreak.html", ns=ns, active="nutristreak")


@app.get("/api/nutristreak")
@login_required()
def api_nutristreak():
    u = me()
    req_day = request.args.get("day", "").strip()
    return jsonify(_nutristreak_for_user(u, selected_day=req_day or None))


def _goals_payload(u, tz_name=None):
    tz_ok = valid_tz(tz_name) or user_tz(u)
    day_str = local_today(tz_ok, u)
    lang = session.get("lang", "en") if has_request_context() else "en"
    daily = mc.round_targets(nd.targets(u))
    rt = effective_routine(u)
    plan_today = get_day_plan(u, day_str, tz_ok)
    mt_map = mc.distribute(daily, rt)
    cards = []
    for mid in rt:
        tg = mt_map.get(mid, {})
        cards.append({
            "id": mid,
            "label": meal_label_i18n(mid, lang),
            "icon": mc.icon(mid),
            "time_range": mc.MEAL_TIME_RANGE.get(mid, ""),
            "kind": mc.MEAL_KIND.get(mid, "main"),
            "targets": tg,
        })
    has_logged_today = bool(q1("SELECT 1 FROM meals WHERE user_id=? AND day=? LIMIT 1", (u["id"], day_str)))
    return {
        "day": day_str,
        "tz": tz_ok,
        "daily": daily,
        "routine": rt,
        "has_meal_routine": bool(u.get("has_meal_routine")),
        "has_logged_today": has_logged_today,
        "today_plan_routine": plan_today["routine"],
        "meals": cards,
        "all_options": mc.options(rt, translate=lambda k: translate(k, lang)),
    }


@app.get("/goals")
@login_required()
def goals_page():
    u = me()
    return render_template("goals.html", gdata=_goals_payload(u), active="goals")


@app.get("/api/goals")
@login_required()
def api_goals():
    return jsonify(_goals_payload(me()))


def _history_payload(u, day_str=None, tz_name=None):
    tz_ok = valid_tz(tz_name) or user_tz(u)
    cur_today = local_today(tz_ok, u)
    sel_day = parse_iso_date(day_str) or cur_today
    if sel_day > cur_today:
        return None, "Cannot view future dates"
    lang = session.get("lang", "en") if has_request_context() else "en"
    plan = get_day_plan(u, sel_day, tz_ok)
    daily_tg = plan["targets"]
    cons_day = consumed(u["id"], sel_day)
    daily_pct = {k: min(100, round(cons_day[k] / daily_tg[k] * 100)) if daily_tg.get(k) else 0 for k in nd.NUT}
    daily_rem = {k: r1(max(0.0, float(daily_tg.get(k, 0.0)) - cons_day[k])) for k in nd.NUT}

    if _is_ephemeral_guest(u):
        blob = _guest_load(u["guest_sid"]) or _guest_default_blob()
        rows = sorted(
            [m for m in blob.get("meals", []) if m.get("day") == sel_day],
            key=lambda m: int(m.get("id") or 0),
        )
    else:
        rows = q(
            "SELECT id, meal_time, name, items, kcal, protein, carbs, fats, fiber, vitc, calcium, iron, "
            "sugar_g, added_sugar_g, sugar_known_count, added_sugar_known_count, sugar_item_count, "
            "logged_at_utc, created_at, tz, source, est_price FROM meals "
            "WHERE user_id=? AND day=? ORDER BY id ASC",
            (u["id"], sel_day),
        )
    grouped = {}
    all_day_raw_items = []
    for r in rows:
        mt = r["meal_time"] or "o"
        grp = grouped.setdefault(mt, {
            "meal_time": mt,
            "meal_label": meal_label_i18n(mt, lang),
            "meal_icon": mc.icon(mt),
            "time_range": mc.MEAL_TIME_RANGE.get(mt, ""),
            "consumed": {k: 0.0 for k in nd.NUT},
            "dishes": [],
            "raw_items": [],
            "first_time": "",
            "last_time": "",
            "record_ids": [],
        })
        grp["record_ids"].append(r["id"])
        for k in nd.NUT:
            grp["consumed"][k] += float(r[k] or 0.0)
        tm_str = format_local_time(r["logged_at_utc"] or r["created_at"], r["tz"] or tz_ok)
        if tm_str:
            if not grp["first_time"]:
                grp["first_time"] = tm_str
            grp["last_time"] = tm_str
        try:
            raw_items = json.loads(r["items"] or "[]")
        except Exception:
            raw_items = []
        if isinstance(raw_items, list):
            grp["raw_items"].extend(raw_items)
            all_day_raw_items.extend(raw_items)
        for d_item in _expand_meal_items(raw_items, lang):
            d_item["meal_record_id"] = r["id"]
            d_item["logged_time"] = tm_str
            grp["dishes"].append(d_item)

    # Sort confirmed meals chronologically using central meal_config
    logged_meals = []
    for mt in mc.sort_meals(list(grouped.keys())):
        grp = grouped[mt]
        orig_tg = plan["meal_targets"].get(mt)
        has_target = isinstance(orig_tg, dict) and orig_tg.get("kcal", 0) > 0
        mt_tg = orig_tg if has_target else {k: 0.0 for k in nd.NUT}
        cons_r = {k: r1(grp["consumed"][k]) for k in nd.NUT}
        rem_r = {k: r1(max(0.0, float(mt_tg.get(k, 0.0)) - grp["consumed"][k])) for k in nd.NUT}
        pct_r = {k: min(100, round(grp["consumed"][k] / mt_tg[k] * 100)) if mt_tg.get(k) else 0 for k in nd.NUT}
        meal_sug = nd.sugar_totals(grp["raw_items"])
        logged_meals.append({
            "meal_time": mt,
            "meal_label": grp["meal_label"],
            "meal_icon": grp["meal_icon"],
            "time_range": grp["time_range"],
            "logged_time": grp["first_time"],
            "consumed": cons_r,
            "sugar": meal_sug,
            "target": {k: r1(mt_tg.get(k, 0.0)) for k in nd.NUT},
            "has_target": has_target,
            "remaining": rem_r,
            "pct": pct_r,
            "dishes": grp["dishes"],
            "record_ids": grp["record_ids"],
        })

    day_sug = nd.sugar_totals(all_day_raw_items)
    sel_date_obj = date.fromisoformat(sel_day)
    prev_day = (sel_date_obj - timedelta(days=1)).isoformat()
    next_day = (sel_date_obj + timedelta(days=1)).isoformat()
    can_next = next_day <= cur_today
    disp_date = sel_date_obj.strftime("%d %b %Y") + (" (Today)" if sel_day == cur_today else "")

    return {
        "day": sel_day,
        "today": cur_today,
        "tz": tz_ok,
        "is_today": sel_day == cur_today,
        "display_date": disp_date,
        "prev_day": prev_day,
        "next_day": next_day if can_next else None,
        "can_next": can_next,
        "daily_summary": {
            "targets": {k: r1(v) for k, v in daily_tg.items()},
            "consumed": {k: r1(v) for k, v in cons_day.items()},
            "remaining": daily_rem,
            "pct": daily_pct,
            "sugar": day_sug,
        },
        "logged_meals": logged_meals,
        "meal_count": len(logged_meals),
        "plan_source": plan["source"],
    }, None


@app.get("/history")
@login_required()
def history_page():
    u = me()
    req_day = request.args.get("day", "").strip()
    open_meal = request.args.get("meal", "").strip()
    hdata, err = _history_payload(u, req_day)
    if err:
        hdata, _ = _history_payload(u, None)
    return render_template("history.html", h=hdata, open_meal=open_meal, active="history")


@app.get("/api/history")
@login_required()
def api_history():
    u = me()
    req_day = request.args.get("day", "").strip()
    hdata, err = _history_payload(u, req_day)
    if err:
        return jsonify(error=err), 400
    return jsonify(hdata)


@app.get("/api/meal-analysis")
@login_required()
def api_meal_analysis():
    u = me()
    mt = (request.args.get("meal_time") or flow().get("meal_time") or effective_routine(u)[0]).strip()
    day_str = parse_iso_date(request.args.get("day")) or flow().get("day") or local_today(u=u)
    return jsonify(meal_analysis(u, mt, day_str=day_str))


@app.get("/fasting")
@login_required()
def fasting():
    return render_template("fasting.html", active="fasting")


def _recipe_review_mode():
    return rc.is_review_mode(host=request.host)


def _normalize_recipe_items(raw_items):
    """Normalize dish items [{id, name, qty, state_section, unit}] deduplicating by id/name."""
    out = []
    seen = {}
    for it in raw_items or []:
        if not isinstance(it, dict):
            continue
        fid = str(it.get("id") or it.get("food_id") or "").strip()
        f = nd.FOODS_BY_ID.get(fid) if fid else None
        name = str(it.get("name") or (f["name"] if f else "")).strip()
        if not name:
            continue
        try:
            qty = max(0.5, min(20.0, round(float(it.get("qty") or it.get("servings") or 1) * 2) / 2))
        except (TypeError, ValueError):
            qty = 1.0
        state_sec = str(it.get("state_section") or (f["state_section"] if f else "")).strip()
        unit = str(it.get("unit") or (f["unit"] if f else "1 serving")).strip()
        dedup_key = fid or name.lower()
        if dedup_key in seen:
            prev = seen[dedup_key]
            prev["qty"] = min(20.0, round((prev["qty"] + qty) * 2) / 2)
        else:
            rec = {"id": fid, "name": name, "qty": qty, "state_section": state_sec, "unit": unit}
            seen[dedup_key] = rec
            out.append(rec)
    return out


def _user_meal_groups_for_recipes(u, limit=25):
    """Collect recent logged meals grouped by (day, meal_time) for 'Get Recipe from My Selection'."""
    if _is_ephemeral_guest(u):
        blob = _guest_load(u["guest_sid"]) or {}
        rows = list(reversed(blob.get("meals") or []))
    else:
        rows = q(
            "SELECT id, day, meal_time, name, items, source, created_at FROM meals WHERE user_id=? ORDER BY day DESC, id DESC LIMIT 120",
            (u["id"],),
        )
    grouped = {}
    order = []
    for raw_r in rows:
        r = dict(raw_r)
        day_s = str(r.get("day") or "").strip()
        mt = str(r.get("meal_time") or "o").strip()
        gkey = (day_s, mt)
        if gkey not in grouped:
            grouped[gkey] = {
                "day": day_s,
                "meal_time": mt,
                "meal_label": meal_label_i18n(mt, session.get("lang", "en")),
                "items": [],
                "has_gap_fill": False,
                "meal_ids": [],
            }
            order.append(gkey)
        grp = grouped[gkey]
        grp["meal_ids"].append(r.get("id"))
        if str(r.get("source") or "").lower() in ("gap", "recommendation", "gap_fill", "combo"):
            grp["has_gap_fill"] = True
        try:
            parsed_items = json.loads(r.get("items") or "[]")
        except Exception:
            parsed_items = []
        for it in parsed_items:
            if not isinstance(it, dict):
                continue
            fid = str(it.get("id") or "").strip()
            f = nd.FOODS_BY_ID.get(fid) if fid else None
            nm = str(it.get("name") or (f["name"] if f else "")).strip()
            if not nm:
                continue
            grp["items"].append({
                "id": fid,
                "name": nm,
                "qty": it.get("qty", 1),
                "state_section": (f["state_section"] if f else ""),
                "unit": str(it.get("unit") or (f["unit"] if f else "1 serving")),
            })
    out = []
    for k in order[:limit]:
        g = grouped[k]
        g["items"] = _normalize_recipe_items(g["items"])
        if g["items"]:
            out.append(g)
    return out


def _user_saved_recipe_selections(u, limit=20):
    """Fetch user-isolated saved custom / gap-filling selections."""
    if _is_ephemeral_guest(u):
        raw = list(session.get("guest_recipe_selections") or [])
        return raw[:limit]
    rows = q(
        "SELECT id, source_type, title, meal_time, day, items_json, created_at FROM recipe_selections WHERE user_id=? ORDER BY id DESC LIMIT ?",
        (u["id"], limit),
    )
    out = []
    for raw_r in rows:
        r = dict(raw_r)
        try:
            items = _normalize_recipe_items(json.loads(r.get("items_json") or "[]"))
        except Exception:
            items = []
        if not items:
            continue
        out.append({
            "id": r["id"],
            "source_type": r.get("source_type") or "custom",
            "title": r.get("title") or "Custom Selection",
            "meal_time": r.get("meal_time") or "",
            "day": r.get("day") or "",
            "items": items,
            "created_at": r.get("created_at") or "",
        })
    return out


def _save_user_recipe_selection(u, title, items, source_type="custom", meal_time="", day=""):
    norm_items = _normalize_recipe_items(items)
    if not norm_items:
        return None
    clean_title = (str(title or "").strip() or "Custom Meal Selection")[:120]
    if _is_ephemeral_guest(u):
        cur = list(session.get("guest_recipe_selections") or [])
        new_id = f"g{int(time.time() * 1000)}"
        cur.insert(0, {
            "id": new_id,
            "source_type": source_type,
            "title": clean_title,
            "meal_time": meal_time,
            "day": day,
            "items": norm_items,
            "created_at": local_today(u=u),
        })
        session["guest_recipe_selections"] = cur[:15]
        return new_id
    return run(
        "INSERT INTO recipe_selections(user_id, source_type, title, meal_time, day, items_json) VALUES(?,?,?,?,?,?)",
        (u["id"], source_type, clean_title, meal_time, day, json.dumps(norm_items)),
    )


@app.get("/recipes")
@login_required()
def recipes():
    return render_template("recipes.html", active="recipes", review_mode=_recipe_review_mode())


@app.get("/recipes/build")
@login_required()
def recipes_build():
    return render_template(
        "recipes_build.html",
        active="recipes",
        sections=nd.STATE_SECTIONS,
        review_mode=_recipe_review_mode(),
    )


@app.get("/recipes/selections")
@login_required()
def recipes_selections():
    u = me()
    meal_groups = _user_meal_groups_for_recipes(u, limit=25)
    saved_sels = _user_saved_recipe_selections(u, limit=20)
    return render_template(
        "recipes_selections.html",
        active="recipes",
        meal_groups=meal_groups,
        saved_selections=saved_sels,
        review_mode=_recipe_review_mode(),
    )


@app.route("/recipes/results", methods=["GET", "POST"])
@login_required()
def recipes_results():
    u = me()
    review_mode = _recipe_review_mode()
    items = []
    source_title = "Your Selected Recipes"
    source_sub = ""
    back_href = "/recipes"

    if request.method == "POST":
        raw_json = request.form.get("items") or ""
        source_title = (request.form.get("title") or source_title).strip()[:120]
        source_sub = (request.form.get("subtitle") or "").strip()[:160]
        back_href = _safe_return_path(request.form.get("back") or "/recipes/build", default="/recipes/build")
        try:
            items = _normalize_recipe_items(json.loads(raw_json))
        except Exception:
            items = []
        if items and request.form.get("save_selection") == "1":
            src_type = (request.form.get("source_type") or "custom").strip()[:32]
            _save_user_recipe_selection(u, source_title, items, source_type=src_type)
    else:
        mt = (request.args.get("meal_time") or "").strip()
        day_s = parse_iso_date(request.args.get("day")) or ""
        sel_id = (request.args.get("selection_id") or "").strip()
        items_q = (request.args.get("items") or "").strip()
        back_href = _safe_return_path(request.args.get("back") or "", default="/recipes")

        if sel_id:
            if _is_ephemeral_guest(u):
                hit = next((s for s in (session.get("guest_recipe_selections") or []) if str(s.get("id")) == sel_id), None)
                if hit:
                    items = _normalize_recipe_items(hit.get("items") or [])
                    source_title = hit.get("title") or source_title
                    source_sub = f"Saved selection · {hit.get('created_at') or ''}".strip(" ·")
            else:
                try:
                    sid_int = int(sel_id)
                except ValueError:
                    sid_int = -1
                row = q1(
                    "SELECT title, items_json, created_at FROM recipe_selections WHERE id=? AND user_id=?",
                    (sid_int, u["id"]),
                )
                if row:
                    rd = dict(row)
                    items = _normalize_recipe_items(json.loads(rd.get("items_json") or "[]"))
                    source_title = rd.get("title") or source_title
                    source_sub = "From your saved selection"
            if back_href == "/recipes":
                back_href = "/recipes/selections"
        elif mt and day_s:
            if _is_ephemeral_guest(u):
                blob = _guest_load(u["guest_sid"]) or {}
                mrows = [m for m in (blob.get("meals") or []) if m.get("day") == day_s and m.get("meal_time") == mt]
            else:
                mrows = q(
                    "SELECT items, name, source FROM meals WHERE user_id=? AND day=? AND meal_time=? ORDER BY id ASC",
                    (u["id"], day_s, mt),
                )
            raw_list = []
            for raw_mr in mrows:
                mr = dict(raw_mr)
                try:
                    parsed = json.loads(mr.get("items") or "[]")
                except Exception:
                    parsed = []
                for it in parsed:
                    if isinstance(it, dict):
                        raw_list.append(it)
            items = _normalize_recipe_items(raw_list)
            lbl = meal_label_i18n(mt, session.get("lang", "en"))
            source_title = f"{lbl} Recipes"
            source_sub = f"{lbl} · {day_s} ({len(items)} {'dish' if len(items) == 1 else 'dishes'})"
            if back_href == "/recipes":
                back_href = f"/analysis/overview?meal_time={mt}&day={day_s}"
        elif items_q:
            try:
                items = _normalize_recipe_items(json.loads(items_q))
            except Exception:
                items = []
            source_title = (request.args.get("title") or source_title).strip()[:120]
            source_sub = (request.args.get("subtitle") or "").strip()[:160]

    cards = [
        rc.resolve_dish_recipe(
            dish_name=it["name"],
            requested_servings=it["qty"],
            state_section=it.get("state_section", ""),
            unit=it.get("unit", ""),
            food_id=it.get("id", ""),
            review_mode=review_mode,
        )
        for it in items
    ]
    avail_count = sum(1 for c in cards if c["available"])
    first_avail_idx = next((i for i, c in enumerate(cards) if c["available"]), -1)
    return render_template(
        "recipes_results.html",
        active="recipes",
        cards=cards,
        avail_count=avail_count,
        first_avail_idx=first_avail_idx,
        source_title=source_title,
        source_sub=source_sub,
        back_href=back_href,
        review_mode=review_mode,
    )


@app.post("/api/recipes/resolve")
@login_required()
def api_recipes_resolve():
    d = body()
    items = _normalize_recipe_items(d.get("items") or [])
    review_mode = _recipe_review_mode()
    cards = [
        rc.resolve_dish_recipe(
            dish_name=it["name"],
            requested_servings=it["qty"],
            state_section=it.get("state_section", ""),
            unit=it.get("unit", ""),
            food_id=it.get("id", ""),
            review_mode=review_mode,
        )
        for it in items
    ]
    return jsonify(ok=True, review_mode=review_mode, cards=cards)


@app.post("/api/recipes/selections")
@login_required()
def api_recipes_save_selection():
    u = me()
    d = body()
    items = _normalize_recipe_items(d.get("items") or [])
    if not items:
        return jsonify(ok=False, error="Please select at least one dish."), 400
    title = (d.get("title") or "Custom Selection").strip()[:120]
    source_type = (d.get("source_type") or "custom").strip()[:32]
    mt = (d.get("meal_time") or "").strip()[:16]
    day_s = parse_iso_date(d.get("day")) or ""
    sid = _save_user_recipe_selection(u, title, items, source_type=source_type, meal_time=mt, day=day_s)
    return jsonify(ok=True, selection_id=sid, url=url_for("recipes_results", selection_id=sid))


@app.get("/remedy")
@login_required()
def remedy():
    return render_template("remedy.html", junk=nd.JUNK, active="remedy")


# ---------------------------------------------------------------- analysis flow
@app.get("/analysis/start")
@login_required()
def analysis_start():
    session["flow"] = {}
    return redirect(url_for("flow_cuisine"))


@app.get("/analysis/cuisine")
@login_required()
def flow_cuisine():
    opts = [
        dict(
            id=n,
            label=n,
            emoji=e,
            img=cuisine_img(n),
            landmark=cuisine_landmark(n),
            is_other=(n == "Other"),
        )
        for n, e in nd.CUISINES
    ]
    return render_template("flow_select.html", step=1, key="cuisine", options=opts, selected=flow().get("cuisine"),
                           title="Select Your Cuisine Type", sub="Choose the cuisine you usually prefer for your meals.",
                           next_url=url_for("flow_meal_time"), back_url=url_for("dashboard"))


@app.get("/analysis/meal-time")
@login_required()
def flow_meal_time():
    u = me()
    lang = session.get("lang", "en")
    rt = effective_routine(u)
    opts = [
        dict(
            id=o["id"],
            label=o["label"],
            time_range=o["time_range"],
            icon=o["icon"],
            in_routine=o["in_routine"],
            img=meal_img(o["id"]),
        )
        for o in mc.options(rt, translate=lambda k: translate(k, lang))
    ]
    sel = flow().get("meal_time")
    return render_template("flow_select.html", step=2, key="meal_time", options=opts, selected=sel,
                           title=translate("select_meal_time", lang),
                           sub="Your daily routine meals are highlighted. You can also log an occasional meal.",
                           next_url=url_for("flow_prefs"), back_url=url_for("flow_cuisine"))


@app.get("/analysis/preferences")
@login_required()
def flow_prefs():
    default_diets = me()["diet"] or ["Vegetarian"]
    p = flow().get("prefs") or {"meal_type": default_diets, "food_pref": nd.FOOD_PREF[0],
                                "cooking_time": "Under 15 Minutes"}
    p = dict(p, meal_type=nd.parse_diets(p.get("meal_type")) or default_diets)
    return render_template("flow_select.html", step=3, key="prefs", prefs=p, title="Meal Preferences",
                           sub="Tell us your food preferences so we can personalize your meals for you.",
                           next_url=url_for("flow_log"), back_url=url_for("flow_meal_time"))


@app.post("/api/flow")
@login_required()
def api_flow():
    d, fl = body(), flow()
    if "cuisine" in d and d["cuisine"] in [c[0] for c in nd.CUISINES]:
        fl["cuisine"] = d["cuisine"]
    if "meal_time" in d and (mc.is_valid(d["meal_time"]) or d["meal_time"] in nd.MEAL_SHARE):
        fl["meal_time"] = d["meal_time"]
        fl["day"] = parse_iso_date(d.get("day")) or local_today(u=me())
    if isinstance(d.get("prefs"), dict):
        p = d["prefs"]
        raw_mt = nd._raw_diets(p.get("meal_type"))
        if not raw_mt:
            return jsonify(ok=False, error="Please choose at least one food type."), 400
        conflicts = nd.detect_diet_conflicts(raw_mt)
        if conflicts and not bool(p.get("conflict_confirmed") or p.get("diet_conflict_confirmed")):
            return jsonify(
                ok=False,
                conflict=True,
                conflicts=[[a, b] for a, b in conflicts],
                error=nd.format_diet_conflict_message(raw_mt),
            ), 400
        if p.get("food_pref") in nd.FOOD_PREF and p.get("cooking_time") in nd.COOK_TIME:
            fl["prefs"] = {"meal_type": raw_mt, "food_pref": p["food_pref"], "cooking_time": p["cooking_time"]}
    save_flow()
    return jsonify(ok=True, meal_time=fl.get("meal_time"), day=fl.get("day"))


def _food_dto(f, u, pref_cuisine, lang):
    return dict(
        id=f["id"],
        name=nd.localized_name(f, lang),
        name_en=f["name"],
        name_hi=f.get("name_hi", f["name"]),
        name_mr=f.get("name_mr", f["name"]),
        name_gu=f.get("name_gu", f["name"]),
        kcal=round(f["kcal"]),
        protein=round(f["protein"], 1),
        carbs=round(f["carbs"], 1),
        fats=round(f["fats"], 1),
        sugar=round(f["sugar"], 1) if f.get("sugar") is not None else None,
        added_sugar=round(f["added_sugar"], 1) if f.get("added_sugar") is not None else None,
        unit=f["unit"],
        state_section=f["state_section"],
        sub_region=f["sub_region"],
        cuisines=f["cuisines"],
        preferred=bool(pref_cuisine and pref_cuisine in f["cuisines"]),
        diet=f["diet"],
        diet_ok=nd.diet_ok(f, u["diet"]),
        allergy_ok=nd.allergy_ok(f, u["allergies"]),
        emoji=f["emoji"],
        img=food_img(f["id"]),
    )


@app.get("/analysis/log")
@login_required()
def flow_log():
    sel_cuisine = flow().get("cuisine") or ""
    mapped_secs = nd.CUISINE_TO_STATES.get(sel_cuisine, [])
    return render_template("log.html", sections=nd.STATE_SECTIONS, selected_cuisine=sel_cuisine,
                           default_section=mapped_secs[0] if mapped_secs else "", i18n_texts=I18N_TEXT)


@app.get("/api/foods/sections")
@login_required()
def api_food_sections():
    return jsonify(nd.STATE_SECTIONS)


@app.get("/api/foods")
@app.get("/api/foods/search")
@login_required()
def api_foods():
    u = me()
    qs = request.args.get("q", "").strip()[:80]
    sec = request.args.get("section", "").strip()
    sub = request.args.get("sub_region", "").strip()
    explicit_cui = request.args.get("cuisine", "").strip()
    pref_cuisine = "" if explicit_cui == "__none__" else (explicit_cui if explicit_cui and explicit_cui != "__all__" else (flow().get("cuisine") or ""))
    diet_only = request.args.get("diet_only") == "1"
    show_all = request.args.get("all") == "1"
    want_meta = request.args.get("meta") == "1"
    lang = (request.args.get("lang") or session.get("lang", "en")).strip()
    if lang not in ("en", "hi", "mr", "gu"):
        lang = "en"
    try:
        limit = min(150, max(1, int(request.args.get("limit", 80 if show_all else 10))))
    except (TypeError, ValueError):
        limit = 80 if show_all else 10

    # Filtering by specific state section only happens when a user explicitly selects a state tab/dropdown,
    # NEVER solely from Step 1 cuisine selection (Step 1 cuisine only ranks matches first).
    if sec and sec not in ("__all__", "__cuisine__"):
        pool = list(nd.FOODS_BY_SECTION.get(sec, []))
    else:
        pool = list(nd.FOODS)

    if sub and sub != "__all__":
        pool = [f for f in pool if f["sub_region"] == sub]
    if diet_only:
        pool = [f for f in pool if nd.diet_ok(f, u["diet"]) and nd.allergy_ok(f, u["allergies"])]
    if request.args.get("exclude_packaged") == "1":
        pool = [
            f for f in pool
            if not f.get("raw") and not rc.is_ineligible_for_recipe(
                dish_name=f["name"],
                state_section=f["state_section"],
                unit=f["unit"],
                entry=rc.match_catalog_entry(f["name"], f["state_section"], f["unit"]),
            )
        ]

    suggestions = []
    if qs:
        found, suggestions = nd.search_foods(pool, qs, pref_cuisine=pref_cuisine)
    else:
        non_comp = [f for f in pool if not f["component"]]
        if pref_cuisine:
            pref_list = [f for f in non_comp if pref_cuisine in f["cuisines"]]
            other_list = [f for f in non_comp if pref_cuisine not in f["cuisines"]]
            if show_all:
                # Preferred cuisine first, then the rest of the dataset immediately following under View More Options
                pref_head = pref_list[:max(15, limit // 2)]
                rest_need = max(10, limit - len(pref_head))
                found = pref_head + other_list[:rest_need + 1]
            else:
                found = (pref_list + other_list)
        else:
            pop_ids = [i for i in nd.POPULAR if i in nd.FOODS_BY_ID]
            pop_set = set(pop_ids)
            pop_foods = [nd.FOODS_BY_ID[i] for i in pop_ids if nd.FOODS_BY_ID[i] in pool]
            other_foods = [f for f in non_comp if f["id"] not in pop_set]
            found = pop_foods + other_foods if pop_foods else non_comp

    total = len(found)
    sliced = found[:limit]
    items_out = [_food_dto(f, u, pref_cuisine, lang) for f in sliced]
    if want_meta:
        sugg_out = [_food_dto(f, u, pref_cuisine, lang) for f in suggestions]
        return jsonify(items=items_out, suggestions=sugg_out, total=total, has_more=total > limit)
    return jsonify(items_out)


@app.get("/api/foods/<fid>")
@login_required()
def api_food_detail(fid):
    f = nd.FOODS_BY_ID.get(fid)
    if not f:
        return jsonify(error="Not found"), 404
    lang = session.get("lang", "en")
    clean = {k: v for k, v in f.items() if k != "_idx"}
    clean["name"] = nd.localized_name(f, lang)
    clean["name_en"] = f["name"]
    return jsonify(dict(clean, img=food_img(fid)))


@app.get("/api/options/cuisines")
def api_opt_cuisines():
    return jsonify([{"id": n, "label": n, "img": cuisine_img(n)} for n, _ in nd.CUISINES])


@app.get("/api/options/meal-times")
def api_opt_meals():
    u = me()
    lang = session.get("lang", "en")
    rt = effective_routine(u) if u else []
    return jsonify([
        dict(o, img=meal_img(o["id"]))
        for o in mc.options(rt, translate=lambda k: translate(k, lang))
    ])


@app.get("/api/options/goals")
def api_opt_goals():
    return jsonify(nd.GOALS)


@app.get("/api/dashboard/today")
@app.get("/api/dashboard/summary")
@login_required()
def api_dashboard_today():
    return jsonify(summary(me()))


@app.get("/api/nutrition-gap")
@login_required()
def api_nutrition_gap():
    return jsonify(summary(me())["left"])


@app.post("/api/flow/rename")
@login_required()
def flow_rename():
    u = me()
    name = str(body().get("name", "")).strip()[:120]
    if not name:
        return jsonify(error="Enter a valid meal name"), 400
    if _is_ephemeral_guest(u):
        mid = flow().get("meal_id")
        blob = _guest_load(u["guest_sid"]) or _guest_default_blob()
        target = next((m for m in blob.get("meals", []) if int(m.get("id") or 0) == int(mid or -1)), None)
        if not target and blob.get("meals"):
            target = blob["meals"][-1]
        if not target:
            return jsonify(error="Enter a valid meal name"), 400
        target["name"] = name
        _guest_save(u["guest_sid"], blob)
        return jsonify(ok=True, name=name)
    m = current_meal(u)
    if not m:
        return jsonify(error="Enter a valid meal name"), 400
    run("UPDATE meals SET name=? WHERE id=? AND user_id=?", (name, m["id"], u["id"]))
    return jsonify(ok=True, name=name)


@app.post("/api/flow/items")
@login_required()
def flow_items():
    items = items_valid(body().get("items"))
    if not items:
        return jsonify(error="Select at least one food"), 400
    for it in items:
        it["_section"] = "manual"
    flow()["items"] = items
    flow()["scan_mode"] = "manual"
    flow().pop("scan_id", None)
    flow().pop("skipped_items", None)
    save_flow()
    return jsonify(ok=True, next=url_for("flow_detected"))


@app.get("/analysis/camera")
@login_required()
def flow_camera():
    return redirect(url_for("flow_log"))


_SCAN_RATE = {}
_SCAN_LIMIT = 15
_SCAN_WINDOW = 60.0


def _scan_rate_ok(uid):
    now = time.monotonic()
    ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "local").split(",")[0].strip()
    key = f"u:{uid}|ip:{ip}"
    hits = [t for t in _SCAN_RATE.get(key, []) if now - t < _SCAN_WINDOW]
    if len(hits) >= _SCAN_LIMIT:
        _SCAN_RATE[key] = hits
        return False
    hits.append(now)
    _SCAN_RATE[key] = hits
    return True


_SCAN_ERR_I18N_MAP = {
    "api_config_missing": "scan_err_config",
    "service_unavailable": "scan_err_unavailable",
    "quota_exhausted": "scan_err_quota",
    "invalid_photo": "scan_err_invalid_photo",
    "scan_timeout": "scan_err_timeout",
}


@app.post("/api/scan")
@login_required()
def api_scan():
    lang = session.get("lang", "en")
    u = me()
    if not _scan_rate_ok(u["id"]):
        msg = translate("scan_err_quota", lang)
        return jsonify(status="error", error_code="quota_exhausted", error=msg, message=msg), 429
    raw_image = None
    upload = request.files.get("image") if request.files else None
    if upload and upload.filename:
        raw_bytes = upload.read()
        if not raw_bytes:
            msg = translate("scan_err_invalid_photo", lang)
            return jsonify(status="error", error_code="invalid_photo", error=msg, message=msg), 400
        mime = (upload.mimetype or "").lower().strip()
        if mime == "image/jpg":
            mime = "image/jpeg"
        if mime not in ("image/jpeg", "image/png", "image/webp"):
            ext = Path(upload.filename).suffix.lower()
            mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(ext, "")
        if mime not in ("image/jpeg", "image/png", "image/webp"):
            msg = translate("scan_err_invalid_photo", lang)
            return jsonify(status="error", error_code="invalid_photo", error=msg, message=msg), 400
        raw_image = f"data:{mime};base64,{base64.b64encode(raw_bytes).decode('ascii')}"
    else:
        d = request.get_json(silent=True)
        if isinstance(d, dict):
            raw_image = d.get("image")
    if not raw_image:
        msg = translate("scan_err_invalid_photo", lang)
        return jsonify(status="error", error_code="invalid_photo", error=msg, message=msg), 400
    try:
        clean_url = vision.validate_data_url(raw_image)
    except ValueError:
        msg = translate("scan_err_invalid_photo", lang)
        return jsonify(status="error", error_code="invalid_photo", error=msg, message=msg), 400

    try:
        res = vision.scan_plate(clean_url, nd)
    except vision.ai_providers.VisionScanError as exc:
        app.logger.warning("Food camera scan failed: code=%s detail=%s", exc.code, exc)
        i18n_key = _SCAN_ERR_I18N_MAP.get(exc.code, "scan_err_unavailable")
        msg = translate(i18n_key, lang)
        return jsonify(status="error", error_code=exc.code, error=msg, message=msg), exc.http_status
    except Exception:
        app.logger.exception("Unexpected error during food camera scan")
        msg = translate("scan_err_unavailable", lang)
        return jsonify(status="error", error_code="service_unavailable", error=msg, message=msg), 500

    if not res.get("is_food") or not res.get("items"):
        # Clear any previous scan results in session so stale items cannot be logged
        fl = flow()
        fl.pop("items", None)
        fl.pop("skipped_items", None)
        fl.pop("cands", None)
        fl.pop("scan_id", None)
        fl.pop("scan_mode", None)
        save_flow()
        reason = res.get("rejection_reason") or "non_food"
        if reason == "unidentifiable":
            title_txt = translate("unable_identify_food", lang)
            msg_txt = translate("unable_identify_food_sub", lang)
        else:
            reason = "non_food"
            title_txt = translate("non_food_detected", lang)
            msg_txt = translate("non_food_detected_sub", lang)
        return jsonify(
            status="no_food",
            is_food=False,
            rejection_reason=reason,
            title=title_txt,
            detail=msg_txt,
            food_name="",
            confidence=res.get("confidence", 0.0),
            nutrition={},
            source="none",
            items=[],
            message=translate("no_food_detected", lang),
        )

    scan_id = secrets.token_hex(8)
    flow().update(items=res["items"], skipped_items=[], cands=None, scan_mode="scan", scan_id=scan_id)
    save_flow()
    return jsonify(
        status="ok",
        is_food=True,
        scan_id=scan_id,
        food_name=res["food_name"],
        confidence=res["confidence"],
        nutrition=res["nutrition"],
        source=res["source"],
        alternatives=res.get("alternatives", []),
        next=url_for("flow_detected"),
        items=res["items"],
    )


@app.post("/api/scan/rematch")
@login_required()
def api_scan_rematch():
    d = body()
    name = str(d.get("name") or "").strip()[:120]
    if not name:
        return jsonify(error="Food name is required"), 400
    grams = None
    if d.get("grams") is not None and str(d.get("grams")).strip() != "":
        try:
            g = float(d["grams"])
            if g > 0 and g <= 5000:
                grams = g
        except (TypeError, ValueError):
            return jsonify(error="Invalid grams value"), 400
    count = None
    if d.get("count") is not None and str(d.get("count")).strip() != "":
        try:
            c = int(d["count"])
            if 1 <= c <= 100:
                count = c
        except (TypeError, ValueError):
            return jsonify(error="Invalid count value"), 400
    try:
        item = vision.rematch_item(
            name,
            nd,
            grams=grams,
            count=count,
            brand=d.get("brand"),
            variant=d.get("variant"),
            preparation=d.get("preparation"),
            fetch_ai_if_unmatched=bool(d.get("fetch_ai", True)),
        )
    except Exception:
        app.logger.exception("Scan rematch failed")
        lang = session.get("lang", "en")
        return jsonify(error=translate("scan_failed_err", lang)), 500
    return jsonify(ok=True, item=item)


@app.get("/analysis/choose")
@login_required()
def flow_choose():
    cands = flow().get("cands")
    if not cands:
        return redirect(url_for("flow_log"))
    det_map = {"veg_pulao": "det_pulao", "dal_khichdi": "det_khichdi"}
    for c in cands:
        fid = c["items"][0]["id"]
        f = nd.FOODS_BY_ID[fid]
        c["emoji"] = f["emoji"]
        img_id = "roti_sabji_rice" if c["key"] == "roti_sabji_rice" else det_map.get(fid, fid)
        c["img"] = food_img(img_id)
    return render_template("choose.html", cands=cands)


@app.post("/api/flow/choose")
@login_required()
def flow_choose_post():
    key = body().get("key")
    for c in flow().get("cands", []):
        if c["key"] == key:
            flow()["items"] = c["items"]
            save_flow()
            return jsonify(ok=True, next=url_for("flow_detected"))
    return jsonify(error="Choose one of the options"), 400


@app.get("/analysis/detected")
@login_required()
def flow_detected():
    items = flow().get("items")
    skipped_items = flow().get("skipped_items") or []
    if not items and not skipped_items:
        return redirect(url_for("flow_log"))
    lang = session.get("lang", "en")
    foods = []
    for i in (items or []):
        if i.get("source") == "ai":
            foods.append({
                "source": "ai",
                "_section": i.get("_section", "scanned"),
                "id": i.get("id", "ai_item"),
                "name": i.get("name", "Estimated dish"),
                "detected_name": i.get("detected_name", i.get("name", "")),
                "brand": i.get("brand"),
                "variant": i.get("variant"),
                "preparation": i.get("preparation"),
                "serving_label": i.get("serving_label"),
                "is_packaged": bool(i.get("is_packaged")),
                "packet_net_weight_g": i.get("packet_net_weight_g"),
                "portion_size": i.get("portion_size"),
                "scale_basis": i.get("scale_basis"),
                "estimate_basis": i.get("estimate_basis"),
                "unit_type": i.get("unit_type", "g"),
                "alternatives": i.get("alternatives") or [],
                "count": i.get("count"),
                "grams": i.get("grams"),
                "typical_serving_g": i.get("typical_serving_g"),
                "per_100g": i.get("per_100g") or {},
                "qty": i.get("qty", 1),
                "unit": i.get("unit", i.get("estimated_portion", "1 serving")),
                "estimated_portion": i.get("estimated_portion", i.get("unit", "1 serving")),
                "cuisine": i.get("cuisine", ""),
                "confidence": i.get("confidence"),
                "estimated_calories": i.get("estimated_calories", i.get("kcal")),
                "kcal": i.get("kcal"),
                "protein": i.get("protein"),
                "carbs": i.get("carbs"),
                "fats": i.get("fats"),
                "fiber": i.get("fiber"),
                "sugar": i.get("sugar"),
                "added_sugar": i.get("added_sugar"),
                "sugar_source": i.get("sugar_source", ""),
                "sugar_status": i.get("sugar_status", "ai_estimate" if i.get("sugar") is not None else "unavailable"),
                "vitc": i.get("vitc"),
                "calcium": i.get("calcium"),
                "iron": i.get("iron"),
                "uncertain": bool(i.get("uncertain")),
                "ambiguous": bool(i.get("ambiguous")),
                "low_confidence": bool(i.get("low_confidence")),
                "needs_verify": bool(i.get("needs_verify")),
                "needs_gram_confirm": bool(i.get("needs_gram_confirm")),
                "db_candidates": i.get("db_candidates") or [],
                "source_label": i.get("source_label") or translate("approx_ai", lang),
                "img": url_for("static", filename="img/foods/default_dish.svg"),
            })
        else:
            fid = i.get("id")
            if fid not in nd.FOODS_BY_ID:
                continue
            base = {k: v for k, v in nd.FOODS_BY_ID[fid].items() if k != "_idx"}
            base["source"] = "db"
            base["_section"] = i.get("_section", "scanned")
            base["qty"] = i.get("qty", 1)
            base["grams"] = i.get("grams")
            base["count"] = i.get("count")
            base["serving_grams"] = i.get("serving_grams") or vision.parse_serving_grams(base.get("unit"))
            base["name"] = i.get("custom_name") or nd.localized_name(base, lang)
            base["detected_name"] = i.get("detected_name", "")
            base["cuisine"] = i.get("cuisine", "")
            base["estimated_portion"] = i.get("estimated_portion", "")
            base["uncertain"] = bool(i.get("uncertain"))
            base["ambiguous"] = bool(i.get("ambiguous"))
            base["confidence"] = i.get("confidence")
            base["low_confidence"] = bool(i.get("low_confidence"))
            base["needs_verify"] = bool(i.get("needs_verify"))
            base["needs_gram_confirm"] = bool(i.get("needs_gram_confirm"))
            base["db_candidates"] = i.get("db_candidates") or []
            base["source_label"] = i.get("source_label") or ("From database" if i.get("_section") == "manual" else "Database matched")
            base["img"] = food_img(fid)
            foods.append(base)
    db_ids = {f["id"] for f in foods if f["source"] == "db"}
    hero_id = "roti_sabji_rice" if {"roti", "sabji", "rice"} <= db_ids else (
        next((f["id"] for f in foods if f["source"] == "db"), "default_dish")
    )
    hero_photo = url_for("static", filename="img/foods/default_dish.svg") if hero_id == "default_dish" else food_img(hero_id)
    has_ai = any(f["source"] == "ai" for f in foods)
    is_scan_flow = (flow().get("scan_mode") == "scan") or has_ai
    active_scan_id = flow().get("scan_id") or ""
    return render_template("detected.html", foods=foods, skipped_items=skipped_items, has_ai=has_ai,
                           is_scan_flow=is_scan_flow, scan_id=active_scan_id,
                           title=", ".join(f["name"] for f in foods) or "Meal Items", hero_photo=hero_photo)


def _save_meal(uid, meal_time, items, day=None, tz_name=None, submission_id=None, source="manual", est_price=None):
    """Persist a confirmed meal atomically with UTC timestamp, timezone, local date,
    historical day-plan snapshot, and DB-level duplicate-submission protection.

    For ephemeral guests (uid == 0), stores ONLY inside the 24h temporary guest_sessions blob.
    Returns `(meal_id, is_duplicate)`.
    """
    cur_u = me() if (uid == 0 and has_request_context()) else None
    if _is_ephemeral_guest(cur_u):
        blob = _guest_load(cur_u["guest_sid"]) or _guest_default_blob()
        tz_ok = valid_tz(tz_name) or valid_tz(cur_u.get("tz")) or DEFAULT_TZ
        now_utc = utc_now()
        local_day = parse_iso_date(day) or now_utc.astimezone(ZoneInfo(tz_ok)).date().isoformat()
        sub_id = (str(submission_id).strip()[:120] if submission_id else None) or None
        if sub_id:
            for m in blob.get("meals", []):
                if m.get("submission_id") == sub_id:
                    return int(m["id"]), True
        tot, names, _has_ai = nd.totals(items)
        st = nd.sugar_totals(items)
        if local_day not in (blob.get("day_plans") or {}):
            daily = mc.round_targets(nd.targets(cur_u))
            rt = effective_routine(cur_u)
            blob.setdefault("day_plans", {})[local_day] = {
                "day": local_day, "tz": tz_ok, "targets": daily,
                "meal_targets": mc.distribute(daily, rt), "routine": rt,
                "water_l": None, "source": "snapshot",
            }
        mid = int(blob.get("next_meal_id") or 1)
        blob["next_meal_id"] = mid + 1
        rec = {
            "id": mid, "day": local_day, "meal_time": meal_time,
            "name": ", ".join(names)[:120], "items": json.dumps(items),
            "sugar_g": st["sugar"], "added_sugar_g": st["added_sugar"],
            "sugar_known_count": st["sugar_known"], "added_sugar_known_count": st["added_sugar_known"],
            "sugar_item_count": st["total_items"],
            "logged_at_utc": now_utc.isoformat(), "created_at": now_utc.isoformat(),
            "tz": tz_ok, "submission_id": sub_id, "source": source, "est_price": est_price,
        }
        for k in nd.NUT:
            rec[k] = tot[k]
        blob.setdefault("meals", []).append(rec)
        _guest_save(cur_u["guest_sid"], blob)
        return mid, False

    u_row = q1("SELECT u.id, p.age, p.gender, p.height, p.weight, p.target_weight, p.goal, p.diet, "
               "p.activity, p.water, p.notes, p.meal_routine, p.tz FROM users u LEFT JOIN profiles p ON p.user_id=u.id "
               "WHERE u.id=?", (uid,))
    u_dict = dict(u_row) if u_row else {"id": uid}
    tz_ok = valid_tz(tz_name) or valid_tz(u_dict.get("tz")) or DEFAULT_TZ
    now_utc = utc_now()
    local_day = parse_iso_date(day) or now_utc.astimezone(ZoneInfo(tz_ok)).date().isoformat()
    sub_id = (str(submission_id).strip()[:120] if submission_id else None) or None

    if sub_id:
        existing = q1("SELECT id FROM meals WHERE user_id=? AND submission_id=?", (uid, sub_id))
        if existing:
            return existing["id"], True

    tot, names, _has_ai = nd.totals(items)
    st = nd.sugar_totals(items)
    c = conn()
    try:
        with c:
            # Ensure historical day-plan snapshot exists for this local date
            snap = c.execute("SELECT 1 FROM day_plans WHERE user_id=? AND day=?", (uid, local_day)).fetchone()
            if not snap:
                daily = mc.round_targets(nd.targets(u_dict))
                rt = mc.parse_routine(u_dict.get("meal_routine")) or list(mc.DEFAULT_ROUTINE)
                mt_dist = mc.distribute(daily, rt)
                c.execute(
                    "INSERT INTO day_plans(user_id, day, tz, targets_json, meal_targets_json, routine_json, water_l, source, updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(user_id, day) DO NOTHING",
                    (uid, local_day, tz_ok, json.dumps(daily), json.dumps(mt_dist), json.dumps(rt), None, "snapshot", now_utc.isoformat()),
                )
            cur = c.execute(
                "INSERT INTO meals(user_id, day, meal_time, name, items, " + ",".join(nd.NUT) +
                ", sugar_g, added_sugar_g, sugar_known_count, added_sugar_known_count, sugar_item_count"
                ", logged_at_utc, tz, submission_id, source, est_price) VALUES(?,?,?,?,?," +
                ",".join("?" * len(nd.NUT)) + ",?,?,?,?,?,?,?,?,?,?)",
                (uid, local_day, meal_time, ", ".join(names)[:120], json.dumps(items),
                 *[tot[k] for k in nd.NUT],
                 st["sugar"], st["added_sugar"], st["sugar_known"], st["added_sugar_known"], st["total_items"],
                 now_utc.isoformat(), tz_ok, sub_id, source, est_price),
            )
            return cur.lastrowid, False
    except Exception as exc:
        try:
            c.rollback()
        except Exception:
            pass
        if db.is_unique_violation(exc) and sub_id:
            existing = q1("SELECT id FROM meals WHERE user_id=? AND submission_id=?", (uid, sub_id))
            if existing:
                return existing["id"], True
        raise


_MEAL_IDEMP = {}


@app.post("/api/meals")
@login_required()
def api_meals():
    u = me()
    d = body()
    items = items_valid(d.get("items"))
    mt = (d.get("meal_time") or flow().get("meal_time") or effective_routine(u)[0]).strip()
    if not items or (not mc.is_valid(mt) and mt not in nd.MEAL_SHARE):
        return jsonify(error="Invalid meal"), 400
    uid = u["id"]
    tz_ok = user_tz(u, d.get("tz"))
    today_str = local_today(tz_ok, u)
    day_str = parse_iso_date(d.get("day")) or flow().get("day") or today_str
    if day_str > today_str:
        return jsonify(error="Cannot log meals for a future date"), 400
    idem_key = str(d.get("idempotency_key") or d.get("submission_id") or "").strip()[:120]
    src = str(d.get("source") or "manual").strip()[:20]
    mid, is_dup = _save_meal(uid, mt, items, day=day_str, tz_name=tz_ok, submission_id=idem_key or None, source=src)
    flow().update(meal_id=mid, meal_time=mt, day=day_str, items=items)
    save_flow()
    nxt = url_for("flow_overview", meal_time=mt, day=day_str)
    return jsonify(ok=True, id=mid, duplicate=is_dup, meal_time=mt, day=day_str,
                   meal_analysis=meal_analysis(u, mt, day_str, tz_ok),
                   summary=summary(u, day=day_str, tz_name=tz_ok), next=nxt)


@app.get("/analysis/overview")
@login_required()
def flow_overview():
    u = me()
    m = current_meal(u)
    req_mt = (request.args.get("meal_time") or "").strip()
    req_day = parse_iso_date(request.args.get("day"))
    mt = req_mt if (mc.is_valid(req_mt) or req_mt in mc.LEGACY_LABEL) else (m["meal_time"] if m else flow().get("meal_time"))
    if not mt:
        return redirect(url_for("flow_log"))
    day_str = req_day or (m["day"] if m else flow().get("day")) or local_today(u=u)
    ov = meal_analysis(u, mt, day_str=day_str)
    first_db = next((d["id"] for d in ov["dishes"] if d.get("source") != "ai" and d.get("id") in nd.FOODS_BY_ID), None)
    ov["img"] = food_img(first_db) if first_db else url_for("static", filename="img/foods/default_dish.svg")
    flow().update(meal_time=mt, day=day_str, gap=ov["gap"])
    save_flow()
    return render_template("overview.html", ov=ov, active="analysis")


def _gap_cuisine_context(selected_raw):
    """Build compact 6-card cuisine list and full popup cuisine list using shared finalized assets."""
    primary_five = ["Maharashtrian", "South Indian", "North Indian", "Indian Street Food", "Chinese"]
    all_names = [n for n, _ in nd.CUISINES if n != "Other"] + ["North Indian", "Other"]
    all_cuisines = [
        dict(
            id=n,
            label=n,
            img=cuisine_img(n),
            landmark=cuisine_landmark(n),
            is_other=(n in ("Other", "Others")),
        )
        for n in all_names
    ]
    raw = (selected_raw or "").strip()
    valid_all = set(all_names) | set(nd.REC_CUISINES.keys())
    if raw in primary_five:
        sel = raw
    elif raw in valid_all and raw != "Others":
        sel = raw
    else:
        mapped = nd.CUISINE_TO_GROUP.get(raw, raw)
        sel = mapped if mapped in nd.REC_CUISINES else "Maharashtrian"
    return all_cuisines, sel


@app.get("/analysis/gap")
@login_required()
def flow_gap():
    u = me()
    mt = (request.args.get("meal_time") or flow().get("meal_time") or "").strip()
    day_str = parse_iso_date(request.args.get("day")) or flow().get("day") or local_today(u=u)
    all_cuisines, sel = _gap_cuisine_context(request.args.get("cuisine") or flow().get("cuisine"))
    if mt and (mc.is_valid(mt) or mt in mc.LEGACY_LABEL):
        ma = meal_analysis(u, mt, day_str=day_str)
        rows = [
            {"key": r["key"], "label": r["label"], "unit": r["unit"], "gap": r["gap"],
             "pend_pct": round(r["gap"] / r["target"] * 100, 1) if r["target"] > 0 else 0.0,
             "target": r["target"], "consumed": r["got"]}
            for r in ma["rows"] if r["key"] in nd.CORE_TRACKED
        ]
        return render_template("gap.html", s=summary(u, day=day_str), ma=ma, rows=rows,
                               primary_gap=ma["primary_gap"], goal_completed=ma["meal_completed"],
                               meal_time=mt, meal_label=ma["meal_label"], day=day_str,
                               groups=list(nd.REC_CUISINES), all_cuisines=all_cuisines,
                               sel=sel, budgets=nd.BUDGETS)
    s = summary(u, day=day_str)
    return render_template("gap.html", s=s, ma=None, rows=s["pending_rows"], primary_gap=s["primary_gap"],
                           goal_completed=s["goal_completed"], meal_time="", meal_label="", day=day_str,
                           groups=list(nd.REC_CUISINES), all_cuisines=all_cuisines,
                           sel=sel, budgets=nd.BUDGETS)


@app.get("/analysis/recommendations")
@login_required()
def flow_recs():
    import gap_pricing
    u = me()
    mt = (request.args.get("meal_time") or flow().get("meal_time") or "").strip()
    day_str = parse_iso_date(request.args.get("day")) or flow().get("day") or local_today(u=u)
    sel = nd.CUISINE_TO_GROUP.get(flow().get("cuisine"), flow().get("cuisine"))
    default_grp = sel if sel in nd.REC_CUISINES else "Maharashtrian"
    chosen_group = (request.args.get("cuisine") or default_grp).strip() or default_grp
    rec_groups = list(nd.REC_CUISINES)
    if chosen_group not in rec_groups and chosen_group in ({n for n, _ in nd.CUISINES} | {"North Indian"}):
        rec_groups.append(chosen_group)
    s = summary(u, day=day_str)
    if mt and (mc.is_valid(mt) or mt in mc.LEGACY_LABEL):
        ma = meal_analysis(u, mt, day_str=day_str)
        rows = [
            {"key": r["key"], "label": r["label"], "unit": r["unit"], "gap": r["gap"],
             "target": r["target"], "consumed": r["got"]}
            for r in ma["rows"] if r["key"] in nd.CORE_TRACKED
        ]
        return render_template("recs.html", s=s, ma=ma, rows=rows, primary_gap=ma["primary_gap"],
                               goal_completed=ma["meal_completed"], meal_time=mt, meal_label=ma["meal_label"], day=day_str,
                               groups=rec_groups, budgets=nd.BUDGETS,
                               group=chosen_group,
                               budget=request.args.get("budget", "budget"),
                               prices_available=gap_pricing.is_available())
    return render_template("recs.html", s=s, ma=None, rows=s["pending_rows"], primary_gap=s["primary_gap"],
                           goal_completed=s["goal_completed"], meal_time="", meal_label="", day=day_str,
                           groups=rec_groups, budgets=nd.BUDGETS,
                           group=chosen_group,
                           budget=request.args.get("budget", "budget"),
                           prices_available=gap_pricing.is_available())


@app.get("/api/gap/combos")
@login_required()
def api_gap_combos():
    u = me()
    cuisine = request.args.get("cuisine", "").strip()
    if cuisine.startswith("Cuisine:"):
        cuisine = cuisine.split(":", 1)[1].strip()
    budget = request.args.get("budget", "budget").strip()
    meal_time = (request.args.get("meal_time") or flow().get("meal_time") or "").strip()
    day_str = parse_iso_date(request.args.get("day")) or flow().get("day") or local_today(u=u)
    price_region = (request.args.get("price_region") or "").strip() or None
    try:
        page = max(1, int(request.args.get("page", 1)))
    except ValueError:
        page = 1
    lang = session.get("lang", "en")

    # Use ONLY selected meal's targets & consumption when a meal_time is active
    target_override = None
    cons_use = consumed(u["id"], day_str)
    ma = None
    if meal_time and (mc.is_valid(meal_time) or meal_time in mc.LEGACY_LABEL):
        ma = meal_analysis(u, meal_time, day_str=day_str)
        target_override = ma["target"]
        cons_use = ma["consumed"]

    res = nd.build_gap_combos(
        u, cons_use, cuisine_group=cuisine or None, budget=budget,
        page=page, per_page=10, prefs=flow().get("prefs"), lang=lang, time_limit=2.0,
        meal_time=meal_time or "o", price_region=price_region,
        target_override=target_override,
    )
    res["summary"] = summary(u, day=day_str)
    res["day"] = day_str
    if ma:
        res["meal_analysis"] = ma
        res["meal_label"] = ma["meal_label"]
    return jsonify(res)


@app.post("/api/gap/log")
@login_required()
def api_gap_log():
    import gap_pricing

    u = me()
    d = body()
    raw_items = d.get("items") or []
    if not isinstance(raw_items, list) or not raw_items:
        return jsonify(error="No dishes selected"), 400

    # Deduplicate by stable dish_id, validate qty strictly
    merged = {}
    for it in raw_items:
        if not isinstance(it, dict):
            return jsonify(error="Invalid dish payload"), 400
        fid = (it.get("dish_id") or it.get("id") or "").strip()
        if fid not in nd.FOODS_BY_ID:
            return jsonify(error=f"Unknown dish: {fid}"), 400
        try:
            qty = float(it.get("qty", 1))
        except (ValueError, TypeError):
            return jsonify(error="Invalid quantity"), 400
        if qty <= 0 or qty > 10:
            return jsonify(error="Quantity must be between 0.5 and 10"), 400
        qty = max(0.5, min(10.0, round(qty * 2) / 2))
        merged[fid] = min(10.0, merged.get(fid, 0.0) + qty)

    norm_items = [{"id": fid, "qty": q} for fid, q in merged.items()]
    if not norm_items:
        return jsonify(error="No valid dishes selected"), 400

    # Enforce diet & allergy eligibility server-side
    diet = (flow().get("prefs") or {}).get("meal_type") or u.get("diet")
    for it in norm_items:
        f = nd.FOODS_BY_ID[it["id"]]
        if not nd.diet_ok(f, diet):
            return jsonify(error=f"{f['name']} does not match your diet preference"), 400
        if not nd.allergy_ok(f, u.get("allergies")):
            return jsonify(error=f"{f['name']} conflicts with your allergy settings"), 400

    # Enforce cumulative budget cap server-side when budget is provided & capped
    cuisine = (d.get("cuisine") or "").strip()
    if cuisine.startswith("Cuisine:"):
        cuisine = cuisine.split(":", 1)[1].strip()
    price_region = (d.get("price_region") or cuisine or "").strip() or None
    budget_arg = (d.get("budget") or "").strip()
    total_price = None
    if budget_arg and gap_pricing.is_available():
        b_key, b_lo, b_hi, b_capped = nd._normalize_budget_band(budget_arg)
        tot_p = 0
        for it in norm_items:
            f = nd.FOODS_BY_ID[it["id"]]
            pr = gap_pricing.get_food_price(f, cuisine_group=cuisine or None, price_region=price_region, qty=it["qty"])
            if pr is None:
                if b_capped:
                    return jsonify(error=f"Price unavailable for {f['name']}; cannot verify ₹{b_hi} budget cap"), 400
                tot_p = None
                break
            if b_capped and pr["price"] > b_hi:
                return jsonify(error=f"{f['name']} (₹{pr['price']}) exceeds your ₹{b_hi} budget cap"), 400
            tot_p += pr["price"]
        total_price = tot_p
        if b_capped and total_price is not None and total_price > b_hi:
            return jsonify(error=f"Total ₹{total_price} exceeds your ₹{b_hi} budget cap"), 400

    tz_ok = user_tz(u, d.get("tz"))
    today_str = local_today(tz_ok, u)
    day_str = parse_iso_date(d.get("day")) or flow().get("day") or today_str
    if day_str > today_str:
        return jsonify(error="Cannot log meals for a future date"), 400

    mt = (d.get("meal_time") or flow().get("meal_time") or effective_routine(u)[0]).strip()
    if not mc.is_valid(mt) and mt not in nd.MEAL_SHARE:
        mt = effective_routine(u)[0]

    # DB-level + session idempotency guard against double-taps / retries
    idem_key = (d.get("idempotency_key") or d.get("submission_id") or "").strip()[:120]
    if not idem_key:
        sig = json.dumps({"day": day_str, "mt": mt, "items": sorted([(x["id"], x["qty"]) for x in norm_items])})
        idem_key = f"gap_{hashlib.sha256(sig.encode('utf-8')).hexdigest()[:16]}"

    try:
        mid, is_dup = _save_meal(
            u["id"], mt, norm_items, day=day_str, tz_name=tz_ok,
            submission_id=idem_key, source="gap", est_price=total_price,
        )
    except Exception as exc:
        app.logger.exception("api_gap_log failed: %s", exc)
        return jsonify(error="Failed to save meal. Please try again."), 500

    flow().update(meal_id=mid, meal_time=mt, day=day_str)
    save_flow()
    nxt = url_for("flow_overview", meal_time=mt, day=day_str)
    return jsonify(
        ok=True,
        duplicate=is_dup,
        id=mid,
        meal_time=mt,
        day=day_str,
        total_price=total_price,
        meal_analysis=meal_analysis(u, mt, day_str, tz_ok),
        summary=summary(u, day=day_str, tz_name=tz_ok),
        next=nxt,
    )


@app.get("/api/recommendations")
@login_required()
def api_recs():
    u = me()
    foods, note, gap_res = recommend(u, None, request.args.get("cuisine", ""), request.args.get("budget", "medium"),
                                     flow().get("prefs"))
    s = summary(u)
    try:
        offset = max(0, int(request.args.get("offset", 0)))
    except ValueError:
        offset = 0
    try:
        limit = max(1, min(50, int(request.args.get("limit", 10))))
    except ValueError:
        limit = 10
    all_sets = gap_res.get("all_sets", [])
    page_sets = all_sets[offset:offset + limit]
    return jsonify(
        foods=foods,
        sets=page_sets,
        total_sets=len(all_sets),
        has_more=(offset + limit < len(all_sets)),
        active_gaps=gap_res.get("active_gaps", []),
        note=note,
        combos=gap_res["combos"],
        primary=gap_res["primary"],
        secondary=gap_res["secondary"],
        goal_completed=gap_res["goal_completed"],
        pending=s["left"],
        pending_rows=s["pending_rows"],
        targets=s["targets"],
        consumed=s["consumed"],
    )


@app.post("/api/favorites")
@login_required()
def api_fav():
    fid, uid = body().get("food_id"), me()["id"]
    if fid not in nd.FOODS_BY_ID:
        return jsonify(error="Unknown food"), 400
    if q1("SELECT 1 FROM favorites WHERE user_id=? AND food_id=?", (uid, fid)):
        run("DELETE FROM favorites WHERE user_id=? AND food_id=?", (uid, fid))
        return jsonify(fav=False)
    run("INSERT INTO favorites VALUES(?,?)", (uid, fid))
    return jsonify(fav=True)


# ---------------------------------------------------------------- fasting
def active_fast(uid):
    r = q1("SELECT * FROM fasts WHERE user_id=? AND ended_at IS NULL ORDER BY id DESC LIMIT 1", (uid,))
    return dict(r) if r else None


@app.get("/api/fast")
@login_required()
def fast_status():
    return jsonify(fast=active_fast(me()["id"]), now=time.time())


@app.post("/api/fast/start")
@login_required()
def fast_start():
    plan = body().get("plan")
    if plan not in ("12:12", "14:10", "16:8", "18:6"):
        return jsonify(error="Choose a plan"), 400
    uid = me()["id"]
    if not active_fast(uid):
        run("INSERT INTO fasts(user_id, plan, started_at) VALUES(?,?,?)", (uid, plan, time.time()))
    return jsonify(fast=active_fast(uid), now=time.time())


@app.post("/api/fast/stop")
@login_required()
def fast_stop():
    run("UPDATE fasts SET ended_at=? WHERE user_id=? AND ended_at IS NULL", (time.time(), me()["id"]))
    return jsonify(fast=None)


def _validate_guest_profile(raw_p):
    """Strictly validate incoming guest onboarding profile fields on the server."""
    if not isinstance(raw_p, dict) or not raw_p.get("onboarded"):
        return None
    name = str(raw_p.get("name") or "").strip()[:60]
    if not name:
        return None
    age, e1 = _parse_num(raw_p.get("age"), 10, 120, "age", as_int=True)
    height, e2 = _parse_num(raw_p.get("height"), 80, 250, "height (cm)")
    weight, e3 = _parse_num(raw_p.get("weight"), 20, 300, "current weight (kg)")
    if e1 or e2 or e3:
        return None
    gender = raw_p.get("gender")
    goal = raw_p.get("goal")
    activity = raw_p.get("activity")
    water = raw_p.get("water")
    if gender not in nd.GENDERS or goal not in nd.GOALS or activity not in nd.ACTIVITY or water not in nd.WATER:
        return None
    diet_list = nd.parse_diets(raw_p.get("diet"))
    if not diet_list:
        return None
    tw = None
    if goal in ("Weight Loss", "Weight Gain"):
        tw, e4 = _parse_num(raw_p.get("target_weight"), 20, 300, "target weight (kg)")
        if e4:
            return None
        if goal == "Weight Loss" and tw >= weight:
            return None
        if goal == "Weight Gain" and tw <= weight:
            return None
    rt = mc.parse_routine(raw_p.get("meal_routine"))
    tz_ok = valid_tz(raw_p.get("tz")) or DEFAULT_TZ
    notes = str(raw_p.get("notes") or "")[:300]
    allergies = str(raw_p.get("allergies") or "")[:200]
    tg_dict = mc.round_targets(nd.targets({
        "age": age, "gender": gender, "height": height, "weight": weight, "target_weight": tw,
        "goal": goal, "diet": diet_list, "activity": activity, "notes": notes,
    }))
    return {
        "name": name, "age": age, "gender": gender, "height": height, "weight": weight,
        "target_weight": tw, "goal": goal, "diet": diet_list, "activity": activity,
        "water": water, "allergies": allergies, "notes": notes,
        "meal_routine": json.dumps(rt) if rt else None, "tz": tz_ok, "targets": tg_dict,
    }


@app.get("/api/guest/state")
def api_guest_state():
    """Return current temporary guest snapshot for browser sessionStorage mirroring."""
    u = me()
    if not u or not u.get("is_guest"):
        return jsonify(is_guest=False, state=None)
    if _is_ephemeral_guest(u):
        blob = _guest_load(u["guest_sid"])
        if not blob:
            return jsonify(is_guest=False, expired=True, state=None)
        prof = dict(blob.get("profile") or {})
        meals_out = []
        for m in blob.get("meals", []):
            try:
                its = json.loads(m.get("items") or "[]")
            except Exception:
                its = []
            meals_out.append({
                "id": m.get("id"),
                "day": m.get("day"),
                "meal_time": m.get("meal_time"),
                "items": its,
                "tz": m.get("tz") or prof.get("tz") or DEFAULT_TZ,
                "source": m.get("source") or "manual",
                "est_price": m.get("est_price"),
            })
        return jsonify(
            is_guest=True,
            guest_sid=u["guest_sid"],
            expires_at=blob.get("_expires_at"),
            state={
                "profile": prof,
                "targets": mc.round_targets(nd.targets(u)) if prof.get("onboarded") else None,
                "meals": meals_out,
                "day_plans": blob.get("day_plans") or {},
                "flow": {
                    "cuisine": flow().get("cuisine"),
                    "meal_time": flow().get("meal_time"),
                    "day": flow().get("day"),
                },
            },
        )
    # Legacy /demo guest fallback
    return jsonify(is_guest=True, guest_sid="", state={"profile": {"name": u.get("name"), "onboarded": u.get("onboarded")}, "meals": []})


@app.post("/api/guest/transfer")
def api_guest_transfer():
    """Atomically & idempotently transfer temporary guest nutrition data to an authenticated user."""
    u = me()
    if not u or u.get("is_guest"):
        return jsonify(ok=False, error="Authentication required to save guest data"), 401
    lang = session.get("lang", "en")
    d = body()
    transfer_id = str(d.get("transfer_id") or "").strip()[:120]
    if not transfer_id or len(transfer_id) < 4:
        return jsonify(ok=False, error="Valid transfer_id is required"), 400

    safe_next = _safe_return_path(d.get("return_to"), default="/dashboard")
    is_new_acct = bool(d.get("is_new_account"))
    guest_sid = str(d.get("guest_sid") or session.get("pending_guest_sid") or "").strip()[:64]
    guest_data = d.get("guest_data") if isinstance(d.get("guest_data"), dict) else {}

    # Prefer unexpired server-side ephemeral guest store if available, else validated sessionStorage payload
    server_blob = _guest_load(guest_sid) if guest_sid else None
    raw_profile = (server_blob.get("profile") if server_blob else None) or guest_data.get("profile")
    raw_meals = []
    if server_blob and server_blob.get("meals"):
        for m in server_blob["meals"]:
            try:
                its = json.loads(m.get("items") or "[]")
            except Exception:
                its = []
            raw_meals.append({
                "day": m.get("day"), "meal_time": m.get("meal_time"), "items": its,
                "tz": m.get("tz"), "source": m.get("source") or "manual", "est_price": m.get("est_price"),
            })
    elif isinstance(guest_data.get("meals"), list):
        raw_meals = guest_data["meals"][:100]

    raw_day_plans = (server_blob.get("day_plans") if server_blob else None) or (
        guest_data.get("day_plans") if isinstance(guest_data.get("day_plans"), dict) else {}
    )

    uid = u["id"]
    tz_ok = user_tz(u, d.get("tz"))
    cur_today = local_today(tz_ok, u)
    c = conn()
    profile_transferred = False
    transferred_meals = 0

    try:
        with c:
            existing_tx = c.execute(
                "SELECT 1 FROM guest_transfers WHERE user_id=? AND transfer_id=?",
                (uid, transfer_id),
            ).fetchone()
            if existing_tx:
                return jsonify(
                    ok=True,
                    already_transferred=True,
                    next=safe_next,
                    message=translate("data_saved_ok", lang),
                )

            # 1. Profile transfer: ONLY for new / un-onboarded accounts; NEVER overwrite existing onboarded profile
            u_onboarded = bool(u.get("onboarded"))
            if not u_onboarded:
                vp = _validate_guest_profile(raw_profile)
                if vp:
                    g_lang = (raw_profile.get("lang") if isinstance(raw_profile, dict) else None) or session.get("lang") or "en"
                    if g_lang not in dict(LANGS):
                        g_lang = "en"
                    c.execute(
                        "UPDATE profiles SET name=?, age=?, gender=?, height=?, weight=?, target_weight=?, "
                        "goal=?, diet=?, activity=?, water=?, allergies=?, notes=?, targets_json=?, "
                        "meal_routine=?, tz=?, lang=?, onboarded=1 WHERE user_id=?",
                        (
                            vp["name"], vp["age"], vp["gender"], vp["height"], vp["weight"], vp["target_weight"],
                            vp["goal"], json.dumps(vp["diet"]), vp["activity"], vp["water"],
                            vp["allergies"], vp["notes"], json.dumps(vp["targets"]),
                            vp["meal_routine"], vp["tz"], g_lang, uid,
                        ),
                    )
                    profile_transferred = True
                    u_onboarded = True
                    tz_ok = vp["tz"]
                    cur_today = local_today(tz_ok, u)

            # Refresh user profile snapshot for target calculations
            u_row = c.execute(
                "SELECT u.id, p.age, p.gender, p.height, p.weight, p.target_weight, p.goal, p.diet, "
                "p.activity, p.water, p.notes, p.meal_routine, p.tz FROM users u "
                "LEFT JOIN profiles p ON p.user_id=u.id WHERE u.id=?",
                (uid,),
            ).fetchone()
            u_dict = dict(u_row) if u_row else {"id": uid}
            if u_dict.get("diet"):
                u_dict["diet"] = nd.parse_diets(u_dict["diet"]) or ["Vegetarian"]
            daily_tg = mc.round_targets(nd.targets(u_dict))
            rt_list = mc.parse_routine(u_dict.get("meal_routine")) or list(mc.DEFAULT_ROUTINE)
            mt_dist = mc.distribute(daily_tg, rt_list)

            # 2. Transfer water for today on new accounts if provided and valid
            if profile_transferred and isinstance(raw_day_plans, dict):
                td_dp = raw_day_plans.get(cur_today)
                if isinstance(td_dp, dict) and td_dp.get("water_l") is not None:
                    try:
                        wl = round(max(0.0, min(10.0, float(td_dp["water_l"]))), 2)
                        c.execute(
                            "INSERT INTO day_plans(user_id, day, tz, targets_json, meal_targets_json, routine_json, water_l, source, updated_at) "
                            "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(user_id, day) DO NOTHING",
                            (uid, cur_today, tz_ok, json.dumps(daily_tg), json.dumps(mt_dist), json.dumps(rt_list), wl, "snapshot", utc_now().isoformat()),
                        )
                    except (TypeError, ValueError):
                        pass

            # 3. Validate & recalculate every meal server-side (never trusting browser totals)
            now_utc = utc_now()
            for idx, m in enumerate(raw_meals):
                if not isinstance(m, dict):
                    continue
                valid_items = items_valid(m.get("items"))
                if not valid_items:
                    continue
                mt = str(m.get("meal_time") or rt_list[0]).strip()
                if not mc.is_valid(mt) and mt not in nd.MEAL_SHARE:
                    mt = rt_list[0]
                m_tz = valid_tz(m.get("tz")) or tz_ok
                m_day = parse_iso_date(m.get("day")) or cur_today
                if m_day > cur_today:
                    continue
                # For existing onboarded accounts, merge today's guest meals only
                if not profile_transferred and not is_new_acct and m_day != cur_today:
                    continue
                sub_id = f"gt_{transfer_id}_{idx}"[:120]
                dup = c.execute(
                    "SELECT 1 FROM meals WHERE user_id=? AND submission_id=?",
                    (uid, sub_id),
                ).fetchone()
                if dup:
                    continue
                tot, names, _has_ai = nd.totals(valid_items)
                st = nd.sugar_totals(valid_items)
                c.execute(
                    "INSERT INTO day_plans(user_id, day, tz, targets_json, meal_targets_json, routine_json, water_l, source, updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(user_id, day) DO NOTHING",
                    (uid, m_day, m_tz, json.dumps(daily_tg), json.dumps(mt_dist), json.dumps(rt_list), None, "snapshot", now_utc.isoformat()),
                )
                src = str(m.get("source") or "manual").strip()[:20]
                est_p = None
                if m.get("est_price") is not None:
                    try:
                        ep = float(m["est_price"])
                        if 0.0 <= ep <= 50000.0:
                            est_p = round(ep, 2)
                    except (TypeError, ValueError):
                        pass
                c.execute(
                    "INSERT INTO meals(user_id, day, meal_time, name, items, " + ",".join(nd.NUT) +
                    ", sugar_g, added_sugar_g, sugar_known_count, added_sugar_known_count, sugar_item_count"
                    ", logged_at_utc, tz, submission_id, source, est_price) VALUES(?,?,?,?,?," +
                    ",".join("?" * len(nd.NUT)) + ",?,?,?,?,?,?,?,?,?,?)",
                    (
                        uid, m_day, mt, ", ".join(names)[:120], json.dumps(valid_items),
                        *[tot[k] for k in nd.NUT],
                        st["sugar"], st["added_sugar"], st["sugar_known"], st["added_sugar_known"], st["total_items"],
                        now_utc.isoformat(), m_tz, sub_id, src, est_p,
                    ),
                )
                transferred_meals += 1

            c.execute(
                "INSERT INTO guest_transfers(user_id, transfer_id) VALUES(?,?)",
                (uid, transfer_id),
            )
            if guest_sid:
                c.execute("DELETE FROM guest_sessions WHERE sid=?", (guest_sid,))
            session.pop("pending_guest_sid", None)
    except Exception as exc:
        try:
            c.rollback()
        except Exception:
            pass
        if db.is_unique_violation(exc):
            session.pop("pending_guest_sid", None)
            return jsonify(
                ok=True,
                already_transferred=True,
                next=safe_next,
                message=translate("data_saved_ok", lang),
            )
        raise

    g.pop("user", None)
    final_next = safe_next if u_onboarded else url_for("onboarding")
    return jsonify(
        ok=True,
        already_transferred=False,
        profile_transferred=profile_transferred,
        transferred_meals=transferred_meals,
        next=final_next,
        message=translate("data_saved_ok", lang),
    )


if __name__ == "__main__":
    app.run(debug=not PROD, port=int(os.environ.get("PORT", 8000)))
