# Chinese → Vietnamese Video Reup

Automated pipeline: monitor Douyin channels → download → Chinese ASR → segment
into sentence beats → DeepSeek translation (sales-tone Vietnamese) → VieNeu TTS
per beat → sync each dub segment to its original window → FFmpeg (strip audio,
burn subtitles, 9:16, cover overlays) → quality gates → publish to TikTok /
Facebook Reels / YouTube Shorts → dashboard.

Reuses the VieNeu TTS server from `mrai_video_mixer_tool` over its
OpenAI-compatible speech API. This project is standalone; it does not modify the
existing project.

## Quick start (pilot on the M1)

```bash
cp .env.example .env            # fill DEEPSEEK_API_KEY, REUP_VIENEU_URL, TELEGRAM_*
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 1) phase-0 spike: compare ASR backends on one real clip
python -m spike.asr_ab "https://www.douyin.com/video/XXXX" --backend all --segment

# 2) run the API (control plane) and the worker
uvicorn app.main:app --reload --port 8000
python -m app.worker_entry
```

Add a channel, pull videos, and process them:

```bash
curl -X POST localhost:8000/api/channels \
  -H 'content-type: application/json' \
  -d '{"name":"demo","douyin_url":"https://www.douyin.com/user/XXXX","niche_id":1}'
curl -X POST "localhost:8000/api/ingest/1?limit=10"
curl -X POST localhost:8000/api/videos/1/process
```

Until TikTok/FB/YouTube apps are approved, publishing runs **dry-run**: the
final MP4 + `{title,caption,hashtags}` manifest land in `data/out/<platform>/`
for manual posting. Remove dry-run by storing a decrypted access token on the
account (`access_token_enc` via `app.crypto.encrypt`).

## Publishing accounts (TikTok / Facebook)

Tokens are encrypted at rest with `REUP_TOKEN_KEY`; store them with the spike
helpers (both need the venv: `./.venv/bin/python -m spike...`).

```bash
# --- TikTok ---
python -m spike.tiktok_auth --authorize          # open the URL, approve, copy redirect URL
python -m spike.tiktok_auth --code "<url>" --handle mytiktok
python -m spike.tiktok_auth --check --handle mytiktok
# REUP_TIKTOK_MODE=direct (audited app) | inbox (draft to the creator's inbox)

# --- Facebook Reels (Page only) ---
# 1) Graph API Explorer -> add pages_show_list, pages_read_engagement,
#    pages_manage_posts -> Generate Access Token -> copy it
# 2) list the Pages the token can post to
python -m spike.facebook_setup --token "<USER_TOKEN>"
# 3) store one Page (Page tokens minted from a long-lived token never expire,
#    so set FACEBOOK_APP_ID / FACEBOOK_APP_SECRET in .env first)
python -m spike.facebook_setup --token "<USER_TOKEN>" --page-id 1471212792739145 --save

# --- YouTube Shorts (Data API v3) ---
# 1) Google Cloud Console: create a project, enable "YouTube Data API v3"
# 2) OAuth consent screen -> External -> add your account as a test user
# 3) Credentials -> OAuth client ID -> Web application, authorized redirect URI:
#    http://localhost:8080/oauth2callback
# 4) put the client id/secret in .env, then:
python -m spike.youtube_auth --authorize --serve --handle mychannel
python -m spike.youtube_auth --check --handle mychannel   # refreshes + prints the channel

# --- smoke-test any account with a local file ---
python -m spike.publish_now --list
python -m spike.publish_now --platform youtube --handle mychannel \
    --video data/out/video_5_fb.mp4 --title "Mẹo hay #Shorts" --hashtags "#shorts #xuhuong"
python -m spike.publish_now --platform facebook --handle "Sản Phẩm Thú Vị" \
    --video data/out/video_5_fb.mp4 --title "Mẹo hay" --caption "..." --hashtags "#reels"
```

Facebook Reels limits: mp4, 9:16, ≥540×960, 24–60 fps, **3–90 seconds**.
A clip longer than 90 s is **auto-trimmed for Facebook only**: the publisher
writes `video_<id>_fb_trimmed.mp4` (fast `-c copy` remux at 88.5 s, re-encoded
precisely at 89.5 s if keyframes overshoot) and uploads that, leaving the
original render untouched for TikTok/YouTube. A clip shorter than 3 s is a
pipeline error and is rejected instead of posted.

YouTube notes:
- Shorts must be **vertical and ≤ 180 s**; `#Shorts` is appended to the
  description automatically. Longer clips are **auto-trimmed to 178.5 s**
  (`video_<id>_yt_trimmed.mp4`, remux then precise re-encode if keyframes
  overshoot) and the original render is left untouched for other platforms.
- `videos.insert` costs ~1,600 of the default **10,000 units/day** quota
  (~6 uploads/day). Request a quota increase for more.
- Access tokens last 1 h but are refreshed automatically from the stored
  refresh token (worker + `publish_now` both call `tokens.ensure_valid_token`).
- While the OAuth consent screen is in **Testing**, Google expires refresh
  tokens after **7 days** — publish the app (or use an Internal/Workspace app)
  for long-lived credentials.
- **`Error 403: access_denied` / "has not completed the Google verification
  process"** means the Google account you signed in with is not an approved
  tester. Add it under *APIs & Services → OAuth consent screen → Audience →
  Test users* (up to 100 accounts), then re-run `--authorize`. Use an Incognito
  window so the browser doesn't silently pick a different Google account.

## Running a full flow (Douyin → published)

`spike.run_full_flow` launches the whole pipeline for one URL **in the
background** — one detached process per video, so several can run at once.
Progress is written to `data/logs/video_<id>.log` and the launcher streams it
live until the run finishes.

```bash
# download -> ASR -> translate -> TTS dub -> edit -> QC -> publish, following the log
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
11:55:04 INFO  flow | source url: https://www.douyin.com/video/...
11:55:04 INFO  app.worker | video 8: QUEUED (stage=-)
11:55:05 WARNING app.ingest | yt-dlp failed for ...: no info returned
11:55:13 INFO  flow | flow done video=8 status=QUARANTINED in 8.8s
11:55:13 INFO  flow | __FLOW_RESULT__ status=QUARANTINED exit=1 elapsed=8.8
```

Every stage logs `video <id>: <from> -> <to> in Ns`, publishers log upload
speed, and the last line (`__FLOW_RESULT__`) is the sentinel the launcher waits
for. `Ctrl-C` on the launcher only stops *watching*; the flow keeps running
(`--follow <id>` reattaches). `data/logs/video_<id>.pid` records pid, platforms,
url and start time.

### Scheduling the publish time (native, timezone-aware)

Pass the local wall-clock time plus the timezone; the program converts it to
UTC and hands it to the platform, so the publish happens **on Facebook/YouTube
servers** — your machine can be off.

```bash
# today (or tomorrow if 15:00 already passed) in Vietnam time
./.venv/bin/python -m spike.run_full_flow --url "..." --platforms facebook,youtube \
    --at "15:00" --timezone "Asia/Ho_Chi_Minh"

# explicit date, or a different timezone
./.venv/bin/python -m spike.run_full_flow --url "..." --platforms youtube \
    --at "2026-11-20 15:00" --timezone "Asia/Ho_Chi_Minh"
./.venv/bin/python -m spike.run_full_flow --url "..." --at "09:30" --timezone "Europe/Berlin"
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
  lead: ~10 min for Meta, ~2 min for YouTube) no longer fails the post — the
  publisher logs a warning and publishes right away instead. Late renders still
  go live; only the timing is lost.
- `REUP_TIMEZONE` sets the default when `--timezone` is omitted.

## Batch scheduling (many videos from a CSV)

`spike.run_batch` reads a CSV (or JSON) manifest and launches one detached flow
per row — ideal for compiling the day's list up front:

```bash
./.venv/bin/python -m spike.run_batch --example > data/batch.csv   # starter file
./.venv/bin/python -m spike.run_batch --manifest data/batch.csv --dry-run
./.venv/bin/python -m spike.run_batch --manifest data/batch.csv
```

```csv
url,at,platforms,niche_id,voice_preset_id
https://www.douyin.com/video/7627045153513493499,2026-11-21 16:00,tiktok|facebook|youtube,,
https://v.douyin.com/abcDEF/,16:00,,,
https://www.douyin.com/video/7627045153513493500,2026-11-22 09:30,youtube,,
```

- `at` accepts `HH:MM` (today/tomorrow) or `YYYY-MM-DD HH:MM` for **any future
  date**; blank = publish as soon as it renders. One `--timezone` applies to all.
- `platforms` is separated by `|` (or `;`) so it stays CSV-safe; blank = all active.
- **Duplicate handling** happens before anything launches:
  - URLs repeated *inside* the manifest — prompts "keep how many copies?" (1..N/all);
    every kept copy after the first gets its own `video` row.
  - URLs whose **Douyin id was already uploaded** — prints the prior video id +
    status and asks whether to reup; `skip` by default in non-interactive shells.
  - Non-interactive policies: `--dup-within keep-first|keep-all`,
    `--dup-history skip|reup`, and `--yes` to never prompt.
- Bad rows (past date, unknown platform) are reported and skipped; the rest of
  the batch still launches. Follow progress with
  `python -m spike.run_full_flow --jobs`.


## Recovering a partially failed publish

A video is marked `SCHEDULED`/`PUBLISHED` when *any* platform succeeds, so a
video can look done while TikTok or YouTube never posted. `spike.retry_posts`
re-runs only the failed platforms, reusing the stored copy and leaving the
successful posts untouched:

```bash
./.venv/bin/python -m spike.retry_posts --list-failed
./.venv/bin/python -m spike.retry_posts --source-id 7607011935167727732 --platforms tiktok,youtube
./.venv/bin/python -m spike.retry_posts --video-id 8 --at "17:00"    # or --now / --dry-run
```

It reuses the video's future publish time by default (so YouTube lands in the
same slot as a scheduled Facebook reel) and refreshes TikTok/YouTube tokens
first.

## Pipeline states

```
QUEUED → DOWNLOADED → TRANSCRIBED → TRANSLATED → DUBBED → EDITED → PASSED → PUBLISHED
                                    └── any error → retry ×2 → QUARANTINED (+ Telegram alert)
```

## Key modules

| Module | Role |
|---|---|
| `app/ingest.py` | yt-dlp channel listing + download (cookies) |
| `app/asr.py` | Whisper / Paraformer / SenseVoice adapters (word timestamps) |
| `app/segment.py` | word rows → semantic beats (LLM, midpoint boundaries) |
| `app/translate.py` | DeepSeek client: boundaries, per-beat translate, rewrite |
| `app/tts/vieneu.py` | VieNeu OpenAI-compatible client |
| `app/dub.py` | per-beat TTS + 0.85–1.15× fit, timeline placement (segments keep their original start, silent bed spans the whole video) and per-segment caching so a retry resumes instead of re-synthesizing |
| `app/subtitles.py` | ASS subtitles with Vietnamese diacritics |
| `app/edit.py` | FFmpeg render (audio replace, burn, 9:16, cover) |
| `app/qc.py` | automated quality gates |
| `app/publish/*` | TikTok / Facebook / YouTube / dry-run |
| `app/worker.py` | polling orchestrator + state machine |
| `app/stats.py` | dashboard aggregations |

## ASR notes

- Default `REUP_ASR_BACKEND=whisper` (faster-whisper, word timestamps).
- `paraformer` / `sensevoice` need `pip install funasr`; Paraformer-zh is usually
  the most accurate for Mandarin and includes word timestamps. Run the spike to
  decide per niche.

## Fonts and FFmpeg

Subtitle burn-in needs an FFmpeg build **with libass** and a Vietnamese-capable
font (e.g. Noto Sans) in `fonts/`. Verify:

```bash
ffmpeg -filters | grep subtitles      # must list the 'subtitles' filter
```

If missing, install a libass-enabled build (e.g. homebrew-core ffmpeg); the
renderer raises a clear error instead of silently producing a video without subs.

## Tests

```bash
pytest -q
```
