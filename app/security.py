"""Cryptography helpers: Fernet for API keys, JWT for dashboard auth."""
from __future__ import annotations

import time
import uuid

import jwt
from cryptography.fernet import Fernet, InvalidToken

from .config import get_settings


def encrypt_key(plain: str) -> bytes:
    return Fernet(get_settings().fernet_key()).encrypt(plain.encode("utf-8"))


def decrypt_key(blob: bytes) -> str:
    try:
        return Fernet(get_settings().fernet_key()).decrypt(bytes(blob)).decode("utf-8")
    except InvalidToken as exc:  # pragma: no cover - defensive
        raise ValueError("stored key cannot be decrypted (wrong SECRET_KEY?)") from exc


def make_jwt(address: str) -> str:
    s = get_settings()
    return jwt.encode(
        {"sub": address.lower(), "iat": int(time.time()), "exp": int(time.time()) + s.jwt_expire_hours * 3600},
        s.jwt_secret(),
        algorithm="HS256",
    )


def decode_jwt(token: str) -> str:
    s = get_settings()
    payload = jwt.decode(token, s.jwt_secret(), algorithms=["HS256"])
    return payload["sub"]


def new_nonce() -> str:
    return f"{uuid.uuid4().hex}{time.time_ns()}"
