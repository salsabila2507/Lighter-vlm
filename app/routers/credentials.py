"""Lighter API credential management (encrypted at rest)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .. import db
from ..config import get_settings
from ..deps import require_user
from ..security import decrypt_key, encrypt_key
from bot.lighter_conn import validate_credential

router = APIRouter(prefix="/v1/lighter", tags=["lighter"])


class CredentialReq(BaseModel):
    account_index: int
    api_key_index: int = Field(ge=4, le=254, description="API key slot (4..254)")
    api_private_key: str


class CredentialResp(BaseModel):
    account_index: int
    api_key_index: int
    source: str = "api_key"
    has_credential: bool = True
    validated: bool = True


@router.post("/credentials", response_model=CredentialResp)
async def save_credential(req: CredentialReq, user: str = Depends(require_user)):
    key = req.api_private_key.strip()
    if key.startswith("0x") or key.startswith("0X"):
        key = key[2:]
    if len(key) < 40:
        raise HTTPException(status_code=400, detail="API private key looks too short")

    err = await validate_credential(req.account_index, req.api_key_index, key)
    if err:
        raise HTTPException(status_code=400, detail=f"Lighter rejected the key: {err}")

    await db.upsert_credential(user, req.account_index, req.api_key_index, encrypt_key(key))
    return CredentialResp(account_index=req.account_index, api_key_index=req.api_key_index)


@router.post("/accounts/resolve")
async def resolve_accounts(user: str = Depends(require_user)):
    creds = await db.list_credentials(user)
    return [
        {
            "account_index": c["account_index"],
            "api_key_index": c["api_key_index"],
            "source": "api_key",
            "has_credential": True,
        }
        for c in creds
    ]


@router.get("/credentials/status")
async def credentials_status(user: str = Depends(require_user)):
    creds = await db.list_credentials(user)
    return {
        "has_credential": bool(creds),
        "accounts": [
            {
                "account_index": c["account_index"],
                "api_key_index": c["api_key_index"],
                "masked_key": mask_key(decrypt_key(c["key_encrypted"])),
            }
            for c in creds
        ],
    }


def mask_key(key: str) -> str:
    if len(key) <= 8:
        return "*" * len(key)
    return f"{key[:4]}…{key[-4:]}"


@router.get("/integrator/status")
async def integrator_status(user: str = Depends(require_user)):
    s = get_settings()
    return {
        "collector_account_index": s.integrator_account_index or None,
        "maker_fee_ticks": s.integrator_maker_fee_ticks,
        "taker_fee_ticks": s.integrator_taker_fee_ticks,
        "enabled": bool(s.integrator_account_index),
    }
