"""Publishing wiring tests: factory registration, token guards, crypto."""
import pytest

from app.publish.base import get_publisher
from app.publish.tiktok import TikTokPublisher
from app.publish.facebook import FacebookPublisher
from app.publish.instagram import InstagramPublisher
from app.publish.youtube import YouTubePublisher


class _Acc:
    def __init__(self, token_enc=None, external_id=None, handle="h", platform="x"):
        self.access_token_enc = token_enc
        self.external_id = external_id
        self.handle = handle
        self.platform = platform


def test_factory_returns_platform_publishers():
    assert isinstance(get_publisher("tiktok", dry_run=False), TikTokPublisher)
    assert isinstance(get_publisher("facebook", dry_run=False), FacebookPublisher)
    assert isinstance(get_publisher("instagram", dry_run=False), InstagramPublisher)
    assert isinstance(get_publisher("youtube", dry_run=False), YouTubePublisher)


def test_publishers_refuse_without_token(tmp_path):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"x")
    for pub in (TikTokPublisher(), FacebookPublisher(), InstagramPublisher(), YouTubePublisher()):
        res = pub.publish(str(f), "t", "c", "#h", _Acc())
        assert res.ok is False
        assert res.error


def test_token_roundtrip(monkeypatch):
    from cryptography.fernet import Fernet
    from app import config, crypto
    monkeypatch.setattr(config, "TOKEN_KEY", Fernet.generate_key().decode())
    enc = crypto.encrypt("secret-token")
    assert enc and enc != "secret-token"
    assert crypto.decrypt(enc) == "secret-token"
