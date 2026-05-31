"""
Single-user auth: bcrypt password stored in .env, JWT in httpOnly cookie.
Uses the bcrypt library directly (passlib not required).
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import bcrypt
from fastapi import Cookie, HTTPException
from jose import JWTError, jwt

_SECRET       = os.environ.get("AUTH_SECRET", "change-me")
_ALGORITHM    = "HS256"
_EXPIRE_HOURS = int(os.environ.get("AUTH_TOKEN_HOURS", "24"))

AUTH_USERNAME      = os.environ.get("AUTH_USERNAME", "")
AUTH_PASSWORD_HASH = os.environ.get("AUTH_PASSWORD_HASH", "")


def verify_password(plain: str) -> bool:
    if not AUTH_PASSWORD_HASH:
        return False
    try:
        return bcrypt.checkpw(plain.encode(), AUTH_PASSWORD_HASH.encode())
    except Exception:
        return False


def create_token(username: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(hours=_EXPIRE_HOURS)
    return jwt.encode({"sub": username, "exp": expire}, _SECRET, algorithm=_ALGORITHM)


def decode_token(token: str) -> str | None:
    try:
        payload = jwt.decode(token, _SECRET, algorithms=[_ALGORITHM])
        return payload.get("sub")
    except JWTError:
        return None


def require_auth(session_token: str | None = Cookie(default=None)) -> str:
    if not session_token:
        raise HTTPException(status_code=401, detail="Not authenticated")
    user = decode_token(session_token)
    if not user:
        raise HTTPException(status_code=401, detail="Session expired — please log in again")
    return user
