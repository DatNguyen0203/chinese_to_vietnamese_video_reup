"""DeepSeek client: explicit timeouts and reconnects on transient failures."""
from __future__ import annotations

import httpx
from openai import APITimeoutError

from app import translate


class _Usage:
    prompt_tokens = 10
    completion_tokens = 5


class _Message:
    content = '{"segments": [{"vi_text": "xin chào"}]}'


class _Choice:
    message = _Message()


class _Response:
    usage = _Usage()
    choices = [_Choice()]


def _timeout_error() -> APITimeoutError:
    request = httpx.Request("POST", "https://api.deepseek.com/chat/completions")
    return APITimeoutError(request=request)


class _Completions:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def create(self, **_kw):
        self.calls += 1
        outcome = self.outcomes.pop(0) if self.outcomes else _Response()
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class _Chat:
    def __init__(self, completions):
        self.completions = completions


class _FakeClient:
    def __init__(self, outcomes):
        self.completions = _Completions(outcomes)
        self.chat = _Chat(self.completions)


def _patch_openai(monkeypatch, outcomes_per_client):
    """Feed one outcome list per constructed client; return the created clients."""
    created: list[_FakeClient] = []

    def fake_openai(**_kw):
        outcomes = outcomes_per_client[min(len(created), len(outcomes_per_client) - 1)]
        created.append(_FakeClient(outcomes))
        return created[-1]

    monkeypatch.setattr(translate, "OpenAI", fake_openai)
    monkeypatch.setattr(translate.time, "sleep", lambda _s: None)
    monkeypatch.setattr(translate.config, "DEEPSEEK_API_KEY", "test-key")
    return created


def test_client_pins_timeout_and_disables_sdk_retries(monkeypatch):
    seen = {}

    def fake_openai(**kw):
        seen.update(kw)
        return _FakeClient([])

    monkeypatch.setattr(translate, "OpenAI", fake_openai)
    monkeypatch.setattr(translate.config, "DEEPSEEK_API_KEY", "test-key")

    client = translate.DeepSeekClient(attempts=2, timeout=7.0)

    assert client.attempts == 2
    assert client.timeout == 7.0
    assert seen["max_retries"] == 0
    assert isinstance(seen["timeout"], httpx.Timeout)


def test_chat_json_reconnects_after_timeout(monkeypatch):
    created = _patch_openai(monkeypatch, [[_timeout_error()], [_Response()]])

    client = translate.DeepSeekClient(attempts=2, timeout=5.0)
    data = client.chat_json("system", "user")

    assert data["segments"][0]["vi_text"] == "xin chào"
    assert len(created) == 2           # retried on a brand-new connection pool
    assert client.last_usage == {"input_tokens": 10, "output_tokens": 5}
    assert client.cost_usd > 0


def test_chat_json_gives_up_after_attempts(monkeypatch):
    created = _patch_openai(monkeypatch, [[_timeout_error()], [_timeout_error()]])

    client = translate.DeepSeekClient(attempts=2, timeout=5.0)
    try:
        client.chat_json("system", "user")
    except APITimeoutError:
        pass
    else:  # pragma: no cover - the call must not silently succeed
        raise AssertionError("expected the timeout to surface")
    assert len(created) == 2


def test_chat_json_does_not_retry_programming_errors(monkeypatch):
    created = _patch_openai(monkeypatch, [[ValueError("boom")]])

    client = translate.DeepSeekClient(attempts=3, timeout=5.0)
    try:
        client.chat_json("system", "user")
    except ValueError:
        pass
    else:  # pragma: no cover
        raise AssertionError("expected ValueError to propagate")
    assert len(created) == 1           # no pointless reconnect


def test_transient_classification():
    request = httpx.Request("POST", "https://api.deepseek.com/chat/completions")
    assert translate._transient(_timeout_error()) is True
    assert translate._transient(ConnectionResetError(54, "reset")) is True
    assert translate._transient(httpx.ConnectError("boom", request=request)) is True
    assert translate._transient(ValueError("bad json")) is False
