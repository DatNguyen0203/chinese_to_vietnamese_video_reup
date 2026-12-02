"""Encrypt platform OAuth tokens at rest (Fernet). Same pattern as mrai."""
from __future__ import annotations

from cryptography.fernet import Fernet

from . import config


def _fernet() -> Fernet:
    if not config.TOKEN_KEY:
        raise RuntimeError("REUP_TOKEN_KEY is not set (required to store platform tokens)")
    return Fernet(config.TOKEN_KEY.encode())


def encrypt(value: str | None) -> str | None:
    return _fernet().encrypt(value.encode()).decode() if value else None


def decrypt(value: str | None) -> str | None:
    return _fernet().decrypt(value.encode()).decode() if value else None
