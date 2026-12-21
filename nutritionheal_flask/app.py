"""NutritionHeal - Flask backend + server-rendered pages. Run: python app.py"""
import hashlib
import json
import os
import re
import secrets
import smtplib
import ssl
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from email.message import EmailMessage
from functools import wraps

import base64
import requests

from flask import (Flask, g, jsonify, redirect, render_template, request, session, url_for)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

import db
import nutrition_data as nd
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
SHOW_OTP = os.environ.get("DEV_SHOW_OTP", "0" if PROD else "1") == "1"
CONTACT_EMAIL = os.environ.get("CONTACT_EMAIL", "hello@example.com")
AUTH_API_URL = os.environ.get("AUTH_API_URL", "").strip().rstrip("/")
db.init(DB_PATH)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# ---------------------------------------------------------------- helpers
def conn():
    if "db" not in g:
        g.db = db.connect(DB_PATH)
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
    cur = conn().execute(sql, args)
    conn().commit()
    return cur


def me():
    if "user" not in g:
        g.user = None
        if session.get("uid"):
            r = q1("SELECT u.id, u.email, u.is_guest, p.name, p.age, p.gender, p.height, p.weight, "
                   "p.target_weight, p.goal, p.diet, p.activity, p.water, p.allergies, p.notes, p.targets_json, p.onboarded "
                   "FROM users u LEFT JOIN profiles p ON p.user_id = u.id WHERE u.id = ?", (session["uid"],))
            if r:
                d_user = dict(r)
                d_user["diet"] = nd.parse_diets(d_user.get("diet")) or ["Vegetarian"]
                d_user["diet_label"] = ", ".join(d_user["diet"])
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
        if request.headers.get("X-CSRF-Token") != session["csrf"]:
            return jsonify(error="Session expired, please refresh the page"), 400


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
        return url_for("static", filename=f"img/cuisines/{slug}.svg")
    jpg = os.path.join(_STATIC_IMG, "cuisines", f"{slug}.jpg")
    if os.path.isfile(jpg):
        return url_for("static", filename=f"img/cuisines/{slug}.jpg")
    return url_for("static", filename=f"img/cuisines/{slug}.svg")


def meal_img(meal_id):
    jpg = os.path.join(_STATIC_IMG, "meals", f"{meal_id}.jpg")
    if os.path.isfile(jpg):
        return url_for("static", filename=f"img/meals/{meal_id}.jpg")
    return url_for("static", filename=f"img/meals/{meal_id}.svg")


@app.context_processor
def inject():
    lang = session.get("lang", "en")
    return dict(t=lambda k: translate(k, lang), lang=lang, langs=LANGS, csrf_token=session.get("csrf", ""),
                user=me(), contact_email=CONTACT_EMAIL, auth_api_url=AUTH_API_URL, nd=nd,
                food_img=food_img, cuisine_img=cuisine_img, meal_img=meal_img)


@app.after_request
def headers(r):
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["X-Frame-Options"] = "DENY"
    r.headers["Referrer-Policy"] = "same-origin"
    if request.path.startswith("/api/") or request.path in ("/dashboard", "/my-dashboard", "/analysis/gap", "/analysis/recommendations"):
        r.headers["Cache-Control"] = "no-store"
    return r


def r1(x):
    return round(float(x), 1)


def today():
    return date.today().isoformat()


def flow():
    return session.setdefault("flow", {})


def save_flow():
    session.modified = True


def items_valid(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 30:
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
                for mk in nd.NUT:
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
            for mk in nd.NUT:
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


def consumed(uid, day=None):
    row = q1("SELECT " + ",".join("COALESCE(SUM(%s),0) AS %s" % (k, k) for k in nd.NUT) +
             " FROM meals WHERE user_id=? AND day=?", (uid, day or today()))
    return {k: float(row[k]) for k in nd.NUT}


def summary(u):
    tg, c = nd.targets(u), consumed(u["id"])
    pct = {k: min(100, round(c[k] / tg[k] * 100)) if tg[k] else 0 for k in nd.NUT}
    left_raw = {k: max(0.0, tg[k] - c[k]) for k in nd.NUT}
    left = {k: r1(left_raw[k]) for k in nd.NUT}
    pend_pct = {k: round(left_raw[k] / tg[k] * 100, 1) if tg[k] else 0.0 for k in nd.CORE_TRACKED}
    goal_completed = all((left_raw[k] / tg[k] <= 0.05) if tg[k] else True for k in nd.CORE_TRACKED)
    active_gaps = sorted([k for k in nd.CORE_TRACKED if tg[k] and left_raw[k] / tg[k] > 0.05], key=lambda k: -(left_raw[k] / tg[k]))
    primary_gap = active_gaps[0] if active_gaps else max(nd.CORE_TRACKED, key=lambda k: (left_raw[k] / tg[k]) if tg[k] else 0.0)
    pending_rows = [
        {"key": k, "label": nd.LABEL[k], "unit": nd.UNIT[k], "gap": left[k], "gap_raw": left_raw[k],
         "pend_pct": pend_pct[k], "target": r1(tg[k]), "consumed": r1(c[k])}
        for k in nd.CORE_TRACKED
    ]
    rows = q("SELECT id, name, meal_time, items, kcal, protein, carbs, fats, fiber FROM meals "
             "WHERE user_id=? AND day=? ORDER BY id DESC", (u["id"], today()))
    today_meals = []
    any_ai = False
    for r in rows:
        try:
            raw_items = json.loads(r["items"] or "[]")
        except Exception:
            raw_items = []
        has_ai = any(isinstance(it, dict) and it.get("source") == "ai" for it in raw_items)
        if has_ai:
            any_ai = True
        today_meals.append({
            "id": r["id"],
            "name": r["name"],
            "meal_time": nd.MEAL_LABEL.get(r["meal_time"], "Meal"),
            "kcal": round(r["kcal"]),
            "protein": r1(r["protein"]),
            "carbs": r1(r["carbs"]),
            "fats": r1(r["fats"]),
            "fiber": r1(r["fiber"]),
            "has_ai_estimate": has_ai,
        })
    water_cur = nd.WATER_MID_L.get(u.get("water"), 1.5)
    return {"targets": {k: r1(v) for k, v in tg.items()}, "consumed": {k: r1(v) for k, v in c.items()},
            "pct": pct, "left": left, "left_raw": left_raw, "covered": pct["kcal"],
            "goal_completed": goal_completed, "primary_gap": primary_gap, "active_gaps": active_gaps,
            "pending_rows": pending_rows, "has_ai_estimate": any_ai,
            "water_current": water_cur, "water_left": r1(max(0.0, tg["water"] - water_cur)),
            "meals_today": len(today_meals), "today_meals": today_meals}


def meal_overview(u, m):
    tg, share = nd.targets(u), nd.MEAL_SHARE.get(m["meal_time"], 0.3)
    rows = []
    for k in nd.NUT[:6]:
        target = tg[k] * share
        pct = min(100, round(m[k] / target * 100)) if target else 100
        rows.append({"key": k, "label": nd.LABEL[k], "unit": nd.UNIT[k], "got": r1(m[k]), "target": r1(target),
                     "pct": pct, "covered": pct >= 85, "gap": r1(max(0, target - m[k]))})
    return {"id": m["id"], "name": m["name"], "meal_time": nd.MEAL_LABEL.get(m["meal_time"], "Meal"),
            "rows": rows, "overall": round(sum(r["pct"] for r in rows) / len(rows)),
            "gap": {r["key"]: r["gap"] for r in rows}}


def current_meal(u):
    mid = flow().get("meal_id")
    m = q1("SELECT * FROM meals WHERE id=? AND user_id=?", (mid, u["id"])) if mid else None
    return m


def recommend(u, gap_ignored, group, budget, prefs):
    favs = {r["food_id"] for r in q("SELECT food_id FROM favorites WHERE user_id=?", (u["id"],))}
    lang = session.get("lang", "en")
    res = nd.analyze_gap(u, consumed(u["id"]), cuisine_group=group, budget=budget, prefs=prefs,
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
            app.logger.warning("OTP for %s is %s (email provider not configured)", email, code)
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


def hash_code(email, code):
    return hashlib.sha256((app.config["SECRET_KEY"] + email + code).encode()).hexdigest()


def check_otp(email, code):
    row = q1("SELECT * FROM otps WHERE email=?", (email,))
    if not row or row["expires_at"] < time.time() or row["attempts"] >= 5:
        return False
    run("UPDATE otps SET attempts=attempts+1 WHERE email=?", (email,))
    if secrets.compare_digest(row["code_hash"], hash_code(email, str(code).strip())):
        run("DELETE FROM otps WHERE email=?", (email,))
        return True
    return False


def start_session(uid, remember=True):
    session.clear()
    session["uid"] = uid
    session["csrf"] = secrets.token_hex(16)
    session.permanent = bool(remember)


def new_user(email=None, pw=None, guest=0):
    cur = run("INSERT INTO users(email, password_hash, is_guest) VALUES(?,?,?)",
              (email, generate_password_hash(pw) if pw else None, guest))
    run("INSERT INTO profiles(user_id) VALUES(?)", (cur.lastrowid,))
    return cur.lastrowid


def body():
    return request.get_json(silent=True) or {}


# ---------------------------------------------------------------- public pages
@app.get("/")
def landing():
    return render_template("landing.html")


@app.get("/auth")
def auth_page():
    if me():
        return redirect(url_for("dashboard"))
    return render_template("auth.html", mode=request.args.get("mode", "login"))


@app.get("/logout")
def logout():
    session.clear()
    if request.args.get("next") == "auth":
        return redirect(url_for("auth_page"))
    return redirect(url_for("landing"))


@app.get("/healthz")
def healthz():
    return "ok"


@app.get("/demo")
def demo():
    uid = new_user(guest=1)
    run("UPDATE profiles SET name='Aryan', age=26, gender='Male', height=175, weight=70, target_weight=NULL, "
        "goal='Maintain Health', diet='[\"Vegetarian\"]', activity='Moderately Active', water='2 - 3 L', "
        "allergies='', notes='', onboarded=1 WHERE user_id=?", (uid,))
    for mt, items in (("b", [{"id": "poha", "qty": 1}]), ("l", [{"id": "dal_rice", "qty": 1}])):
        _save_meal(uid, mt, items)
    start_session(uid)
    return redirect(url_for("dashboard"))


# ---------------------------------------------------------------- auth API
@app.post("/api/auth/send-otp")
def send_otp():
    email = str(body().get("email", "")).strip().lower()
    if not EMAIL_RE.match(email):
        return jsonify(success=False, error="Enter a valid email address", message="Enter a valid email address"), 400
    row = q1("SELECT sent_at FROM otps WHERE email=?", (email,))
    if row and time.time() - row["sent_at"] < 30:
        msg = "Please wait 30 seconds before requesting another code"
        return jsonify(success=False, error=msg, message=msg), 429
    code = "%06d" % secrets.randbelow(10 ** 6)
    run("REPLACE INTO otps(email, code_hash, expires_at, sent_at, attempts) VALUES(?,?,?,?,0)",
        (email, hash_code(email, code), time.time() + 600, time.time()))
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


@app.post("/api/auth/signup")
def signup():
    d = body()
    email, pw = str(d.get("email", "")).strip().lower(), str(d.get("password", ""))
    conf = d.get("confirmPassword") if "confirmPassword" in d else d.get("confirm")
    rem = d.get("rememberMe") if "rememberMe" in d else d.get("remember", True)
    if not EMAIL_RE.match(email):
        return jsonify(success=False, error="Enter a valid email address", message="Enter a valid email address"), 400
    if len(pw) < 8:
        msg = "Password must be at least 8 characters"
        return jsonify(success=False, error=msg, message=msg), 400
    if pw != conf:
        return jsonify(success=False, error="Passwords do not match", message="Passwords do not match"), 400
    if q1("SELECT 1 FROM users WHERE email=?", (email,)):
        msg = "An account with this email already exists. Please login."
        return jsonify(success=False, error=msg, message=msg), 409
    if not check_otp(email, d.get("otp", "")):
        msg = "Invalid or expired verification code"
        return jsonify(success=False, error=msg, message=msg), 400
    uid = new_user(email, pw)
    start_session(uid, rem)
    return jsonify(ok=True, success=True, message="Account created successfully.",
                   user={"id": uid, "email": email, "profileCompleted": False},
                   next=url_for("onboarding"))


@app.post("/api/auth/login")
def login():
    d = body()
    email = str(d.get("email", "")).strip().lower()
    rem = d.get("rememberMe") if "rememberMe" in d else d.get("remember", True)
    u = q1("SELECT u.id, u.email, u.password_hash, p.onboarded FROM users u LEFT JOIN profiles p ON p.user_id=u.id WHERE u.email=?", (email,))
    if not u or not check_password_hash(u["password_hash"] or "", str(d.get("password", ""))):
        msg = "Incorrect email or password"
        return jsonify(success=False, error=msg, message=msg), 401
    start_session(u["id"], rem)
    prof_done = bool(u["onboarded"])
    return jsonify(ok=True, success=True, message="Login successful.",
                   user={"id": u["id"], "email": u["email"], "profileCompleted": prof_done},
                   next=url_for("dashboard") if prof_done else url_for("onboarding"))


@app.post("/api/auth/logout")
def api_logout():
    session.clear()
    return jsonify(ok=True, success=True, message="Logged out successfully.")


@app.get("/api/auth/me")
def api_me():
    u = me()
    if not u:
        return jsonify(success=False, message="Not logged in. Please login first."), 401
    return jsonify(success=True, user={"id": u["id"], "email": u["email"], "profileCompleted": bool(u["onboarded"])})


@app.post("/api/auth/forgot-password")
def forgot_password():
    email = str(body().get("email", "")).strip().lower()
    if not EMAIL_RE.match(email):
        return jsonify(success=False, error="Enter a valid email address", message="Enter a valid email address"), 400
    dev_otp = None
    if q1("SELECT 1 FROM users WHERE email=?", (email,)):
        code = "%06d" % secrets.randbelow(10 ** 6)
        run("REPLACE INTO otps(email, code_hash, expires_at, sent_at, attempts) VALUES(?,?,?,?,0)",
            (email, hash_code(email, code), time.time() + 600, time.time()))
        try:
            send_otp_email(email, code, "Reset your password")
        except Exception as exc:  # noqa: BLE001
            app.logger.error("Reset email failed: %s", exc)
            if not SHOW_OTP:
                msg = str(exc) if isinstance(exc, RuntimeError) else "Could not send reset email."
                return jsonify(success=False, error=msg, message=msg), 502
        if SHOW_OTP:
            dev_otp = code
    resp = {"ok": True, "success": True, "message": "If this email is registered, an OTP has been sent to it."}
    if dev_otp:
        resp["dev_otp"] = dev_otp
    return jsonify(resp)


@app.post("/api/auth/bridge")
def auth_bridge():
    d = body()
    email = str(d.get("email", "")).strip().lower()
    if not EMAIL_RE.match(email):
        return jsonify(error="Invalid email"), 400
    u = q1("SELECT id FROM users WHERE email=?", (email,))
    if u:
        uid = u["id"]
    else:
        uid = new_user(email=email, pw=None, guest=0)
    prof_ok = bool(d.get("profileCompleted"))
    if prof_ok:
        run("UPDATE profiles SET onboarded=1 WHERE user_id=?", (uid,))
    p = q1("SELECT onboarded FROM profiles WHERE user_id=?", (uid,))
    is_onboarded = bool(p and p["onboarded"]) and prof_ok
    start_session(uid, d.get("rememberMe", True))
    nxt = url_for("dashboard") if is_onboarded else url_for("onboarding")
    return jsonify(ok=True, next=nxt)


@app.post("/api/auth/guest")
def guest():
    start_session(new_user(guest=1), False)
    return jsonify(ok=True, next=url_for("onboarding"))


@app.post("/api/auth/reset")
@app.post("/api/auth/reset-password")
def reset_password():
    d = body()
    email = str(d.get("email", "")).strip().lower()
    pw = str(d.get("newPassword") if "newPassword" in d else d.get("password", ""))
    if "confirmPassword" in d and pw != d.get("confirmPassword"):
        return jsonify(success=False, error="Passwords do not match", message="Passwords do not match"), 400
    if len(pw) < 8:
        msg = "Password must be at least 8 characters"
        return jsonify(success=False, error=msg, message=msg), 400
    if not q1("SELECT 1 FROM users WHERE email=?", (email,)) or not check_otp(email, d.get("otp", "")):
        msg = "Invalid or expired verification code"
        return jsonify(success=False, error=msg, message=msg), 400
    run("UPDATE users SET password_hash=? WHERE email=?", (generate_password_hash(pw), email))
    return jsonify(ok=True, success=True, message="Password reset successful. Please login with your new password.")


@app.post("/api/lang")
def set_lang():
    lang = body().get("lang")
    if lang not in dict(LANGS):
        return jsonify(error="Unsupported language"), 400
    session["lang"] = lang
    return jsonify(ok=True)


@app.post("/api/account/delete")
@login_required(onboarded=False)
def delete_account():
    uid = me()["id"]
    for tbl, col in (("meals", "user_id"), ("favorites", "user_id"), ("fasts", "user_id"),
                     ("profiles", "user_id"), ("users", "id")):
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

    diet_list = nd.parse_diets(d.get("diet"))
    if not diet_list:
        return jsonify(error="Please choose at least one food type"), 400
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

    tg_dict = nd.targets({
        "age": age, "gender": gender, "height": height, "weight": weight, "target_weight": tw,
        "goal": vals["goal"], "diet": vals["diet"], "activity": vals["activity"], "notes": str(d.get("notes", ""))[:300],
    })
    run("UPDATE profiles SET name=?, age=?, gender=?, height=?, weight=?, target_weight=?, "
        "goal=?, diet=?, activity=?, water=?, allergies=?, notes=?, targets_json=?, onboarded=1 WHERE user_id=?",
        (name, age, gender, height, weight, tw, vals["goal"], json.dumps(vals["diet"]), vals["activity"], vals["water"],
         str(d.get("allergies", ""))[:200], str(d.get("notes", ""))[:300], json.dumps(tg_dict), me()["id"]))
    g.pop("user", None)
    return jsonify(ok=True, profile=me(), summary=summary(me()), next=url_for("dashboard"))


@app.route("/api/meals/<int:mid>", methods=["DELETE"])
@app.post("/api/meals/<int:mid>/delete")
@login_required()
def delete_meal(mid):
    run("DELETE FROM meals WHERE id=? AND user_id=?", (mid, me()["id"]))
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
    return render_template("mydash.html", s=summary(me()))


@app.get("/fasting")
@login_required()
def fasting():
    return render_template("fasting.html", active="fasting")


@app.get("/recipes")
@login_required()
def recipes():
    u = me()
    sec = request.args.get("section", "").strip()
    valid_secs = [s["name"] for s in nd.STATE_SECTIONS]
    if sec not in valid_secs:
        c = flow().get("cuisine") or ""
        mapped = nd.CUISINE_TO_STATES.get(c, [])
        sec = mapped[0] if mapped and mapped[0] in valid_secs else valid_secs[0]
    pool = nd.FOODS_BY_SECTION.get(sec, [])
    lang = session.get("lang", "en")
    foods = [dict({k: v for k, v in f.items() if k != "_idx"}, display_name=nd.localized_name(f, lang))
             for f in pool if not f["component"] and nd.diet_ok(f, u["diet"]) and nd.allergy_ok(f, u["allergies"])]
    return render_template("recipes.html", foods=foods, sections=nd.STATE_SECTIONS, active_section=sec, active="recipes")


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
    opts = [dict(id=n, label=n, emoji=e, img=cuisine_img(n)) for n, e in nd.CUISINES]
    return render_template("flow_select.html", step=1, key="cuisine", options=opts, selected=flow().get("cuisine"),
                           title="Select Your Cuisine Type", sub="Choose the cuisine you usually prefer for your meals.",
                           next_url=url_for("flow_meal_time"), back_url=url_for("dashboard"))


@app.get("/analysis/meal-time")
@login_required()
def flow_meal_time():
    opts = [dict(id=i, label=l, emoji=e, img=meal_img(i)) for i, l, e, _ in nd.MEAL_TIMES]
    return render_template("flow_select.html", step=2, key="meal_time", options=opts, selected=flow().get("meal_time"),
                           title="Select Your Meal Time", sub="Choose when you usually have this meal.",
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
    if "meal_time" in d and d["meal_time"] in nd.MEAL_SHARE:
        fl["meal_time"] = d["meal_time"]
    if isinstance(d.get("prefs"), dict):
        p = d["prefs"]
        mt_list = nd.parse_diets(p.get("meal_type"))
        if mt_list and p.get("food_pref") in nd.FOOD_PREF and p.get("cooking_time") in nd.COOK_TIME:
            fl["prefs"] = {"meal_type": mt_list, "food_pref": p["food_pref"], "cooking_time": p["cooking_time"]}
    save_flow()
    return jsonify(ok=True)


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
    return jsonify([{"id": i, "label": l, "img": meal_img(i)} for i, l, _, _ in nd.MEAL_TIMES])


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
    m = current_meal(me())
    name = str(body().get("name", "")).strip()[:120]
    if not m or not name:
        return jsonify(error="Enter a valid meal name"), 400
    run("UPDATE meals SET name=? WHERE id=? AND user_id=?", (name, m["id"], me()["id"]))
    return jsonify(ok=True, name=name)


@app.post("/api/flow/items")
@login_required()
def flow_items():
    items = items_valid(body().get("items"))
    if not items:
        return jsonify(error="Select at least one food"), 400
    flow()["items"] = items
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


@app.post("/api/scan")
@login_required()
def api_scan():
    lang = session.get("lang", "en")
    u = me()
    if not _scan_rate_ok(u["id"]):
        msg = translate("scan_failed_err", lang)
        return jsonify(status="error", error=msg, message=msg), 429
    raw_image = None
    upload = request.files.get("image") if request.files else None
    if upload and upload.filename:
        raw_bytes = upload.read()
        if not raw_bytes:
            return jsonify(error="Please choose or capture a food photo to scan"), 400
        mime = (upload.mimetype or "").lower().strip()
        if mime == "image/jpg":
            mime = "image/jpeg"
        if mime not in ("image/jpeg", "image/png", "image/webp"):
            ext = Path(upload.filename).suffix.lower()
            mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}.get(ext, "")
        if mime not in ("image/jpeg", "image/png", "image/webp"):
            return jsonify(error="Please upload a valid food image (JPG, PNG, or WEBP)"), 400
        raw_image = f"data:{mime};base64,{base64.b64encode(raw_bytes).decode('ascii')}"
    else:
        d = request.get_json(silent=True)
        if isinstance(d, dict):
            raw_image = d.get("image")
    if not raw_image:
        return jsonify(error="Please choose or capture a food photo to scan"), 400
    try:
        clean_url = vision.validate_data_url(raw_image)
    except ValueError:
        return jsonify(error="Please upload a valid food image (JPG, PNG, or WEBP)"), 400

    try:
        res = vision.scan_plate(clean_url, nd)
    except Exception:
        app.logger.exception("Food camera scan failed across all providers")
        msg = translate("scan_failed_err", lang)
        return jsonify(status="error", error=msg, message=msg), 500

    if not res.get("is_food") or not res.get("items"):
        return jsonify(
            status="no_food",
            is_food=False,
            food_name="",
            confidence=res.get("confidence", 0.0),
            nutrition={},
            source="none",
            items=[],
            message=translate("no_food_detected", lang),
        )

    flow().update(items=res["items"], skipped_items=[], cands=None)
    save_flow()
    return jsonify(
        status="ok",
        is_food=True,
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
                "vitc": i.get("vitc"),
                "calcium": i.get("calcium"),
                "iron": i.get("iron"),
                "uncertain": bool(i.get("uncertain")),
                "ambiguous": bool(i.get("ambiguous")),
                "low_confidence": bool(i.get("low_confidence")),
                "needs_verify": bool(i.get("needs_verify")),
                "needs_gram_confirm": bool(i.get("needs_gram_confirm")),
                "db_candidates": i.get("db_candidates") or [],
                "source_label": translate("approx_ai", lang),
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
    return render_template("detected.html", foods=foods, skipped_items=skipped_items, has_ai=has_ai,
                           title=", ".join(f["name"] for f in foods) or "Meal Items", hero_photo=hero_photo)


def _save_meal(uid, meal_time, items):
    tot, names, _has_ai = nd.totals(items)
    cur = run("INSERT INTO meals(user_id, day, meal_time, name, items, " + ",".join(nd.NUT) + ") VALUES(?,?,?,?,?," +
              ",".join("?" * len(nd.NUT)) + ")",
              (uid, today(), meal_time, ", ".join(names)[:120], json.dumps(items), *[tot[k] for k in nd.NUT]))
    return cur.lastrowid


_MEAL_IDEMP = {}


@app.post("/api/meals")
@login_required()
def api_meals():
    d = body()
    items = items_valid(d.get("items"))
    mt = d.get("meal_time") or flow().get("meal_time") or "o"
    if not items or mt not in nd.MEAL_SHARE:
        return jsonify(error="Invalid meal"), 400
    uid = me()["id"]
    idem_key = str(d.get("idempotency_key") or "").strip()[:80]
    if idem_key:
        now = time.monotonic()
        cache_k = f"{uid}:{idem_key}"
        prev = _MEAL_IDEMP.get(cache_k)
        if prev and (now - prev[0]) < 15.0:
            return jsonify(ok=True, id=prev[1], duplicate=True, next=url_for("flow_overview"))
    mid = _save_meal(uid, mt, items)
    if idem_key:
        _MEAL_IDEMP[f"{uid}:{idem_key}"] = (time.monotonic(), mid)
    flow().update(meal_id=mid, items=items)
    save_flow()
    return jsonify(ok=True, id=mid, next=url_for("flow_overview"))


@app.get("/analysis/overview")
@login_required()
def flow_overview():
    m = current_meal(me())
    if not m:
        return redirect(url_for("flow_log"))
    ov = meal_overview(me(), m)
    try:
        m_items = json.loads(m["items"] or "[]")
    except Exception:
        m_items = []
    db_ids = {i.get("id") for i in m_items if isinstance(i, dict) and i.get("source") != "ai"}
    first_db = next((i.get("id") for i in m_items if isinstance(i, dict) and i.get("source") != "ai" and i.get("id") in nd.FOODS_BY_ID), None)
    hero_id = "roti_sabji_rice" if {"roti", "sabji", "rice"} <= db_ids else first_db
    ov["img"] = food_img(hero_id) if hero_id else url_for("static", filename="img/foods/default_dish.svg")
    ov["has_ai_estimate"] = any(isinstance(i, dict) and i.get("source") == "ai" for i in m_items)
    flow()["gap"] = ov["gap"]
    save_flow()
    return render_template("overview.html", ov=ov)


@app.get("/analysis/gap")
@login_required()
def flow_gap():
    u = me()
    s = summary(u)
    sel = nd.CUISINE_TO_GROUP.get(flow().get("cuisine"), flow().get("cuisine"))
    return render_template("gap.html", s=s, rows=s["pending_rows"], primary_gap=s["primary_gap"],
                           goal_completed=s["goal_completed"], groups=list(nd.REC_CUISINES),
                           sel=sel if sel in nd.REC_CUISINES else "Maharashtrian",
                           budgets=nd.BUDGETS)


@app.get("/analysis/recommendations")
@login_required()
def flow_recs():
    import gap_pricing
    u = me()
    s = summary(u)
    sel = nd.CUISINE_TO_GROUP.get(flow().get("cuisine"), flow().get("cuisine"))
    default_grp = sel if sel in nd.REC_CUISINES else "Maharashtrian"
    return render_template("recs.html", s=s, rows=s["pending_rows"], primary_gap=s["primary_gap"],
                           goal_completed=s["goal_completed"], groups=list(nd.REC_CUISINES), budgets=nd.BUDGETS,
                           group=request.args.get("cuisine", default_grp),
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
    meal_time = (request.args.get("meal_time") or flow().get("meal_time") or "o").strip()
    price_region = (request.args.get("price_region") or "").strip() or None
    try:
        page = max(1, int(request.args.get("page", 1)))
    except ValueError:
        page = 1
    lang = session.get("lang", "en")
    res = nd.build_gap_combos(
        u, consumed(u["id"]), cuisine_group=cuisine or None, budget=budget,
        page=page, per_page=10, prefs=flow().get("prefs"), lang=lang, time_limit=2.0,
        meal_time=meal_time, price_region=price_region,
    )
    res["summary"] = summary(u)
    return jsonify(res)


@app.post("/api/gap/log")
@login_required()
def api_gap_log():
    import hashlib
    import gap_pricing

    u = me()
    d = body()
    raw_items = d.get("items") or []
    if not isinstance(raw_items, list) or not raw_items:
        return jsonify(error="No dishes selected"), 400

    # Deduplicate by dish_id, validate qty strictly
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

    # Idempotency guard against double-taps
    idem_key = (d.get("idempotency_key") or "").strip()
    if not idem_key:
        sig = json.dumps(sorted([(x["id"], x["qty"]) for x in norm_items]))
        idem_key = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:16]
    recent = session.get("gap_log_keys") or {}
    now_ts = time.time()
    recent = {k: v for k, v in recent.items() if now_ts - v < 15.0}
    if idem_key in recent:
        session["gap_log_keys"] = recent
        return jsonify(ok=True, duplicate=True, total_price=total_price, summary=summary(u), next="/my-dashboard")

    mt = (d.get("meal_time") or flow().get("meal_time") or "o").strip()
    if mt not in nd.MEAL_SHARE:
        mt = "o"

    # Atomic transaction (all succeed or rollback)
    try:
        mid = _save_meal(u["id"], mt, norm_items)
    except Exception as exc:
        app.logger.exception("api_gap_log failed: %s", exc)
        return jsonify(error="Failed to save meal. Please try again."), 500

    recent[idem_key] = now_ts
    session["gap_log_keys"] = recent
    return jsonify(ok=True, duplicate=False, id=mid, total_price=total_price, summary=summary(u), next="/my-dashboard")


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


if __name__ == "__main__":
    app.run(debug=not PROD, port=int(os.environ.get("PORT", 8000)))
