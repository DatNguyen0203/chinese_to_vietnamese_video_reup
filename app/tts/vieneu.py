"""VieNeu TTS client — the same OpenAI-compatible speech API used by mrai.

POST {REUP_VIENEU_URL}/v1/audio/speech
  {"model": ..., "input": text, "voice": voice, "response_format": "wav", "speed": 1.0}
"""
from __future__ import annotations

import time

import httpx

from .. import config
from .base import TTSProvider


class VieNeuTTS(TTSProvider):
    def __init__(self) -> None:
        self.url = config.VIENEU_URL
        self.model = config.VIENEU_MODEL
        self.key = config.VIENEU_API_KEY

    def synthesize(self, text: str, voice: str, speed: float = 1.0) -> bytes:
        if not text.strip():
            raise ValueError("Cannot synthesize empty text")
        payload = {
            "model": self.model,
            "input": text,
            "voice": voice,
            "response_format": "wav",
            "speed": speed,
        }
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        attempts = 6
        delay = 2.0
        last_exc: Exception | None = None
        for _ in range(attempts):
            with httpx.Client(timeout=180) as client:
                resp = client.post(f"{self.url}/v1/audio/speech", json=payload, headers=headers)
            if resp.status_code == 429 or resp.status_code >= 500:
                last_exc = httpx.HTTPStatusError(
                    f"TTS HTTP {resp.status_code}",
                    request=resp.request,
                    response=resp,
                )
                wait = delay
                retry_after = resp.headers.get("Retry-After")
                if retry_after:
                    try:
                        wait = max(wait, float(retry_after))
                    except ValueError:
                        pass
                time.sleep(min(wait, 30.0))
                delay = min(delay * 2, 30.0)
                continue
            resp.raise_for_status()
            data = resp.content
            if len(data) < 512:
                raise ValueError("TTS returned suspiciously small audio")
            return data
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("TTS failed with no response")

    def voices(self) -> list[str]:
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        with httpx.Client(timeout=15) as client:
            resp = client.get(f"{self.url}/v1/voices", headers=headers)
            resp.raise_for_status()
            data = resp.json()
        items = data.get("data", data) if isinstance(data, dict) else data
        return [v.get("name") or v.get("id") for v in items if isinstance(v, dict)]
