"""Index one or more GitHub repos into the code assistant's FAISS store.

Usage:
    python -m scripts.build_rag_index <repo_url> [<repo_url> ...]

Example:
    python -m scripts.build_rag_index https://github.com/your-org/api-service

The index is saved under data/indexes/<repo_name>/ and is automatically
loaded the next time the FastAPI app starts.
"""
import sys
import logging

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("build_rag_index")

from app.services.rag_service import RAGService  # noqa: E402 (needs logging configured first)


def main():
    if len(sys.argv) < 2:
        print("Usage: python -m scripts.build_rag_index <repo_url> [<repo_url> ...]")
        sys.exit(1)

    rag = RAGService()

    for repo_url in sys.argv[1:]:
        logger.info("Indexing: %s", repo_url)
        try:
            result = rag.index_repo(repo_url)
            logger.info("Done: repo=%s  chunks=%d", result["repo"], result["chunks_indexed"])
        except Exception:
            logger.exception("Failed to index %s", repo_url)


if __name__ == "__main__":
    main()
