"""FastAPI control plane: enqueue videos, run the pipeline, view health/stats."""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session as OrmSession

from . import config, ingest, stats
from .alerts import kill_switch_active
from .crypto import encrypt
from .db import Session, init_db
from .models import DestinationAccount, KillSwitch, Niche, SourceChannel, Video
from .voices import sync_presets
from .worker import process_video


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    yield


app = FastAPI(title="Chinese→Vietnamese Video Reup", version="0.1.0", lifespan=lifespan)


@app.middleware("http")
async def api_token_guard(request: Request, call_next):
    """When REUP_API_TOKEN is set, require a Bearer token on /api/* routes."""
    if config.API_TOKEN and request.url.path.startswith("/api/"):
        if request.headers.get("authorization") != f"Bearer {config.API_TOKEN}":
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
    return await call_next(request)


def get_db():
    db = Session()
    try:
        yield db
    finally:
        db.close()


@app.get("/health")
def health():
    return {"ok": True, "asr": config.ASR_BACKEND, "tts": config.VIENEU_URL}


class ChannelIn(BaseModel):
    name: str
    douyin_url: str
    niche_id: int | None = None


@app.post("/api/channels")
def add_channel(body: ChannelIn, db: OrmSession = Depends(get_db)):
    ch = SourceChannel(name=body.name, douyin_url=body.douyin_url, niche_id=body.niche_id)
    db.add(ch)
    db.commit()
    return {"id": ch.id}


@app.post("/api/ingest/{channel_id}")
def ingest_channel(channel_id: int, limit: int = 20, db: OrmSession = Depends(get_db)):
    ch = db.get(SourceChannel, channel_id)
    if not ch:
        raise HTTPException(404, "channel not found")
    found = ingest.list_channel_videos(ch.douyin_url, limit=limit)
    created = 0
    for item in found:
        exists = db.query(Video).filter_by(source_channel_id=ch.id,
                                           source_video_id=item["id"]).first()
        if exists:
            continue
        db.add(Video(source_channel_id=ch.id, source_video_id=item["id"],
                     url=item["url"], niche_id=ch.niche_id, status="QUEUED"))
        created += 1
    db.commit()
    return {"found": len(found), "created": created}


@app.get("/api/videos")
def list_videos(status: str | None = None, limit: int = 100, db: OrmSession = Depends(get_db)):
    q = db.query(Video)
    if status:
        q = q.filter_by(status=status)
    rows = q.order_by(Video.created_at.desc()).limit(limit).all()
    return [{"id": v.id, "status": v.status, "stage": v.stage, "retries": v.retries,
             "error": v.error, "voice_preset_id": v.voice_preset_id} for v in rows]


@app.post("/api/videos/{video_id}/process")
def process_now(video_id: int, background: BackgroundTasks, db: OrmSession = Depends(get_db)):
    if not db.get(Video, video_id):
        raise HTTPException(404, "video not found")
    background.add_task(process_video, video_id)
    return {"queued": video_id}


class KillIn(BaseModel):
    active: bool
    reason: str | None = None


@app.post("/api/kill")
def set_kill(body: KillIn, db: OrmSession = Depends(get_db)):
    row = db.get(KillSwitch, 1)
    if row is None:
        row = KillSwitch(id=1)
        db.add(row)
    row.active = body.active
    row.reason = body.reason
    db.commit()
    return {"active": row.active}


@app.get("/api/overview")
def overview(db: OrmSession = Depends(get_db)):
    return stats.overview(db)


@app.get("/api/stats/voice")
def stats_voice(db: OrmSession = Depends(get_db)):
    return stats.by_voice(db)


@app.get("/api/stats/hour")
def stats_hour(db: OrmSession = Depends(get_db)):
    return stats.by_hour(db)


class NicheIn(BaseModel):
    name: str


@app.post("/api/niches")
def add_niche(body: NicheIn, db: OrmSession = Depends(get_db)):
    row = Niche(name=body.name)
    db.add(row)
    db.commit()
    return {"id": row.id}




class AccountIn(BaseModel):
    platform: str
    handle: str
    external_id: str | None = None
    access_token: str | None = None
    refresh_token: str | None = None
    token_expires_at: datetime | None = None
    niche_id: int | None = None
    voice_preset_id: int | None = None
    posts_per_day: int = 4
    active: bool = True


@app.get("/api/accounts")
def list_accounts(db: OrmSession = Depends(get_db)):
    rows = db.query(DestinationAccount).all()
    return [{"id": a.id, "platform": a.platform, "handle": a.handle,
             "external_id": a.external_id, "active": a.active,
             "has_token": bool(a.access_token_enc)} for a in rows]


@app.post("/api/accounts")
def add_account(body: AccountIn, db: OrmSession = Depends(get_db)):
    data = body.model_dump()
    try:
        data["access_token_enc"] = encrypt(data.pop("access_token", None))
        data["refresh_token_enc"] = encrypt(data.pop("refresh_token", None))
    except RuntimeError as exc:
        raise HTTPException(400, str(exc)) from exc
    row = DestinationAccount(**data)
    db.add(row)
    db.commit()
    return {"id": row.id, "platform": row.platform, "handle": row.handle}


@app.post("/api/presets/sync")
def presets_sync(db: OrmSession = Depends(get_db)):
    return {"synced": sync_presets(db)}


@app.get("/api/killed")
def killed(db: OrmSession = Depends(get_db)):
    return {"active": kill_switch_active(db)}
