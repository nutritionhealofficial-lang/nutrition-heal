"""SQLite helpers. Swap this module for PostgreSQL later without touching routes."""
import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT,
    is_guest INTEGER DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS otps(
    email TEXT PRIMARY KEY, code_hash TEXT, expires_at REAL, sent_at REAL, attempts INTEGER DEFAULT 0);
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
"""

_PROFILE_MIGRATIONS = (
    ("age", "INTEGER"),
    ("gender", "TEXT"),
    ("height", "REAL"),
    ("weight", "REAL"),
    ("target_weight", "REAL"),
    ("targets_json", "TEXT"),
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
    existing = {r["name"] for r in conn.execute("PRAGMA table_info(profiles)").fetchall()}
    for col, typ in _PROFILE_MIGRATIONS:
        if col not in existing:
            conn.execute(f"ALTER TABLE profiles ADD COLUMN {col} {typ}")
    conn.commit()
    conn.close()
