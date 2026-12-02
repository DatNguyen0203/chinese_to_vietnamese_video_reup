"""Douyin ingest: yt-dlp primary, iesdouyin share-page fallback. Conservative to survive anti-bot."""
from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path

import httpx

from . import config

log = logging.getLogger(__name__)

# Douyin feed/share links carry the video id in a query param or a share path;
# yt-dlp only understands the canonical /video/<id> form.
_MODAL_ID = re.compile(r"[?&]modal_id=(\d+)")
_VIDEO_PATH = re.compile(r"/(?:video|share/video)/(\d+)")


def normalize_url(url: str) -> str:
    """Map Douyin feed/share URLs to the canonical https://www.douyin.com/video/<id>."""
    url = url.strip()
    match = _MODAL_ID.search(url) or _VIDEO_PATH.search(url)
    return f"https://www.douyin.com/video/{match.group(1)}" if match else url


_MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1"
)


def _cookie_header() -> str:
    """Build a Cookie header string from the Netscape cookie file."""
    if not config.COOKIES_FILE.is_file():
        return ""
    header: list[str] = []
    now = int(time.time())
    domains = {"douyin.com", "iesdouyin.com"}
    for line in config.COOKIES_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain, _, _, _, expires, name, value = parts[:7]
        if not any(domain == d or domain == "." + d or domain.endswith("." + d) for d in domains):
            continue
        if expires and expires.isdigit() and int(expires) and int(expires) < now:
            continue
        header.append(f"{name}={value}")
    return "; ".join(header)


def _find_play_url(node: object) -> str | None:
    """Recursively locate the first Douyin video play URL in parsed JSON."""
    if isinstance(node, dict):
        for key in ("play_addr", "play_addr_h264"):
            play = node.get(key)
            if isinstance(play, dict):
                for url in play.get("url_list") or []:
                    if isinstance(url, str) and url.startswith("http"):
                        return url
        for value in node.values():
            found = _find_play_url(value)
            if found:
                return found
    elif isinstance(node, list):
        for value in node:
            found = _find_play_url(value)
            if found:
                return found
    return None


def _resolve_douyin_play_url(url: str) -> str | None:
    """Parse the iesdouyin share page for a play URL (no signed API needed)."""
    match = _MODAL_ID.search(url) or _VIDEO_PATH.search(url)
    if not match:
        return None
    aweme_id = match.group(1)
    headers = {
        "User-Agent": _MOBILE_UA,
        "Referer": "https://www.iesdouyin.com/",
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    cookie = _cookie_header()
    if cookie:
        headers["Cookie"] = cookie
    try:
        resp = httpx.get(
            f"https://www.iesdouyin.com/share/video/{aweme_id}",
            headers=headers,
            follow_redirects=True,
            timeout=30,
        )
        resp.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        log.warning("iesdouyin share page failed for %s: %s", aweme_id, exc)
        return None
    match = re.search(r"_ROUTER_DATA\s*=\s*(\{.*?\})\s*</script>", resp.text, re.S)
    if not match:
        log.warning("no _ROUTER_DATA in share page for %s", aweme_id)
        return None
    try:
        data = json.loads(match.group(1))
    except json.JSONDecodeError:
        log.warning("could not parse _ROUTER_DATA for %s", aweme_id)
        return None
    return _find_play_url(data)


def _ydl(download: bool, outtmpl: str | None = None):
    import yt_dlp

    opts = {
        "quiet": True,
        "no_warnings": True,
        "download_archive": None,
        "noplaylist": False if not download else True,
        "ratelimit": 2 * 1024 * 1024,
        "retries": 3,
        "fragment_retries": 3,
        "socket_timeout": 30,
        "ignoreerrors": True,
    }
    if config.COOKIES_FROM_BROWSER:
        opts["cookiesfrombrowser"] = (config.COOKIES_FROM_BROWSER,)
    elif config.COOKIES_FILE.is_file():
        opts["cookiefile"] = str(config.COOKIES_FILE)
    else:
        log.warning("No cookies file at %s; Douyin may rate-limit or block", config.COOKIES_FILE)
    if download:
        opts["format"] = "mp4/bestvideo*+bestaudio/best"
        opts["outtmpl"] = outtmpl or str(config.VIDEO_DIR / "%(id)s.%(ext)s")
    return yt_dlp.YoutubeDL(opts)


def list_channel_videos(url: str, limit: int = 20) -> list[dict]:
    """Return [{id, url, title, duration}] without downloading."""
    with _ydl(download=False) as ydl:
        info = ydl.extract_info(url, download=False)
    if not info:
        return []
    entries = info.get("entries") or [info]
    videos = []
    for e in entries:
        if not e or not e.get("id"):
            continue
        videos.append({
            "id": str(e["id"]),
            "url": e.get("webpage_url") or e.get("url") or url,
            "title": e.get("title") or "",
            "duration": e.get("duration"),
        })
        if len(videos) >= limit:
            break
    return videos


def _download_ytdlp(url: str) -> Path:
    with _ydl(download=True) as ydl:
        info = ydl.extract_info(url, download=True)
    if not info:
        raise RuntimeError("no info returned")
    path = Path(ydl.prepare_filename(info))
    if path.exists():
        return path
    info_id = info.get("id", "")
    matches = list(config.VIDEO_DIR.glob(f"{info_id}.*"))
    if matches:
        return matches[0]
    raise RuntimeError("download produced no file")


def _download_douyin_fallback(url: str) -> Path:
    play_url = _resolve_douyin_play_url(url)
    if not play_url:
        raise RuntimeError("could not resolve Douyin play URL (share page parse failed)")
    if "/playwm/" in play_url:
        play_url = play_url.replace("/playwm/", "/play/")
    match = _MODAL_ID.search(url) or _VIDEO_PATH.search(url)
    aweme_id = match.group(1) if match else "douyin"
    out = config.VIDEO_DIR / f"{aweme_id}.mp4"
    headers = {"User-Agent": _MOBILE_UA, "Referer": "https://www.iesdouyin.com/"}
    with httpx.stream("GET", play_url, headers=headers, follow_redirects=True, timeout=60) as resp:
        resp.raise_for_status()
        with open(out, "wb") as fh:
            for chunk in resp.iter_bytes(chunk_size=1 << 20):
                fh.write(chunk)
    if not out.exists() or out.stat().st_size == 0:
        raise RuntimeError("Douyin fallback downloaded an empty file")
    log.info("douyin fallback downloaded %s (%d bytes)", out.name, out.stat().st_size)
    return out


def download(url: str) -> Path:
    """Download one video; return the file path. Raises RuntimeError with the
    underlying reason on failure so callers can surface it."""
    url = normalize_url(url)
    ytdlp_exc: Exception | None = None
    try:
        return _download_ytdlp(url)
    except Exception as exc:  # noqa: BLE001 - fall through to Douyin fallback
        # NOTE: keep the exception outside the except block: Python unbinds
        # `exc` when the block exits, which used to hide the real reason.
        ytdlp_exc = exc
        log.warning("yt-dlp failed for %s: %s", url, exc)
    if "douyin.com" in url or "iesdouyin.com" in url:
        try:
            return _download_douyin_fallback(url)
        except Exception as fallback_exc:  # noqa: BLE001
            raise RuntimeError(f"yt-dlp: {ytdlp_exc}; douyin fallback: {fallback_exc}") from fallback_exc
    raise RuntimeError(str(ytdlp_exc))
