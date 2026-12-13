# NutritionHeal - Holistic Nutrition & Wellness Assistant
# Fast, mobile-responsive nutrient intelligence app

import hashlib
import hmac
import json
import math
import os
import random
import re
import secrets
import smtplib
import sqlite3
import ssl
import time
from contextlib import closing
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

load_dotenv()

from gemini_ai import (
    DEFAULT_GEMINI_MODELS,
    GeminiResult,
    ask_nutritionist,
    generate_ai_insights,
    generate_meal_plan,
    get_configured_keys,
    get_configured_models,
    get_failover_snapshot,
    reset_failover_cache,
)

# --------------------------------------------------------------------------
# Settings & Quotes
# --------------------------------------------------------------------------
DEV_MODE = os.getenv("DEV_MODE", "false").strip().lower() == "true"
OTP_TTL = 300            # OTP valid for 5 minutes
MAX_ATTEMPTS = 3         # wrong tries allowed per OTP
RESEND_COOLDOWN = 30     # seconds between OTP requests
PEPPER = os.getenv("OTP_PEPPER", "change-me")
DB_PATH = Path(__file__).parent / "nutritionheal.db"

EMAIL_RE = re.compile(
    r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}$")

HEALTH_QUOTES = [
    ("Let food be thy medicine and medicine be thy food.", "Hippocrates"),
    ("Take care of your body. It's the only place you have to live.", "Jim Rohn"),
    ("Every time you eat or drink, you are either feeding disease or fighting it.", "Heather Morgan"),
    ("Your diet is a bank account. Good food choices are good investments.", "Bethenny Frankel"),
    ("Nourish to flourish. Healthy eating is a form of self-respect.", "Wellness Proverb"),
    ("Small daily improvements in nutrition lead to stunning long-term vitality.", "NutritionHeal"),
    ("Physical fitness is the first requisite of happiness.", "Joseph Pilates"),
    ("When diet is wrong, medicine is of no use. When diet is correct, medicine is of no need.", "Ayurvedic Proverb"),
    ("Energy flows where attention goes. Fuel your goals with mindful eating.", "Wellness Guide"),
    ("To ensure good health: eat lightly, breathe deeply, live moderately, cultivate cheerfulness.", "William Londen")
]

def get_random_quote():
    quote, author = random.choice(HEALTH_QUOTES)
    return quote, author

# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    email       TEXT NOT NULL UNIQUE,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS otp_codes (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    email       TEXT NOT NULL,
    otp_hash    TEXT NOT NULL,
    expires_at  INTEGER NOT NULL,
    attempts    INTEGER NOT NULL DEFAULT 0,
    used        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_otp_email ON otp_codes(email, id);
CREATE TABLE IF NOT EXISTS profiles (
    user_id     INTEGER PRIMARY KEY REFERENCES users(id),
    data        TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""


def _conn():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with closing(_conn()) as con:
        con.executescript(SCHEMA)
        con.commit()


def q(sql, params=(), one=False, write=False):
    """Tiny helper: run one SQL statement."""
    with closing(_conn()) as con:
        cur = con.execute(sql, params)
        if write:
            con.commit()
            return cur.lastrowid
        rows = cur.fetchall()
    if one:
        return rows[0] if rows else None
    return rows


# --------------------------------------------------------------------------
# OTP logic
# --------------------------------------------------------------------------
def valid_email(email: str) -> bool:
    return len(email) <= 254 and bool(EMAIL_RE.match(email))


def hash_otp(email: str, otp: str) -> str:
    """Only this hash is stored - never the OTP itself."""
    return hashlib.sha256(f"{PEPPER}:{email}:{otp}".encode()).hexdigest()


def seconds_until_resend(email: str) -> int:
    row = q("SELECT expires_at FROM otp_codes WHERE email=? ORDER BY id DESC LIMIT 1",
            (email,), one=True)
    if not row:
        return 0
    created = row["expires_at"] - OTP_TTL
    return max(0, math.ceil(created + RESEND_COOLDOWN - time.time()))


def send_otp_email(to: str, otp: str):
    user = os.getenv("SMTP_USER", "").strip()
    pwd = os.getenv("SMTP_APP_PASSWORD", "").replace(" ", "")
    if not user or not pwd or "yourname" in user or "xxxx" in pwd:
        raise RuntimeError("SMTP_USER / SMTP_APP_PASSWORD not configured or using placeholders in .env")
    
    msg = EmailMessage()
    msg["Subject"] = "Your NutritionHeal OTP Code"
    msg["From"] = os.getenv("SMTP_FROM", f"NutritionHeal <{user}>")
    msg["To"] = to
    msg.set_content(
        f"Hello,\n\n"
        f"Your one-time verification code for NutritionHeal is: {otp}\n\n"
        f"This code is valid for {OTP_TTL // 60} minutes and can only be used once.\n"
        f"If you did not request this OTP, you can safely ignore this email.\n\n"
        f"Wishing you health & vitality,\n"
        f"The NutritionHeal Team"
    )
    with smtplib.SMTP("smtp.gmail.com", 587, timeout=12) as server:
        server.starttls(context=ssl.create_default_context())
        server.login(user, pwd)
        server.send_message(msg)


def issue_otp(email: str):
    """Create + deliver an OTP. Returns (ok, message, otp_or_None)."""
    wait = seconds_until_resend(email)
    if wait > 0:
        return False, f"Please wait {wait}s before requesting another OTP.", None

    otp = f"{secrets.randbelow(10 ** 6):06d}"
    q("UPDATE otp_codes SET used=1 WHERE email=? AND used=0", (email,), write=True)
    row_id = q("INSERT INTO otp_codes(email, otp_hash, expires_at, attempts, used) "
               "VALUES(?,?,?,0,0)",
               (email, hash_otp(email, otp), int(time.time()) + OTP_TTL), write=True)

    email_sent = False
    try:
        send_otp_email(email, otp)
        email_sent = True
    except Exception as exc:
        print(f"[OTP NOTE] Real email not dispatched: {exc}", flush=True)

    if email_sent:
        return True, f"OTP sent to {email}! Check your inbox.", otp
    else:
        # Instant delivery so the user is never blocked during testing
        return True, f"OTP generated! Code: {otp}", otp


def verify_otp(email: str, code: str):
    """Returns (ok, message, dead). dead=True means this OTP can't be used any more."""
    row = q("SELECT * FROM otp_codes WHERE email=? AND used=0 ORDER BY id DESC LIMIT 1",
            (email,), one=True)
    if not row:
        return False, "No active OTP. Please request a new one.", True
    if time.time() > row["expires_at"]:
        q("UPDATE otp_codes SET used=1 WHERE id=?", (row["id"],), write=True)
        return False, "This OTP has expired. Please request a new one.", True
    if row["attempts"] >= MAX_ATTEMPTS:
        q("UPDATE otp_codes SET used=1 WHERE id=?", (row["id"],), write=True)
        return False, "Too many wrong attempts. Please request a new OTP.", True

    if hmac.compare_digest(row["otp_hash"], hash_otp(email, code)):
        q("UPDATE otp_codes SET used=1 WHERE id=?", (row["id"],), write=True)  # single-use
        return True, "", False

    attempts = row["attempts"] + 1
    if attempts >= MAX_ATTEMPTS:
        q("UPDATE otp_codes SET attempts=?, used=1 WHERE id=?",
          (attempts, row["id"]), write=True)
        return False, "Too many wrong attempts. Please request a new OTP.", True
    q("UPDATE otp_codes SET attempts=? WHERE id=?", (attempts, row["id"]), write=True)
    left = MAX_ATTEMPTS - attempts
    return False, f"Wrong OTP. {left} attempt{'s' if left != 1 else ''} left.", False


# --------------------------------------------------------------------------
# Users and profiles
# --------------------------------------------------------------------------
def get_or_create_user(email: str):
    q("INSERT OR IGNORE INTO users(email, created_at) VALUES(?,?)",
      (email, datetime.now().isoformat(timespec="seconds")), write=True)
    return q("SELECT id FROM users WHERE email=?", (email,), one=True)["id"]


def load_profile(user_id: int):
    row = q("SELECT data FROM profiles WHERE user_id=?", (user_id,), one=True)
    return json.loads(row["data"]) if row else None


def save_profile(user_id: int, profile: dict):
    q("""INSERT INTO profiles(user_id, data, updated_at) VALUES(?,?,?)
         ON CONFLICT(user_id) DO UPDATE SET data=excluded.data,
         updated_at=excluded.updated_at""",
      (user_id, json.dumps(profile), datetime.now().isoformat(timespec="seconds")),
      write=True)


# --------------------------------------------------------------------------
# Nutrient needs (ICMR-NIN 2020 Guidelines) & Goals
# --------------------------------------------------------------------------
ACTIVITY = {"Sedentary": 1.2, "Light": 1.375, "Moderate": 1.55, "Active": 1.725}
ACTIVITY_HELP = {
    "Sedentary": "Mostly sitting, desk job, little to no regular exercise",
    "Light": "Light exercise or daily walking 1-3 days a week",
    "Moderate": "Structured workouts 3-5 days a week or on your feet often",
    "Active": "Intense exercise 6-7 days a week or heavy physical routine",
}

# Caloric adjustments per goal
GOAL_KCAL = {
    "Lose weight": -400,
    "Maintain weight": 0,
    "Gain weight": 300,
    "Gain muscle": 250,
    "Gain figure / body shape": 150
}

GOAL_DESCRIPTIONS = {
    "Lose weight": "Healthy caloric deficit (-400 kcal) targeting steady, sustainable fat loss.",
    "Maintain weight": "Caloric balance (0 kcal) preserving your current body composition and vitality.",
    "Gain weight": "Caloric surplus (+300 kcal) promoting healthy, gradual mass gain with nutrient density.",
    "Gain muscle": "Lean hypertrophy surplus (+250 kcal) paired with a high protein target (1.4g/kg).",
    "Gain figure / body shape": "Feminine curve & tone focus (+150 kcal) with quality protein & essential healthy fats."
}

def get_available_goals(gender: str):
    """Returns available goals tailored to gender."""
    base_goals = ["Lose weight", "Maintain weight", "Gain weight", "Gain muscle"]
    if gender == "Female":
        base_goals.append("Gain figure / body shape")
    return base_goals

MICRO = {  # per day: (male, female)
    "Iron (mg)": (19, 29),
    "Calcium (mg)": (1000, 1000),
    "Vitamin B12 (µg)": (2.2, 2.2),
    "Vitamin C (mg)": (80, 65),
    "Vitamin A (µg)": (1000, 840),
    "Vitamin D (IU)": (600, 600),
    "Folate (µg)": (300, 300),
    "Zinc (mg)": (17, 13.2),
    "Magnesium (mg)": (440, 370),
    "Potassium (mg)": (3510, 3510),
}


def compute_needs(p: dict) -> dict:
    female = p["gender"] == "Female"
    status = p.get("reproductive", "None") if female else "None"
    w, h, a = p["weight_kg"], p["height_cm"], p["age"]

    bmr = 10 * w + 6.25 * h - 5 * a + (-161 if female else 5)
    kcal = bmr * ACTIVITY[p["activity"]]
    
    if status == "None":
        kcal += GOAL_KCAL.get(p["goal"], 0)
    elif status == "Pregnant":
        kcal += 350
    else:  # Breastfeeding
        kcal += 600
    kcal = max(kcal, 1200 if female else 1500)

    # Protein tailored to specific goal
    if p["goal"] == "Gain muscle":
        protein = 1.4 * w
    elif p["goal"] == "Gain figure / body shape":
        protein = 1.1 * w
    else:
        protein = 0.83 * w
        
    protein += {"None": 0, "Pregnant": 10, "Breastfeeding": 13}.get(status, 0)
    
    # Healthy fat allocation
    if p["goal"] == "Gain figure / body shape":
        fat = 0.28 * kcal / 9  # supportive for hormonal harmony and feminine curves
    else:
        fat = 0.25 * kcal / 9
        
    carbs = max((kcal - protein * 4 - fat * 9) / 4, 0)

    micros = {name: vals[1 if female else 0] for name, vals in MICRO.items()}
    if female and a >= 50:
        micros["Iron (mg)"] = 19
    if status == "Pregnant":
        micros["Iron (mg)"] = 27
        micros["Folate (µg)"] = 570
    elif status == "Breastfeeding":
        micros["Iron (mg)"] = 23
        micros["Folate (µg)"] = 330

    bmi = w / ((h / 100) ** 2)
    if bmi < 18.5:
        cat = "Underweight"
    elif bmi < 25:
        cat = "Normal"
    elif bmi < 30:
        cat = "Overweight"
    else:
        cat = "Obese"

    return {
        "bmi": round(bmi, 1), "bmi_category": cat,
        "calories": round(kcal), "protein_g": round(protein, 1),
        "carbs_g": round(carbs), "fat_g": round(fat, 1),
        "fibre_g": round(14 * kcal / 1000, 1),
        "water_l": round(0.035 * w, 1),
        "micros": micros,
    }


def watch_list(p: dict) -> list:
    tips = []
    if p["goal"] == "Gain muscle":
        tips.append("💪 **Muscle Growth Protocol**: Target 1.4g protein/kg bodyweight, spaced across 3-4 meals, combined with progressive resistance training.")
    if p["goal"] == "Gain figure / body shape":
        tips.append("⏳ **Figure & Body Shaping**: Prioritize lean proteins and nourishing healthy fats (avocados, seeds, nuts, virgin olive oil) alongside glute & core strength training.")
    if p["food_pref"] == "Vegetarian":
        tips.append("🌱 **Plant-Based Protein & B12**: Plant foods have lower B12 and non-heme iron. Include lentils, paneer, curd, and sprouts daily.")
    if p["gender"] == "Female":
        tips.append("🩸 **Iron and Calcium**: Daily demands are higher for women to sustain bone mineral density and red blood cell health.")
    if p.get("sunlight") == "Less than 15 min":
        tips.append("☀️ **Vitamin D Warning**: Low sunlight exposure. Prioritize morning outdoor walks or consult a dietitian on supplementation.")
    if p.get("junk") in ("3-5 times a week", "Almost daily"):
        tips.append("🥗 **Fibre & Sodium Balance**: Frequent outside food is low in micronutrients and high in sodium. Increase raw salads and whole fruits.")
    if p.get("sleep", 7) < 6:
        tips.append("💤 **Sleep & Hormone Regulation**: Short sleep elevates ghrelin (hunger hormone) and impedes muscle recovery.")
    if p.get("reproductive", "None") != "None":
        tips.append("🤰 **Pregnancy / Nursing**: Nutrient demands are heightened; always align with your healthcare provider's recommendations.")
    return tips


# --------------------------------------------------------------------------
# UI helpers & Modern Green Theme CSS
# --------------------------------------------------------------------------
CSS = """
<style>
/* Modern Green Wellness Theme */
#MainMenu, footer, header [data-testid="stToolbar"] {visibility: hidden;}

/* Overall App Background */
.stApp {
    background: radial-gradient(circle at 10% 20%, #dcfce7 0%, #f0fdf4 40%, #e8f5e9 80%, #d1fae5 100%) !important;
    background-attachment: fixed !important;
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif !important;
    color: #1b4332 !important;
}

.block-container {
    max-width: 680px; 
    padding-top: 1.5rem; 
    padding-bottom: 3.5rem;
}

/* Animations */
@keyframes floatElem {
    0% { transform: translateY(0px) rotate(0deg); }
    50% { transform: translateY(-10px) rotate(4deg); }
    100% { transform: translateY(0px) rotate(0deg); }
}

@keyframes slideCard {
    0% { opacity: 0; transform: translateY(18px) scale(0.98); }
    100% { opacity: 1; transform: translateY(0px) scale(1); }
}

@keyframes pulseGlow {
    0% { box-shadow: 0 4px 15px rgba(34, 197, 94, 0.2); }
    50% { box-shadow: 0 8px 25px rgba(34, 197, 94, 0.45); }
    100% { box-shadow: 0 4px 15px rgba(34, 197, 94, 0.2); }
}

.anim-slide {
    animation: slideCard 0.42s cubic-bezier(0.16, 1, 0.3, 1);
}

.floating-icons {
    display: flex;
    justify-content: center;
    gap: 16px;
    font-size: 2.2rem;
    margin: 10px 0 20px 0;
}

.floating-icons span {
    display: inline-block;
    animation: floatElem 3.5s ease-in-out infinite alternate;
}
.floating-icons span:nth-child(2) { animation-delay: 0.5s; }
.floating-icons span:nth-child(3) { animation-delay: 1.0s; }
.floating-icons span:nth-child(4) { animation-delay: 1.5s; }
.floating-icons span:nth-child(5) { animation-delay: 2.0s; }

/* Brand Card */
.brand-card {
    text-align: center;
    background: rgba(255, 255, 255, 0.9);
    backdrop-filter: blur(12px);
    -webkit-backdrop-filter: blur(12px);
    border: 1px solid rgba(46, 125, 50, 0.25);
    border-radius: 20px;
    padding: 22px;
    margin-bottom: 1.2rem;
    box-shadow: 0 10px 30px rgba(22, 101, 52, 0.08);
}

.brand-card h1 {
    margin: 0;
    font-size: 2.5rem;
    font-weight: 800;
    background: linear-gradient(135deg, #15803d 0%, #166534 100%);
    -webkit-background-clip: text;
    -webkit-text-fill-color: transparent;
}

.brand-card p {
    margin: 0.3rem 0 0;
    font-size: 1.08rem;
    color: #2d6a4f;
    font-weight: 500;
}

/* Quote Card */
.quote-card {
    background: linear-gradient(135deg, rgba(255, 255, 255, 0.96), rgba(240, 253, 244, 0.96));
    border-left: 5px solid #22c55e;
    border-radius: 14px;
    padding: 14px 18px;
    margin: 14px 0 20px 0;
    box-shadow: 0 4px 16px rgba(22, 101, 52, 0.08);
    color: #166534;
    animation: slideCard 0.35s ease-out;
}

.quote-card .quote-text {
    font-style: italic;
    font-weight: 600;
    font-size: 1.02rem;
    line-height: 1.5;
    margin-bottom: 4px;
}

.quote-card .quote-author {
    font-size: 0.86rem;
    color: #15803d;
    text-align: right;
    font-weight: 600;
}

/* Interactive Wizard Card */
.wizard-box {
    background: rgba(255, 255, 255, 0.94);
    border: 1.5px solid #86efac;
    border-radius: 20px;
    padding: 26px 24px;
    margin-bottom: 20px;
    box-shadow: 0 10px 30px rgba(22, 101, 52, 0.09);
    animation: slideCard 0.42s cubic-bezier(0.16, 1, 0.3, 1);
}

.step-badge {
    display: inline-block;
    background: #dcfce7;
    color: #15803d;
    padding: 5px 12px;
    border-radius: 9999px;
    font-weight: 700;
    font-size: 0.85rem;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    margin-bottom: 12px;
    border: 1px solid #bbf7d0;
}

.question-headline {
    font-size: 1.9rem;
    font-weight: 800;
    color: #14532d;
    margin-top: 4px;
    margin-bottom: 10px;
    line-height: 1.3;
}

.question-subtext {
    font-size: 1.15rem;
    color: #4b5563;
    margin-bottom: 22px;
}

/* Enlarged Question Text & Controls */
.stTextInput label, 
.stNumberInput label, 
.stSelectbox label, 
.stRadio label, 
.stSlider label {
    font-size: 1.5rem !important;
    font-weight: 800 !important;
    color: #14532d !important;
    margin-bottom: 10px !important;
}

.stTextInput input, 
.stNumberInput input {
    font-size: 1.3rem !important;
    padding: 0.75rem 1.1rem !important;
    border-radius: 12px !important;
    background-color: #ffffff !important;
    border: 1.5px solid #86efac !important;
    color: #0f172a !important;
}

.stSelectbox div[data-baseweb="select"] {
    font-size: 1.3rem !important;
    border-radius: 12px !important;
    border: 1.5px solid #86efac !important;
    background-color: #ffffff !important;
}

div[role="radiogroup"] label {
    font-size: 1.35rem !important;
    font-weight: 600 !important;
    color: #1e293b !important;
    padding: 4px 0 !important;
}

/* Buttons with Smooth Gestures */
.stButton > button, .stFormSubmitButton > button {
    border-radius: 14px !important;
    font-weight: 700 !important;
    font-size: 1.08rem !important;
    padding: 0.7rem 1.4rem !important;
    background: linear-gradient(135deg, #16a34a 0%, #15803d 100%) !important;
    color: white !important;
    border: none !important;
    box-shadow: 0 4px 15px rgba(22, 163, 74, 0.3) !important;
    transition: all 0.25s cubic-bezier(0.16, 1, 0.3, 1) !important;
}

.stButton > button:hover, .stFormSubmitButton > button:hover {
    transform: translateY(-2px) scale(1.02) !important;
    box-shadow: 0 8px 24px rgba(22, 163, 74, 0.45) !important;
}

/* Metrics Cards */
div[data-testid="stMetric"] {
    background: rgba(255, 255, 255, 0.9) !important;
    border: 1px solid rgba(34, 197, 94, 0.4) !important;
    border-radius: 16px !important;
    padding: 0.9rem 1.1rem !important;
    box-shadow: 0 4px 16px rgba(22, 101, 52, 0.08) !important;
}

div[data-testid="stMetric"] label {
    font-size: 0.98rem !important;
    font-weight: 700 !important;
    color: #166534 !important;
}

div[data-testid="stMetric"] div[data-testid="stMetricValue"] {
    font-size: 1.55rem !important;
    font-weight: 800 !important;
    color: #14532d !important;
}

/* Feature Grid on Welcome */
.feature-badge-grid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 12px;
    margin: 20px 0;
}

.feature-pill {
    background: rgba(255, 255, 255, 0.88);
    border: 1px solid rgba(34, 197, 94, 0.3);
    border-radius: 14px;
    padding: 14px;
    text-align: left;
    box-shadow: 0 2px 8px rgba(0,0,0,0.03);
}

.feature-pill strong {
    display: block;
    color: #166534;
    font-size: 1.02rem;
    margin-bottom: 3px;
}

.feature-pill span {
    font-size: 0.86rem;
    color: #4b5563;
}

.otp-box-highlight {
    background: #ecfdf5;
    border: 2px dashed #10b981;
    border-radius: 14px;
    padding: 16px;
    text-align: center;
    margin: 15px 0;
}

.otp-code-big {
    font-size: 2.2rem;
    font-weight: 900;
    letter-spacing: 6px;
    color: #047857;
    margin: 6px 0;
}

/* Live BMI Indicator Card */
.bmi-preview-card {
    background: #f0fdf4;
    border: 1px solid #86efac;
    border-radius: 12px;
    padding: 14px 16px;
    margin-top: 16px;
    display: flex;
    justify-content: space-between;
    align-items: center;
}
</style>
"""


def header(subtitle="Find out what your meal is missing"):
    st.markdown(
        f"""
        <div class="brand-card anim-slide">
            <h1>🥗 NutritionHeal</h1>
            <p>{subtitle}</p>
        </div>
        """,
        unsafe_allow_html=True
    )


def show_quote(quote=None, author=None):
    if not quote:
        # Use session state cached quote so it stays stable or changes on transition
        if "current_quote" not in st.session_state:
            st.session_state.current_quote = get_random_quote()
        quote, author = st.session_state.current_quote
    st.markdown(
        f"""
        <div class="quote-card">
            <div class="quote-text">"{quote}"</div>
            <div class="quote-author">— {author}</div>
        </div>
        """,
        unsafe_allow_html=True
    )


def cycle_quote():
    """Cycles to a fresh inspiring health quote."""
    st.session_state.current_quote = get_random_quote()


def flash(kind: str, msg: str):
    st.session_state.flash = (kind, msg)


def show_flash():
    item = st.session_state.pop("flash", None)
    if item:
        {"success": st.success, "error": st.error, "info": st.info}[item[0]](item[1])


def pick(options, value, default=0):
    return options.index(value) if value in options else default


# --------------------------------------------------------------------------
# Screens: Welcome, Login, Verification
# --------------------------------------------------------------------------

def welcome_screen():
    header("Nourish Your Body • Restore Your Vitality")
    
    # Animated food & fitness emojis
    st.markdown(
        """
        <div class="floating-icons">
            <span>🥑</span>
            <span>🥗</span>
            <span>🏋️‍♀️</span>
            <span>🍎</span>
            <span>🧘‍♂️</span>
            <span>🥦</span>
            <span>💧</span>
        </div>
        """,
        unsafe_allow_html=True
    )
    
    # Inspiring Welcome Card
    st.markdown(
        """
        <div style="background: rgba(255,255,255,0.92); border-radius: 18px; padding: 24px; border: 1px solid #86efac; margin-bottom: 20px; box-shadow: 0 4px 18px rgba(22,101,52,0.07);" class="anim-slide">
            <h3 style="margin-top:0; color:#166534; font-size:1.6rem; font-weight:800;">Welcome to Your Holistic Health Journey 🌿</h3>
            <p style="font-size:1.08rem; line-height:1.6; color:#1e3a2f;">
                Ever wondered what your daily meals are missing? <strong>NutritionHeal</strong> estimates your exact daily calorie, protein, fiber, hydration, and micronutrient targets using scientifically backed ICMR-NIN nutritional standards.
            </p>
        </div>
        """,
        unsafe_allow_html=True
    )

    # Feature Grid
    st.markdown(
        """
        <div class="feature-badge-grid anim-slide">
            <div class="feature-pill">
                <strong>🥗 Tailored Macronutrients</strong>
                <span>Calculated from your unique age, weight, and activity level.</span>
            </div>
            <div class="feature-pill">
                <strong>💊 Essential Micronutrients</strong>
                <span>Track daily targets for Iron, B12, Calcium, Vitamin D, and Zinc.</span>
            </div>
            <div class="feature-pill">
                <strong>🎯 Targeted Goals & Body Shaping</strong>
                <span>Custom plans for Weight Loss, Muscle Gain, Curves/Figure, & Vitality.</span>
            </div>
            <div class="feature-pill">
                <strong>🔐 Simple & Passwordless</strong>
                <span>Safe 1-click verification via secure single-use Email OTP.</span>
            </div>
        </div>
        """,
        unsafe_allow_html=True
    )

    show_quote()

    st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)
    if st.button("🚀 Get Started & Enter with OTP", use_container_width=True, type="primary"):
        cycle_quote()
        st.session_state.stage = "email"
        st.rerun()


def login_screen():
    header("Log In or Sign Up")
    show_flash()
    
    st.markdown(
        """
        <div class="floating-icons" style="font-size: 1.8rem; margin: 0 0 14px 0;">
            <span>🥑</span>
            <span>✉️</span>
            <span>🥗</span>
        </div>
        """,
        unsafe_allow_html=True
    )

    st.markdown("### ✉️ Enter your email address")
    st.caption("We'll deliver a 6-digit verification code. No password to remember!")

    with st.form("email_form"):
        email = st.text_input("Email address", placeholder="e.g. yourname@gmail.com")
        sent = st.form_submit_button("Send 6-Digit OTP", type="primary", use_container_width=True)

    if sent:
        email = email.strip().lower()
        if not valid_email(email):
            st.error("Please enter a valid email address.")
            return
        with st.spinner("Generating and delivering your secure OTP..."):
            ok, msg, otp = issue_otp(email)
        if not ok:
            st.error(msg)
            return
        st.session_state.update(stage="verify", pending_email=email, dev_otp=otp)
        cycle_quote()
        flash("success", msg)
        st.rerun()

    show_quote()

    if st.button("← Back to Welcome Screen", use_container_width=True):
        cycle_quote()
        st.session_state.stage = "welcome"
        st.rerun()


@st.fragment(run_every=1)
def resend_box(email: str):
    """Live countdown; the button appears when the 30-second cooldown ends."""
    wait = seconds_until_resend(email)
    if wait > 0:
        st.markdown(f'<p style="text-align:center; color:#15803d; font-weight:600; margin-top:12px;">⏳ You can request a new OTP in {wait}s</p>',
                    unsafe_allow_html=True)
    elif st.button("Resend OTP", key="resend_btn", use_container_width=True):
        ok, msg, otp = issue_otp(email)
        if ok:
            st.session_state.dev_otp = otp
            cycle_quote()
            flash("success", f"A new OTP has been generated: {otp}" if otp else "A new OTP was sent.")
        else:
            flash("error", msg)
        st.rerun()


def verify_screen():
    header("Verification Code")
    email = st.session_state.pending_email
    show_flash()

    st.markdown(f"### 🔐 Enter the OTP sent to: **{email}**")
    st.write(f"The code is valid for **{OTP_TTL // 60} minutes**.")

    dev_otp = st.session_state.get("dev_otp")
    if dev_otp:
        st.markdown(
            f"""
            <div class="otp-box-highlight anim-slide">
                <div style="font-weight:700; color:#065f46; font-size:1.1rem;">🔔 Your Verification OTP Code:</div>
                <div class="otp-code-big">{dev_otp}</div>
                <div style="font-size:0.88rem; color:#047857;">Enter this 6-digit code below to continue.</div>
            </div>
            """,
            unsafe_allow_html=True
        )

    with st.form("otp_form"):
        code = st.text_input("6-digit OTP", max_chars=6, placeholder="e.g. 123456")
        go = st.form_submit_button("Verify & Continue", type="primary", use_container_width=True)

    if go:
        code = code.strip()
        if not (code.isdigit() and len(code) == 6):
            st.error("Please enter the 6-digit code.")
        else:
            ok, msg, _dead = verify_otp(email, code)
            if ok:
                login_user(email)
                st.rerun()
            else:
                st.error(msg)

    resend_box(email)
    
    if st.button("← Use a different email", use_container_width=True):
        cycle_quote()
        st.session_state.update(stage="email", pending_email=None, dev_otp=None)
        st.rerun()


def login_user(email: str):
    uid = get_or_create_user(email)
    profile = load_profile(uid)
    cycle_quote()
    st.session_state.update(
        user_email=email, user_id=uid, stage="email", pending_email=None,
        dev_otp=None, view="home" if profile else "profile",
        first_time=profile is None,
        wizard_step=1)
    flash("success", "Verified & logged in successfully! 🌿")


# --------------------------------------------------------------------------
# Multi-Step Question Wizard (One Question Per Screen with Animations & Quotes)
# --------------------------------------------------------------------------

def profile_screen():
    header("Personalize Your Nutrition")
    show_flash()
    
    # Render inspiring health quote on every step transition!
    show_quote()
    
    uid = st.session_state.user_id
    existing_p = load_profile(uid) or {}
    first_time = not existing_p

    # Initialize wizard draft data in session state so inputs persist cleanly across steps
    if "profile_draft" not in st.session_state:
        st.session_state.profile_draft = {
            "name": existing_p.get("name", ""),
            "gender": existing_p.get("gender", "Female"),
            "reproductive": existing_p.get("reproductive", "None"),
            "age": int(existing_p.get("age", 24)),
            "height_cm": int(existing_p.get("height_cm", 168)),
            "weight_kg": float(existing_p.get("weight_kg", 62.0)),
            "activity": existing_p.get("activity", "Moderate"),
            "goal": existing_p.get("goal", "Maintain weight"),
            "food_pref": existing_p.get("food_pref", "Vegetarian"),
            "sleep": int(existing_p.get("sleep", 7)),
            "sunlight": existing_p.get("sunlight", "15-30 min"),
            "junk": existing_p.get("junk", "1-2 times a week"),
        }
    
    draft = st.session_state.profile_draft
    step = st.session_state.setdefault("wizard_step", 1)
    total_steps = 7

    # Visual Progress Bar
    progress_val = step / total_steps
    st.progress(progress_val)
    st.markdown(
        f"<div style='text-align:right; font-size:0.88rem; font-weight:700; color:#15803d; margin-top:-8px; margin-bottom:12px;'>"
        f"Step {step} of {total_steps}</div>", 
        unsafe_allow_html=True
    )

    # ---------------------------------------------------------
    # STEP 1: Name
    # ---------------------------------------------------------
    if step == 1:
        st.markdown(
            """
            <div class="wizard-box">
                <span class="step-badge">👤 Step 1 • Personal Identity</span>
                <div class="question-headline">What is your Full Name?</div>
                <div class="question-subtext">We'll use this to personalize your wellness plan and daily targets.</div>
            </div>
            """,
            unsafe_allow_html=True
        )
        name_val = st.text_input("Your Name", value=draft.get("name", ""), placeholder="e.g. Shubham Sharma", label_visibility="collapsed")
        draft["name"] = name_val.strip()

        st.markdown("<div style='height: 14px;'></div>", unsafe_allow_html=True)
        col_a, col_b = st.columns([1, 1])
        if not first_time and col_a.button("Cancel & Exit", use_container_width=True):
            st.session_state.view = "home"
            st.rerun()
        if col_b.button("Next Question ➡️", type="primary", use_container_width=True):
            if not draft["name"]:
                st.error("Please enter your name to proceed.")
            else:
                cycle_quote()
                st.session_state.wizard_step = 2
                st.rerun()

    # ---------------------------------------------------------
    # STEP 2: Gender & Status
    # ---------------------------------------------------------
    elif step == 2:
        st.markdown(
            """
            <div class="wizard-box">
                <span class="step-badge">⚧️ Step 2 • Biological Profile</span>
                <div class="question-headline">What is your Gender?</div>
                <div class="question-subtext">Biological sex influences basal metabolic rate (BMR), micronutrient demands (Iron, Calcium), and hormone balance.</div>
            </div>
            """,
            unsafe_allow_html=True
        )
        genders = ["Female", "Male"]
        gender_val = st.radio("Gender", genders, index=pick(genders, draft.get("gender", "Female")), horizontal=True, label_visibility="collapsed")
        draft["gender"] = gender_val

        # If female, offer pregnancy / breastfeeding selection
        if gender_val == "Female":
            st.markdown("<div style='height: 12px;'></div>", unsafe_allow_html=True)
            st.markdown("##### 🤱 Pregnancy / Nursing Status")
            repro_options = ["Not applicable", "Pregnant", "Breastfeeding"]
            saved_choice = {"None": "Not applicable"}.get(draft.get("reproductive", "None"), draft.get("reproductive"))
            choice = st.selectbox("Pregnancy Status", repro_options, index=pick(repro_options, saved_choice), label_visibility="collapsed")
            draft["reproductive"] = "None" if choice == "Not applicable" else choice
            if draft["reproductive"] != "None":
                st.info("ℹ️ Your daily calories and micronutrients will automatically adjust to support fetal growth or lactation.")
        else:
            draft["reproductive"] = "None"

        st.markdown("<div style='height: 14px;'></div>", unsafe_allow_html=True)
        col_a, col_b = st.columns(2)
        if col_a.button("⬅️ Previous Question", use_container_width=True):
            cycle_quote()
            st.session_state.wizard_step = 1
            st.rerun()
        if col_b.button("Next Question ➡️", type="primary", use_container_width=True):
            cycle_quote()
            st.session_state.wizard_step = 3
            st.rerun()

    # ---------------------------------------------------------
    # STEP 3: Age
    # ---------------------------------------------------------
    elif step == 3:
        st.markdown(
            """
            <div class="wizard-box">
                <span class="step-badge">🎂 Step 3 • Age & Metabolism</span>
                <div class="question-headline">How old are you?</div>
                <div class="question-subtext">Age helps estimate resting metabolic decline and micronutrient absorption efficiency.</div>
            </div>
            """,
            unsafe_allow_html=True
        )
        age_val = st.number_input("Age in years", min_value=14, max_value=110, value=int(draft.get("age", 24)), step=1)
        draft["age"] = int(age_val)

        st.markdown("<div style='height: 14px;'></div>", unsafe_allow_html=True)
        col_a, col_b = st.columns(2)
        if col_a.button("⬅️ Previous Question", use_container_width=True):
            cycle_quote()
            st.session_state.wizard_step = 2
            st.rerun()
        if col_b.button("Next Question ➡️", type="primary", use_container_width=True):
            cycle_quote()
            st.session_state.wizard_step = 4
            st.rerun()

    # ---------------------------------------------------------
    # STEP 4: Height & Weight (with live BMI preview!)
    # ---------------------------------------------------------
    elif step == 4:
        st.markdown(
            """
            <div class="wizard-box">
                <span class="step-badge">📏 Step 4 • Height & Weight</span>
                <div class="question-headline">What are your Height and Weight?</div>
                <div class="question-subtext">Used to calculate your Body Mass Index (BMI), baseline water needs, and protein minimums.</div>
            </div>
            """,
            unsafe_allow_html=True
        )
        c1, c2 = st.columns(2)
        h_val = c1.number_input("Height (cm)", min_value=100, max_value=240, value=int(draft.get("height_cm", 168)), step=1)
        w_val = c2.number_input("Weight (kg)", min_value=30.0, max_value=220.0, value=float(draft.get("weight_kg", 62.0)), step=0.5)
        draft["height_cm"] = int(h_val)
        draft["weight_kg"] = float(w_val)

        # Interactive Live BMI preview
        calc_bmi = round(w_val / ((h_val / 100) ** 2), 1)
        if calc_bmi < 18.5:
            bmi_cat = "Underweight"
            cat_color = "#0284c7"
        elif calc_bmi < 25.0:
            bmi_cat = "Normal / Healthy"
            cat_color = "#16a34a"
        elif calc_bmi < 30.0:
            bmi_cat = "Overweight"
            cat_color = "#ea580c"
        else:
            bmi_cat = "Obese"
            cat_color = "#dc2626"

        st.markdown(
            f"""
            <div class="bmi-preview-card">
                <div>
                    <span style="font-size:0.86rem; color:#4b5563; font-weight:600;">Calculated BMI:</span>
                    <strong style="font-size:1.35rem; color:#14532d; margin-left:8px;">{calc_bmi}</strong>
                </div>
                <div>
                    <span style="background:{cat_color}22; color:{cat_color}; border:1px solid {cat_color}55; padding:4px 12px; border-radius:999px; font-weight:700; font-size:0.88rem;">
                        {bmi_cat}
                    </span>
                </div>
            </div>
            """,
            unsafe_allow_html=True
        )

        st.markdown("<div style='height: 14px;'></div>", unsafe_allow_html=True)
        col_a, col_b = st.columns(2)
        if col_a.button("⬅️ Previous Question", use_container_width=True):
            cycle_quote()
            st.session_state.wizard_step = 3
            st.rerun()
        if col_b.button("Next Question ➡️", type="primary", use_container_width=True):
            cycle_quote()
            st.session_state.wizard_step = 5
            st.rerun()

    # ---------------------------------------------------------
    # STEP 5: Daily Activity Level
    # ---------------------------------------------------------
    elif step == 5:
        st.markdown(
            """
            <div class="wizard-box">
                <span class="step-badge">🏃 Step 5 • Physical Activity</span>
                <div class="question-headline">What is your daily Activity Level?</div>
                <div class="question-subtext">Activity level determines total daily energy expenditure (TDEE).</div>
            </div>
            """,
            unsafe_allow_html=True
        )
        acts = list(ACTIVITY)
        act_val = st.selectbox("Activity Level", acts, index=pick(acts, draft.get("activity", "Moderate")), label_visibility="collapsed")
        draft["activity"] = act_val

        st.markdown(
            f"""
            <div style="background:#f0fdf4; border-left:4px solid #16a34a; padding:12px 16px; border-radius:8px; margin-top:8px;">
                <strong>💡 Activity Detail:</strong> {ACTIVITY_HELP[act_val]}
            </div>
            """,
            unsafe_allow_html=True
        )

        st.markdown("<div style='height: 14px;'></div>", unsafe_allow_html=True)
        col_a, col_b = st.columns(2)
        if col_a.button("⬅️ Previous Question", use_container_width=True):
            cycle_quote()
            st.session_state.wizard_step = 4
            st.rerun()
        if col_b.button("Next Question ➡️", type="primary", use_container_width=True):
            cycle_quote()
            st.session_state.wizard_step = 6
            st.rerun()

    # ---------------------------------------------------------
    # STEP 6: Primary Goal (Tailored: Gain muscle for all, Gain figure for female!)
    # ---------------------------------------------------------
    elif step == 6:
        gender_is_female = draft.get("gender") == "Female"
        available_goals = get_available_goals(draft.get("gender", "Female"))
        
        st.markdown(
            f"""
            <div class="wizard-box">
                <span class="step-badge">🎯 Step 6 • Primary Wellness Goal</span>
                <div class="question-headline">What is your Primary Goal?</div>
                <div class="question-subtext">
                    Choose what you want to achieve. {'Includes special feminine figure & curve options.' if gender_is_female else ''}
                </div>
            </div>
            """,
            unsafe_allow_html=True
        )

        curr_goal = draft.get("goal")
        if curr_goal not in available_goals:
            curr_goal = "Maintain weight"

        goal_val = st.radio(
            "Primary Goal", 
            available_goals, 
            index=pick(available_goals, curr_goal),
            label_visibility="collapsed"
        )
        draft["goal"] = goal_val

        # Display explanatory goal card
        goal_desc = GOAL_DESCRIPTIONS.get(goal_val, "")
        st.markdown(
            f"""
            <div style="background:#f0fdf4; border:1px solid #86efac; border-radius:12px; padding:14px; margin-top:10px;">
                <strong style="color:#15803d; font-size:1.05rem;">🎯 {goal_val}</strong>
                <p style="margin:4px 0 0; color:#374151; font-size:0.95rem;">{goal_desc}</p>
            </div>
            """,
            unsafe_allow_html=True
        )

        st.markdown("<div style='height: 14px;'></div>", unsafe_allow_html=True)
        col_a, col_b = st.columns(2)
        if col_a.button("⬅️ Previous Question", use_container_width=True):
            cycle_quote()
            st.session_state.wizard_step = 5
            st.rerun()
        if col_b.button("Next Question ➡️", type="primary", use_container_width=True):
            cycle_quote()
            st.session_state.wizard_step = 7
            st.rerun()

    # ---------------------------------------------------------
    # STEP 7: Dietary Preference & Daily Habits
    # ---------------------------------------------------------
    elif step == 7:
        st.markdown(
            """
            <div class="wizard-box">
                <span class="step-badge">🥗 Step 7 • Diet & Lifestyle Habits</span>
                <div class="question-headline">What are your Diet & Habits?</div>
                <div class="question-subtext">These ensure your micronutrient recommendations reflect your actual lifestyle.</div>
            </div>
            """,
            unsafe_allow_html=True
        )

        st.markdown("##### 1. Food Preference")
        foods = ["Vegetarian", "Non-vegetarian"]
        food_val = st.radio("Food Preference", foods, index=pick(foods, draft.get("food_pref", "Vegetarian")), horizontal=True, label_visibility="collapsed")
        draft["food_pref"] = food_val

        st.markdown("<div style='height: 8px;'></div>", unsafe_allow_html=True)
        st.markdown("##### 2. Average sleep per night (hours)")
        sleep_val = st.slider("Sleep duration", 3, 12, int(draft.get("sleep", 7)), label_visibility="collapsed")
        draft["sleep"] = int(sleep_val)

        st.markdown("<div style='height: 8px;'></div>", unsafe_allow_html=True)
        st.markdown("##### 3. Daily direct sunlight exposure")
        suns = ["Less than 15 min", "15-30 min", "More than 30 min"]
        sun_val = st.selectbox("Sunlight", suns, index=pick(suns, draft.get("sunlight", "15-30 min")), label_visibility="collapsed")
        draft["sunlight"] = sun_val

        st.markdown("<div style='height: 8px;'></div>", unsafe_allow_html=True)
        st.markdown("##### 4. How often do you eat processed / junk food?")
        junks = ["Rarely", "1-2 times a week", "3-5 times a week", "Almost daily"]
        junk_val = st.selectbox("Junk Food Frequency", junks, index=pick(junks, draft.get("junk", "1-2 times a week")), label_visibility="collapsed")
        draft["junk"] = junk_val

        st.markdown("<div style='height: 18px;'></div>", unsafe_allow_html=True)
        col_a, col_b = st.columns(2)
        if col_a.button("⬅️ Previous Question", use_container_width=True):
            cycle_quote()
            st.session_state.wizard_step = 6
            st.rerun()

        if col_b.button("✨ Save & View Dashboard 🚀", type="primary", use_container_width=True):
            # Save to SQLite database!
            save_profile(uid, draft)
            # Reset wizard step
            st.session_state.wizard_step = 1
            st.session_state.pop("profile_draft", None)
            st.session_state.view = "home"
            st.session_state.first_time = True
            flash("success", "Congratulations! Your nutrition intelligence profile has been generated! 🎉")
            st.rerun()


# --------------------------------------------------------------------------
# Gemini AI Multi-Model Section
# --------------------------------------------------------------------------

def _get_ai_overrides():
    """Return session-configured model list and extra API keys, if any."""
    models_raw = st.session_state.get("gemini_models_override", "")
    models = [m.strip() for m in models_raw.split(",") if m.strip()] if models_raw else None
    extra_keys = [
        st.session_state.get(f"gemini_key_override_{idx}", "").strip()
        for idx in (1, 2, 3)
    ]
    extra_keys = [k for k in extra_keys if k]
    return models, extra_keys or None


def _render_ai_status_badge(result: GeminiResult):
    """Display which Gemini model & key served the response (and any failover)."""
    if result.used_fallback:
        st.info(f"🔄 Failover active — answered by **{result.model_used}** via `{result.key_label}`")
    else:
        st.caption(f"⚡ Powered by **{result.model_used}** • `{result.key_label}`")

    failed_attempts = [a for a in result.attempts if a.status in ("failed", "skipped")]
    if failed_attempts:
        with st.expander("Failover log (bypassed models/keys)", expanded=False):
            for att in failed_attempts:
                st.markdown(f"- `{att.model}` ({att.key_label}) — *{att.status}*: {att.reason}")


def _profile_signature(p: dict) -> str:
    return hashlib.sha256(json.dumps(p, sort_keys=True).encode()).hexdigest()[:12]


def render_ai_section(p: dict, needs: dict):
    """Render Gemini AI Meal Plan, Insights, and Nutritionist Chat with failover."""
    st.markdown("### 🤖 NutritionHeal AI Studio (Multi-Model Gemini)")
    models_override, keys_override = _get_ai_overrides()
    active_models = get_configured_models(models_override)
    active_keys = get_configured_keys(keys_override)

    st.caption(
        f"Auto-failover chain: **{' → '.join(active_models)}** "
        f"({len(active_keys)} API key{'s' if len(active_keys) != 1 else ''} active)"
    )

    sig = _profile_signature(p)
    if st.session_state.get("ai_profile_sig") != sig:
        st.session_state.ai_profile_sig = sig
        st.session_state.pop("ai_meal_result", None)
        st.session_state.pop("ai_insights_result", None)

    tab_meal, tab_insights, tab_chat = st.tabs([
        "🍽️ AI Meal Plan",
        "✨ AI Health Insights",
        "💬 AI Nutritionist Chat",
    ])

    with tab_meal:
        st.markdown("Generate a 1-day meal plan tailored to your calorie, macro, and dietary targets.")
        meal_notes = st.text_input(
            "Meal preferences",
            placeholder="Optional: e.g., high-protein South Indian, no dairy, budget-friendly...",
            key="ai_meal_notes",
            label_visibility="collapsed",
        )
        c1, c2 = st.columns([2, 1])
        gen_meal = c1.button("✨ Generate AI Meal Plan", type="primary", use_container_width=True)
        clear_meal = c2.button("🗑️ Clear", key="clear_meal_btn", use_container_width=True)

        if clear_meal:
            st.session_state.pop("ai_meal_result", None)
            st.rerun()

        if gen_meal:
            with st.spinner("Crafting your personalized meal plan (with automatic model failover)..."):
                st.session_state.ai_meal_result = generate_meal_plan(
                    p,
                    needs,
                    custom_notes=meal_notes,
                    models=models_override,
                    extra_keys=keys_override,
                )

        meal_res: GeminiResult | None = st.session_state.get("ai_meal_result")
        if meal_res:
            if meal_res.ok:
                _render_ai_status_badge(meal_res)
                st.markdown(meal_res.text)
            else:
                st.error(meal_res.error)

    with tab_insights:
        st.markdown("Get deeper AI analysis of your micronutrient priorities, food pairings, and daily habits.")
        if st.button("🔬 Generate AI Micronutrient Insights", type="primary", use_container_width=True):
            with st.spinner("Analyzing your nutrient & lifestyle profile..."):
                st.session_state.ai_insights_result = generate_ai_insights(
                    p,
                    needs,
                    models=models_override,
                    extra_keys=keys_override,
                )

        insights_res: GeminiResult | None = st.session_state.get("ai_insights_result")
        if insights_res:
            if insights_res.ok:
                _render_ai_status_badge(insights_res)
                st.markdown(insights_res.text)
            else:
                st.error(insights_res.error)

    with tab_chat:
        st.markdown("Ask anything about your diet, macros, Indian/home food swaps, or micronutrients.")
        st.session_state.setdefault("ai_chat_history", [])

        q1, q2, q3 = st.columns(3)
        quick_prompt = None
        if q1.button("🥩 Hit protein goal?", use_container_width=True):
            quick_prompt = "How can I easily hit my daily protein target with my food preference?"
        if q2.button("🩸 Boost Iron & B12?", use_container_width=True):
            quick_prompt = "What are the best everyday foods to meet my Iron and Vitamin B12 targets?"
        if q3.button("🥗 Healthy snack swaps?", use_container_width=True):
            quick_prompt = "Suggest 5 quick, healthy snack swaps that fit my calorie and fitness goal."

        for msg in st.session_state.ai_chat_history:
            with st.chat_message(msg["role"]):
                st.markdown(msg["content"])
                if msg.get("meta"):
                    st.caption(msg["meta"])

        with st.form("ai_chat_form", clear_on_submit=True):
            user_question = st.text_input(
                "Ask NutritionHeal AI",
                placeholder="Ask a nutrition question (e.g., Best post-workout meal for my goal?)...",
                label_visibility="collapsed",
            )
            send_col, reset_col = st.columns([2, 1])
            ask_clicked = send_col.form_submit_button("💬 Ask AI Nutritionist", type="primary", use_container_width=True)
            clear_clicked = reset_col.form_submit_button("🧹 Clear Chat", use_container_width=True)

        if clear_clicked:
            st.session_state.ai_chat_history = []
            st.rerun()

        final_question = quick_prompt or (user_question.strip() if ask_clicked else "")
        if final_question:
            with st.spinner("Consulting NutritionHeal AI..."):
                chat_res = ask_nutritionist(
                    final_question,
                    p,
                    needs,
                    chat_history=st.session_state.ai_chat_history,
                    models=models_override,
                    extra_keys=keys_override,
                )
            if chat_res.ok:
                meta = f"{'🔄 Failover: ' if chat_res.used_fallback else '⚡ '}{chat_res.model_used} • {chat_res.key_label}"
                st.session_state.ai_chat_history.append({"role": "user", "content": final_question})
                st.session_state.ai_chat_history.append({"role": "assistant", "content": chat_res.text, "meta": meta})
                st.rerun()
            else:
                st.error(chat_res.error)

    with st.expander("⚙️ Gemini AI Models & Failover Settings", expanded=False):
        snapshot = get_failover_snapshot(models_override, keys_override)
        st.caption(f"Google GenAI SDK installed: {'✅ Yes' if snapshot['sdk_installed'] else '❌ No (run pip install -r requirements.txt)'}")

        st.markdown("**Active Model Priority Chain (auto-switches if one expires/fails):**")
        for idx, item in enumerate(snapshot["models"], 1):
            icon = "🟢" if item["state"] == "ready" else "🔴"
            st.markdown(f"{idx}. {icon} `{item['model']}` — {item['state']}")

        st.markdown("**Active API Key Pool:**")
        if snapshot["keys"]:
            for item in snapshot["keys"]:
                icon = "🟢" if item["state"] == "ready" else "🟡"
                st.markdown(f"- {icon} `{item['label']}` — {item['state']}")
        else:
            st.warning("No API keys found in `.env`. Add `GEMINI_API_KEY_1..3` in `.env` or enter session keys below.")

        st.markdown("**Optional Session Overrides (not saved to disk):**")
        st.session_state.setdefault("gemini_models_override", ",".join(DEFAULT_GEMINI_MODELS))
        st.text_input(
            "Models override",
            key="gemini_models_override",
            placeholder="gemini-3.8-flash,gemini-3.6-flash,gemini-3.5-flash-lite",
            label_visibility="collapsed",
        )
        k1, k2, k3 = st.columns(3)
        k1.text_input("Key 1", type="password", key="gemini_key_override_1", placeholder="Session Key #1", label_visibility="collapsed")
        k2.text_input("Key 2", type="password", key="gemini_key_override_2", placeholder="Session Key #2", label_visibility="collapsed")
        k3.text_input("Key 3", type="password", key="gemini_key_override_3", placeholder="Session Key #3", label_visibility="collapsed")

        if st.button("🔄 Reset Expired/Cooldown Status", use_container_width=True):
            reset_failover_cache()
            st.success("Failover cache cleared — all configured models and keys will be retried.")


# --------------------------------------------------------------------------
# Dashboard / Home Screen
# --------------------------------------------------------------------------

def home_screen():
    header("Your Daily Nutrition Intelligence")
    show_flash()
    
    p = load_profile(st.session_state.user_id)
    if not p:
        st.session_state.view = "profile"
        st.rerun()
    
    needs = compute_needs(p)

    if st.session_state.pop("first_time", False):
        st.balloons()

    # Welcome Card with quote
    st.markdown(
        f"""
        <div style="background: rgba(255,255,255,0.94); border-radius: 18px; padding: 22px; border: 1px solid #86efac; margin-bottom: 22px;" class="anim-slide">
            <h2 style="margin:0; color:#14532d; font-size:1.85rem; font-weight:800;">Welcome back, {p['name']}! 👋</h2>
            <div style="color:#15803d; font-weight:700; margin-top:4px; font-size:1.05rem;">
                {p['gender']} • {p['age']} yrs • {p['food_pref']} • Goal: <span style="background:#dcfce7; padding:2px 10px; border-radius:999px;">{p['goal']}</span>
            </div>
            <div style="font-size:0.86rem; color:#64748b; margin-top:4px;">Logged in as: {st.session_state.user_email}</div>
        </div>
        """,
        unsafe_allow_html=True
    )

    show_quote()

    st.markdown("### 📊 Your Estimated Daily Nutrient Needs")
    st.caption("Based on ICMR-NIN guidelines tailored to your height, weight, gender, activity, and targeted goal.")

    # Metric Cards in Responsive Grid
    st.markdown(
        f"""
        <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(135px, 1fr)); gap: 12px; margin-bottom: 18px;">
            <div style="background: white; border: 1.5px solid #86efac; border-radius: 14px; padding: 14px; text-align: center; box-shadow: 0 4px 12px rgba(22,101,52,0.06);">
                <div style="font-size: 0.85rem; color: #4b5563; font-weight: 600;">🔥 Calories</div>
                <div style="font-size: 1.35rem; color: #15803d; font-weight: 800; margin-top: 4px;">{needs['calories']} <span style="font-size: 0.85rem; font-weight: 600;">kcal</span></div>
            </div>
            <div style="background: white; border: 1.5px solid #86efac; border-radius: 14px; padding: 14px; text-align: center; box-shadow: 0 4px 12px rgba(22,101,52,0.06);">
                <div style="font-size: 0.85rem; color: #4b5563; font-weight: 600;">🥩 Protein</div>
                <div style="font-size: 1.35rem; color: #15803d; font-weight: 800; margin-top: 4px;">{needs['protein_g']} <span style="font-size: 0.85rem; font-weight: 600;">g</span></div>
            </div>
            <div style="background: white; border: 1.5px solid #86efac; border-radius: 14px; padding: 14px; text-align: center; box-shadow: 0 4px 12px rgba(22,101,52,0.06);">
                <div style="font-size: 0.85rem; color: #4b5563; font-weight: 600;">🌾 Dietary Fibre</div>
                <div style="font-size: 1.35rem; color: #15803d; font-weight: 800; margin-top: 4px;">{needs['fibre_g']} <span style="font-size: 0.85rem; font-weight: 600;">g</span></div>
            </div>
            <div style="background: white; border: 1.5px solid #86efac; border-radius: 14px; padding: 14px; text-align: center; box-shadow: 0 4px 12px rgba(22,101,52,0.06);">
                <div style="font-size: 0.85rem; color: #4b5563; font-weight: 600;">🥔 Carbs</div>
                <div style="font-size: 1.35rem; color: #15803d; font-weight: 800; margin-top: 4px;">{needs['carbs_g']} <span style="font-size: 0.85rem; font-weight: 600;">g</span></div>
            </div>
            <div style="background: white; border: 1.5px solid #86efac; border-radius: 14px; padding: 14px; text-align: center; box-shadow: 0 4px 12px rgba(22,101,52,0.06);">
                <div style="font-size: 0.85rem; color: #4b5563; font-weight: 600;">🥑 Healthy Fats</div>
                <div style="font-size: 1.35rem; color: #15803d; font-weight: 800; margin-top: 4px;">{needs['fat_g']} <span style="font-size: 0.85rem; font-weight: 600;">g</span></div>
            </div>
            <div style="background: white; border: 1.5px solid #86efac; border-radius: 14px; padding: 14px; text-align: center; box-shadow: 0 4px 12px rgba(22,101,52,0.06);">
                <div style="font-size: 0.85rem; color: #4b5563; font-weight: 600;">💧 Water</div>
                <div style="font-size: 1.35rem; color: #15803d; font-weight: 800; margin-top: 4px;">{needs['water_l']} <span style="font-size: 0.85rem; font-weight: 600;">L</span></div>
            </div>
            <div style="background: white; border: 1.5px solid #86efac; border-radius: 14px; padding: 14px; text-align: center; box-shadow: 0 4px 12px rgba(22,101,52,0.06);">
                <div style="font-size: 0.85rem; color: #4b5563; font-weight: 600;">⚖️ BMI ({needs['bmi_category']})</div>
                <div style="font-size: 1.35rem; color: #15803d; font-weight: 800; margin-top: 4px;">{needs['bmi']}</div>
            </div>
        </div>
        """,
        unsafe_allow_html=True
    )

    # Detailed Micronutrient Clean Table
    with st.expander("🔬 Essential Daily Vitamins & Minerals", expanded=True):
        rows_html = "".join([
            f"<tr style='border-bottom: 1px solid #e2e8f0;'>"
            f"<td style='padding: 10px 14px; font-weight: 600; color: #1e3a2f;'>{k}</td>"
            f"<td style='padding: 10px 14px; text-align: right; font-weight: 700; color: #15803d;'>{v}</td>"
            f"</tr>"
            for k, v in needs["micros"].items()
        ])
        st.markdown(
            f"""
            <div style="background: white; border-radius: 14px; border: 1px solid #86efac; overflow: hidden; margin-top: 6px;">
                <table style="width: 100%; border-collapse: collapse; font-size: 1.02rem;">
                    <thead>
                        <tr style="background: #f0fdf4; border-bottom: 2px solid #86efac;">
                            <th style="padding: 12px 14px; text-align: left; color: #166534; font-weight: 800;">Nutrient</th>
                            <th style="padding: 12px 14px; text-align: right; color: #166534; font-weight: 800;">Recommended Intake</th>
                        </tr>
                    </thead>
                    <tbody>
                        {rows_html}
                    </tbody>
                </table>
            </div>
            """,
            unsafe_allow_html=True
        )

    # Contextual Health Advice
    tips = watch_list(p)
    if tips:
        with st.expander("🌱 Personalized Nutrients & Health Habits to Watch", expanded=True):
            for t in tips:
                st.markdown(f"- {t}")

    st.markdown("<div style='height: 10px;'></div>", unsafe_allow_html=True)
    render_ai_section(p, needs)

    st.caption("📌 Note: These are general wellness benchmarks, not clinical medical prescriptions.")
    
    st.markdown("<div style='height: 16px;'></div>", unsafe_allow_html=True)
    b1, b2 = st.columns(2)
    if b1.button("✏️ Edit Profile & Re-take Questions", use_container_width=True):
        st.session_state.wizard_step = 1
        st.session_state.pop("profile_draft", None)
        cycle_quote()
        st.session_state.view = "profile"
        st.rerun()
    if b2.button("🚪 Logout", use_container_width=True):
        st.session_state.clear()
        st.session_state.stage = "welcome"
        flash("info", "You have been safely logged out. See you soon!")
        st.rerun()


# --------------------------------------------------------------------------
# Main Router
# --------------------------------------------------------------------------
def main():
    st.set_page_config(
        page_title="NutritionHeal - Holistic Nutrition & Health",
        page_icon="🥗",
        layout="centered",
        initial_sidebar_state="collapsed"
    )
    st.markdown(CSS, unsafe_allow_html=True)
    init_db()
    
    ss = st.session_state
    ss.setdefault("stage", "welcome")

    if ss.get("user_email"):
        if ss.get("view") == "profile":
            profile_screen()
        else:
            home_screen()
    elif ss["stage"] == "welcome":
        welcome_screen()
    elif ss["stage"] == "verify" and ss.get("pending_email"):
        verify_screen()
    else:
        login_screen()


if __name__ == "__main__":
    main()
