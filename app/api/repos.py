"""Admin endpoints for managing repo indexes.

  POST /repos   Clone/pull a repo and (re)build its FAISS vector index.
  GET  /repos   List all currently indexed repos and their chunk counts.

Authentication
──────────────
POST /repos is protected by an optional bearer token (ADMIN_TOKEN in .env).
If ADMIN_TOKEN is not set, the endpoint is open — convenient for local dev
but should always be configured in shared/production environments.

The GET endpoint is intentionally public so team members can check which
repos are available without needing the admin token.

Why asyncio.to_thread()?
  Indexing involves git clone/pull (network), file I/O, AST parsing, and
  embedding generation (CPU). All of these are synchronous/blocking. Running
  them in a thread pool prevents blocking the event loop during a potentially
  long indexing run (can take 30–120 seconds for a large repo).
"""
import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from app.utils.config import settings

router = APIRouter()
logger = logging.getLogger("code-assistant.repos")

# HTTPBearer extracts the "Authorization: Bearer <token>" header.
# auto_error=False means missing/malformed headers return None instead of
# raising a 403 automatically — we handle the logic in _verify_token below.
_bearer = HTTPBearer(auto_error=False)


def _verify_token(creds: HTTPAuthorizationCredentials = Depends(_bearer)):
    """Dependency: enforce bearer token when ADMIN_TOKEN is configured.

    If settings.admin_token is None (not set in .env), all requests pass
    through — suitable for local development only.
    If settings.admin_token is set, the request must supply a matching token
    in the Authorization header, otherwise a 401 is returned.
    """
    if settings.admin_token:
        token_missing  = creds is None
        token_mismatch = creds is not None and creds.credentials != settings.admin_token
        if token_missing or token_mismatch:
            raise HTTPException(
                status_code=401,
                detail="Invalid or missing admin token. "
                       "Provide 'Authorization: Bearer <ADMIN_TOKEN>' header.",
            )


# ── Request model ────────────────────────────────────────────────────────────

class RepoIn(BaseModel):
    repo_url: str
    """Full HTTPS URL of the GitHub (or any git) repository.
    Example: https://github.com/your-org/your-repo
    The repo will be cloned to data/repos/{repo_name}/ locally."""


# ── Routes ───────────────────────────────────────────────────────────────────

@router.post("", dependencies=[Depends(_verify_token)])
async def add_repo(request: Request, body: RepoIn):
    """Clone or refresh a repo and rebuild its vector index.

    If the repo was already cloned locally, a `git pull` is run instead of
    a fresh clone, then the index is rebuilt from scratch.

    This is an idempotent operation — calling it multiple times on the same
    repo is safe and always produces a clean, up-to-date index.
    """
    rag = getattr(request.app.state, "rag", None)
    if rag is None:
        raise HTTPException(status_code=503, detail="RAG service is not available.")

    try:
        # Offload to a thread — git + embedding are blocking operations
        result = await asyncio.to_thread(rag.index_repo, body.repo_url)
        return result  # {"repo": str, "chunks_indexed": int}

    except ValueError as exc:
        # Raised by RAGService when no indexable files are found in the repo
        raise HTTPException(status_code=422, detail=str(exc))

    except Exception:
        logger.exception("Failed to index repo: %s", body.repo_url)
        raise HTTPException(
            status_code=500,
            detail="Indexing failed. Check server logs for details.",
        )


@router.get("")
async def list_repos(request: Request):
    """Return all indexed repos and how many chunks each contains.

    Chunk count is a rough measure of how much of the repo was successfully
    indexed. Typical values:
      - Small repo (< 10k lines): 50–300 chunks
      - Medium repo (10k–50k lines): 300–2000 chunks
      - Large repo (> 50k lines): 2000+ chunks
    """
    rag = getattr(request.app.state, "rag", None)
    if rag is None:
        raise HTTPException(status_code=503, detail="RAG service is not available.")
    return {"repos": rag.list_repos()}
