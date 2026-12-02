"""TikTok publisher: chunked upload + transient-error retry."""
from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from app import config, crypto
from app.publish import tiktok as tt


class _Acc:
    platform = "tiktok"
    handle = "mytiktok"
    external_id = "open-1"

    def __init__(self, token_enc):
        self.access_token_enc = token_enc


class _Resp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = str(self._payload)
        self.content = b"{}"

    def json(self):
        return self._payload


class _FakeClient:
    """Fake httpx.Client with class-level counters (one client per PUT now)."""

    put_failures = 0
    status_failures = 0
    posts: list[str] = []
    puts: list[str] = []

    @classmethod
    def reset(cls):
        cls.put_failures = 0
        cls.status_failures = 0
        cls.posts = []
        cls.puts = []

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, **kwargs):
        _FakeClient.posts.append(url)
        if url == tt.STATUS_URL:
            if _FakeClient.status_failures:
                _FakeClient.status_failures -= 1
                raise BrokenPipeError(32, "Broken pipe")
            return _Resp(200, {"data": {"status": "SEND_TO_USER_INBOX"}})
        return _Resp(200, {"data": {"upload_url": "https://upload.example/x",
                                    "publish_id": "pub-1"}})

    def put(self, url, **kwargs):
        _FakeClient.puts.append(url)
        if _FakeClient.put_failures:
            _FakeClient.put_failures -= 1
            raise BrokenPipeError(32, "Broken pipe")
        return _Resp(201, {"ok": True})


@pytest.fixture
def ctx(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "TOKEN_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(tt.time, "sleep", lambda *_a: None)  # no backoff delay
    _FakeClient.reset()
    monkeypatch.setattr(tt.httpx, "Client", _FakeClient)
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"x" * 1024)  # < 5 MiB -> one chunk
    return _Acc(crypto.encrypt("tiktok-token")), video


def test_chunk_upload_retries_transient_broken_pipe(ctx):
    account, video = ctx
    _FakeClient.put_failures = 2          # fail twice, succeed on the 3rd attempt

    result = tt.TikTokPublisher().publish(str(video), "t", "c", "#h", account)

    assert result.ok is True and result.platform_post_id == "pub-1"
    assert len(_FakeClient.puts) == 3     # retried twice


def test_upload_gives_up_after_retry_budget(ctx):
    account, video = ctx
    _FakeClient.put_failures = 99         # always fails

    result = tt.TikTokPublisher().publish(str(video), "t", "c", "#h", account)

    assert result.ok is False
    assert "Broken pipe" in (result.error or "")
    assert len(_FakeClient.puts) == 3     # 3 attempts total, then fail


def test_status_poll_error_does_not_fail_the_publish(ctx):
    account, video = ctx
    _FakeClient.status_failures = 2       # two failed polls, then success

    result = tt.TikTokPublisher().publish(str(video), "t", "c", "#h", account)

    assert result.ok is True              # upload already succeeded; poll recovered
    polls = [u for u in _FakeClient.posts if u == tt.STATUS_URL]
    assert len(polls) == 3


def test_large_file_uses_5mib_chunks(monkeypatch, tmp_path):
    """A 12 MiB file must split into floor(12/5)=2 chunks of 5 MiB."""
    size = 12 * 1024 * 1024
    video = tmp_path / "big.mp4"
    video.write_bytes(b"x" * size)
    seen = []

    def _fake_put(upload_url, chunk, start, end, total):
        seen.append((len(chunk), start, end, total))
        return _Resp(201)

    monkeypatch.setattr(tt, "_put_chunk", _fake_put)
    monkeypatch.setattr(tt.time, "sleep", lambda *_a: None)
    monkeypatch.setattr(config, "TOKEN_KEY", Fernet.generate_key().decode())
    _FakeClient.reset()
    monkeypatch.setattr(tt.httpx, "Client", _FakeClient)

    result = tt.TikTokPublisher().publish(
        str(video), "t", "c", "#h", _Acc(crypto.encrypt("tok")))

    assert result.ok is True
    assert [s[0] for s in seen] == [tt.CHUNK_SIZE, size - tt.CHUNK_SIZE]
    assert seen[0] == (tt.CHUNK_SIZE, 0, tt.CHUNK_SIZE - 1, size)
