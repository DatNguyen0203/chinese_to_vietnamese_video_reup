"""Dashboard aggregation queries (used by the API and any BI tool)."""
from __future__ import annotations

from sqlalchemy import func, select

from .models import Post, Stat, Video, VoicePreset


def overview(db) -> dict:
    counts = dict(db.execute(select(Video.status, func.count()).group_by(Video.status)).all())
    total = sum(counts.values())
    published = counts.get("PUBLISHED", 0)
    failed = counts.get("QUARANTINED", 0)
    cost = db.execute(select(func.coalesce(func.sum(Video.cost_usd), 0.0))).scalar_one()
    return {
        "videos": {"total": total, "published": published, "failed": failed,
                   "by_status": counts},
        "cost_usd_total": round(float(cost), 4),
        "cost_per_published": round(float(cost) / published, 4) if published else 0.0,
    }


def by_voice(db) -> list[dict]:
    rows = db.execute(
        select(VoicePreset.name,
               func.count(func.distinct(Video.id)),
               func.coalesce(func.sum(Stat.views), 0),
               func.coalesce(func.sum(Stat.likes), 0))
        .select_from(Video)
        .join(Post, Post.video_id == Video.id)
        .outerjoin(Stat, Stat.post_id == Post.id)
        .outerjoin(VoicePreset, VoicePreset.id == Video.voice_preset_id)
        .group_by(VoicePreset.name)
    ).all()
    return [
        {"voice_preset": name or "unset", "videos": int(v),
         "views": int(views), "likes": int(likes),
         "like_rate": round(int(likes) / int(views), 4) if views else 0.0}
        for name, v, views, likes in rows
    ]


def by_hour(db) -> list[dict]:
    rows = db.execute(
        select(func.strftime("%H", Post.posted_at), func.count(),
               func.coalesce(func.sum(Stat.views), 0))
        .select_from(Post)
        .outerjoin(Stat, Stat.post_id == Post.id)
        .where(Post.posted_at.is_not(None))
        .group_by(func.strftime("%H", Post.posted_at))
    ).all()
    return [{"hour": h or "?", "posts": int(n), "views": int(v)} for h, n, v in rows]
