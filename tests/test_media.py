"""Media helpers: the auto-trim used by the Facebook publisher."""
from __future__ import annotations

import pytest

from app import media


def test_trim_remuxes_by_default(monkeypatch, tmp_path):
    calls = []

    def _fake_run_ffmpeg(args, timeout=1800):
        calls.append(args)
        # emulate ffmpeg writing the output file (last arg)
        tmp_path.joinpath("out.mp4").write_bytes(b"x")

    monkeypatch.setattr(media, "run_ffmpeg", _fake_run_ffmpeg)
    out = media.trim(tmp_path / "in.mp4", tmp_path / "out.mp4", 88.5)

    assert out == tmp_path / "out.mp4"
    args = calls[0]
    assert "-t" in args and "88.500" in args
    assert "-c" in args and "copy" in args        # fast, no re-encode
    assert args[-1].endswith("out.mp4")


def test_trim_precise_reencodes(monkeypatch, tmp_path):
    calls = []

    def _fake_run_ffmpeg(args, timeout=1800):
        calls.append(args)
        tmp_path.joinpath("out.mp4").write_bytes(b"x")

    monkeypatch.setattr(media, "run_ffmpeg", _fake_run_ffmpeg)
    media.trim(tmp_path / "in.mp4", tmp_path / "out.mp4", 89.5, precise=True)

    args = calls[0]
    assert "libx264" in args and "copy" not in args


def test_trim_raises_when_no_output(monkeypatch, tmp_path):
    monkeypatch.setattr(media, "run_ffmpeg", lambda *a, **k: None)
    with pytest.raises(RuntimeError, match="produced no file"):
        media.trim(tmp_path / "in.mp4", tmp_path / "missing.mp4", 10)
