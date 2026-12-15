"""
Analytics API routes for dashboard insights.
"""
from datetime import datetime, timedelta
from typing import Optional, List
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from loguru import logger

from app.database import get_database
from app.core.site_access import resolve_site_scope
from app.routes.auth import require_admin_or_user


router = APIRouter(prefix="/api/analytics", tags=["Analytics"])


# ==================== Response Models ====================

class AnalyticsOverview(BaseModel):
    """Overview statistics for the dashboard."""
    total_conversations: int = Field(0, description="Total number of conversations")
    total_messages: int = Field(0, description="Total messages sent")
    messages_today: int = Field(0, description="Messages sent today")
    messages_this_week: int = Field(0, description="Messages sent this week")
    avg_messages_per_conversation: float = Field(0.0, description="Average messages per conversation")
    total_feedback: int = Field(0, description="Total feedback received")
    positive_feedback: int = Field(0, description="Positive feedback count")
    satisfaction_rate: float = Field(0.0, description="Satisfaction rate (0-100)")
    active_sites: int = Field(0, description="Number of active sites")
    total_handoffs: int = Field(0, description="Total handoff sessions")
    resolved_handoffs: int = Field(0, description="Resolved handoff sessions")
    handoff_rate: float = Field(0.0, description="Handoff rate as % of conversations")


class SiteConversationStat(BaseModel):
    """Per-site conversation count."""
    site_id: str
    site_name: str
    conversation_count: int
    message_count: int


class DailyStats(BaseModel):
    """Daily statistics for charting."""
    date: str = Field(..., description="Date in YYYY-MM-DD format")
    conversations: int = Field(0, description="Number of conversations")
    messages: int = Field(0, description="Number of messages")


class ConversationTrend(BaseModel):
    """Conversation trend data."""
    period: str = Field(..., description="Time period (7d, 30d)")
    data: List[DailyStats] = Field(default_factory=list, description="Daily statistics")
    total_conversations: int = Field(0, description="Total conversations in period")
    total_messages: int = Field(0, description="Total messages in period")
    change_percentage: float = Field(0.0, description="Change from previous period")


class PopularQuestion(BaseModel):
    """Popular question with frequency."""
    question: str = Field(..., description="The question text")
    count: int = Field(0, description="Number of times asked")
    percentage: float = Field(0.0, description="Percentage of total")


class SourceUsage(BaseModel):
    """Source document usage statistics."""
    url: str = Field(..., description="Source URL")
    title: str = Field(..., description="Source title")
    citation_count: int = Field(0, description="Number of times cited")
    percentage: float = Field(0.0, description="Percentage of total citations")


class RecentConversation(BaseModel):
    """Recent conversation summary."""
    session_id: str = Field(..., description="Session ID")
    site_id: Optional[str] = Field(None, description="Site ID")
    message_count: int = Field(0, description="Number of messages")
    first_message: str = Field("", description="First user message")
    last_activity: datetime = Field(..., description="Last activity time")
    has_feedback: bool = Field(False, description="Whether feedback was given")


# ==================== Analytics Endpoints ====================
# Every number below comes from one SQL aggregate in Database (app/database/postgres.py).

@router.get("/overview", response_model=AnalyticsOverview)
async def get_analytics_overview(
    site_id: Optional[str] = Query(None, description="Filter by site ID"),
    user: dict = Depends(require_admin_or_user),
):
    """Overview analytics for the dashboard."""
    try:
        db = await get_database()
        scope = await resolve_site_scope(user, db, site_id)
        stats = await db.analytics_overview(scope)

        conversations = stats["total_conversations"]
        feedback = stats["total_feedback"]
        return AnalyticsOverview(
            total_conversations=conversations,
            total_messages=stats["total_messages"],
            messages_today=stats["messages_today"],
            messages_this_week=stats["messages_this_week"],
            avg_messages_per_conversation=round(stats["total_messages"] / conversations, 1) if conversations else 0.0,
            total_feedback=feedback,
            positive_feedback=stats["positive_feedback"],
            satisfaction_rate=round(stats["positive_feedback"] / feedback * 100, 1) if feedback else 0.0,
            active_sites=stats["active_sites"],
            total_handoffs=stats["total_handoffs"],
            resolved_handoffs=stats["resolved_handoffs"],
            handoff_rate=round(stats["total_handoffs"] / conversations * 100, 1) if conversations else 0.0,
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Analytics overview error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/conversations", response_model=ConversationTrend)
async def get_conversation_trend(
    site_id: Optional[str] = Query(None, description="Filter by site ID"),
    period: str = Query("7d", description="Time period: 7d, 30d or 90d"),
    user: dict = Depends(require_admin_or_user),
):
    """Daily conversation and message counts for charts."""
    try:
        db = await get_database()
        scope = await resolve_site_scope(user, db, site_id)

        days = {"7d": 7, "30d": 30, "90d": 90}.get(period, 7)
        end_date = datetime.utcnow().replace(hour=23, minute=59, second=59, microsecond=999999)
        # The window ends today, so today's chats appear in the chart and in the totals
        start_date = (end_date - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
        prev_start_date = start_date - timedelta(days=days)

        trend = await db.conversation_trend(scope, start_date, end_date, prev_start_date)

        data = []
        for i in range(days):
            day = (start_date + timedelta(days=i)).strftime("%Y-%m-%d")
            conversations, messages = trend["daily"].get(day, (0, 0))
            data.append(DailyStats(date=day, conversations=conversations, messages=messages))

        current = trend["current_conversations"]
        previous = trend["previous_conversations"]
        change = ((current - previous) / previous * 100) if previous else 0.0

        return ConversationTrend(
            period=period,
            data=data,
            total_conversations=current,
            total_messages=trend["current_messages"],
            change_percentage=round(change, 1),
        )
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Conversation trend error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/popular-questions", response_model=List[PopularQuestion])
async def get_popular_questions(
    site_id: Optional[str] = Query(None, description="Filter by site ID"),
    limit: int = Query(10, description="Number of results", ge=1, le=50),
    user: dict = Depends(require_admin_or_user),
):
    """Most frequently asked visitor questions."""
    try:
        db = await get_database()
        scope = await resolve_site_scope(user, db, site_id)
        rows, total = await db.popular_questions(scope, limit)
        return [
            PopularQuestion(
                question=row["question"],
                count=row["count"],
                percentage=round(row["count"] / total * 100, 1) if total else 0.0,
            )
            for row in rows
        ]
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Popular questions error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/sources-used", response_model=List[SourceUsage])
async def get_sources_used(
    site_id: Optional[str] = Query(None, description="Filter by site ID"),
    limit: int = Query(10, description="Number of results", ge=1, le=50),
    user: dict = Depends(require_admin_or_user),
):
    """Most frequently cited sources."""
    try:
        db = await get_database()
        scope = await resolve_site_scope(user, db, site_id)
        rows, total = await db.sources_used(scope, limit)
        return [
            SourceUsage(
                url=row["url"],
                title=row["title"],
                citation_count=row["citation_count"],
                percentage=round(row["citation_count"] / total * 100, 1) if total else 0.0,
            )
            for row in rows
        ]
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Sources used error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/recent-conversations", response_model=List[RecentConversation])
async def get_recent_conversations(
    site_id: Optional[str] = Query(None, description="Filter by site ID"),
    limit: int = Query(20, description="Number of results", ge=1, le=100),
    user: dict = Depends(require_admin_or_user),
):
    """Recent conversations with summaries."""
    try:
        db = await get_database()
        scope = await resolve_site_scope(user, db, site_id)
        rows = await db.recent_conversations(scope, limit)
        return [RecentConversation(**row) for row in rows]
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Recent conversations error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/conversations-by-site", response_model=List[SiteConversationStat])
async def get_conversations_by_site(user: dict = Depends(require_admin_or_user)):
    """Conversation and message counts grouped by site."""
    try:
        db = await get_database()
        scope = await resolve_site_scope(user, db)
        rows = await db.conversations_by_site(scope, limit=20)
        return [SiteConversationStat(**row) for row in rows]
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Conversations by site error: {e}")
        raise HTTPException(status_code=500, detail=str(e))
