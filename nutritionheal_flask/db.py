"""Database layer supporting both durable PostgreSQL (via DATABASE_URL) and local SQLite.

- Production (Render): set DATABASE_URL to a free persistent PostgreSQL connection string (e.g. Neon).
- Local development / pytest: uses SQLite at DATABASE_PATH.
- All schema migrations are strictly non-destructive (CREATE TABLE IF NOT EXISTS / ADD COLUMN IF NOT EXISTS).
"""
import os
import re
import sqlite3

SCHEMA_SQLITE = """
CREATE TABLE IF NOT EXISTS users(
    id INTEGER PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT,
    is_guest INTEGER DEFAULT 0, email_verified INTEGER DEFAULT 0, session_version INTEGER DEFAULT 1,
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
CREATE TABLE IF NOT EXISTS vision_quota_events(
    id INTEGER PRIMARY KEY,
    scope TEXT NOT NULL,
    key TEXT NOT NULL,
    ts REAL NOT NULL,
    tokens INTEGER NOT NULL DEFAULT 0,
    neurons INTEGER NOT NULL DEFAULT 0,
    request_id TEXT);
CREATE INDEX IF NOT EXISTS idx_vqe_scope_key_ts ON vision_quota_events(scope, key, ts);
CREATE INDEX IF NOT EXISTS idx_vqe_req ON vision_quota_events(request_id);
CREATE TABLE IF NOT EXISTS vision_quota_cooldowns(
    scope TEXT NOT NULL,
    key TEXT NOT NULL,
    until_ts REAL NOT NULL,
    reason TEXT,
    PRIMARY KEY(scope, key));
CREATE TABLE IF NOT EXISTS vision_quota_headers(
    key TEXT PRIMARY KEY,
    ratio REAL NOT NULL,
    expires_ts REAL NOT NULL);
CREATE TABLE IF NOT EXISTS recipe_selections(
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    source_type TEXT NOT NULL DEFAULT 'custom',
    title TEXT NOT NULL,
    meal_time TEXT DEFAULT '',
    day TEXT DEFAULT '',
    items_json TEXT NOT NULL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS idx_recipe_sel_user ON recipe_selections(user_id, created_at);
"""

SCHEMA = SCHEMA_SQLITE

SCHEMA_PG = [
    """CREATE TABLE IF NOT EXISTS users(
        id SERIAL PRIMARY KEY, email TEXT UNIQUE, password_hash TEXT,
        is_guest INTEGER DEFAULT 0, email_verified INTEGER DEFAULT 0, session_version INTEGER DEFAULT 1,
        created_at TEXT DEFAULT to_char(CURRENT_TIMESTAMP AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS'))""",
    """CREATE TABLE IF NOT EXISTS otps(
        email TEXT PRIMARY KEY, code_hash TEXT, expires_at DOUBLE PRECISION,
        sent_at DOUBLE PRECISION, attempts INTEGER DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS auth_otps(
        email TEXT NOT NULL, purpose TEXT NOT NULL, code_hash TEXT,
        expires_at DOUBLE PRECISION NOT NULL, sent_at DOUBLE PRECISION NOT NULL,
        attempts INTEGER DEFAULT 0, verified_token_hash TEXT,
        verified_session_id TEXT, verified_expires_at DOUBLE PRECISION,
        PRIMARY KEY(email, purpose))""",
    """CREATE TABLE IF NOT EXISTS profiles(
        user_id INTEGER PRIMARY KEY, name TEXT, age INTEGER, gender TEXT,
        height DOUBLE PRECISION, weight DOUBLE PRECISION, target_weight DOUBLE PRECISION,
        goal TEXT, diet TEXT, activity TEXT, water TEXT, allergies TEXT, notes TEXT,
        onboarded INTEGER DEFAULT 0, lang TEXT DEFAULT 'en',
        targets_json TEXT, meal_routine TEXT, tz TEXT)""",
    """CREATE TABLE IF NOT EXISTS meals(
        id SERIAL PRIMARY KEY, user_id INTEGER, day TEXT, meal_time TEXT, name TEXT, items TEXT,
        kcal DOUBLE PRECISION, protein DOUBLE PRECISION, carbs DOUBLE PRECISION, fats DOUBLE PRECISION,
        fiber DOUBLE PRECISION, vitc DOUBLE PRECISION, calcium DOUBLE PRECISION, iron DOUBLE PRECISION,
        logged_at_utc TEXT, tz TEXT, submission_id TEXT, source TEXT, est_price DOUBLE PRECISION,
        sugar_g DOUBLE PRECISION, added_sugar_g DOUBLE PRECISION,
        sugar_known_count INTEGER, added_sugar_known_count INTEGER, sugar_item_count INTEGER,
        created_at TEXT DEFAULT to_char(CURRENT_TIMESTAMP AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS'))""",
    "CREATE INDEX IF NOT EXISTS idx_meals_user_day ON meals(user_id, day)",
    "CREATE TABLE IF NOT EXISTS favorites(user_id INTEGER, food_id TEXT, PRIMARY KEY(user_id, food_id))",
    """CREATE TABLE IF NOT EXISTS fasts(
        id SERIAL PRIMARY KEY, user_id INTEGER, plan TEXT,
        started_at DOUBLE PRECISION, ended_at DOUBLE PRECISION)""",
    """CREATE TABLE IF NOT EXISTS day_plans(
        user_id INTEGER NOT NULL, day TEXT NOT NULL, tz TEXT,
        targets_json TEXT NOT NULL, meal_targets_json TEXT NOT NULL, routine_json TEXT NOT NULL,
        water_l DOUBLE PRECISION, source TEXT DEFAULT 'live',
        created_at TEXT DEFAULT to_char(CURRENT_TIMESTAMP AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS'),
        updated_at TEXT,
        PRIMARY KEY(user_id, day))""",
    """CREATE TABLE IF NOT EXISTS guest_sessions(
        sid TEXT PRIMARY KEY, data_json TEXT NOT NULL,
        created_at DOUBLE PRECISION NOT NULL, expires_at DOUBLE PRECISION NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_guest_sessions_exp ON guest_sessions(expires_at)",
    """CREATE TABLE IF NOT EXISTS guest_transfers(
        user_id INTEGER NOT NULL, transfer_id TEXT NOT NULL,
        created_at TEXT DEFAULT to_char(CURRENT_TIMESTAMP AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS'),
        PRIMARY KEY(user_id, transfer_id))""",
    """CREATE TABLE IF NOT EXISTS vision_quota_events(
        id SERIAL PRIMARY KEY, scope TEXT NOT NULL, key TEXT NOT NULL,
        ts DOUBLE PRECISION NOT NULL, tokens INTEGER NOT NULL DEFAULT 0,
        neurons INTEGER NOT NULL DEFAULT 0, request_id TEXT)""",
    "CREATE INDEX IF NOT EXISTS idx_vqe_scope_key_ts ON vision_quota_events(scope, key, ts)",
    "CREATE INDEX IF NOT EXISTS idx_vqe_req ON vision_quota_events(request_id)",
    """CREATE TABLE IF NOT EXISTS vision_quota_cooldowns(
        scope TEXT NOT NULL, key TEXT NOT NULL,
        until_ts DOUBLE PRECISION NOT NULL, reason TEXT,
        PRIMARY KEY(scope, key))""",
    """CREATE TABLE IF NOT EXISTS vision_quota_headers(
        key TEXT PRIMARY KEY, ratio DOUBLE PRECISION NOT NULL,
        expires_ts DOUBLE PRECISION NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS recipe_selections(
        id SERIAL PRIMARY KEY, user_id INTEGER NOT NULL,
        source_type TEXT NOT NULL DEFAULT 'custom',
        title TEXT NOT NULL, meal_time TEXT DEFAULT '', day TEXT DEFAULT '',
        items_json TEXT NOT NULL,
        created_at TEXT DEFAULT to_char(CURRENT_TIMESTAMP AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS'))""",
    "CREATE INDEX IF NOT EXISTS idx_recipe_sel_user ON recipe_selections(user_id, created_at)",
]

_PROFILE_MIGRATIONS = (
    ("age", "INTEGER"),
    ("gender", "TEXT"),
    ("height", "REAL"),
    ("weight", "REAL"),
    ("target_weight", "REAL"),
    ("targets_json", "TEXT"),
    ("meal_routine", "TEXT"),
    ("tz", "TEXT"),
)

_MEAL_MIGRATIONS = (
    ("logged_at_utc", "TEXT"),
    ("tz", "TEXT"),
    ("submission_id", "TEXT"),
    ("source", "TEXT"),
    ("est_price", "REAL"),
    ("sugar_g", "REAL"),
    ("added_sugar_g", "REAL"),
    ("sugar_known_count", "INTEGER"),
    ("added_sugar_known_count", "INTEGER"),
    ("sugar_item_count", "INTEGER"),
)

_PG_PK_COLS = {
    "profiles": ("user_id",),
    "otps": ("email",),
    "auth_otps": ("email", "purpose"),
    "favorites": ("user_id", "food_id"),
    "day_plans": ("user_id", "day"),
    "guest_sessions": ("sid",),
    "guest_transfers": ("user_id", "transfer_id"),
    "vision_quota_cooldowns": ("scope", "key"),
    "vision_quota_headers": ("key",),
}

_PG_SERIAL_TABLES = {"users", "meals", "fasts", "vision_quota_events"}
_RE_INSERT_REPLACE = re.compile(
    r"^\s*(?:INSERT\s+OR\s+)?REPLACE\s+INTO\s+(\w+)\s*\(([^)]+)\)\s*VALUES\s*\((.+)\)\s*$",
    re.I | re.S,
)
_RE_INSERT_IGNORE = re.compile(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\s+", re.I)
_RE_INSERT_TABLE = re.compile(r"^\s*INSERT\s+INTO\s+(\w+)\b", re.I)


def is_unique_violation(exc: Exception) -> bool:
    """Backend-agnostic check for SQLite IntegrityError or PostgreSQL UniqueViolation (SQLSTATE 23505)."""
    if isinstance(exc, sqlite3.IntegrityError):
        return True
    if getattr(exc, "sqlstate", None) == "23505":
        return True
    ename = type(exc).__name__.lower()
    if "unique" in ename or "integrity" in ename:
        return True
    msg = str(exc).lower()
    return "duplicate key" in msg or "unique constraint" in msg


def is_postgres_url(target: str) -> bool:
    s = str(target or "").strip().lower()
    return s.startswith("postgres://") or s.startswith("postgresql://")


def backend_name(target: str) -> str:
    return "postgresql" if is_postgres_url(target) else "sqlite"


def is_persistent(target: str) -> bool:
    if is_postgres_url(target):
        return True
    p = str(target or "").replace("\\", "/").lower()
    if p.startswith("/tmp/") or "/tmp/" in p:
        return False
    return True


def _translate_sql_for_pg(sql: str):
    """Translate SQLite-dialect SQL used by app.py into standard PostgreSQL SQL."""
    s = sql.strip()
    returning_id = False

    m_rep = _RE_INSERT_REPLACE.match(s)
    if m_rep:
        tbl = m_rep.group(1).lower()
        cols = [c.strip() for c in m_rep.group(2).split(",")]
        vals = m_rep.group(3)
        pks = _PG_PK_COLS.get(tbl, (cols[0],))
        non_pks = [c for c in cols if c not in pks]
        if non_pks:
            upd = ", ".join(f"{c}=EXCLUDED.{c}" for c in non_pks)
            s = f"INSERT INTO {tbl}({', '.join(cols)}) VALUES({vals}) ON CONFLICT ({', '.join(pks)}) DO UPDATE SET {upd}"
        else:
            s = f"INSERT INTO {tbl}({', '.join(cols)}) VALUES({vals}) ON CONFLICT ({', '.join(pks)}) DO NOTHING"
    elif _RE_INSERT_IGNORE.match(s):
        s = _RE_INSERT_IGNORE.sub("INSERT INTO ", s, count=1) + " ON CONFLICT DO NOTHING"
    else:
        m_ins = _RE_INSERT_TABLE.match(s)
        if m_ins and m_ins.group(1).lower() in _PG_SERIAL_TABLES and "RETURNING" not in s.upper():
            s = s.rstrip(";") + " RETURNING id"
            returning_id = True

    s = s.replace("?", "%s")
    return s, returning_id


class _PgCursorWrapper:
    def __init__(self, cur, lastrowid=None):
        self._cur = cur
        self.lastrowid = lastrowid

    @property
    def rowcount(self):
        return self._cur.rowcount

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()


class PgConnectionWrapper:
    """Thin compatibility wrapper around psycopg3 connection matching sqlite3.Connection API."""

    def __init__(self, raw_conn):
        self._conn = raw_conn

    def execute(self, sql, args=()):
        pg_sql, returning_id = _translate_sql_for_pg(sql)
        cur = self._conn.cursor()
        cur.execute(pg_sql, tuple(args) if args else None)
        last_id = None
        if returning_id:
            row = cur.fetchone()
            if row is not None:
                last_id = row["id"] if isinstance(row, dict) else row[0]
        return _PgCursorWrapper(cur, lastrowid=last_id)

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is None:
            self._conn.commit()
        else:
            self._conn.rollback()
        return False


def connect(target):
    if is_postgres_url(target):
        import psycopg
        from psycopg.rows import dict_row

        url = str(target).strip()
        if url.startswith("postgres://"):
            url = "postgresql://" + url[len("postgres://"):]
        raw = psycopg.connect(url, row_factory=dict_row, connect_timeout=10)
        return PgConnectionWrapper(raw)

    conn = sqlite3.connect(target, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init(target):
    if is_postgres_url(target):
        conn = connect(target)
        try:
            for stmt in SCHEMA_PG:
                conn.execute(stmt)
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified INTEGER DEFAULT 0")
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS session_version INTEGER DEFAULT 1")
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_nocase "
                "ON users(LOWER(TRIM(email))) WHERE email IS NOT NULL AND TRIM(email) != ''"
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_meals_user_submission "
                "ON meals(user_id, submission_id) WHERE submission_id IS NOT NULL"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_meals_user_day_time ON meals(user_id, day, meal_time)")
            conn.commit()
        finally:
            conn.close()
        return

    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    conn = connect(target)
    try:
        conn.executescript(SCHEMA_SQLITE)
        existing_u = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "session_version" not in existing_u:
            conn.execute("ALTER TABLE users ADD COLUMN session_version INTEGER DEFAULT 1")
        if "email_verified" not in existing_u:
            conn.execute("ALTER TABLE users ADD COLUMN email_verified INTEGER DEFAULT 0")
        try:
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_nocase "
                "ON users(LOWER(TRIM(email))) WHERE email IS NOT NULL AND TRIM(email) != ''"
            )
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
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_meals_user_submission "
            "ON meals(user_id, submission_id) WHERE submission_id IS NOT NULL"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_meals_user_day_time ON meals(user_id, day, meal_time)")
        conn.commit()
    finally:
        conn.close()
