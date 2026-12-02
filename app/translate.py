"""DeepSeek (OpenAI-compatible) translation client.

Responsibilities:
  - parse_boundaries: LLM call used by segment.segment_words
  - translate_beats:   per-beat, style-driven Chinese -> Vietnamese
  - rewrite_for_duration: shorten/pad a line so TTS fits its beat window
"""
from __future__ import annotations

import json
import logging
import time
from pathlib import Path

import httpx
import yaml
from openai import (APIConnectionError, APIStatusError, APITimeoutError,
                    OpenAI, RateLimitError)

from . import config

log = logging.getLogger(__name__)

GLOSSARY_DIR = Path(__file__).resolve().parent.parent / "glossary"

TRANSLATE_SYSTEM = """Bạn là biên tập viên lồng tiếng cho video bán hàng ngắn của Việt Nam.
Dịch từng câu tiếng Trung sang tiếng Việt NÓI, tự nhiên, thuyết phục, có nhịp điệu
kể chuyện bán hàng. KHÔNG dịch máy móc. Giữ nguyên thông tin sản phẩm và con số.
Áp dụng bảng thuật ngữ khi có. Trả về JSON đúng định dạng:
{"segments": [{"vi_text": "..."}]} với đúng một phần tử cho mỗi dòng đầu vào, giữ nguyên thứ tự."""

REWRITE_SYSTEM = """Bạn rút gọn hoặc kéo dài một câu thoại tiếng Việt cho vừa thời lượng
đọc mục tiêu mà vẫn giữ ý bán hàng và tự nhiên khi nói. Trả về JSON: {"text": "..."}."""


def load_glossary(niche_name: str | None) -> dict[str, str]:
    if not niche_name:
        return {}
    path = GLOSSARY_DIR / f"{niche_name}.yaml"
    if not path.is_file():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {str(k): str(v) for k, v in (data.get("terms") or {}).items()}


def _transient(exc: BaseException) -> bool:
    """True for errors worth retrying on a fresh connection."""
    if isinstance(exc, (APITimeoutError, APIConnectionError, RateLimitError,
                        httpx.TimeoutException, httpx.TransportError,
                        ConnectionError, TimeoutError)):
        return True
    return isinstance(exc, APIStatusError) and exc.status_code >= 500


class DeepSeekClient:
    def __init__(self, attempts: int | None = None, timeout: float | None = None) -> None:
        if not config.DEEPSEEK_API_KEY:
            raise RuntimeError("DEEPSEEK_API_KEY is not set")
        self.model = config.DEEPSEEK_MODEL
        self.timeout = config.LLM_TIMEOUT_S if timeout is None else timeout
        self.attempts = config.LLM_ATTEMPTS if attempts is None else attempts
        self.last_usage = {"input_tokens": 0, "output_tokens": 0}
        self.cost_usd = 0.0
        self.client = self._new_client()

    def _new_client(self) -> OpenAI:
        """Open a brand-new client (fresh connection pool).

        Long-lived keep-alive sockets to DeepSeek/relays go stale: reusing one
        made a single request hang past the SDK's 600 s timeout and then die with
        "[Errno 54] Connection reset by peer", which quarantined the video. An
        explicit timeout plus a fresh client per retry fixes that.
        """
        return OpenAI(
            api_key=config.DEEPSEEK_API_KEY,
            base_url=config.DEEPSEEK_BASE_URL,
            timeout=httpx.Timeout(self.timeout, connect=min(10.0, self.timeout)),
            max_retries=0,  # we retry ourselves, on a new connection
        )

    def _chat(self, system: str, user: str):
        """POST /chat/completions, reconnecting between transient failures."""
        last: Exception | None = None
        delay = 1.5
        for attempt in range(1, self.attempts + 1):
            try:
                return self.client.chat.completions.create(
                    model=self.model,
                    messages=[{"role": "system", "content": system},
                              {"role": "user", "content": user}],
                    response_format={"type": "json_object"},
                    temperature=0.2,
                )
            except Exception as exc:  # noqa: BLE001 - classified right below
                if not _transient(exc):
                    raise
                last = exc
                if attempt == self.attempts:
                    break
                log.warning("deepseek: request failed (%s) on attempt %d/%d; "
                            "reconnecting in %.1fs", exc, attempt, self.attempts, delay)
                time.sleep(delay)
                delay *= 2
                self.client = self._new_client()
        assert last is not None
        raise last

    def chat_json(self, system: str, user: str) -> dict:
        resp = self._chat(system, user)
        if resp.usage:
            self.last_usage = {
                "input_tokens": resp.usage.prompt_tokens,
                "output_tokens": resp.usage.completion_tokens,
            }
            self.cost_usd += (
                self.last_usage["input_tokens"] * config.LLM_PRICE_INPUT_USD_PER_M
                + self.last_usage["output_tokens"] * config.LLM_PRICE_OUTPUT_USD_PER_M
            ) / 1_000_000
        content = resp.choices[0].message.content or "{}"
        return json.loads(content)

    def parse_boundaries(self, instructions: str, payload: str, model_cls):
        data = self.chat_json(
            instructions + " Return JSON: {\"beats\": [{\"first_word\": int, \"last_word\": int}]}.",
            payload,
        )
        return model_cls.model_validate(data)

    def translate_beats(self, beats: list[dict], glossary: dict[str, str]) -> list[str]:
        lines = [b["text"] for b in beats]
        system = TRANSLATE_SYSTEM
        if glossary:
            system += "\nBảng thuật ngữ (Trung -> Việt): " + json.dumps(glossary, ensure_ascii=False)
        out = self._translate_lines(system, lines)
        if out is not None:
            return out
        # Fallback: translate each line on its own so the 1:1 mapping always holds.
        fallback = [self._single_line(system, line) for line in lines]
        if any(not t for t in fallback):
            raise ValueError("Translation returned an empty segment")
        return fallback

    def _translate_lines(self, system: str, lines: list[str]) -> list[str] | None:
        numbered = "\n".join(f"{i + 1}. {text}" for i, text in enumerate(lines))
        try:
            data = self.chat_json(system, numbered)
        except Exception:  # noqa: BLE001 - retry per line below
            return None
        segs = data.get("segments") or []
        if len(segs) != len(lines):
            return None
        out = [str(s.get("vi_text", "")).strip() for s in segs]
        return out if all(out) else None

    def _single_line(self, system: str, line: str) -> str:
        try:
            data = self.chat_json(system, line)
        except Exception:  # noqa: BLE001 - surface as empty, caller validates
            return ""
        segs = data.get("segments") or []
        if segs:
            return str(segs[0].get("vi_text", "")).strip()
        return str(data.get("text", "")).strip()

    def rewrite_for_duration(self, text: str, target_sec: float, spoken_chars_per_sec: float = 14.0) -> str:
        target_chars = max(8, int(target_sec * spoken_chars_per_sec))
        data = self.chat_json(
            REWRITE_SYSTEM,
            f"Thời lượng mục tiêu: {target_sec:.2f} giây (~{target_chars} ký tự). Câu gốc:\n{text}",
        )
        return str(data.get("text", text)).strip() or text
