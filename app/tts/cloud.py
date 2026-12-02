"""Cloud TTS placeholder for the scale stage (ElevenLabs / Azure / Google).

Keep this a thin adapter so switching providers is a config change, not a rewrite.
Implement synthesize() against the chosen vendor and reuse the same WAV contract.
"""
from __future__ import annotations

from .base import TTSProvider


class CloudTTS(TTSProvider):
    def synthesize(self, text: str, voice: str, speed: float = 1.0) -> bytes:  # pragma: no cover
        raise NotImplementedError(
            "Cloud TTS not wired yet. Implement ElevenLabs/Azure here and set "
            "voice preset provider to 'cloud' when moving off the MacBook."
        )
