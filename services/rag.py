import json
import logging
import os
from collections.abc import AsyncIterator

from dotenv import load_dotenv
from langchain_groq import ChatGroq
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import ChatPromptTemplate
from starlette.concurrency import run_in_threadpool

from core.errors import DependencyUnavailableError
from services.reranker import retrieve_and_rerank

load_dotenv()

logger = logging.getLogger(__name__)

llm = ChatGroq(
    model="qwen/qwen3.8-27b",
    temperature=0,
    api_key=os.getenv("GROQ_API_KEY"),
)

rewrite_prompt = ChatPromptTemplate.from_messages([
    ("system", """Rewrite the latest user question as a standalone search query for retrieving evidence from one YouTube transcript.
Use recent conversation only to resolve references such as 'it', 'that', 'the second point', or 'give an example'.
If latest question is already standalone, return it unchanged.
Do not answer the question. Do not add facts, assumptions, entities, or details not present in the conversation.
Return only the rewritten query, with no quotes or explanation."""),
    ("human", """Recent conversation (oldest first):\n{history}\n\nLatest question:\n{question}\n\nStandalone retrieval query:"""),
])
rewrite_chain = rewrite_prompt | llm | StrOutputParser()

answer_prompt = ChatPromptTemplate.from_messages([
    ("system", """You are a helpful assistant answering questions about YouTube videos.
Answer using ONLY the provided transcript context as factual evidence.
Recent conversation is supplied only to resolve references and understand what the user means; it is NOT evidence.
Do not use external knowledge or invent information.
If transcript context does not contain the answer, clearly say: "This information is not available in the video transcript."
Give clear, concise answers. Explain technical concepts using context provided.
Do not mention retrieval, reranking, query rewriting, or internal implementation.
When relevant, mention timestamp references from provided context using [HH:MM:SS] format.
Only use timestamps explicitly provided in context. Never invent timestamps.
Place timestamp references beside claims they support; do not append a separate timestamp list."""),
    ("human", """Recent conversation (for reference resolution only):\n{history}\n\nTranscript context (only factual source):\n{context}\n\nOriginal user question:\n{question}\n\nAnswer:"""),
])
answer_chain = answer_prompt | llm | StrOutputParser()

UNAVAILABLE_MESSAGE = "This information is not available in the video transcript."
MAX_HISTORY_TURNS = 6


def format_timestamp(seconds: float) -> str:
    seconds = int(seconds)
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    seconds = seconds % 60
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}"


def format_history(history: list[dict] | None) -> str:
    if not history:
        return "No previous conversation."
    lines = []
    for message in history[-MAX_HISTORY_TURNS:]:
        role = message.get("role", "user").upper()
        content = str(message.get("content", "")).strip()
        if content:
            lines.append(f"{role}: {content[:4000]}")
    return "\\n".join(lines) or "No previous conversation."


def rewrite_follow_up(question: str, history: list[dict] | None) -> str:
    """Resolve conversational references. Fall back safely to original question."""
    if not history:
        return question
    try:
        rewritten = rewrite_chain.invoke({
            "history": format_history(history),
            "question": question,
        }).strip().strip('"')
        if not rewritten:
            return question
        return rewritten[:2000]
    except Exception:
        logger.exception("Follow-up query rewriting failed; using original question")
        return question


def retrieve_video_context(video_id: str, query: str):
    """Retrieve and format transcript context for a standalone retrieval query."""
    try:
        results = retrieve_and_rerank(
            video_id=video_id,
            query=query,
            top_k=4,
            candidate_k=20,
        )
    except Exception as exc:
        logger.exception("Transcript retrieval failed")
        raise DependencyUnavailableError("Transcript retrieval unavailable") from exc

    if not results or float(results[0][1]) < -5.0:
        return None, []

    context_parts = []
    sources = []
    for doc, score in results:
        start_time = doc.metadata.get("start_time")
        end_time = doc.metadata.get("end_time")
        if start_time is not None and end_time is not None:
            timestamp = f"[{format_timestamp(start_time)} - {format_timestamp(end_time)}]"
        else:
            timestamp = "[Timestamp unavailable]"
        context_parts.append(f"{timestamp}\\n{doc.page_content}")
        source = {
            "chunk_id": doc.metadata["chunk_id"],
            "score": round(float(score), 4),
            "content": doc.page_content,
            "start_time": start_time,
            "end_time": end_time,
        }
        if start_time is not None:
            source["youtube_url"] = (
                f"https://www.youtube.com/watch?v={video_id}&t={int(start_time)}s"
            )
        sources.append(source)
    return "\\n\\n".join(context_parts), sources


def _prepare(video_id: str, question: str, history: list[dict] | None, contextual: bool):
    safe_history = (history or [])[-MAX_HISTORY_TURNS:] if contextual else []
    standalone_query = rewrite_follow_up(question, safe_history) if contextual else question
    context, sources = retrieve_video_context(video_id, standalone_query)
    return context, sources, standalone_query, format_history(safe_history)


def ask_video(
    video_id: str,
    question: str,
    session_id: str | None = None,
    history: list[dict] | None = None,
    contextual: bool = True,
):
    # session_id is deliberately not used as a global server-side memory key.
    # History is supplied per request, preventing cross-session state leakage.
    context, sources, standalone_query, conversation = _prepare(
        video_id, question, history, contextual
    )
    if context is None:
        return {
            "answer": UNAVAILABLE_MESSAGE,
            "sources": [],
            "session_id": session_id,
            "rewritten_query": standalone_query,
        }
    try:
        answer = answer_chain.invoke({
            "context": context,
            "question": question,
            "history": conversation,
        })
    except Exception as exc:
        logger.exception("Answer generation failed")
        raise DependencyUnavailableError("Answer generation unavailable") from exc
    return {
        "answer": answer,
        "sources": sources,
        "session_id": session_id,
        "rewritten_query": standalone_query,
    }


async def stream_video_answer(
    video_id: str,
    question: str,
    session_id: str | None = None,
    history: list[dict] | None = None,
    contextual: bool = True,
) -> AsyncIterator[str]:
    """Yield SSE events: meta, token, sources, done, or error."""
    def event(payload: dict) -> str:
        return f"data: {json.dumps(payload, ensure_ascii=False)}\\n\\n"

    try:
        context, sources, standalone_query, conversation = await run_in_threadpool(
            _prepare, video_id, question, history, contextual
        )
        yield event({"type": "meta", "session_id": session_id, "rewritten_query": standalone_query})
        if context is None:
            yield event({"type": "token", "content": UNAVAILABLE_MESSAGE})
            yield event({"type": "sources", "sources": []})
            yield event({"type": "done"})
            return
        async for token in answer_chain.astream({
            "context": context,
            "question": question,
            "history": conversation,
        }):
            if token:
                yield event({"type": "token", "content": token})
        yield event({"type": "sources", "sources": sources})
        yield event({"type": "done"})
    except Exception:
        logger.exception("Streaming answer generation failed")
        yield event({"type": "error", "detail": "Answer generation unavailable. Please retry."})
