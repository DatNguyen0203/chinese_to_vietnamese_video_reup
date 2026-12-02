"""Facebook Reels publisher: three-phase upload flow and media guards."""
import pytest
from cryptography.fernet import Fernet

from app import config, crypto
from app.publish import facebook as fb


class _Acc:
    platform = "facebook"
    handle = "Sản Phẩm Thú Vị"

    def __init__(self, token_enc, external_id="1471212792739145"):
        self.access_token_enc = token_enc
        self.external_id = external_id


class _Resp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = str(self._payload)

    def json(self):
        return self._payload


class _FakeClient:
    """Records calls and replays Meta's start/upload/finish/status responses."""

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
        if url.endswith("/video_reels") and kwargs.get("data", {}).get("upload_phase") == "start":
            return _Resp(200, {"video_id": "999",
                               "upload_url": "https://rupload.facebook.com/video-upload/999"})
        return _Resp(200, {"success": True})

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return _Resp(200, {"status": {"video_status": "published"}})


@pytest.fixture
def token_account(monkeypatch):
    monkeypatch.setattr(config, "TOKEN_KEY", Fernet.generate_key().decode())
    return _Acc(crypto.encrypt("page-token"))


def test_publish_runs_start_upload_finish(monkeypatch, tmp_path, token_account):
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"x" * 2048)
    monkeypatch.setattr(fb, "probe_duration", lambda _p: 45.0)
    _FakeClient.instances.clear()
    monkeypatch.setattr(fb.httpx, "Client", _FakeClient)

    result = fb.FacebookPublisher().publish(str(video), "Title", "Caption", "#reels", token_account)

    assert result.ok is True
    assert result.platform_post_id == "999"
    calls = _FakeClient.instances[0].calls
    posts = [c for c in calls if c[0] == "POST"]
    assert posts[0][2]["data"]["upload_phase"] == "start"
    upload = posts[1]
    assert upload[1] == "https://rupload.facebook.com/video-upload/999"
    assert upload[2]["headers"]["Authorization"] == "OAuth page-token"
    assert upload[2]["headers"]["file_size"] == "2048"
    assert upload[2]["headers"]["offset"] == "0"
    assert upload[2]["content"] == b"x" * 2048
    finish = posts[2][2]["data"]
    assert finish["upload_phase"] == "finish"
    assert finish["video_state"] == "PUBLISHED"
    assert finish["description"] == "Title\nCaption\n#reels"


def test_long_reel_is_auto_trimmed(monkeypatch, tmp_path, token_account):
    """>90s clips are trimmed for Facebook only; the original stays untouched."""
    original = tmp_path / "long.mp4"
    original.write_bytes(b"O" * 4096)
    monkeypatch.setattr(
        fb, "probe_duration",
        lambda p: 92.6 if "_fb_trimmed" not in str(p) else 88.4)
    trims = []

    def _fake_trim(src, dst, seconds, precise=False):
        trims.append((str(src), str(dst), seconds, precise))
        dst.write_bytes(b"T" * 1024)
        return dst

    monkeypatch.setattr(fb, "trim", _fake_trim)
    _FakeClient.instances.clear()
    monkeypatch.setattr(fb.httpx, "Client", _FakeClient)

    result = fb.FacebookPublisher().publish(str(original), "t", "c", "#h", token_account)

    assert result.ok is True
    assert trims == [(str(original), str(tmp_path / "long_fb_trimmed.mp4"),
                      90 - fb.AUTO_TRIM_MARGIN, False)]
    upload = [c for c in _FakeClient.instances[0].calls
              if c[1] == "https://rupload.facebook.com/video-upload/999"][0]
    assert upload[2]["content"] == b"T" * 1024          # trimmed file uploaded
    assert upload[2]["headers"]["file_size"] == "1024"
    assert original.read_bytes() == b"O" * 4096         # original untouched


def test_trim_falls_back_to_precise_reencode(monkeypatch, tmp_path, token_account):
    original = tmp_path / "long.mp4"
    original.write_bytes(b"O")
    durations = iter([92.6, 90.4, 89.6])   # original, remux overshoot, precise result

    def _probe(path):
        return next(durations)

    monkeypatch.setattr(fb, "probe_duration", _probe)
    trims = []

    def _fake_trim(src, dst, seconds, precise=False):
        trims.append((seconds, precise))
        dst.write_bytes(b"T")
        return dst

    monkeypatch.setattr(fb, "trim", _fake_trim)
    _FakeClient.instances.clear()
    monkeypatch.setattr(fb.httpx, "Client", _FakeClient)

    result = fb.FacebookPublisher().publish(str(original), "t", "c", "#h", token_account)

    assert result.ok is True
    assert trims == [(90 - fb.AUTO_TRIM_MARGIN, False), (89.5, True)]


def test_trim_failure_is_reported(monkeypatch, tmp_path, token_account):
    original = tmp_path / "long.mp4"
    original.write_bytes(b"O")
    monkeypatch.setattr(fb, "probe_duration", lambda p: 120.0)

    def _boom(*_a, **_k):
        raise RuntimeError("ffmpeg exploded")

    monkeypatch.setattr(fb, "trim", _boom)
    _FakeClient.instances.clear()
    monkeypatch.setattr(fb.httpx, "Client", _FakeClient)

    result = fb.FacebookPublisher().publish(str(original), "t", "c", "#h", token_account)

    assert result.ok is False
    assert "auto-trim failed" in result.error
    assert _FakeClient.instances == []


def test_short_reel_is_still_rejected(monkeypatch, tmp_path, token_account):
    video = tmp_path / "tiny.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(fb, "probe_duration", lambda _p: 1.5)
    _FakeClient.instances.clear()
    monkeypatch.setattr(fb.httpx, "Client", _FakeClient)

    result = fb.FacebookPublisher().publish(str(video), "t", "c", "#h", token_account)

    assert result.ok is False
    assert "under the 3s minimum" in result.error
    assert _FakeClient.instances == []


def test_publish_reports_start_failure(monkeypatch, tmp_path, token_account):
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(fb, "probe_duration", lambda _p: 30.0)

    class _Denied(_FakeClient):
        def post(self, url, **kwargs):
            return _Resp(400, {"error": {"message": "(#100) No permission"}})

    monkeypatch.setattr(fb.httpx, "Client", _Denied)

    result = fb.FacebookPublisher().publish(str(video), "t", "c", "#h", token_account)

    assert result.ok is False
    assert "start failed 400" in result.error


def test_publish_schedules_natively(monkeypatch, tmp_path, token_account):
    from datetime import datetime, timedelta, timezone

    video = tmp_path / "reel.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(fb, "probe_duration", lambda _p: 30.0)
    _FakeClient.instances.clear()
    monkeypatch.setattr(fb.httpx, "Client", _FakeClient)
    when = datetime.now(timezone.utc) + timedelta(hours=3)

    result = fb.FacebookPublisher().publish(str(video), "t", "c", "#h", token_account,
                                            scheduled_at=when)

    assert result.ok is True
    finish = [c for c in _FakeClient.instances[0].calls
              if c[0] == "POST" and c[2].get("data", {}).get("upload_phase") == "finish"][0]
    assert finish[2]["data"]["video_state"] == "SCHEDULED"
    assert finish[2]["data"]["scheduled_publish_time"] == str(int(when.timestamp()))
    # No status polling: a scheduled reel is not live yet.
    assert not [c for c in _FakeClient.instances[0].calls if c[0] == "GET"]


def test_schedule_inside_meta_minimum_lead_publishes_now(monkeypatch, tmp_path, token_account):
    """Rendering late must not lose the reel: drop the schedule, publish now."""
    from datetime import datetime, timedelta, timezone

    video = tmp_path / "reel.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(fb, "probe_duration", lambda _p: 30.0)
    _FakeClient.instances.clear()
    monkeypatch.setattr(fb.httpx, "Client", _FakeClient)

    result = fb.FacebookPublisher().publish(
        str(video), "t", "c", "#h", token_account,
        scheduled_at=datetime.now(timezone.utc) + timedelta(minutes=2))

    assert result.ok is True and result.platform_post_id == "999"
    finish = [c for c in _FakeClient.instances[0].calls
              if c[0] == "POST" and c[2].get("data", {}).get("upload_phase") == "finish"][0]
    assert finish[2]["data"]["video_state"] == "PUBLISHED"
    assert "scheduled_publish_time" not in finish[2]["data"]
    # The immediate path waits for the reel to go live.
    assert [c for c in _FakeClient.instances[0].calls if c[0] == "GET"]


def test_schedule_already_passed_publishes_now(monkeypatch, tmp_path, token_account):
    from datetime import datetime, timedelta, timezone

    video = tmp_path / "reel.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(fb, "probe_duration", lambda _p: 30.0)
    _FakeClient.instances.clear()
    monkeypatch.setattr(fb.httpx, "Client", _FakeClient)

    result = fb.FacebookPublisher().publish(
        str(video), "t", "c", "#h", token_account,
        scheduled_at=datetime.now(timezone.utc) - timedelta(hours=2))

    finish = [c for c in _FakeClient.instances[0].calls
              if c[0] == "POST" and c[2].get("data", {}).get("upload_phase") == "finish"][0]
    assert result.ok is True
    assert finish[2]["data"]["video_state"] == "PUBLISHED"


def test_schedule_too_far_out_is_still_rejected(monkeypatch, tmp_path, token_account):
    from datetime import datetime, timedelta, timezone

    video = tmp_path / "reel.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(fb, "probe_duration", lambda _p: 30.0)
    _FakeClient.instances.clear()
    monkeypatch.setattr(fb.httpx, "Client", _FakeClient)

    result = fb.FacebookPublisher().publish(
        str(video), "t", "c", "#h", token_account,
        scheduled_at=datetime.now(timezone.utc) + timedelta(days=80))

    assert result.ok is False
    assert "days out" in result.error
    assert _FakeClient.instances == []
