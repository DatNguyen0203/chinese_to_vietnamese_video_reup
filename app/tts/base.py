"""TTS provider interface. Any provider must return WAV bytes for a line of text."""
from __future__ import annotations

from abc import ABC, abstractmethod


class TTSProvider(ABC):
    @abstractmethod
    def synthesize(self, text: str, voice: str, speed: float = 1.0) -> bytes:
        """Return WAV bytes."""


def get_provider(name: str) -> TTSProvider:
    if name == "vieneu":
        from .vieneu import VieNeuTTS

        return VieNeuTTS()
    if name == "cloud":
        from .cloud import CloudTTS

        return CloudTTS()
    raise ValueError(f"Unknown TTS provider {name!r}")
