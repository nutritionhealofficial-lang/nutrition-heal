"""SQLite helpers. Swap this module for PostgreSQL later without touching routes."""
import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT,
    is_guest INTEGER DEFAULT 0, session_version INTEGER DEFAULT 1,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS otps(
    email TEXT PRIMARY KEY, code_hash TEXT, expires_at REAL, sent_at REAL, attempts INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS auth_otps(
    email TEXT NOT NULL,
    purpose TEXT NOT NULL,
    code_hash TEXT,
    expires_at REAL NOT NULL,
    sent_at REAL NOT NULL,
    attempts INTEGER DEFAULT 0,
    verified_token_hash TEXT,
    verified_session_id TEXT,
    verified_expires_at REAL,
    PRIMARY KEY(email, purpose));
CREATE TABLE IF NOT EXISTS profiles(
    user_id INTEGER PRIMARY KEY, name TEXT, age INTEGER, gender TEXT, height REAL, weight REAL,
    target_weight REAL, goal TEXT, diet TEXT, activity TEXT, water TEXT,
    allergies TEXT, notes TEXT, onboarded INTEGER DEFAULT 0, lang TEXT DEFAULT 'en');
CREATE TABLE IF NOT EXISTS meals(
    id INTEGER PRIMARY KEY, user_id INTEGER, day TEXT, meal_time TEXT, name TEXT, items TEXT,
    kcal REAL, protein REAL, carbs REAL, fats REAL, fiber REAL, vitc REAL, calcium REAL, iron REAL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_meals_user_day ON meals(user_id, day);
CREATE TABLE IF NOT EXISTS favorites(user_id INTEGER, food_id TEXT, PRIMARY KEY(user_id, food_id));
CREATE TABLE IF NOT EXISTS fasts(
    id INTEGER PRIMARY KEY, user_id INTEGER, plan TEXT, started_at REAL, ended_at REAL);
CREATE TABLE IF NOT EXISTS day_plans(
    user_id INTEGER NOT NULL, day TEXT NOT NULL, tz TEXT,
    targets_json TEXT NOT NULL, meal_targets_json TEXT NOT NULL, routine_json TEXT NOT NULL,
    water_l REAL, source TEXT DEFAULT 'live', created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT,
    PRIMARY KEY(user_id, day));
CREATE TABLE IF NOT EXISTS guest_sessions(
    sid TEXT PRIMARY KEY,
    data_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS idx_guest_sessions_exp ON guest_sessions(expires_at);
CREATE TABLE IF NOT EXISTS guest_transfers(
    user_id INTEGER NOT NULL,
    transfer_id TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(user_id, transfer_id));
"""

_PROFILE_MIGRATIONS = (
    ("age", "INTEGER"),
    ("gender", "TEXT"),
    ("height", "REAL"),
    ("weight", "REAL"),
    ("target_weight", "REAL"),
    ("targets_json", "TEXT"),
    ("meal_routine", "TEXT"),      # JSON list of stable meal ids (see meal_config.py)
    ("tz", "TEXT"),                # last known IANA timezone of the user
)

# Non-destructive additions to the meals table. Existing rows keep NULLs; `day` stays the local date.
_MEAL_MIGRATIONS = (
    ("logged_at_utc", "TEXT"),     # server-generated confirmation timestamp (UTC, ISO-8601)
    ("tz", "TEXT"),                # IANA timezone applied when the record was confirmed
    ("submission_id", "TEXT"),     # client idempotency key -> unique per user
    ("source", "TEXT"),            # scan | manual | gap | demo
    ("est_price", "REAL"),         # estimated total price for gap-filling confirmations
    ("sugar_g", "REAL"),           # nullable total sugar snapshot (g); NULL = unavailable
    ("added_sugar_g", "REAL"),     # nullable added sugar snapshot (g); NULL = unavailable
    ("sugar_known_count", "INTEGER"),
    ("added_sugar_known_count", "INTEGER"),
    ("sugar_item_count", "INTEGER"),
)


def connect(path):
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init(path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = connect(path)
    conn.executescript(SCHEMA)
    existing_u = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
    if "session_version" not in existing_u:
        conn.execute("ALTER TABLE users ADD COLUMN session_version INTEGER DEFAULT 1")
    try:
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_nocase "
                     "ON users(LOWER(TRIM(email))) WHERE email IS NOT NULL AND TRIM(email) != ''")
    except sqlite3.IntegrityError:
        pass
    existing = {r["name"] for r in conn.execute("PRAGMA table_info(profiles)").fetchall()}
    for col, typ in _PROFILE_MIGRATIONS:
        if col not in existing:
            conn.execute(f"ALTER TABLE profiles ADD COLUMN {col} {typ}")
    existing_m = {r["name"] for r in conn.execute("PRAGMA table_info(meals)").fetchall()}
    for col, typ in _MEAL_MIGRATIONS:
        if col not in existing_m:
            conn.execute(f"ALTER TABLE meals ADD COLUMN {col} {typ}")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_meals_user_submission "
                 "ON meals(user_id, submission_id) WHERE submission_id IS NOT NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_meals_user_day_time ON meals(user_id, day, meal_time)")
    conn.commit()
    conn.close()
