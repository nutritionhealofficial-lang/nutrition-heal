import os
from dotenv import load_dotenv

load_dotenv()


def _int(name, default):
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


def _bool(name, default=False):
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes")


APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
IS_PROD = APP_ENV == "production"
PORT = _int("PORT", 5000)

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./nutritionheal.db")
JWT_SECRET = os.getenv("JWT_SECRET", "")

_default_origins = [
    "http://localhost:3000",
    "http://localhost:5173",
    "http://localhost:5500",
    "http://127.0.0.1:5500",
    "http://localhost:8000",
]
CLIENT_URLS = [u.strip() for u in os.getenv("CLIENT_URL", "").split(",") if u.strip()] or _default_origins

OTP_EXPIRY_MINUTES = _int("OTP_EXPIRY_MINUTES", 5)
OTP_RESEND_COOLDOWN_SECONDS = _int("OTP_RESEND_COOLDOWN_SECONDS", 60)
OTP_MAX_ATTEMPTS = _int("OTP_MAX_ATTEMPTS", 5)

SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com").strip()
SMTP_PORT = _int("SMTP_PORT", 587)
SMTP_USER = os.getenv("SMTP_USER", "").strip()
SMTP_PASS = os.getenv("SMTP_PASS", "").replace(" ", "").strip()  # Gmail shows app passwords with spaces
EMAIL_FROM = os.getenv("EMAIL_FROM", "").strip() or SMTP_USER
DEV_PRINT_OTP = _bool("DEV_PRINT_OTP", False)
