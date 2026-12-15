"""
Chat API routes.
"""
import asyncio
import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from slowapi import Limiter
from slowapi.util import get_remote_address
from loguru import logger

from app.core.widget_origin import check_widget_origin
from app.models.schemas import ChatRequest, ChatResponse, ConversationHistory, Message
from app.services.rag_engine import get_rag_engine
from app.core.ai_limit import take_ai_request
from app.database import get_database
from app.routes.auth import require_admin
from app.config import settings
from app.core.security import get_client_ip

router = APIRouter(prefix="/api/chat", tags=["Chat"])

# Rate limiter
limiter = Limiter(key_func=get_client_ip)


async def check_handoff_suggestion(site_id: str, answer: str, confidence: float) -> tuple[bool, str]:
    """Check if handoff should be suggested based on confidence and response content."""
    db = await get_database()

    config = await db.get_site_handoff_config(site_id) if site_id else None

    if not config or not config.get("enabled", True):
        return False, None

    threshold = config.get("confidence_threshold", 0.3)
    auto_phrases = config.get("auto_suggest_phrases", [
        "I'm not sure",
        "I don't have information",
        "I cannot help with",
        "please contact support"
    ])

    if confidence < threshold:
        return True, "low_confidence"

    answer_lower = answer.lower()
    for phrase in auto_phrases:
        if phrase.lower() in answer_lower:
            return True, "uncertain_response"

    return False, None


async def _check_chat_site(request: Request, site_id: Optional[str]) -> None:
    """Only a chatbot that exists may answer, so a deleted or made-up site never uses the AI."""
    await check_widget_origin(request, site_id)
    db = await get_database()
    if not site_id or not await db.get_site(site_id):
        raise HTTPException(status_code=404, detail="This chatbot does not exist.")


async def _add_handoff_suggestion(site_id: str, response: ChatResponse) -> ChatResponse:
    response.suggest_handoff, response.handoff_reason = await check_handoff_suggestion(
        site_id, response.answer, response.confidence
    )
    return response


def _chat_failed(error: Exception) -> HTTPException:
    """Log the real reason; the visitor gets a plain message without server details."""
    if isinstance(error, (asyncio.TimeoutError, TimeoutError)):
        logger.error(f"Chat timed out after {settings.CHAT_TIMEOUT_SECONDS}s")
        return HTTPException(status_code=504, detail="The assistant is taking too long. Please try again.")
    logger.error(f"Chat error: {error!r}")
    return HTTPException(status_code=500, detail="The assistant could not answer. Please try again.")


def _event(data: dict) -> str:
    return f"data: {json.dumps(data)}\n\n"


@router.post("", response_model=ChatResponse)
@limiter.limit(f"{settings.RATE_LIMIT_REQUESTS}/minute")
async def chat(request: Request, body: ChatRequest):
    """
    Send a message and get a response from the chatbot.

    - **message**: The user's message
    - **session_id**: Unique session identifier for conversation tracking
    - **user_id**: Optional user ID for long-term memory
    - **stream**: Whether to stream the response (use /stream endpoint instead)
    """
    await _check_chat_site(request, body.site_id)
    try:
        response = await asyncio.wait_for(
            get_rag_engine().chat(
                message=body.message,
                session_id=body.session_id,
                user_id=body.user_id,
                site_id=body.site_id,
                before_ai=take_ai_request,
            ),
            settings.CHAT_TIMEOUT_SECONDS,
        )
        return await _add_handoff_suggestion(body.site_id, response)

    except HTTPException:
        raise
    except Exception as e:
        raise _chat_failed(e)


@router.post("/stream")
@limiter.limit(f"{settings.RATE_LIMIT_REQUESTS}/minute")
async def chat_stream(request: Request, body: ChatRequest):
    """
    Send a message and get the answer as it is written (Server-Sent Events).

    Each event is JSON: {"delta": "..."} for a piece of text, then {"done": {...}} with the whole
    ChatResponse (answer, sources, handoff suggestion), or {"error": "..."} if the AI stops midway.
    Problems before the first piece (site not found, daily limit, AI not answering) are normal HTTP errors.
    """
    await _check_chat_site(request, body.site_id)
    pieces = get_rag_engine().chat_stream(
        message=body.message,
        session_id=body.session_id,
        user_id=body.user_id,
        site_id=body.site_id,
        before_ai=take_ai_request,
    )
    try:
        first = await asyncio.wait_for(anext(pieces), settings.CHAT_TIMEOUT_SECONDS)
    except HTTPException:
        raise
    except Exception as e:
        raise _chat_failed(e)

    async def events():
        piece = first
        try:
            while True:
                if isinstance(piece, ChatResponse):
                    done = await _add_handoff_suggestion(body.site_id, piece)
                    yield _event({"done": done.model_dump(mode="json")})
                    return
                yield _event({"delta": piece})
                piece = await asyncio.wait_for(anext(pieces), settings.CHAT_TIMEOUT_SECONDS)
        except Exception as e:
            yield _event({"error": _chat_failed(e).detail})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        # X-Accel-Buffering: nginx must pass each piece on at once instead of collecting them
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/history/{session_id}", response_model=ConversationHistory, dependencies=[Depends(require_admin)])
async def get_history(session_id: str):
    """
    Get conversation history for a session (admin only; owners use /api/conversations).

    - **session_id**: The session ID to get history for
    """
    try:
        db = await get_database()
        messages = await db.get_conversation_history(session_id, limit=50)

        return ConversationHistory(
            session_id=session_id,
            messages=[
                Message(
                    role=m["role"],
                    content=m["content"],
                    sources=m.get("sources", []),
                    timestamp=m.get("timestamp")
                )
                for m in messages
            ],
            created_at=messages[0]["timestamp"] if messages else None,
            updated_at=messages[-1]["timestamp"] if messages else None
        )

    except Exception as e:
        logger.error(f"History error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.delete("/history/{session_id}", dependencies=[Depends(require_admin)])
async def clear_history(session_id: str):
    """
    Clear conversation history for a session.

    - **session_id**: The session ID to clear
    """
    try:
        db = await get_database()
        result = await db.clear_conversation(session_id)

        return {"success": result, "message": "Conversation cleared"}

    except Exception as e:
        logger.error(f"Clear history error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/sessions", dependencies=[Depends(require_admin)])
async def get_sessions(limit: int = 20):
    """
    Get all conversation sessions (admin only; owners use /api/conversations).

    - **limit**: Maximum number of sessions to return
    """
    try:
        db = await get_database()
        sessions = await db.get_all_sessions(limit=limit)

        return {
            "sessions": [
                {
                    "session_id": s["session_id"],
                    "created_at": s.get("created_at"),
                    "updated_at": s.get("updated_at")
                }
                for s in sessions
            ]
        }

    except Exception as e:
        logger.error(f"Sessions error: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/feedback")
async def submit_feedback(
    session_id: str,
    message_index: int,
    feedback: str
):
    """
    Submit feedback for a chat message.

    - **session_id**: The conversation session ID
    - **message_index**: Index of the message to rate
    - **feedback**: Either "positive" or "negative"
    """
    if feedback not in ["positive", "negative"]:
        raise HTTPException(status_code=400, detail="Feedback must be 'positive' or 'negative'")

    try:
        db = await get_database()
        result = await db.add_feedback_by_index(session_id, message_index, feedback)

        if result:
            return {"success": True, "message": "Feedback recorded"}
        else:
            raise HTTPException(status_code=404, detail="Message not found")

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Feedback error: {e}")
        raise HTTPException(status_code=500, detail=str(e))
