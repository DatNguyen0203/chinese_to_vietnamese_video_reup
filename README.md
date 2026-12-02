# Chinese → Vietnamese Video Reup

Automated pipeline: monitor Douyin channels → download → Chinese ASR → segment
into sentence beats → DeepSeek translation (sales-tone Vietnamese) → VieNeu TTS
per beat → sync each dub segment to its original window → FFmpeg (strip audio,
burn subtitles, 9:16, cover overlays) → quality gates → publish to TikTok /
Facebook Reels / YouTube Shorts → dashboard.

This project reuses the VieNeu TTS server from `mrai_video_mixer_tool` over its
OpenAI-compatible speech API. It is standalone and does not modify that project.

```
┌──────────┐   ┌─────────┐   ┌──────────┐   ┌────────────┐   ┌─────────┐   ┌──────────────┐
│ Douyin   │──▶│ ingest  │──▶│ ASR (zh) │──▶│ translate  │──▶│  dub    │──▶│ edit (FFmpeg)│
│ source   │   │ yt-dlp  │   │ whisper  │   │ DeepSeek   │   │ VieNeu  │   │ subs + 9:16  │
└──────────┘   └─────────┘   └──────────┘   └────────────┘   └─────────┘   └──────────────┘
                                                                                  │
                                                                                  ▼
                                                   ┌──────────────┐   ┌──────────────┐
                                                   │ QC gates     │──▶│ publish      │
                                                   │ (retry ×2)   │   │ TikTok/FB/YT │
                                                   └──────────────┘   └──────────────┘
```

Pipeline states:

```
QUEUED → DOWNLOADED → TRANSCRIBED → TRANSLATED → DUBBED → EDITED → PASSED → PUBLISHED
                                └── any error → retry ×2 → QUARANTINED (+ Telegram alert)
```

---

## Dependencies

### System / toolchain (local)

| Dependency | Used for | Required? |
|---|---|---|
| **Python 3.11** | runtime (Dockerfile uses `python:3.11-slim`) | ✅ always |
| **FFmpeg + libass** (+ `ffprobe`) | audio replace, subtitle burn-in, 9:16 render, duration probing | ✅ for `edit`/QC — see [Fonts & FFmpeg](#fonts--ffmpeg) |
| **Vietnamese-capable font** (e.g. Noto Sans) in `fonts/` | rendering subtitles without tofu | ✅ for burn-in |
| `funasr` (pip, optional) | `paraformer` / `sensevoice` ASR backends | ⚪ only if you switch ASR backend |

### Python packages

Installed from `requirements.txt`: `fastapi`, `uvicorn`, `sqlalchemy`, `httpx`,
`pydantic`, `python-dotenv`, `yt-dlp`, `faster-whisper`, `openai` (DeepSeek is
OpenAI-compatible), `cryptography` (token encryption), `pytest` (dev).

### External services

| Service | Used for | Required? |
|---|---|---|
| **DeepSeek API** (`DEEPSEEK_API_KEY`) | translation, segmentation, captions/copywriting | ✅ to run a video |
| **VieNeu TTS server** (`REUP_VIENEU_URL`) | Vietnamese text-to-speech for the dub | ✅ to run a video (self-host, see below) |
| **Douyin** (source site) | the content itself, via `yt-dlp` + iesdouyin fallback | ✅ (cookies help avoid anti-bot blocks) |
| **TikTok** Content Posting API + Login Kit | TikTok uploads | ⚪ only for real publishing |
| **Facebook Graph API** (Pages + `video_reels`) | Facebook Reels uploads | ⚪ only for real publishing |
| **Instagram Graph API** + a public media host (`REUP_PUBLIC_MEDIA_BASE`) | Instagram Reels — Meta cURLs the video from a public URL | ⚪ only for real publishing |
| **YouTube Data API v3** + Google OAuth | YouTube Shorts uploads | ⚪ only for real publishing |
| **Telegram Bot API** | quarantine/error alerts | ⚪ optional |

Without publishing tokens the pipeline still works — it writes the finished MP4
and a manifest to `data/out/<platform>/` (dry-run) for manual posting.

### Runtime model downloads

- **faster-whisper model** (`large-v3` by default) — pulled to the local cache on
  the first ASR run; later runs are instant.

### Secrets / credentials (stored locally, not services)

- `.env` — API keys, URLs, and tokens (source of truth; copied from `.env.example`)
- `REUP_TOKEN_KEY` — Fernet key that encrypts platform OAuth tokens at rest in SQLite
- **Douyin cookies** — `cookies/douyin.txt` or a browser profile (`REUP_COOKIES_FROM_BROWSER`)
- **Platform OAuth tokens** (TikTok/FB/IG/YouTube) — stored encrypted in `data/db/reup.db`

> Agents: `AGENTS.md` records repo-specific gotchas (entry points, no-linter,
> DB migrations, dry-run publishing). Read it before making changes.

---

## Setting up the VieNeu TTS server (self-hosted)

The `dub` stage uses **VieNeu-TTS**, an open-source (Apache-2.0) on-device
Vietnamese TTS with an OpenAI-compatible server. This repo reuses the same
server as `mrai_video_mixer_tool`; the preset voice names in `voices.yaml`
(`Adam bựa`, `Mai Anh`, `Thiện Minh`, `Ngọc Huyền`, …) are VieNeu-TTS **v3 Turbo**
preset voices.

- Repo: https://github.com/pnnbao97/VieNeu-TTS
- Model: https://huggingface.co/pnnbao-ump/VieNeu-TTS-v3-Turbo (v3 Turbo is the
  current open release; v4 is proprietary/cloud only)

The server exposes `POST /v1/audio/speech`, `GET /v1/voices`, `GET /v1/models`,
and `GET /health` — exactly what `app/tts/vieneu.py` calls.

### Option A — from source with `uv` (CPU / macOS, torch-free)

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh      # install uv (Linux/macOS)
git clone https://github.com/pnnbao97/VieNeu-TTS.git
cd VieNeu-TTS

uv sync                                              # CPU / macOS minimal (ONNX Runtime, no torch)
# uv sync --extra cuda                               # NVIDIA GPU instead (~50x faster)

uv run python -m apps.openai_speech                  # starts the OpenAI-compatible server on :8000
```

### Option B — Docker

```bash
git clone https://github.com/pnnbao97/VieNeu-TTS.git
cd VieNeu-TTS
docker compose -f docker/docker-compose.yml --profile api-cpu up    # CPU (torch-free)
# docker compose -f docker/docker-compose.yml --profile api-gpu up  # NVIDIA GPU
```

### Point this repo at the server

In `.env`:

```bash
REUP_VIENEU_URL=http://localhost:8000    # or your server's host/LAN IP
REUP_VIENEU_API_KEY=                     # leave empty if the server has no auth
REUP_VIENEU_MODEL=vieneu-v3-turbo        # the v3 Turbo model id
```

⚠️ **Port conflict:** VieNeu's server listens on **8000** by default — the same
default as this repo's API (`REUP_PORT=8000`). Run them on different hosts, or
change one port (e.g. set `REUP_PORT=8001` here, or start VieNeu on another
port and point `REUP_VIENEU_URL` at it).

### Verify voices

`voices.yaml` voice values must exactly match the server's voice list:

```bash
curl -s http://localhost:8000/v1/voices
```

### Hardware notes

- **CPU** (torch-free, ONNX): RTF ≈ 0.5 (≈2× real-time) with fp32; `int8` is
  ~1.6× faster but needs AVX-VNNI.
- **GPU** (RTX 3060): RTF ≈ 0.02 batched, 16 concurrent streams.
- Prefer a GPU for bulk dubbing; a modern CPU is fine for a pilot.

If you'd rather not self-host, the hosted **VieNeu Cloud API**
(`https://api.vieneu.io`, OpenAI-compatible) works too — just point
`REUP_VIENEU_URL` and `REUP_VIENEU_API_KEY` at it.

---

## Quick start (pilot on the Mac)

```bash
git clone https://github.com/DatNguyen0203/chinese_to_vietnamese_video_reup.git
cd chinese_to_vietnamese_video_reup

cp .env.example .env            # fill DEEPSEEK_API_KEY, REUP_VIENEU_URL, TELEGRAM_*
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 0) verify FFmpeg can burn subtitles
ffmpeg -filters | grep subtitles      # must list the 'subtitles' filter

# 1) smoke-test the whole chain on a LOCAL file (no Douyin cookies needed,
#    publishes in dry-run). Needs DEEPSEEK_API_KEY + a reachable VieNeu server.
python -m spike.run_one /path/to/any/video.mp4 --voice male_soft_sell

# 2) compare ASR backends on one real Douyin clip (optional, per niche)
python -m spike.asr_ab "https://www.douyin.com/video/XXXX" --backend all --segment

# 3) run the API (control plane) and the worker
uvicorn app.main:app --reload --port 8000
python -m app.worker_entry
```

The API and the worker are **two separate long-running processes**:

- `uvicorn app.main:app` — HTTP control plane (enqueue videos, add accounts,
  health/stats, kill switch).
- `python -m app.worker_entry` — polling worker that reads `data/db/reup.db`
  every 5s and advances one video one stage at a time.

Both can also be started together via Docker:

```bash
docker compose up --build        # runs the API on :8000 and the worker
```

### First run via the API

Add a channel, pull its videos, and process one:

```bash
curl -X POST localhost:8000/api/channels \
  -H 'content-type: application/json' \
  -d '{"name":"demo","douyin_url":"https://www.douyin.com/user/XXXX","niche_id":1}'
curl -X POST "localhost:8000/api/ingest/1?limit=10"
curl -X POST localhost:8000/api/videos/1/process
```

The simplest way to drive a single video end-to-end (in the foreground, no API)
is `python -m spike.run_one <douyin_url | local_file> --voice <preset>`.

---

## Environment variables

All settings are read from `.env` (via `app/config.py`, which calls
`load_dotenv()` at import). `.env.example` is the canonical annotated source —
copy it and edit. `REUP_`-prefixed names always win over legacy aliases.

### Required to run a video

| Variable | Purpose |
|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek API key for translation |
| `REUP_VIENEU_URL` | VieNeu TTS base URL (e.g. `http://192.168.2.245:8001`) |
| `REUP_VIENEU_API_KEY` | VieNeu API key (omit if the server is open) |

### Required to publish (store platform tokens)

| Variable | Purpose |
|---|---|
| `REUP_TOKEN_KEY` | Fernet key that encrypts platform tokens at rest. Generate with `python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'` |
| `TIKTOK_CLIENT_KEY` / `TIKTOK_CLIENT_SECRET` | TikTok Login Kit / Content Posting API app |
| `FACEBOOK_APP_ID` / `FACEBOOK_APP_SECRET` | Meta app (only needed to mint a non-expiring Page token) |
| `REUP_YOUTUBE_CLIENT_ID` / `REUP_YOUTUBE_CLIENT_SECRET` | Google OAuth client (Web app) |
| `REUP_YOUTUBE_REDIRECT_URI` | Must match an authorized redirect URI (default `http://localhost:8080/oauth2callback`) |

### Optional / tuning

| Variable | Default | Purpose |
|---|---|---|
| `REUP_COOKIES_FILE` | `./cookies/douyin.txt` | Netscape-format Douyin cookies |
| `REUP_COOKIES_FROM_BROWSER` | — | `chrome`/`safari`/`edge`/`firefox`; fresher anti-bot tokens than a file |
| `REUP_ASR_BACKEND` | `whisper` | `whisper` \| `paraformer` \| `sensevoice` |
| `REUP_WHISPER_MODEL` | `large-v3` | faster-whisper model (downloaded on first use) |
| `REUP_FFMPEG_BIN` / `REUP_FFPROBE_BIN` | `ffmpeg` / `ffprobe` | point at a libass build if needed |
| `REUP_TARGET_W` / `REUP_TARGET_H` | 1080 / 1920 | output resolution |
| `REUP_VOICE_PRESETS` | `./voices.yaml` | voice preset file |
| `REUP_MAX_RETRIES` | 2 | retries before QUARANTINED |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | — | quarantine alerts |
| `REUP_API_TOKEN` | — | if set, `/api/*` requires `Authorization: Bearer <token>` |
| `REUP_TIMEZONE` | `Asia/Ho_Chi_Minh` | default timezone for `--at` |
| `REUP_LLM_TIMEOUT_S` / `REUP_LLM_ATTEMPTS` | 120 / 3 | translation timeout + retries |
| `REUP_TIKTOK_MODE` | `direct` | `direct` (Direct Post) \| `inbox` (Upload to Inbox draft) |

The **kill switch is DB-backed** (`POST /api/kill`), not an environment variable.

---

## Running a full flow (Douyin → published)

`spike.run_full_flow` launches the whole pipeline for one URL **in the
background** — one detached process per video, so several can run at once.
Progress is written to `data/logs/video_<id>.log` and the launcher streams it
live until the run finishes.

```bash
./.venv/bin/python -m spike.run_full_flow \
    --url "https://www.douyin.com/video/7XXXXXXXXXXXXXXX" \
    --platforms tiktok,youtube

# fire and forget (returns immediately), then check later
./.venv/bin/python -m spike.run_full_flow --url "..." --platforms facebook --no-tail
./.venv/bin/python -m spike.run_full_flow --jobs
./.venv/bin/python -m spike.run_full_flow --follow 12

# common options
#   --niche-id N / --voice-preset-id N   pick glossary + voice
#   --force                              re-run a video that already finished
#   --tail-timeout 7200                  stop following after N seconds (flow keeps running)
#   (omit --platforms to publish to every active account)
```

What you see while it runs:

```
11:55:04 INFO  flow | flow start video=8 status=QUEUED platforms=youtube
11:55:13 INFO  flow | flow done video=8 status=QUARANTINED in 8.8s
11:55:13 INFO  flow | __FLOW_RESULT__ status=QUARANTINED exit=1 elapsed=8.8
```

Every stage logs `video <id>: <from> -> <to> in Ns`, and the last line
(`__FLOW_RESULT__`) is the sentinel the launcher waits for. `Ctrl-C` on the
launcher only stops *watching*; the flow keeps running (`--follow <id>`
reattaches). `data/logs/video_<id>.pid` records pid, platforms, url and start time.

---

## Publishing accounts (TikTok / Facebook / YouTube)

Until platform apps are approved, publishing runs **dry-run**: the final MP4 plus
a `{title,caption,hashtags}` manifest land in `data/out/<platform>/` for manual
posting. Remove dry-run by storing a token on the account (`access_token_enc`
via `app.crypto.encrypt`).

Tokens are encrypted at rest with `REUP_TOKEN_KEY`. Store them with the spike
helpers (all need the venv: `./.venv/bin/python -m spike...`), or with the
generic `spike.add_account` (see below).

### Generic account CLI

```bash
python -m spike.add_account --platform tiktok --handle mytiktok --token ACT...
python -m spike.add_account --platform facebook --handle mypage --external-id PAGE_ID --token PAGE_TOKEN
python -m spike.add_account --platform instagram --handle myig --external-id IG_USER_ID --token IG_TOKEN
# --update edits an existing (platform, handle); --refresh-token, --niche-id,
# --voice-preset-id, --posts-per-day, --inactive also accepted.
```

### TikTok

Full step-by-step guide (developer app, domain verification, OAuth, audit):
[Setting up TikTok for programmatic upload](#setting-up-tiktok-for-programmatic-upload).

```bash
python -m spike.tiktok_auth --authorize          # open the URL, approve, copy redirect URL
python -m spike.tiktok_auth --code "<url>" --handle mytiktok
python -m spike.tiktok_auth --check --handle mytiktok
# REUP_TIKTOK_MODE=inbox (draft to the creator's inbox, no audit) | direct (audited app)
```

### Facebook Reels (Page only)

```bash
# 1) Graph API Explorer -> add pages_show_list, pages_read_engagement,
#    pages_manage_posts -> Generate Access Token -> copy it
# 2) list the Pages the token can post to
python -m spike.facebook_setup --token "<USER_TOKEN>"
# 3) store one Page (set FACEBOOK_APP_ID / FACEBOOK_APP_SECRET in .env first;
#    Page tokens minted from a long-lived token never expire)
python -m spike.facebook_setup --token "<USER_TOKEN>" --page-id 1471212792739145 --save
```

Facebook Reels limits: mp4, 9:16, ≥540×960, 24–60 fps, **3–90 seconds**.
A clip longer than 90 s is **auto-trimmed for Facebook only**: the publisher
writes `video_<id>_fb_trimmed.mp4` (fast `-c copy` remux at 88.5 s, re-encoded
precisely at 89.5 s if keyframes overshoot) and uploads that, leaving the
original render untouched for TikTok/YouTube. A clip shorter than 3 s is a
pipeline error and is rejected instead of posted.

### YouTube Shorts (Data API v3)

```bash
# 1) Google Cloud Console: create a project, enable "YouTube Data API v3"
# 2) OAuth consent screen -> External -> add your account as a test user
# 3) Credentials -> OAuth client ID -> Web application, authorized redirect URI:
#    http://localhost:8080/oauth2callback
# 4) put the client id/secret in .env, then:
python -m spike.youtube_auth --authorize --serve --handle mychannel
python -m spike.youtube_auth --check --handle mychannel   # refreshes + prints the channel
```

YouTube notes:

- Shorts must be **vertical and ≤ 180 s**; `#Shorts` is appended to the
  description automatically. Longer clips are **auto-trimmed to 178.5 s**
  (`video_<id>_yt_trimmed.mp4`, remux then precise re-encode if keyframes
  overshoot); the original render is left untouched for other platforms.
- `videos.insert` costs ~1,600 of the default **10,000 units/day** quota
  (~6 uploads/day). Request a quota increase for more.
- Access tokens last 1 h but are refreshed automatically from the stored
  refresh token (worker + `publish_now` both call `tokens.ensure_valid_token`).
- While the OAuth consent screen is in **Testing**, Google expires refresh
  tokens after **7 days** — publish the app (or use an Internal/Workspace app)
  for long-lived credentials.
- **`Error 403: access_denied` / "has not completed the Google verification
  process"** means the signed-in Google account is not an approved tester. Add
  it under *APIs & Services → OAuth consent screen → Audience → Test users*
  (up to 100 accounts), then re-run `--authorize`. Use an Incognito window so
  the browser doesn't silently pick a different Google account.

### Smoke-test any account with a local file

```bash
python -m spike.publish_now --list
python -m spike.publish_now --platform youtube --handle mychannel \
    --video data/out/video_5_fb.mp4 --title "Mẹo hay #Shorts" --hashtags "#shorts #xuhuong"
python -m spike.publish_now --platform facebook --handle "Sản Phẩm Thú Vị" \
    --video data/out/video_5_fb.mp4 --title "Mẹo hay" --caption "..." --hashtags "#reels"
```

---

## Setting up TikTok for programmatic upload

TikTok's Content Posting API has two posting modes, and the choice drives how
much setup you need:

| | Draft / Inbox (`video.upload`) | Direct Post (`video.publish`) |
|---|---|---|
| Where the video lands | TikTok app **Inbox / Drafts** (you tap Post manually) | Public feed automatically |
| Audit required? | ❌ No — works immediately in Sandbox | ✅ Yes (UX + domain audit, ~1–3 weeks) |
| Visibility before audit | n/a | forced `SELF_ONLY` (private) |
| `REUP_TIKTOK_MODE` | `inbox` | `direct` |

Recommendation: start with `inbox` (zero audit), then submit for audit when you
want hands-free public posting.

### Step 1 — Host Terms & Privacy Policy (domain verification)

TikTok requires a Terms of Service URL, Privacy Policy URL, and Web/Desktop URL,
all on a domain you can **verify**. Free subdomains (Notion `*.notion.site`, raw
GitHub gists `gist.githubusercontent.com`, free policy generators) fail "domain
ownership verification" because you can't upload a verification file to their
root.

Use **GitHub Pages** on your `username.github.io` domain:

1. Create a **public** repo (e.g. `terms`) with an `index.html` containing both
   policies (or separate `Terms-of-Service.md` / `Privacy-Policy.md` files).
2. **Settings → Pages →** deploy from branch `main` → site goes live at
   `https://<username>.github.io/terms/`.
3. In the TikTok Developer Portal, click **Verify URL properties** → select
   **URL prefix** → enter `https://<username>.github.io/terms/` → download the
   `tiktok-developers-site-verification.txt` file → commit it to the repo root →
   click **Verify**.
4. Paste `https://<username>.github.io/terms/` into the Terms of Service,
   Privacy Policy, and Web/Desktop URL fields.

The same verified URL can double as your OAuth redirect URI (Step 3).

### Step 2 — Create the app and get credentials

1. https://developers.tiktok.com → **Manage apps** → **Create app**.
2. Fill in the legal URLs from Step 1.
3. Open **App credentials** and copy the **Client Key** and **Client Secret**.

### Step 3 — Add products, scopes, and the redirect URI

1. **Products → Add products** → add both:
   - **Login Kit** (mandatory prerequisite)
   - **Content Posting API**
2. **Scopes → Add scopes** → add:
   - `video.upload` — Draft/Inbox (works pre-audit)
   - `video.publish` — Direct Post (requires audit)
   - `user.info.basic` — creator info (used by the auth helper + direct post)
3. Under **Login Kit → Redirect URIs**, add your redirect URI. It must **exactly
   match** `REUP_TIKTOK_REDIRECT_URI` — trailing slash included (e.g.
   `https://<username>.github.io/terms/`).

> If `video.upload` / `video.publish` don't appear in the scopes modal, save the
> Content Posting API product first (clear the "unsaved changes" banner), or add
> the Login Kit redirect URI — TikTok only unlocks the posting scopes once the
> products are actually saved.

### Step 4 — Sandbox vs Production

- **Sandbox**: instant, no audit. Your developer account (Org owner) is already
  authorized as a test account, so you can authorize your own TikTok account
  right away.
- **Production**: requires a passed audit for `video.publish`; without it Direct
  Post is forced to `SELF_ONLY`.

The mode toggle sits at the top of the portal. (Heads-up: on a monochrome /
grayscale monitor the red "Sandbox" banner is invisible and it's easy to
configure Production by accident.)

### Step 5 — Point this system at the app

In `.env`:

```bash
REUP_TIKTOK_CLIENT_KEY=...
REUP_TIKTOK_CLIENT_SECRET=...
REUP_TIKTOK_REDIRECT_URI=https://<username>.github.io/terms/   # exact match incl trailing slash
REUP_TIKTOK_MODE=inbox         # inbox (pre-audit) | direct (post-audit)
REUP_TIKTOK_PRIVACY=SELF_ONLY  # SELF_ONLY pre-audit; PUBLIC_TO_EVERYONE post-audit
```

### Step 6 — Authorize and store the account

```bash
python -m spike.tiktok_auth --authorize            # prints the login URL
# open it, log in as the target TikTok account, approve
python -m spike.tiktok_auth --code "<full redirect url>" --handle mytiktok
python -m spike.tiktok_auth --check --handle mytiktok
```

The helper builds

```
https://www.tiktok.com/v2/auth/authorize/?client_key=…&scope=user.info.basic,video.publish,video.upload&response_type=code&redirect_uri=…&state=…
```

exchanges the `code` at `https://open.tiktokapis.com/v2/oauth/token/`, and stores
the encrypted access + refresh tokens on a `DestinationAccount`
(`platform=tiktok`). The redirect URI does **not** need a running server — you
just copy the `code` parameter out of the address bar after TikTok bounces back.

Token lifetimes: access tokens last ~2 hours; refresh tokens ~180 days and
**rotate on every use** (persisted automatically in `app/tokens.py`). `--check`
verifies the stored token and prints the authorized identity.

### What the publisher does (under the hood)

`app/publish/tiktok.py`:

1. `POST /v2/post/publish/inbox/video/init/` (inbox) or
   `/v2/post/publish/video/init/` (direct)
2. PUT the file to the returned `upload_url` in **5 MiB chunks** with
   `Content-Range`
3. poll `POST /v2/post/publish/status/fetch/` until `PUBLISH_COMPLETE` /
   `SEND_TO_USER_INBOX`

Direct Post also sends `post_info` (title/caption/hashtags, `privacy_level`,
comment/duet/stitch and brand-content toggles); inbox mode sends only
`source_info` — the video lands in the app's Inbox for you to finish manually.

### Passing the audit for Direct Post (`video.publish`)

To publish publicly with no manual steps, TikTok's human review requires your
app's UX to:

- show the logged-in creator's nickname/avatar before posting
- offer a **non-defaulted privacy selector** from
  `/v2/post/publish/creator_info/query/` (never hardcode `PUBLIC_TO_EVERYONE`)
- expose toggles for comments, duets, stitches, and brand-content disclosure
- require explicit consent (music-usage confirmation) before posting
- poll `/v2/post/publish/status/fetch/` and show the result to the user

Submission: describe how each scope is used, upload a <50 MB screen recording of
the full flow, and **frame the app as a creator / SaaS tool** — submissions
described as a personal or internal script are auto-rejected. Review typically
takes 1–3 weeks.

---

## Scheduling the publish time (native, timezone-aware)

Pass the local wall-clock time plus the timezone; the program converts it to UTC
and hands it to the platform, so the publish happens **on Facebook/YouTube
servers** — your machine can be off.

```bash
# today (or tomorrow if 15:00 already passed) in Vietnam time
./.venv/bin/python -m spike.run_full_flow --url "..." --platforms facebook,youtube \
    --at "15:00" --timezone "Asia/Ho_Chi_Minh"

# explicit date, or a different timezone
./.venv/bin/python -m spike.run_full_flow --url "..." --platforms youtube \
    --at "2026-11-20 15:00" --timezone "Asia/Ho_Chi_Minh"
```

| Platform | Native scheduling | How |
|---|---|---|
| **Facebook Reels** | ✅ | `video_state=SCHEDULED` + `scheduled_publish_time` (unix). Meta requires **≥10 min** and ≤75 days of lead time. |
| **YouTube Shorts** | ✅ | `status.publishAt` (ISO 8601 Z) — forces `privacyStatus=private` at upload, then YouTube flips it to public at that time. ≥2 min lead. |
| **TikTok** | ❌ | Content Posting API has no scheduled publish (and inbox mode certainly doesn't). The clip still lands in your TikTok inbox; schedule it in the app. |

Notes:

- `--at` is validated before launch: a past time (or unknown timezone) exits
  immediately instead of publishing by surprise. A time-only `--at` that has
  already passed today rolls to tomorrow.
- The target time is stored on the video (`video.publish_scheduled_at`, UTC) and
  shown by `--jobs`; posts recorded as `SCHEDULED` (video status `SCHEDULED`)
  so the DB never claims something is live when it is queued.
- If the flow finishes *after* the scheduled time, the store treats it as
  "publish now" instead of asking the platform for a past timestamp.
- A schedule that is **too close** to be accepted (under the platform's minimum
  lead) no longer fails the post — the publisher logs a warning and publishes
  right away instead. Late renders still go live; only the timing is lost.
- `REUP_TIMEZONE` sets the default when `--timezone` is omitted.

---

## Batch scheduling (many videos from a CSV)

`spike.run_batch` reads a CSV (or JSON) manifest and launches one detached flow
per row:

```bash
./.venv/bin/python -m spike.run_batch --example > data/batch.csv   # starter file
./.venv/bin/python -m spike.run_batch --manifest data/batch.csv --dry-run
./.venv/bin/python -m spike.run_batch --manifest data/batch.csv
```

```csv
url,at,platforms,niche_id,voice_preset_id
https://www.douyin.com/video/7627045153513493499,2026-11-21 16:00,tiktok|facebook|youtube,,
https://v.douyin.com/abcDEF/,16:00,,,
```

- `at` accepts `HH:MM` (today/tomorrow) or `YYYY-MM-DD HH:MM` for **any future
  date**; blank = publish as soon as it renders. One `--timezone` applies to all.
- `platforms` is separated by `|` (or `;`) so it stays CSV-safe; blank = all active.
- **Duplicate handling** happens before anything launches:
  - URLs repeated *inside* the manifest — prompts "keep how many copies?" (1..N/all).
  - URLs whose **Douyin id was already uploaded** — prints the prior video id +
    status and asks whether to reup; `skip` by default in non-interactive shells.
  - Non-interactive policies: `--dup-within keep-first|keep-all`,
    `--dup-history skip|reup`, and `--yes` to never prompt.
- Bad rows (past date, unknown platform) are reported and skipped; the rest still
  launches. Follow progress with `python -m spike.run_full_flow --jobs`.

---

## Recovering a partially failed publish

A video is marked `SCHEDULED`/`PUBLISHED` when *any* platform succeeds, so a
video can look done while TikTok or YouTube never posted. `spike.retry_posts`
re-runs only the failed platforms, reusing the stored copy and leaving
successful posts untouched:

```bash
./.venv/bin/python -m spike.retry_posts --list-failed
./.venv/bin/python -m spike.retry_posts --source-id 7607011935167727732 --platforms tiktok,youtube
./.venv/bin/python -m spike.retry_posts --video-id 8 --at "17:00"    # or --now / --dry-run
```

It reuses the video's future publish time by default and refreshes
TikTok/YouTube tokens first.

---

## Configuration: voices & glossary

**Voices** (`voices.yaml`) — narration presets assigned per destination account.
`voice` values must be exact IDs/names from `GET {REUP_VIENEU_URL}/v1/voices`
(the server rejects unknown voices). Sync them into the DB after editing:

```bash
curl -X POST localhost:8000/api/presets/sync
```

**Glossary** (`glossary/<niche>.yaml`) — per-niche Chinese→Vietnamese term maps
injected into the translation prompt so brand/product names survive even when
ASR mangles them. Create one file per niche, named after the niche:

```yaml
name: beauty
terms:
  "面膜": "mặt nạ"
  "直播间": "livestream"
```

Create the niche itself via `POST /api/niches` (name must match the file stem),
then reference `niche_id` on the channel, account, or `--niche-id`.

---

## ASR notes

- Default `REUP_ASR_BACKEND=whisper` (faster-whisper, word timestamps built in).
- `paraformer` / `sensevoice` need `pip install funasr`; Paraformer-zh is usually
  the most accurate for Mandarin and includes word timestamps. SenseVoice-small
  does **not** return word-level timing with this harness — use whisper or
  paraformer for timestamped output.
- Run `python -m spike.asr_ab "<url>" --backend all --segment` to decide per niche.
- The first whisper run downloads the model (default `large-v3`) to the local
  cache; later runs are instant.

---

## Fonts & FFmpeg

Subtitle burn-in needs an FFmpeg build **with libass** and a Vietnamese-capable
font (e.g. Noto Sans) in `fonts/`. Verify:

```bash
ffmpeg -filters | grep subtitles      # must list the 'subtitles' filter
```

If missing, install a libass-enabled build. On macOS `ffmpeg-full` is keg-only;
its binaries live under `$(brew --prefix ffmpeg-full)/bin` — point
`REUP_FFMPEG_BIN`/`REUP_FFPROBE_BIN` there. The renderer raises a clear error
instead of silently producing a video without subs.

---

## Project layout

```
app/                 application (FastAPI control plane + pipeline)
  main.py            FastAPI routes (channels, videos, accounts, stats, kill switch)
  worker.py          polling orchestrator + state machine (STAGE_FN)
  worker_entry.py    worker entry: python -m app.worker_entry
  ingest.py          yt-dlp channel listing + download, iesdouyin fallback (cookies)
  asr.py             Whisper / Paraformer / SenseVoice adapters (word timestamps)
  segment.py         word rows -> semantic beats (LLM, midpoint boundaries)
  translate.py       DeepSeek client: boundaries, per-beat translate, rewrite
  dub.py             per-beat TTS + 0.85–1.15x fit + per-segment caching
  subtitles.py       ASS subtitles with Vietnamese diacritics
  edit.py            FFmpeg render (audio replace, burn, 9:16, cover)
  qc.py              automated quality gates
  publish/           TikTok / Facebook / Instagram / YouTube / dry-run publishers
  tts/               TTS provider interface (vieneu, cloud placeholder)
  config.py          all env-driven settings (load_dotenv)
  db.py              SQLite (WAL) engine + idempotent column migrations
  crypto.py          Fernet token encryption/decryption
  flow_runner.py     detached per-video process (writes __FLOW_RESULT__ sentinel)
  schedule.py        local wall-clock + IANA tz -> platform UTC payloads
  models.py          SQLAlchemy models
spike/               CLI/ops helper scripts (not imported by the app)
  run_full_flow.py   launch one flow in the background (+ --jobs/--follow)
  run_one.py         foreground end-to-end run (dry-run), local file or URL
  run_batch.py       batch launcher from CSV/JSON manifest
  retry_posts.py     re-run failed platforms only
  asr_ab.py          ASR backend A/B comparison
  add_account.py     add/update a destination account with encrypted tokens
  tiktok_auth.py / youtube_auth.py / facebook_setup.py   OAuth helpers
  publish_now.py     smoke-test publishing a local file
tests/               pytest suite (offline: fake LLM, in-memory SQLite)
glossary/            per-niche Chinese->Vietnamese term maps
voices.yaml          narration voice presets
docker-compose.yml   api + worker services
data/                runtime artifacts (gitignored): db, videos, audio, out, logs
```

Key modules:

| Module | Role |
|---|---|
| `app/ingest.py` | yt-dlp channel listing + download (cookies) |
| `app/asr.py` | Whisper / Paraformer / SenseVoice adapters (word timestamps) |
| `app/segment.py` | word rows → semantic beats (LLM, midpoint boundaries) |
| `app/translate.py` | DeepSeek client: boundaries, per-beat translate, rewrite |
| `app/tts/vieneu.py` | VieNeu OpenAI-compatible client |
| `app/dub.py` | per-beat TTS + 0.85–1.15× fit, timeline placement + per-segment caching |
| `app/subtitles.py` | ASS subtitles with Vietnamese diacritics |
| `app/edit.py` | FFmpeg render (audio replace, burn, 9:16, cover) |
| `app/qc.py` | automated quality gates |
| `app/publish/*` | TikTok / Facebook / YouTube / dry-run |
| `app/worker.py` | polling orchestrator + state machine |
| `app/stats.py` | dashboard aggregations |

---

## Tests

```bash
pytest -q                    # whole suite
pytest tests/test_dub.py     # single file
```

The suite runs fully offline: fake LLM, in-memory SQLite, no model downloads or
network calls. There is no linter/formatter/typechecker configured in this repo.

---

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| `yt-dlp failed ... no info returned` | Douyin anti-bot. Freshen cookies: set `REUP_COOKIES_FROM_BROWSER=chrome` (after logging into douyin.com in that browser) or update `cookies/douyin.txt`. |
| Download falls back to the iesdouyin share-page parser | Normal when yt-dlp is blocked; if it also fails, cookies are stale. |
| `no_voice_configured` at the dub stage | No voice set. Add a preset in `voices.yaml`, sync via `POST /api/presets/sync`, and set `voice_preset_id` on the account/video. |
| TTS `HTTP 4xx` / rejected voice | `voice` in `voices.yaml` must exactly match `GET {REUP_VIENEU_URL}/v1/voices`. |
| `REUP_TOKEN_KEY is not set` | Generate a Fernet key and put it in `.env` before storing tokens. |
| `token_refresh_failed` in publish | Re-run the platform's auth helper (`--authorize` + `--code`/`--check`). |
| Subtitle burn-in fails / no subs | FFmpeg lacks libass. See [Fonts & FFmpeg](#fonts--ffmpeg). |
| Video ends `QUARANTINED` | Inspect `data/logs/video_<id>.log` (and the Telegram alert). Retry with `--force`. |
| `--at` in the past exits immediately | Intended. Use a future time, or omit `--at` to publish now. |
| Push/publish nothing happened | Likely dry-run (no token stored). Check `POST /api/accounts` for `has_token`; output lands in `data/out/<platform>/`. |
| Google OAuth `403 access_denied` | Add the account as a tester (see YouTube notes). |
| TikTok OAuth `client_key` / `unauthorized_client` | Usually a Sandbox/Production mismatch (you configured the wrong mode), a redirect-URI mismatch (must match `REUP_TIKTOK_REDIRECT_URI` exactly, incl. trailing slash), or the scope isn't enabled under Content Posting API. See [Setting up TikTok](#setting-up-tiktok-for-programmatic-upload). |
| TikTok `init failed` / `upload chunk … failed` | Transient network errors are retried automatically; a persistent failure is usually an expired token — re-run `spike.tiktok_auth --authorize` + `--code` + `--check`. |
| TikTok posts land `SELF_ONLY`/private | Expected for unaudited apps in Direct Post mode. Use `REUP_TIKTOK_MODE=inbox` (drafts) or pass the audit for `PUBLIC_TO_EVERYONE`. |

For API reference, hit `http://localhost:8000/docs` (FastAPI auto-generated).
