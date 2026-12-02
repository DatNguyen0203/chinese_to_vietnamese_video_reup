"""Voice preset loading and DB sync."""
from __future__ import annotations

import yaml

from . import config


def load_presets() -> dict[str, dict]:
    if not config.VOICE_PRESETS_FILE.is_file():
        return {}
    data = yaml.safe_load(config.VOICE_PRESETS_FILE.read_text(encoding="utf-8")) or {}
    return {name: dict(cfg) for name, cfg in (data.get("presets") or {}).items()}


def sync_presets(db) -> int:
    """Upsert voice presets from voices.yaml into the DB. Returns count."""
    from .models import VoicePreset

    count = 0
    for name, cfg in load_presets().items():
        row = db.query(VoicePreset).filter_by(name=name).one_or_none()
        if row is None:
            row = VoicePreset(name=name)
            db.add(row)
        row.provider = cfg.get("provider", "vieneu")
        row.voice = str(cfg.get("voice", ""))
        row.speed = float(cfg.get("speed", 1.0))
        row.pitch = float(cfg.get("pitch", 0.0))
        count += 1
    db.commit()
    return count
