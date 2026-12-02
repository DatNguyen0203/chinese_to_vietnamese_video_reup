"""YouTube publisher: resumable upload body, Shorts guard and native scheduling."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet

from app import config, crypto
from app.publish import youtube as yt


class _Acc:
    platform = "youtube"
    handle = "chan"
    external_id = "UC123"

    def __init__(self, token_enc):
        self.access_token_enc = token_enc


class _Resp:
    def __init__(self, status_code=200, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.headers = headers or {}
        self.text = str(self._payload)
        self.content = b"{}"

    def json(self):
        return self._payload


class _FakeClient:
    instances: list["_FakeClient"] = []

    def __init__(self, *args, **kwargs):
        self.calls = []
        _FakeClient.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return _Resp(200, headers={"Location": "https://upload.example/session"})

    def put(self, url, **kwargs):
        self.calls.append(("PUT", url, kwargs))
        return _Resp(200, {"id": "vid-1"})


@pytest.fixture
def account(monkeypatch):
    monkeypatch.setattr(config, "TOKEN_KEY", Fernet.generate_key().decode())
    return _Acc(crypto.encrypt("google-token"))


def _run(monkeypatch, tmp_path, account, **kwargs):
    video = tmp_path / "short.mp4"
    video.write_bytes(b"x" * 1024)
    monkeypatch.setattr(yt, "probe_duration", lambda _p: 45.0)
    _FakeClient.instances.clear()
    monkeypatch.setattr(yt.httpx, "Client", _FakeClient)
    result = yt.YouTubePublisher().publish(str(video), "Title #Shorts", "Cap", "#shorts",
                                          account, **kwargs)
    body = _FakeClient.instances[0].calls[0][2]["json"]
    return result, body


def test_immediate_upload_uses_configured_privacy(monkeypatch, tmp_path, account):
    monkeypatch.setattr(config, "YOUTUBE_PRIVACY", "public")
    result, body = _run(monkeypatch, tmp_path, account)

    assert result.ok is True and result.platform_post_id == "vid-1"
    assert body["status"]["privacyStatus"] == "public"
    assert "publishAt" not in body["status"]
    assert body["snippet"]["description"].endswith("#Shorts")


def test_scheduled_upload_sets_publish_at_and_forces_private(monkeypatch, tmp_path, account):
    monkeypatch.setattr(config, "YOUTUBE_PRIVACY", "public")
    when = datetime.now(timezone.utc) + timedelta(hours=5)

    result, body = _run(monkeypatch, tmp_path, account, scheduled_at=when)

    assert result.ok is True
    # YouTube requires a non-public video when publishAt is used.
    assert body["status"]["privacyStatus"] == "private"
    assert body["status"]["publishAt"].endswith("Z")
    assert body["status"]["publishAt"] == when.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_schedule_too_close_publishes_immediately(monkeypatch, tmp_path, account):
    """A late render must not lose the upload: fall back to publishing now."""
    monkeypatch.setattr(config, "YOUTUBE_PRIVACY", "public")
    video = tmp_path / "short.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(yt, "probe_duration", lambda _p: 45.0)
    _FakeClient.instances.clear()
    monkeypatch.setattr(yt.httpx, "Client", _FakeClient)

    result = yt.YouTubePublisher().publish(
        str(video), "t", "c", "#h", account,
        scheduled_at=datetime.now(timezone.utc) + timedelta(seconds=30))

    body = _FakeClient.instances[0].calls[0][2]["json"]
    assert result.ok is True and result.platform_post_id == "vid-1"
    assert "publishAt" not in body["status"]
    assert body["status"]["privacyStatus"] == "public"


def test_schedule_already_passed_publishes_immediately(monkeypatch, tmp_path, account):
    monkeypatch.setattr(config, "YOUTUBE_PRIVACY", "unlisted")
    video = tmp_path / "short.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(yt, "probe_duration", lambda _p: 45.0)
    _FakeClient.instances.clear()
    monkeypatch.setattr(yt.httpx, "Client", _FakeClient)

    result = yt.YouTubePublisher().publish(
        str(video), "t", "c", "#h", account,
        scheduled_at=datetime.now(timezone.utc) - timedelta(hours=1))

    body = _FakeClient.instances[0].calls[0][2]["json"]
    assert result.ok is True
    assert "publishAt" not in body["status"]
    assert body["status"]["privacyStatus"] == "unlisted"


def test_schedule_too_far_out_is_still_rejected(monkeypatch, tmp_path, account):
    video = tmp_path / "short.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(yt, "probe_duration", lambda _p: 45.0)
    _FakeClient.instances.clear()
    monkeypatch.setattr(yt.httpx, "Client", _FakeClient)

    result = yt.YouTubePublisher().publish(
        str(video), "t", "c", "#h", account,
        scheduled_at=datetime.now(timezone.utc) + timedelta(days=120))

    assert result.ok is False
    assert "days out" in result.error
    assert _FakeClient.instances == []


def test_long_video_is_auto_trimmed_to_shorts_limit(monkeypatch, tmp_path, account):
    """>180s clips are trimmed for YouTube only; the original stays untouched."""
    original = tmp_path / "long.mp4"
    original.write_bytes(b"O" * 4096)
    monkeypatch.setattr(
        yt, "probe_duration",
        lambda p: 203.2 if "_yt_trimmed" not in str(p) else 178.4)
    trims = []

    def _fake_trim(src, dst, seconds, precise=False):
        trims.append((str(src), str(dst), seconds, precise))
        dst.write_bytes(b"T" * 2048)
        return dst

    monkeypatch.setattr(yt, "trim", _fake_trim)
    _FakeClient.instances.clear()
    monkeypatch.setattr(yt.httpx, "Client", _FakeClient)

    result = yt.YouTubePublisher().publish(str(original), "t", "c", "#h", account)

    assert result.ok is True
    assert trims == [(str(original), str(tmp_path / "long_yt_trimmed.mp4"),
                      180 - yt.AUTO_TRIM_MARGIN, False)]
    put = [c for c in _FakeClient.instances[0].calls if c[0] == "PUT"][0]
    assert put[2]["content"] == b"T" * 2048          # trimmed file uploaded
    assert put[2]["headers"]["Content-Length"] == "2048"
    assert original.read_bytes() == b"O" * 4096      # original untouched


def test_trim_falls_back_to_precise_reencode(monkeypatch, tmp_path, account):
    original = tmp_path / "long.mp4"
    original.write_bytes(b"O")
    durations = iter([203.2, 181.0, 179.6])  # original, remux overshoot, precise result

    monkeypatch.setattr(yt, "probe_duration", lambda _p: next(durations))
    trims = []

    def _fake_trim(src, dst, seconds, precise=False):
        trims.append((seconds, precise))
        dst.write_bytes(b"T")
        return dst

    monkeypatch.setattr(yt, "trim", _fake_trim)
    _FakeClient.instances.clear()
    monkeypatch.setattr(yt.httpx, "Client", _FakeClient)

    result = yt.YouTubePublisher().publish(str(original), "t", "c", "#h", account)

    assert result.ok is True
    assert trims == [(180 - yt.AUTO_TRIM_MARGIN, False), (179.5, True)]


def test_trim_failure_is_reported(monkeypatch, tmp_path, account):
    video = tmp_path / "long.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(yt, "probe_duration", lambda _p: 250.0)
    monkeypatch.setattr(yt, "trim", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("ffmpeg exploded")))
    _FakeClient.instances.clear()
    monkeypatch.setattr(yt.httpx, "Client", _FakeClient)

    result = yt.YouTubePublisher().publish(str(video), "t", "c", "#h", account)

    assert result.ok is False
    assert "auto-trim failed" in result.error
    assert _FakeClient.instances == []
