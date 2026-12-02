# AGENTS.md

Chinese → Vietnamese video reup pipeline: Douyin ingest → Whisper ASR → DeepSeek
translate → VieNeu TTS dub → FFmpeg edit (subs, 9:16) → QC → publish to
TikTok / Facebook Reels / YouTube Shorts. Standalone FastAPI + polling worker.
Long usage docs live in `README.md`; this file only records things an agent
would otherwise get wrong.

## Commands

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

uvicorn app.main:app --reload --port 8000   # API (control plane)
python -m app.worker_entry                  # polling worker (see gotcha below)

pytest -q                                   # single file: pytest tests/test_dub.py

# Full end-to-end run for one URL (spawns a detached per-video process):
./.venv/bin/python -m spike.run_full_flow --url "https://www.douyin.com/video/..." \
    --platforms tiktok,youtube
./.venv/bin/python -m spike.run_full_flow --jobs      # list/status of runs
```

- There is **no linter, formatter, typechecker, or build config**. No
  `pyproject.toml` / `setup.cfg` / `Makefile`. `requirements.txt` is the only
  manifest. Don't invent `ruff`/`mypy`/`lint` commands.
- Two long-running processes: the API (`app.main`) and the worker. The worker
  polls `data/db/reup.db` every 5s and advances one video one stage at a time.

## Architecture / entry points

- `app/` = the application. `spike/` = CLI/ops helper scripts (auth, one-off
  runs, batch scheduling), NOT imported by the app or API.
- Pipeline state machine lives in `app/worker.py` (`STAGE_FN`):
  `QUEUED → DOWNLOADED → TRANSCRIBED → TRANSLATED → DUBBED → EDITED → PASSED →
  PUBLISHED`, with retry ×`MAX_RETRIES` → `QUARANTINED`.
- `app/flow_runner.py` is the detached backend process that `spike/run_full_flow.py`
  spawns (one per video). Its last log line is the `__FLOW_RESULT__` sentinel the
  launcher tails. `Ctrl-C` on the launcher only stops tailing; the flow keeps running.
- The worker entry point is **`python -m app.worker_entry`**. The docstring in
  `app/worker_entry.py` says `python -m app.worker`, but `app/worker.py` has no
  `__main__` block, so `python -m app.worker` does nothing.
- Publishers are behind `app/publish/base.py:get_publisher()`. An account with no
  stored token uses `DryRunPublisher` (writes to `data/out/<platform>/`); only
  accounts with `access_token_enc` count as "really published".

## Config & env

- All settings are env-driven and read in `app/config.py` (calls `load_dotenv()`
  at import). Copy `.env.example` → `.env`; `.env` is gitignored.
- `REUP_`-prefixed names win over legacy `YOUTUBE_*` / `TIKTOK_*` fallbacks (a
  stale shell export would otherwise override `.env`, since dotenv never
  replaces already-set vars).
- `REUP_TOKEN_KEY` is **required** to store/decrypt platform tokens;
  `app/crypto.py` raises `RuntimeError` if it's unset. Generate with
  `python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`.
- The kill switch is **DB-backed** (`POST /api/kill`), not an env var.

## Data & DB

- SQLite at `data/db/reup.db` (WAL mode). `init_db()` (worker `loop()` + FastAPI
  `lifespan`) calls `create_all()` plus an idempotent column-add migration in
  `app/db.py:_ADDED_COLUMNS`. There is no migration framework — a new column on
  an existing table must be added to `_ADDED_COLUMNS` or it won't exist in
  existing DBs.
- `data/` (videos, audio, out, quarantine, logs, db) and `cookies/*.txt` are
  gitignored and regenerated at runtime.

## External services / gotchas

- **VieNeu TTS** is an external server (`REUP_VIENEU_URL`, OpenAI-compatible).
  The `dub` stage fails without it. Voice names in `voices.yaml` must exactly
  match `GET {REUP_VIENEU_URL}/v1/voices`.
- **FFmpeg must be built with libass** for subtitle burn-in. `REUP_FFMPEG_BIN`
  can point at a keg-only `ffmpeg-full` (`$(brew --prefix ffmpeg-full)/bin`).
- ASR downloads the Whisper model (`large-v3` by default) on first use;
  `paraformer`/`sensevoice` backends require a separate `pip install funasr`.
- Publishing stays **dry-run** until real platform tokens are stored via the
  `spike/*_auth` helpers. Platform auto-trim rules (FB ≤90s, YT ≤180s) are
  enforced in `app/publish/`.

## Tests

- `pytest -q` runs fully offline: fake LLM, in-memory SQLite, no model downloads
  or network. No `conftest.py`; tests import `app.*` directly.
