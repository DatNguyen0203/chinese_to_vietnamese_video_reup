"""Telegram alerts + kill-switch helpers."""
from __future__ import annotations

import logging

import httpx

from . import config

log = logging.getLogger(__name__)


def notify(text: str) -> None:
    if not (config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID):
        log.info("ALERT (telegram not configured): %s", text)
        return
    try:
        httpx.post(
            f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage",
            json={"chat_id": config.TELEGRAM_CHAT_ID, "text": text[:4000],
                  "disable_web_page_preview": True},
            timeout=15,
        )
    except Exception as exc:  # noqa: BLE001 - alerts must never crash the pipeline
        log.warning("telegram alert failed: %s", exc)


def alert_quarantine(video_id: int, reasons: list[str]) -> None:
    notify(f"⚠️ Video #{video_id} quarantined: {', '.join(reasons)}")


def kill_switch_active(db) -> bool:
    from .models import KillSwitch

    row = db.get(KillSwitch, 1)
    return bool(row and row.active)
