"""Environment-driven settings. One place to read config, mirroring mrai's style."""
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ROOT = Path(__file__).resolve().parent.parent

DATA_DIR = Path(os.getenv("REUP_DATA_DIR", str(ROOT / "data"))).resolve()
VIDEO_DIR = DATA_DIR / "videos"
AUDIO_DIR = DATA_DIR / "audio"
OUT_DIR = DATA_DIR / "out"
QUARANTINE_DIR = DATA_DIR / "quarantine"
# One log file per flow run (spike/run_full_flow.py tails these).
LOG_DIR = DATA_DIR / "logs"
DB_PATH = DATA_DIR / "db" / "reup.db"

for _d in (VIDEO_DIR, AUDIO_DIR, OUT_DIR, QUARANTINE_DIR, LOG_DIR, DB_PATH.parent):
    _d.mkdir(parents=True, exist_ok=True)

COOKIES_FILE = Path(os.getenv("REUP_COOKIES_FILE", str(ROOT / "cookies" / "douyin.txt")))
# Optional: read cookies straight from a browser profile (chrome|safari|edge|firefox).
# When set it takes precedence over REUP_COOKIES_FILE and usually has fresher
# Douyin anti-bot tokens (msToken/__ac_signature).
COOKIES_FROM_BROWSER = os.getenv("REUP_COOKIES_FROM_BROWSER", "").strip().lower()
FONTS_DIR = Path(os.getenv("REUP_FONTS_DIR", str(ROOT / "fonts")))
FFMPEG_BIN = os.getenv("REUP_FFMPEG_BIN", "ffmpeg")
FFPROBE_BIN = os.getenv("REUP_FFPROBE_BIN", "ffprobe")

# ASR
ASR_BACKEND = os.getenv("REUP_ASR_BACKEND", "whisper").strip().lower()
WHISPER_MODEL = os.getenv("REUP_WHISPER_MODEL", "large-v3")
WHISPER_DEVICE = os.getenv("REUP_WHISPER_DEVICE", "auto")
WHISPER_COMPUTE = os.getenv("REUP_WHISPER_COMPUTE", "int8")

# Translation
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_BASE_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
DEEPSEEK_MODEL = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
# A hung LLM request used to sit on the SDK default 600s timeout, retry, and
# quarantine the whole video. Fail fast, reconnect, and try a few times instead.
LLM_TIMEOUT_S = float(os.getenv("REUP_LLM_TIMEOUT_S", "120"))
LLM_ATTEMPTS = int(os.getenv("REUP_LLM_ATTEMPTS", "3"))
# DeepSeek list pricing in USD per 1M tokens (input = cache-miss prompt price).
# Override via env when pricing changes; used for per-video cost tracking.
LLM_PRICE_INPUT_USD_PER_M = float(os.getenv("REUP_LLM_PRICE_IN_USD_PER_M", "0.27"))
LLM_PRICE_OUTPUT_USD_PER_M = float(os.getenv("REUP_LLM_PRICE_OUT_USD_PER_M", "1.10"))

# TTS
VIENEU_URL = os.getenv("REUP_VIENEU_URL", "http://192.168.2.245:8001").rstrip("/")
VIENEU_API_KEY = os.getenv("REUP_VIENEU_API_KEY", "")
VIENEU_MODEL = os.getenv("REUP_VIENEU_MODEL", "vieneu-v3-turbo")

# Editing
FPS = int(os.getenv("REUP_FPS", "30"))
TARGET_W = int(os.getenv("REUP_TARGET_W", "1080"))
TARGET_H = int(os.getenv("REUP_TARGET_H", "1920"))
X264_PRESET = os.getenv("REUP_X264_PRESET", "medium")
VOICE_PRESETS_FILE = Path(os.getenv("REUP_VOICE_PRESETS", str(ROOT / "voices.yaml")))

# Gates
MAX_RETRIES = int(os.getenv("REUP_MAX_RETRIES", "2"))
DURATION_TOLERANCE = float(os.getenv("REUP_DURATION_TOLERANCE", "0.15"))
NORMAL_MIN_SPEED = 0.85
NORMAL_MAX_SPEED = 1.15

# Alerts
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

TOKEN_KEY = os.getenv("REUP_TOKEN_KEY", "")

HOST = os.getenv("REUP_HOST", "127.0.0.1")
PORT = int(os.getenv("REUP_PORT", "8000"))
# IANA timezone used when a flow is launched with a local --at time.
TIMEZONE = os.getenv("REUP_TIMEZONE", "Asia/Ho_Chi_Minh")
# Optional shared secret. When set, /api/* requests must send
# `Authorization: Bearer <token>`. Leave empty for open, local-only use.
API_TOKEN = os.getenv("REUP_API_TOKEN", "")

# Public base URL serving rendered videos (Instagram Reels cURLs the file).
PUBLIC_MEDIA_BASE = os.getenv("REUP_PUBLIC_MEDIA_BASE", "").rstrip("/")
# TikTok visibility (SELF_ONLY until the app passes audit, then PUBLIC_TO_EVERYONE).
TIKTOK_PRIVACY = os.getenv("REUP_TIKTOK_PRIVACY", "SELF_ONLY")
# TikTok posting mode: "direct" (Direct Post API) or "inbox" (Upload to Inbox API).
# "inbox" sends the clip to the creator's TikTok inbox as a draft notification,
# which avoids the unaudited-app CDN playback block and allows posting immediately.
TIKTOK_MODE = os.getenv("REUP_TIKTOK_MODE", "direct").strip().lower()

# Facebook Reels (Page `video_reels` edge). The app id/secret are only used by
# spike/facebook_setup.py to swap a short-lived Graph API Explorer token for a
# long-lived one (a Page token derived from it never expires).
FACEBOOK_APP_ID = os.getenv("FACEBOOK_APP_ID", "")
FACEBOOK_APP_SECRET = os.getenv("FACEBOOK_APP_SECRET", "")
FACEBOOK_GRAPH_VERSION = os.getenv("REUP_FB_GRAPH_VERSION", "v23.0").strip() or "v23.0"
# Limits enforced by Meta for the video_reels endpoint.
FACEBOOK_REEL_MIN_SECONDS = 3.0
FACEBOOK_REEL_MAX_SECONDS = 90.0

# YouTube Shorts (Data API v3 videos.insert). OAuth client comes from Google
# Cloud Console > APIs & Services > Credentials (type: Web application) with
# the redirect URI registered verbatim.
# REUP_-prefixed names win over the legacy YOUTUBE_* ones (a stale YOUTUBE_*
# exported in your shell would otherwise override .env, since dotenv never
# replaces variables that are already set).
YOUTUBE_CLIENT_ID = os.getenv("REUP_YOUTUBE_CLIENT_ID") or os.getenv("YOUTUBE_CLIENT_ID", "")
YOUTUBE_CLIENT_SECRET = (os.getenv("REUP_YOUTUBE_CLIENT_SECRET")
                         or os.getenv("YOUTUBE_CLIENT_SECRET", ""))
YOUTUBE_REDIRECT_URI = (os.getenv("REUP_YOUTUBE_REDIRECT_URI")
                        or os.getenv("YOUTUBE_REDIRECT_URI")
                        or "http://localhost:8080/oauth2callback")
# public | unlisted | private. Use "unlisted" while testing.
YOUTUBE_PRIVACY = os.getenv("REUP_YOUTUBE_PRIVACY", "public").strip().lower()
# Shorts may be up to 3 minutes; anything longer is a regular upload.
YOUTUBE_SHORTS_MAX_SECONDS = 180.0
YOUTUBE_CATEGORY_ID = os.getenv("REUP_YOUTUBE_CATEGORY_ID", "22")  # 22 = People & Blogs

# TikTok OAuth app credentials (Login Kit / Content Posting API).
# client_key + client_secret come from https://developers.tiktok.com > Manage apps.
TIKTOK_CLIENT_KEY = os.getenv("REUP_TIKTOK_CLIENT_KEY") or os.getenv("TIKTOK_CLIENT_KEY", "")
TIKTOK_CLIENT_SECRET = os.getenv("REUP_TIKTOK_CLIENT_SECRET") or os.getenv("TIKTOK_CLIENT_SECRET", "")
# Must exactly match one of the https redirect URIs registered in the app.
TIKTOK_REDIRECT_URI = os.getenv("REUP_TIKTOK_REDIRECT_URI") or os.getenv("TIKTOK_REDIRECT_URI", "")
