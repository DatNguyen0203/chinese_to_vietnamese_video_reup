"""Tests for the YouTube OAuth helper."""
from __future__ import annotations

import pytest

from app import config
from spike import youtube_auth


def _configure(monkeypatch, redirect="http://localhost:8080/oauth2callback"):
    monkeypatch.setattr(config, "YOUTUBE_CLIENT_ID", "cid_test")
    monkeypatch.setattr(config, "YOUTUBE_CLIENT_SECRET", "csecret_test")
    monkeypatch.setattr(config, "YOUTUBE_REDIRECT_URI", redirect)


def test_build_authorize_url_requests_offline_access(monkeypatch):
    _configure(monkeypatch)
    url = youtube_auth.build_authorize_url("state123")
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert "client_id=cid_test" in url
    assert "response_type=code" in url
    assert "access_type=offline" in url          # required to get a refresh token
    assert "prompt=consent" in url
    assert "state=state123" in url
    assert "redirect_uri=http%3A%2F%2Flocalhost%3A8080%2Foauth2callback" in url
    assert "youtube.upload" in url


def test_build_authorize_url_requires_config(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(config, "YOUTUBE_CLIENT_ID", "")
    with pytest.raises(SystemExit):
        youtube_auth.build_authorize_url("s")


def test_extract_code_from_redirect_url():
    code, state = youtube_auth.extract_code(
        "http://localhost:8080/oauth2callback?code=abc123&state=xyz&scope=foo")
    assert code == "abc123"
    assert state == "xyz"


def test_extract_code_from_bare_code():
    assert youtube_auth.extract_code("abc123") == ("abc123", None)


def test_extract_code_surfaces_authorization_error():
    with pytest.raises(SystemExit):
        youtube_auth.extract_code(
            "http://localhost:8080/oauth2callback?error=access_denied&error_description=nope")


def test_exchange_code_posts_client_credentials(monkeypatch):
    _configure(monkeypatch)
    seen = {}

    class _Resp:
        status_code = 200

        def json(self):
            return {"access_token": "at", "refresh_token": "rt", "expires_in": 3599}

    def _post(url, data=None, headers=None, timeout=None):
        seen.update(url=url, data=data)
        return _Resp()

    monkeypatch.setattr(youtube_auth.httpx, "post", _post)
    data = youtube_auth.exchange_code("code_1")

    assert data["refresh_token"] == "rt"
    assert seen["url"] == youtube_auth.TOKEN_URL
    assert seen["data"]["grant_type"] == "authorization_code"
    assert seen["data"]["redirect_uri"] == "http://localhost:8080/oauth2callback"
    assert seen["data"]["client_secret"] == "csecret_test"
