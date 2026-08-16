"""Wallet auth: nonce -> EIP-191 signature -> JWT."""
from __future__ import annotations

import time

from eth_account import Account
from eth_account.messages import encode_defunct
from eth_utils import to_checksum_address
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .. import db
from ..security import make_jwt, new_nonce

router = APIRouter(prefix="/v1/auth", tags=["auth"])

NONCE_TTL_S = 300
MESSAGE_TEMPLATE = "{prefix} — sign in\n\naddress: {address}\nnonce: {nonce}\nchain: evm\nexpires: {expires}"


class NonceReq(BaseModel):
    address: str


class NonceResp(BaseModel):
    message: str
    nonce: str
    expires_at: int


class LoginReq(BaseModel):
    address: str
    signature: str


class LoginResp(BaseModel):
    token: str


@router.post("/nonce", response_model=NonceResp)
async def request_nonce(req: NonceReq) -> NonceResp:
    try:
        address = to_checksum_address(req.address)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"invalid address: {exc}") from exc

    nonce = new_nonce()
    expires = int(time.time()) + NONCE_TTL_S
    message = MESSAGE_TEMPLATE.format(
        prefix="Lighter Ops",
        address=address,
        nonce=nonce,
        expires=expires,
    )
    await db.save_nonce(address, nonce, expires)
    return NonceResp(message=message, nonce=nonce, expires_at=expires)


@router.post("/login", response_model=LoginResp)
async def login(req: LoginReq) -> LoginResp:
    try:
        address = to_checksum_address(req.address)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=f"invalid address: {exc}") from exc

    # Recover the nonce we issued for this address and verify the signature.
    import aiosqlite

    from ..config import get_settings

    s = get_settings()
    async with aiosqlite.connect(s.db_path) as c:
        c.row_factory = aiosqlite.Row
        cur = await c.execute("SELECT nonce, expires_at FROM nonces WHERE address=?", (address.lower(),))
        row = await cur.fetchone()
    if not row or row["expires_at"] < int(time.time()):
        raise HTTPException(status_code=401, detail="no active nonce — request a new one")

    message = MESSAGE_TEMPLATE.format(
        prefix="Lighter Ops",
        address=address,
        nonce=row["nonce"],
        expires=row["expires_at"],
    )
    try:
        recovered = Account.recover_message(encode_defunct(text=message), signature=req.signature)
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=401, detail="invalid signature")

    if recovered.lower() != address.lower():
        raise HTTPException(status_code=401, detail="signature does not match address")

    await db.consume_nonce(address, row["nonce"])
    return LoginResp(token=make_jwt(address))
