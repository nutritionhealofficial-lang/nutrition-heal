import math
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy.orm import Session

import config
from database import utcnow
from email_service import EmailError, send_otp_email
from models import Otp, TokenBlacklist
from security import check_otp, generate_otp, hash_otp


def cleanup_expired(db: Session) -> None:
    """Delete expired OTPs and expired blacklisted tokens."""
    now = utcnow()
    db.query(Otp).filter(Otp.expires_at < now).delete()
    db.query(TokenBlacklist).filter(TokenBlacklist.expires_at < now).delete()
    db.commit()


def issue_otp(db: Session, email: str, purpose: str) -> None:
    """Create a new OTP and email it. Enforces a resend cooldown."""
    now = utcnow()
    record = db.query(Otp).filter(Otp.email == email, Otp.purpose == purpose).first()

    if record is not None:
        elapsed = (now - record.last_sent_at).total_seconds()
        if elapsed < config.OTP_RESEND_COOLDOWN_SECONDS:
            wait = math.ceil(config.OTP_RESEND_COOLDOWN_SECONDS - elapsed)
            raise HTTPException(status_code=429, detail=f"Please wait {wait} seconds before requesting another OTP.")

    otp = generate_otp()
    if record is None:
        record = Otp(email=email, purpose=purpose)
        db.add(record)
    record.otp_hash = hash_otp(otp)
    record.attempts = 0
    record.last_sent_at = now
    record.expires_at = now + timedelta(minutes=config.OTP_EXPIRY_MINUTES)
    db.commit()

    try:
        send_otp_email(email, otp, purpose)
    except EmailError as e:
        # email failed: remove the OTP so the user can retry immediately
        db.delete(record)
        db.commit()
        raise HTTPException(status_code=500, detail=str(e))


def verify_otp(db: Session, email: str, purpose: str, otp: str) -> None:
    """Check the OTP. Deletes it when correct. Raises HTTPException otherwise."""
    record = db.query(Otp).filter(Otp.email == email, Otp.purpose == purpose).first()
    if record is None or record.expires_at < utcnow():
        raise HTTPException(status_code=400, detail="OTP expired or not found. Please request a new OTP.")

    if record.attempts >= config.OTP_MAX_ATTEMPTS:
        db.delete(record)
        db.commit()
        raise HTTPException(status_code=429, detail="Too many wrong attempts. Please request a new OTP.")

    if not check_otp(str(otp or "").strip(), record.otp_hash):
        record.attempts += 1
        db.commit()
        raise HTTPException(status_code=400, detail="Invalid OTP. Please check and try again.")

    db.delete(record)
    db.commit()
