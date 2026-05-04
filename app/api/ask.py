"""POST /ask — the main user-facing endpoint.

Accepts a question with an optional repo scope and returns an LLM-generated
answer grounded in the indexed source code, plus the code chunks used.

Why asyncio.to_thread()?
  FAISS search, sentence-transformer embedding, and the Groq HTTP call are all
  synchronous (blocking) operations. Running them directly in an async route
  would stall the entire event loop and make every other request wait. Wrapping
  the call in asyncio.to_thread() offloads it to a worker thread, keeping the
  event loop free to handle concurrent requests.

Error mapping:
  KeyError  → 404  (the requested repo is not indexed yet)
  Any other → 500  (unexpected failure — details are logged server-side)
"""
import asyncio
import logging
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

router = APIRouter()
logger = logging.getLogger("code-assistant.ask")


# ── Request / Response models ────────────────────────────────────────────────

class AskRequest(BaseModel):
    user_id: str
    """Identifies the user. Used as the Redis key for their conversation history.
    Can be any stable string: username, UUID, phone number, etc."""

    question: str
    """The user's question in plain natural language."""

    repo: Optional[str] = None
    """Optional: restrict the search to one specific indexed repo.
    Omit (or pass null) to search across all indexed repos."""


class SourceRef(BaseModel):
    """One code chunk that was retrieved and used to answer the question."""
    repo:   Optional[str]   # which repository this chunk came from
    file:   Optional[str]   # relative file path inside the repo
    symbol: Optional[str]   # function/class name (None for non-Python files)
    lines:  Optional[str]   # e.g. "12-34"
    score:  Optional[float] # cosine similarity score [0.0 – 1.0]


class AskResponse(BaseModel):
    answer:  str             # LLM-generated answer
    sources: list[SourceRef] # code chunks that informed the answer


# ── Route ────────────────────────────────────────────────────────────────────

@router.post("", response_model=AskResponse)
async def ask(request: Request, body: AskRequest):
    """Ask a question about the indexed codebase."""
    handler = getattr(request.app.state, "chat_handler", None)

    # ChatHandler is None when RAG or the LLM failed to initialise at startup
    if handler is None:
        raise HTTPException(
            status_code=503,
            detail="Chat service is not available. Check server logs for startup errors.",
        )

    try:
        # Run the synchronous pipeline in a thread pool so the event loop
        # stays unblocked during FAISS search + embedding + Groq API call.
        result = await asyncio.to_thread(
            handler.answer, body.user_id, body.question, body.repo
        )
        return result

    except KeyError as exc:
        # RAGService raises KeyError when the requested repo is not indexed.
        raise HTTPException(status_code=404, detail=str(exc))

    except Exception:
        logger.exception("Unhandled error in POST /ask")
        raise HTTPException(status_code=500, detail="Internal server error")
