"""GitHub Code Assistant — application entrypoint.

Startup sequence (lifespan):
  1. RAGService   — scans data/indexes/ and loads any persisted FAISS indexes.
  2. ChatBotModel — initialises the Groq client (validates GROQ_API_TOKEN).
  3. MemoryService — wraps Redis; no blocking I/O at init time.
  4. ChatHandler  — wires the three above into a single callable pipeline.

Why app.state instead of module-level globals?
  - app.state is scoped to one FastAPI instance, so tests can spin up
    isolated instances with mock services without patching globals.
  - Resources are created inside the ASGI lifespan, not at import time,
    so importing this module never triggers heavy I/O or network calls.

Routers mounted:
  POST /ask          ask a question about indexed code
  POST /repos        index a new repo or refresh an existing one  [admin]
  GET  /repos        list all indexed repos and chunk counts
  GET  /health/live  liveness probe (always 200 if process is up)
  GET  /health/ready readiness probe (503 until RAG + chat are ready)
"""
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.chat_models.groq_model import ChatBotModel
from app.services.chat_handler import ChatHandler
from app.services.memory_service import MemoryService
from app.services.rag_service import RAGService

# Load .env before any service reads environment variables
load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger("code-assistant")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """ASGI lifespan: runs startup logic before yield, shutdown after."""
    logger.info("startup: initialising services…")

    # ------------------------------------------------------------------ #
    # 1. RAGService                                                        #
    # Scans data/indexes/ and deserialises every FAISS index it finds.    #
    # New repos can be added later via POST /repos without a restart.     #
    # ------------------------------------------------------------------ #
    try:
        rag = RAGService()
        app.state.rag = rag
        repos = [r["repo"] for r in rag.list_repos()]
        logger.info("RAGService ready. Indexed repos: %s", repos or "(none yet — use POST /repos)")
    except Exception:
        logger.exception("RAGService failed to initialise")
        app.state.rag = None  # app can still start; /ask will return 503

    # ------------------------------------------------------------------ #
    # 2. ChatBotModel (Groq)                                               #
    # Validates GROQ_API_TOKEN at construction time; raises ValueError     #
    # if missing so we get a clear startup error rather than a runtime one.#
    # ------------------------------------------------------------------ #
    model = None
    try:
        model = ChatBotModel()
        logger.info("ChatBotModel ready")
    except Exception:
        logger.exception("ChatBotModel failed to initialise — check GROQ_API_TOKEN in .env")

    # ------------------------------------------------------------------ #
    # 3. MemoryService                                                     #
    # Wraps Redis. The redis.Redis() constructor doesn't open a connection #
    # immediately — it's lazy. No try/except needed here; Redis failures   #
    # will surface as errors on the first actual command.                  #
    # ------------------------------------------------------------------ #
    memory = MemoryService()

    # ------------------------------------------------------------------ #
    # 4. ChatHandler                                                       #
    # Only created when both RAG and the LLM are available. If either     #
    # failed, app.state.chat_handler is set to None and /ask returns 503. #
    # This is intentional: a partial pipeline produces wrong answers,     #
    # so it's better to fail loudly than to serve empty or hallucinated   #
    # responses.                                                           #
    # ------------------------------------------------------------------ #
    if app.state.rag is not None and model is not None:
        app.state.chat_handler = ChatHandler(
            rag_service=app.state.rag,
            chat_model=model,
            memory_service=memory,
        )
        logger.info("ChatHandler ready — all systems go")
    else:
        app.state.chat_handler = None
        logger.warning(
            "ChatHandler unavailable — RAG=%s  model=%s",
            "ok" if app.state.rag else "FAILED",
            "ok" if model else "FAILED",
        )

    yield  # ← ASGI server starts accepting requests here

    # Shutdown: FAISS indexes are file-backed (no explicit flush needed).
    # Redis connections are released when the process exits.
    logger.info("shutdown: nothing to clean up")


# Create the FastAPI application with the lifespan handler
app = FastAPI(
    title="GitHub Code Assistant",
    version="0.1.0",
    description=(
        "Ask natural-language questions about your team's GitHub repositories. "
        "Answers are grounded in actual source code via RAG (Retrieval-Augmented Generation)."
    ),
    lifespan=lifespan,
)

# Routers are imported *after* `app` is created to avoid a circular import:
# routers import from app.utils/services, and if they were at the top of this
# file they'd run before app is defined, causing NameError on include_router.
from app.api import ask, health, repos  # noqa: E402

app.include_router(ask.router,    prefix="/ask",    tags=["ask"])
app.include_router(repos.router,  prefix="/repos",  tags=["repos"])
app.include_router(health.router, prefix="/health", tags=["health"])


if __name__ == "__main__":
    # Local dev runner — use `uvicorn app.main:app --reload` in production
    import uvicorn
    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
