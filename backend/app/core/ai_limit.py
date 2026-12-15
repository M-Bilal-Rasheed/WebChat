"""
Daily limit on AI answers for the whole app (AI_DAILY_LIMIT, every site and visitor together).

Each question that reaches the AI counts one (trained answers do not); the count lives in the database (ai_usage), so it survives restarts and is shared
by every serverless instance. It resets at midnight UTC. When the limit is reached the request is refused with
HTTP 429 and code "ai_daily_limit", before the AI is called; the widget then offers "Talk to a person".
"""
from datetime import datetime, timezone

from fastapi import HTTPException

from app import database as _database
from app.config import settings

LIMIT_CODE = "ai_daily_limit"


async def take_ai_request() -> None:
    """Count one AI request for today, or raise 429 when today's limit is used up."""
    limit = settings.AI_DAILY_LIMIT
    if limit <= 0:
        return
    db = await _database.get_database()
    today = datetime.now(timezone.utc).date()
    if not await db.take_ai_request("global", today, limit):
        raise HTTPException(status_code=429, detail={
            "code": LIMIT_CODE,
            "message": "The assistant has answered all the questions it can for today. "
                       "You can talk to a person instead, or ask again tomorrow.",
        })
