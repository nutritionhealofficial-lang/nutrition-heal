import time
from collections import defaultdict, deque

import jwt
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from database import get_db
from models import TokenBlacklist, User
from security import decode_token, hash_token


def get_token(request: Request):
    """Token can come from 'Authorization: Bearer <token>' header or from the httpOnly cookie."""
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.cookies.get("token")


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User:
    """Use as Depends(get_current_user) on any route that needs a logged-in user."""
    token = get_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="Not logged in. Please login first.")

    if db.query(TokenBlacklist).filter(TokenBlacklist.token_hash == hash_token(token)).first():
        raise HTTPException(status_code=401, detail="Session ended. Please login again.")

    try:
        payload = decode_token(token)
        user_id = int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        raise HTTPException(status_code=401, detail="Invalid or expired session. Please login again.")

    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="User no longer exists.")
    return user


# ---------- simple in-memory rate limiter (per IP) ----------
_hits = defaultdict(deque)


def rate_limit(name: str, max_calls: int, window_seconds: int):
    def dependency(request: Request):
        ip = request.client.host if request.client else "unknown"
        key = (name, ip)
        now = time.time()
        q = _hits[key]
        while q and now - q[0] > window_seconds:
            q.popleft()
        if len(q) >= max_calls:
            raise HTTPException(status_code=429, detail="Too many attempts. Please try again after some time.")
        q.append(now)

    return dependency
