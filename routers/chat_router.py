from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from schemas.chat import ChatRequest
from services.rag import ask_video, stream_video_answer

router = APIRouter(prefix="/chat", tags=["Chat"])


@router.post("/ask")
def chat(request: ChatRequest):
    """Answer a question with optional session-scoped conversation context."""
    return ask_video(
        video_id=request.video_id,
        question=request.question,
        session_id=request.session_id,
        history=[message.model_dump() for message in request.history],
        contextual=request.contextual,
    )


@router.post("/stream")
async def chat_stream(request: ChatRequest):
    """Stream answer tokens as SSE with session-scoped context."""
    return StreamingResponse(
        stream_video_answer(
            video_id=request.video_id,
            question=request.question,
            session_id=request.session_id,
            history=[message.model_dump() for message in request.history],
            contextual=request.contextual,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
