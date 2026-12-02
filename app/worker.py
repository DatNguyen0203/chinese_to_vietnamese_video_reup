"""Pipeline orchestrator: one polling worker, idempotent stage transitions.

State machine:
  QUEUED -> DOWNLOADED -> TRANSCRIBED -> TRANSLATED -> DUBBED
         -> EDITED -> PASSED -> PUBLISHED
  any failure -> retry up to MAX_RETRIES -> QUARANTINED (alert)
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from . import alerts, asr, config, copywriting, dub, edit, ingest, qc, segment, subtitles, tokens, translate
from .db import Session, init_db
from .media import probe_duration
from .models import DestinationAccount, Niche, Post, Video
from .publish.base import get_publisher
from .schedule import as_utc, to_iso8601_z
from .tts.base import get_provider
from .voices import load_presets

log = logging.getLogger(__name__)
PROCESSABLE = ("QUEUED", "DOWNLOADED", "TRANSCRIBED", "TRANSLATED", "DUBBED", "EDITED", "PASSED")


def _llm() -> translate.DeepSeekClient:
    return translate.DeepSeekClient()


def _fail(db, video: Video, reason: str) -> None:
    video.error = reason
    video.retries += 1
    if video.retries >= config.MAX_RETRIES:
        video.status = "QUARANTINED"
        video.quarantine_reason = reason
        alerts.alert_quarantine(video.id, [reason])
    db.commit()


def _parsed(video: Video, field: str) -> list[dict]:
    return json.loads(getattr(video, field) or "[]")


# --- stages -----------------------------------------------------------------

def do_download(db, video: Video) -> None:
    video.stage = "download"
    db.commit()
    try:
        path = ingest.download(video.url)
    except Exception as exc:  # noqa: BLE001 - keep failure code, preserve reason
        raise RuntimeError(f"download_failed: {exc}") from exc
    video.raw_path = str(path)
    video.duration = probe_duration(path)
    video.status = "DOWNLOADED"
    db.commit()


def do_asr(db, video: Video) -> None:
    video.stage = "asr"
    db.commit()
    words = asr.transcribe(video.raw_path, language="zh")
    problems = qc.gate_transcript(words)
    if problems:
        raise RuntimeError(",".join(problems))
    video.transcript_json = json.dumps(words, ensure_ascii=False)
    video.status = "TRANSCRIBED"
    db.commit()


def do_translate(db, video: Video) -> None:
    video.stage = "segment_translate"
    db.commit()
    words = _parsed(video, "transcript_json")
    llm = _llm()
    beats = segment.segment_words(words, llm)
    niche = db.get(Niche, video.niche_id) if video.niche_id else None
    glossary = translate.load_glossary(niche.name if niche else None)
    vi_texts = llm.translate_beats(beats, glossary)
    problems = qc.gate_translation(vi_texts)
    if problems:
        raise RuntimeError(",".join(problems))
    video.beats_json = json.dumps(beats, ensure_ascii=False)
    video.translation_json = json.dumps(
        [{"start": b["start"], "end": b["end"], "vi_text": t} for b, t in zip(beats, vi_texts)],
        ensure_ascii=False,
    )
    video.cost_usd = (video.cost_usd or 0.0) + llm.cost_usd
    video.status = "TRANSLATED"
    db.commit()


def do_dub(db, video: Video) -> None:
    video.stage = "tts"
    db.commit()
    beats = _parsed(video, "beats_json")
    trans = json.loads(video.translation_json or "[]")
    vi_texts = [t["vi_text"] for t in trans]
    preset = None
    if video.voice_preset_id:
        from .models import VoicePreset

        preset = db.get(VoicePreset, video.voice_preset_id)
    if preset:
        provider_name, voice = preset.provider, preset.voice
    else:
        presets = load_presets()
        cfg = presets.get(next(iter(presets), ""), {})
        provider_name, voice = cfg.get("provider", "vieneu"), str(cfg.get("voice", ""))
    if not voice:
        raise RuntimeError("no_voice_configured")
    provider = get_provider(provider_name or "vieneu")
    workdir = Path(config.AUDIO_DIR) / f"video_{video.id}"
    llm = _llm()
    result = dub.build_dub(beats, vi_texts, provider, voice, llm, workdir,
                           total_duration=video.duration)
    dub_sec = probe_duration(result["path"])
    problems = qc.gate_duration(dub_sec, video.duration or 0)
    if problems:
        raise RuntimeError(",".join(problems))
    video.dub_audio_path = result["path"]
    video.cost_usd = (video.cost_usd or 0.0) + llm.cost_usd
    video.status = "DUBBED"
    db.commit()


def do_edit(db, video: Video) -> None:
    video.stage = "edit"
    db.commit()
    segs = _parsed(video, "translation_json")
    ass = subtitles.build_ass(segs, Path(config.OUT_DIR) / f"video_{video.id}.ass")
    out = Path(config.OUT_DIR) / f"video_{video.id}.mp4"
    edit.render(video.raw_path, video.dub_audio_path, ass, out)
    video.subtitles_path = str(ass)
    video.final_path = str(out)
    video.status = "EDITED"
    db.commit()


def do_gate(db, video: Video) -> None:
    video.stage = "gate"
    db.commit()
    problems = qc.gate_output(video.final_path)
    if problems:
        raise RuntimeError(",".join(problems))
    video.status = "PASSED"
    db.commit()


def _target_accounts(db, platforms: list[str] | None = None) -> list[DestinationAccount]:
    """Active accounts, optionally narrowed to the platforms a flow asked for."""
    query = db.query(DestinationAccount).filter_by(active=True)
    if platforms:
        query = query.filter(DestinationAccount.platform.in_(platforms))
    return query.order_by(DestinationAccount.id).all()


def do_publish(db, video: Video, platforms: list[str] | None = None) -> None:
    video.stage = "publish"
    db.commit()
    if alerts.kill_switch_active(db):
        raise RuntimeError("kill_switch_active")
    accounts = _target_accounts(db, platforms)
    if not accounts:
        scope = f" for platforms={','.join(platforms)}" if platforms else ""
        raise RuntimeError(f"no_active_destination_account{scope}")
    log.info("video %s: publishing to %s", video.id,
             ", ".join(f"{a.platform}:{a.handle}" for a in accounts))
    segs = _parsed(video, "translation_json")
    transcript_vi = " ".join(s.get("vi_text") or s.get("text", "") for s in segs)
    niche = db.get(Niche, video.niche_id) if video.niche_id else None
    llm = _llm()
    copy = copywriting.generate_copy(llm, transcript_vi, niche.name if niche else None)
    # Native platform scheduling: the launcher stores the target time (UTC) on
    # the video; a time that has already passed means "publish now".
    scheduled_at = as_utc(video.publish_scheduled_at)
    if scheduled_at is not None:
        if scheduled_at <= datetime.now(timezone.utc):
            log.info("video %s: scheduled time %s already passed; publishing now",
                     video.id, to_iso8601_z(scheduled_at))
            scheduled_at = None
        else:
            log.info("video %s: platforms that support it will publish at %s",
                     video.id, to_iso8601_z(scheduled_at))
    # Accounts without a token get the DryRunPublisher, which always succeeds.
    # Those must not be able to mask a real platform failure, so only accounts
    # with credentials count towards "did anything actually go live".
    real_accounts = [a for a in accounts if a.access_token_enc]
    published = 0
    scheduled = 0
    for account in accounts:
        dry_run = not account.access_token_enc
        try:
            if not dry_run and account.platform in ("tiktok", "youtube"):
                # TikTok tokens live ~2h and rotate their refresh token; Google
                # access tokens live 1h. Refresh (and persist) before publishing.
                tokens.ensure_valid_token(db, account)
        except Exception as exc:  # noqa: BLE001 - record and continue with other accounts
            db.add(Post(video_id=video.id, account_id=account.id, platform=account.platform,
                        title=copy["title"], caption=copy["caption"], hashtags=copy["hashtags"],
                        status="FAILED", error=f"token_refresh_failed: {exc}"))
            continue
        pub = get_publisher(account.platform, dry_run=dry_run)
        result = pub.publish(video.final_path, copy["title"], copy["caption"],
                             copy["hashtags"], account, scheduled_at=scheduled_at)
        if not result.ok:
            status = "FAILED"
        elif dry_run:
            status = "DRY_RUN"
        elif scheduled_at is not None and pub.supports_scheduling:
            status = "SCHEDULED"
        else:
            status = "PUBLISHED"
        log.info("video %s: %s:%s -> %s%s", video.id, account.platform, account.handle,
                 status, "" if result.ok else f" ({result.error})")
        post = Post(video_id=video.id, account_id=account.id, platform=account.platform,
                    platform_post_id=result.platform_post_id, title=copy["title"],
                    caption=copy["caption"], hashtags=copy["hashtags"],
                    status=status, error=result.error)
        if result.ok:
            post.posted_at = datetime.now(timezone.utc)
            if status == "SCHEDULED":
                scheduled += 1
            elif not dry_run:
                published += 1
        db.add(post)
    if real_accounts and (published + scheduled) == 0:
        db.commit()  # keep the FAILED / DRY_RUN rows so the reason is visible
        raise RuntimeError("all_publishes_failed")
    if not real_accounts:
        log.warning("video %s: only dry-run accounts were targeted; nothing was published",
                    video.id)
    video.cost_usd = (video.cost_usd or 0.0) + llm.cost_usd
    video.status = "SCHEDULED" if scheduled and not published else "PUBLISHED"
    video.published_at = datetime.now(timezone.utc)
    db.commit()


# --- driver -----------------------------------------------------------------

STAGE_FN = {
    "QUEUED": do_download,
    "DOWNLOADED": do_asr,
    "TRANSCRIBED": do_translate,
    "TRANSLATED": do_dub,
    "DUBBED": do_edit,
    "EDITED": do_gate,
    "PASSED": do_publish,
}


def step(video_id: int, platforms: list[str] | None = None) -> str:
    """Advance one video by one stage. Returns the new status.

    `platforms` restricts the publish stage to those destination platforms.
    """
    db = Session()
    try:
        video = db.get(Video, video_id)
        if not video:
            return "MISSING"
        fn = STAGE_FN.get(video.status)
        if not fn:
            return video.status
        before = video.status
        started = time.monotonic()
        log.info("video %s: %s (stage=%s)", video_id, before, video.stage or "-")
        try:
            if fn is do_publish:
                fn(db, video, platforms)
            else:
                fn(db, video)
        except Exception as exc:  # noqa: BLE001 - converted to retry/quarantine
            db.rollback()
            video = db.get(Video, video_id)
            _fail(db, video, str(exc)[:800])
            log.warning("video %s failed at %s after %.1fs: %s", video_id, before,
                        time.monotonic() - started, exc)
        else:
            log.info("video %s: %s -> %s in %.1fs", video_id, before, video.status,
                     time.monotonic() - started)
        return video.status
    finally:
        db.close()


def process_video(video_id: int, platforms: list[str] | None = None) -> str:
    """Drive one video through all remaining stages (used by the API and spike)."""
    status = "QUEUED"
    for _ in range(len(STAGE_FN) + 2):
        status = step(video_id, platforms)
        if status in ("PUBLISHED", "SCHEDULED", "QUARANTINED", "MISSING", "FAILED"):
            break
    return status


def run_once() -> str | None:
    db = Session()
    try:
        video = (db.query(Video).filter(Video.status.in_(PROCESSABLE))
                 .order_by(Video.created_at).first())
        if not video:
            return None
        video_id = video.id
    finally:
        db.close()
    return step(video_id)


def loop(interval: float = 5.0) -> None:
    init_db()
    log.info("worker loop started (interval=%ss)", interval)
    while True:
        try:
            result = run_once()
            if result is None:
                time.sleep(interval)
        except KeyboardInterrupt:
            break
        except Exception as exc:  # noqa: BLE001
            log.exception("worker loop error: %s", exc)
            time.sleep(interval)

