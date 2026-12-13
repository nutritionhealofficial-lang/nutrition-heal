import re
from datetime import datetime, timezone

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

import config
from database import get_db, utcnow
from deps import get_current_user, get_token, rate_limit
from models import TokenBlacklist, User
from otp_service import issue_otp, verify_otp
from schemas import ForgotPasswordIn, LoginIn, ResetPasswordIn, SendOtpIn, SignupIn
from security import create_token, decode_token, hash_password, hash_token, verify_password

router = APIRouter(prefix="/api/auth", tags=["Authentication"])

auth_limit = Depends(rate_limit("auth", 20, 15 * 60))
otp_limit = Depends(rate_limit("otp", 10, 15 * 60))

EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")


# ---------- helpers ----------
def norm_email(email: str) -> str:
    return (email or "").strip().lower()


def check_email(email: str) -> None:
    if not EMAIL_RE.match(email) or len(email) > 255:
        raise HTTPException(status_code=400, detail="Please enter a valid email address.")


def check_password(password: str) -> None:
    ok = 8 <= len(password) <= 64 and re.search(r"[A-Za-z]", password) and re.search(r"\d", password)
    if not ok:
        raise HTTPException(
            status_code=400,
            detail="Password must be 8 to 64 characters and contain a letter and a number.",
        )


def _cookie_samesite() -> str:
    return "none" if config.IS_PROD else "lax"


def send_token(response: Response, user: User, remember: bool, status_code: int, message: str) -> dict:
    days = 30 if remember else 1
    token = create_token(user.id, days)

    cookie = dict(key="token", value=token, httponly=True, secure=config.IS_PROD, samesite=_cookie_samesite())
    if remember:
        cookie["max_age"] = days * 24 * 60 * 60  # otherwise it is a session cookie
    response.set_cookie(**cookie)

    response.status_code = status_code
    return {
        "success": True,
        "message": message,
        "token": token,
        "user": {"id": user.id, "email": user.email, "profileCompleted": user.profile_completed},
    }


# ---------- routes ----------
@router.post("/send-otp", dependencies=[otp_limit])
def send_signup_otp(body: SendOtpIn, db: Session = Depends(get_db)):
    """'Send OTP' button on the Sign Up screen. Emails a 6 digit OTP to the entered email."""
    email = norm_email(body.email)
    check_email(email)

    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=409, detail="An account with this email already exists. Please login.")

    issue_otp(db, email, "signup")
    return {
        "success": True,
        "message": f"OTP sent to {email}. It is valid for {config.OTP_EXPIRY_MINUTES} minutes.",
    }


@router.post("/signup", dependencies=[auth_limit])
def signup(body: SignupIn, response: Response, db: Session = Depends(get_db)):
    email = norm_email(body.email)
    check_email(email)
    if not body.otp.strip():
        raise HTTPException(status_code=400, detail="Please enter the OTP sent to your email.")
    check_password(body.password)
    if body.password != body.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")

    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=409, detail="An account with this email already exists. Please login.")

    verify_otp(db, email, "signup", body.otp)

    user = User(email=email, password_hash=hash_password(body.password), is_verified=True)
    db.add(user)
    db.commit()
    db.refresh(user)

    return send_token(response, user, body.remember_me, 201, "Account created successfully.")


@router.post("/login", dependencies=[auth_limit])
def login(body: LoginIn, response: Response, db: Session = Depends(get_db)):
    email = norm_email(body.email)
    if not EMAIL_RE.match(email) or not body.password:
        raise HTTPException(status_code=400, detail="Please enter your email and password.")

    user = db.query(User).filter(User.email == email).first()
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Incorrect email or password.")

    user.last_login_at = utcnow()
    db.commit()

    return send_token(response, user, body.remember_me, 200, "Login successful.")


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    token = get_token(request)
    if token:
        try:
            payload = decode_token(token, verify_exp=False)
        except jwt.PyJWTError:
            payload = None
        if payload and payload.get("exp"):
            th = hash_token(token)
            if not db.query(TokenBlacklist).filter(TokenBlacklist.token_hash == th).first():
                expires = datetime.fromtimestamp(payload["exp"], timezone.utc).replace(tzinfo=None)
                db.add(TokenBlacklist(token_hash=th, expires_at=expires))
                db.commit()

    response.delete_cookie("token", httponly=True, secure=config.IS_PROD, samesite=_cookie_samesite())
    return {"success": True, "message": "Logged out successfully."}


@router.post("/forgot-password", dependencies=[otp_limit])
def forgot_password(body: ForgotPasswordIn, db: Session = Depends(get_db)):
    email = norm_email(body.email)
    check_email(email)

    if db.query(User).filter(User.email == email).first():
        issue_otp(db, email, "reset")

    # Same reply whether the email exists or not (so nobody can check who has an account)
    return {"success": True, "message": "If this email is registered, an OTP has been sent to it."}


@router.post("/reset-password", dependencies=[auth_limit])
def reset_password(body: ResetPasswordIn, db: Session = Depends(get_db)):
    email = norm_email(body.email)
    check_email(email)
    if not body.otp.strip():
        raise HTTPException(status_code=400, detail="Please enter the OTP sent to your email.")
    check_password(body.new_password)
    if body.new_password != body.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")

    user = db.query(User).filter(User.email == email).first()
    if user is None:
        raise HTTPException(status_code=400, detail="Invalid OTP or email.")

    verify_otp(db, email, "reset", body.otp)

    user.password_hash = hash_password(body.new_password)
    db.commit()
    return {"success": True, "message": "Password reset successful. Please login with your new password."}


@router.get("/me")
def me(user: User = Depends(get_current_user)):
    """Frontend can call this on page load to check if the user is logged in."""
    return {
        "success": True,
        "user": {
            "id": user.id,
            "email": user.email,
            "profileCompleted": user.profile_completed,
            "createdAt": user.created_at.isoformat(),
        },
    }
