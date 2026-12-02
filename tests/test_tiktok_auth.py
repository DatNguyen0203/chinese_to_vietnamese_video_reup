"""Tests for the TikTok OAuth helper and token refresh bookkeeping."""
from __future__ import annotations

import pytest

from app import config
from spike import tiktok_auth


def test_build_authorize_url_contains_required_params(monkeypatch):
    monkeypatch.setattr(config, "TIKTOK_CLIENT_KEY", "ck_test")
    monkeypatch.setattr(config, "TIKTOK_REDIRECT_URI", "https://example.com/cb")
    url = tiktok_auth.build_authorize_url("state123")
    assert url.startswith("https://www.tiktok.com/v2/auth/authorize/?")
    assert "client_key=ck_test" in url
    assert "response_type=code" in url
    assert "scope=user.info.basic%2Cvideo.publish%2Cvideo.upload" in url
    assert "redirect_uri=https%3A%2F%2Fexample.com%2Fcb" in url
    assert "state=state123" in url


def test_build_authorize_url_requires_config(monkeypatch):
    monkeypatch.setattr(config, "TIKTOK_CLIENT_KEY", "")
    with pytest.raises(SystemExit):
        tiktok_auth.build_authorize_url("s")


def test_extract_code_from_redirect_url():
    code, state = tiktok_auth.extract_code(
        "https://example.com/cb?code=abc123&state=xyz&scopes=user.info.basic")
    assert code == "abc123"
    assert state == "xyz"


def test_extract_code_from_bare_code():
    assert tiktok_auth.extract_code("abc123") == ("abc123", None)


def test_extract_code_surfaces_authorization_error():
    with pytest.raises(SystemExit):
        tiktok_auth.extract_code(
            "https://example.com/cb?error=access_denied&error_description=nope")


def test_extract_code_rejects_url_without_code():
    with pytest.raises(SystemExit):
        tiktok_auth.extract_code("https://example.com/cb?state=xyz")
