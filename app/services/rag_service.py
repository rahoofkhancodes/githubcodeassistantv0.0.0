"""Multi-repo RAG service.

Maintains one RAGIndex per repository, each persisted to disk under:
    data/indexes/{repo_name}/

Design decisions:
  - One index per repo rather than one flat global index so that:
      a) A single repo can be re-indexed without touching the others.
      b) Queries can be scoped to one repo for more precise answers.
      c) Chunk counts per repo are easy to report.
  - Indexes are loaded at startup from whatever is already on disk,
    so the service survives restarts without needing to re-clone repos.
  - Re-indexing always rebuilds from scratch (vectorstore.reset()) to
    prevent stale chunks from accumulating over multiple runs.
"""
import logging
import os
from typing import Optional

from app.rag.faiss_index import RAGIndex
from app.code_indexer.code_chunker import PythonCodeChunker
from app.code_indexer.line_chunker import LineChunker
from app.code_indexer.repo_loader import RepoLoader
from app.utils.config import settings

logger = logging.getLogger("code-assistant.rag")

# File extensions routed to the AST-aware Python chunker
_PY_EXTS = {".py"}

# File extensions routed to the sliding-window line chunker.
# These produce slightly larger chunks than Python AST chunks but
# capture enough context for the LLM to give useful answers.
_LINE_EXTS = {
    ".js", ".ts", ".tsx", ".jsx",      # JavaScript / TypeScript
    ".go", ".java", ".rb", ".rs",      # other compiled/scripted languages
    ".md", ".yaml", ".yml",            # docs and config
    ".json", ".toml", ".sh",           # more config / scripts
}


class RAGService:
    """Registry of per-repo FAISS indexes with search and indexing methods."""

    def __init__(self, indexes_dir: Optional[str] = None):
        # Allow overriding the index directory (useful in tests)
        self.indexes_dir = indexes_dir or settings.indexes_dir
        os.makedirs(self.indexes_dir, exist_ok=True)

        # Maps repo_name → RAGIndex. Populated from disk at init
        # and updated in-memory when index_repo() is called.
        self._indexes: dict[str, RAGIndex] = {}
        self._load_existing_indexes()

    # ------------------------------------------------------------------
    # Startup: load persisted indexes
    # ------------------------------------------------------------------

    def _load_existing_indexes(self):
        """Scan indexes_dir and load any persisted FAISS indexes into memory.

        Each sub-directory is assumed to be one repo's index.
        Failures are logged but do not prevent the service from starting —
        a partially loaded service is better than no service.
        """
        for entry in os.scandir(self.indexes_dir):
            if not entry.is_dir():
                continue  # skip stray files
            repo_name = entry.name
            try:
                # RAGIndex with no pdf_path will load the persisted FAISS
                # index from persist_dir if the files exist there.
                idx = RAGIndex(persist_dir=entry.path)
                self._indexes[repo_name] = idx
                logger.info(
                    "Loaded index: repo=%s  chunks=%d",
                    repo_name,
                    len(idx.vectorstore.metadata),
                )
            except Exception:
                logger.exception("Failed to load index for repo=%s", repo_name)

    # ------------------------------------------------------------------
    # Indexing
    # ------------------------------------------------------------------

    def index_repo(self, repo_url: str) -> dict:
        """Clone (or pull) a repo, chunk all source files, rebuild its index.

        The rebuild is always from scratch:
          1. vectorstore.reset() discards the old in-memory index.
          2. add_chunks() embeds and adds the new chunks.
          3. The result is saved to disk, overwriting the previous index.

        This prevents stale chunks from accumulating if files are deleted
        or renamed between runs.

        Returns {"repo": str, "chunks_indexed": int}.
        Raises ValueError if no indexable files are found.
        """
        loader = RepoLoader()
        repo_path, files = loader.load_repo(repo_url)
        repo_name = os.path.basename(repo_path)

        py_chunker = PythonCodeChunker()
        line_chunker = LineChunker()
        chunks: list[dict] = []

        # Route each file to the appropriate chunker based on extension.
        # Python files get AST-based chunking (one chunk per function/class),
        # everything else gets the simpler sliding-window line chunker.
        for file_path in files:
            ext = os.path.splitext(file_path)[1].lower()
            if ext in _PY_EXTS:
                chunks.extend(py_chunker.chunk_file(file_path))
            elif ext in _LINE_EXTS:
                chunks.extend(line_chunker.chunk_file(file_path))

        if not chunks:
            raise ValueError(f"No indexable source files found in '{repo_name}'")

        persist_dir = os.path.join(self.indexes_dir, repo_name)

        # Create (or reload) the RAGIndex for this repo, then reset it so
        # we always index fresh rather than appending to stale data.
        idx = RAGIndex(persist_dir=persist_dir)
        idx.vectorstore.reset()  # ← clears old vectors before rebuild
        idx.add_chunks(chunks)   # embeds all chunks and saves to disk

        # Update the in-memory registry so future searches use the new index
        self._indexes[repo_name] = idx
        logger.info("Indexed repo=%s  chunks=%d", repo_name, len(chunks))
        return {"repo": repo_name, "chunks_indexed": len(chunks)}

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def search(self, query: str, repo: Optional[str] = None, top_k: int = 5) -> list[dict]:
        """Search one repo or merge top results across all repos.

        Single-repo search:
          Runs a standard FAISS nearest-neighbour query and returns up to
          top_k results, each tagged with the repo name.

        All-repos search:
          Allocates a proportional budget (top_k / num_repos, min 2) to
          each repo, collects all partial results, then re-ranks globally
          by cosine similarity score and returns the top_k best overall.
          This ensures no single repo dominates if its content happens to
          produce many mediocre matches.

        Raises KeyError if a specific repo is requested but not yet indexed.
        """
        if not self._indexes:
            return []  # no repos indexed yet

        if repo:
            idx = self._indexes.get(repo)
            if idx is None:
                raise KeyError(
                    f"Repo '{repo}' is not indexed. "
                    "POST /repos with the repo URL to index it first."
                )
            results = idx.search(query, top_k=top_k)
            # Tag every result with its source repo for downstream display
            for r in results:
                r["repo"] = repo
            return results

        # --- Cross-repo search ---
        # Give each repo an equal slice of the budget (at least 2 results).
        # Using floor division means more repos = fewer results per repo,
        # which keeps total results near top_k before the final cut.
        per_repo_k = max(2, top_k // len(self._indexes))
        all_results: list[dict] = []

        for name, idx in self._indexes.items():
            try:
                repo_results = idx.search(query, top_k=per_repo_k)
                for r in repo_results:
                    r["repo"] = name
                all_results.extend(repo_results)
            except Exception:
                logger.exception("Search failed for repo=%s — skipping", name)

        # Re-rank all partial results by similarity score (highest = best)
        # and return only the global top_k
        all_results.sort(key=lambda r: r.get("score", 0), reverse=True)
        return all_results[:top_k]

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    def list_repos(self) -> list[dict]:
        """Return all indexed repos with their chunk counts.

        Chunk count is a quick proxy for index size and is useful for
        verifying that a repo was indexed successfully.
        """
        return [
            {"repo": name, "chunks": len(idx.vectorstore.metadata)}
            for name, idx in self._indexes.items()
        ]
