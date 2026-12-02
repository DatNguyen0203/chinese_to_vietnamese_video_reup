"""Generate Vietnamese title, caption and hashtags for a video."""
from __future__ import annotations

import json

COPY_SYSTEM = """Bạn viết tiêu đề và mô tả ngắn cho video bán hàng trên TikTok/Facebook/YouTube.
Giọng tự nhiên, thuyết phục, đúng sản phẩm. Trả về JSON:
{"title": "<=80 ký tự", "caption": "1-2 câu", "hashtags": "3-6 hashtag tiếng Việt"}. """


def generate_copy(llm, transcript_vi: str, niche: str | None) -> dict:
    data = llm.chat_json(
        COPY_SYSTEM + (f"\nNgách: {niche}" if niche else ""),
        transcript_vi[:1500],
    )
    return {
        "title": str(data.get("title", ""))[:100],
        "caption": str(data.get("caption", ""))[:500],
        "hashtags": str(data.get("hashtags", ""))[:300],
    }
