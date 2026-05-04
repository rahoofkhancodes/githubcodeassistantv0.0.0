"""faiss_index.py
RAG index manager using sentence-transformers + FAISS.

Usage:
    from app.rag.faiss_index import RAGIndex

    rag = RAGIndex(persist_dir="data/indexes/my-repo")
    results = rag.search("How does auth work?", top_k=5)
    # results: list of dicts with keys: score, text, meta
"""

import os
import hashlib
import pickle
import numpy as np
from typing import List, Dict, Any, Optional

try:
    from sentence_transformers import SentenceTransformer
except Exception as e:
    raise ImportError("sentence-transformers is required. pip install sentence-transformers") from e

try:
    import faiss
except Exception as e:
    raise ImportError("faiss is required. Install faiss-cpu or faiss-gpu") from e

from PyPDF2 import PdfReader


# ---------- Utilities ----------
def _ensure_dir(path: str):
    os.makedirs(path, exist_ok=True)


def _file_mtime(path: str) -> float:
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0.0


def _file_checksum(path: str, blocksize: int = 65536) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for block in iter(lambda: f.read(blocksize), b""):
                h.update(block)
        return h.hexdigest()
    except OSError:
        return ""


# ---------- PDF Loader (simple) ----------
class PDFLoader:
    @staticmethod
    def load_pdf(file_path: str) -> List[str]:
        """Return a list of page texts (one string per page)."""
        reader = PdfReader(file_path)
        texts = []
        for page in reader.pages:
            try:
                texts.append(page.extract_text() or "")
            except Exception:
                texts.append("")
        return texts


# ---------- Embedding Manager ----------
class EmbeddingManager:
    def __init__(self, model_name: str = "all-MiniLM-L6-v2", device: str = "cpu"):
        self.model_name = model_name
        # sentence-transformers accepts 'device' param on newer versions; fallback if not available
        try:
            self.model = SentenceTransformer(model_name, device=device)
        except TypeError:
            # older versions might not accept device parameter
            self.model = SentenceTransformer(model_name)
        self.dim = self.model.get_sentence_embedding_dimension()

    def generate_embeddings(self, texts: List[str], batch_size: int = 64) -> List[List[float]]:
        """Batch-encode texts into embeddings (list of vectors)."""
        # sentence-transformers returns numpy array
        embeddings = self.model.encode(texts, batch_size=batch_size, show_progress_bar=False, convert_to_numpy=True)
        return embeddings.tolist()


# ---------- Vector Store wrapping FAISS ----------
class VectorStoreFAISS:
    def __init__(self, embedding_dim: int, persist_directory: str):
        self.embedding_dim = embedding_dim
        self.persist_directory = persist_directory
        _ensure_dir(self.persist_directory)
        self.index_file = os.path.join(self.persist_directory, "faiss.index")
        self.meta_file = os.path.join(self.persist_directory, "meta.pkl")

        # in-memory state
        self.index: Optional[faiss.Index] = None
        self.metadata: List[Dict[str, Any]] = []  # metadata aligned with vectors
        self._loaded = False

    def _build_index_flat_ip(self):
        # Use inner-product index with normalized vectors to approximate cosine similarity
        index = faiss.IndexFlatIP(self.embedding_dim)
        return index

    def save(self):
        if self.index is None:
            raise RuntimeError("No index to save")
        faiss.write_index(self.index, self.index_file)
        with open(self.meta_file, "wb") as f:
            pickle.dump(self.metadata, f)

    def load(self) -> bool:
        """Try to load index & metadata from disk. Return True on success, False otherwise."""
        if not (os.path.exists(self.index_file) and os.path.exists(self.meta_file)):
            return False
        try:
            self.index = faiss.read_index(self.index_file)
            with open(self.meta_file, "rb") as f:
                self.metadata = pickle.load(f)
            self._loaded = True
            return True
        except Exception as e:
            # failed to load
            print("Failed to load FAISS index:", e)
            return False

    def reset(self):
        self.index = self._build_index_flat_ip()
        self.metadata = []
        self._loaded = True

    def add_documents(self, docs: List[Dict[str, Any]], embeddings: List[List[float]]):
        """Add docs and embeddings to the index. docs is a list of metadata dicts (must align with embeddings)."""
        if len(docs) != len(embeddings):
            raise ValueError("docs and embeddings length mismatch")
        emb_arr = np.array(embeddings).astype("float32")
        # normalize for cosine-like similarity with IndexFlatIP
        faiss.normalize_L2(emb_arr)
        if self.index is None:
            self.index = self._build_index_flat_ip()
        self.index.add(emb_arr)
        # extend metadata for each vector (we assume vectors append in same order)
        self.metadata.extend(docs)
        self._loaded = True

    def search(self, query_embedding: List[float], top_k: int = 3) -> List[Dict[str, Any]]:
        """Search with one query embedding. Returns list of result dicts containing text, score, id, meta."""
        if self.index is None:
            raise RuntimeError("Index not initialized")
        q = np.array([query_embedding]).astype("float32")
        faiss.normalize_L2(q)
        scores, ids = self.index.search(q, top_k)
        results = []
        for score, idx in zip(scores[0].tolist(), ids[0].tolist()):
            if idx < 0 or idx >= len(self.metadata):
                continue
            meta = self.metadata[idx]
            results.append({
                "score": float(score),
                "id": meta.get("id"),
                "text": meta.get("text"),
                "meta": meta
            })
        return results


# ---------- RAG Index Manager (high level) ----------
class RAGIndex:
    def __init__(self, pdf_path: Optional[str] = None, persist_dir: str = "data/faiss_rag", chunk_words: int = 150, chunk_overlap: int = 30,
                 embed_model: str = "all-MiniLM-L6-v2", device: str = "cpu"):
        """
        Args:
            pdf_path: path to source PDF
            persist_dir: where to persist faiss index and metadata
            chunk_words: approximate number of words per chunk
            chunk_overlap: words overlap between chunks
        """
        self.pdf_path = pdf_path
        self.persist_dir = persist_dir
        _ensure_dir(self.persist_dir)

        self.chunk_words = max(50, chunk_words)
        self.chunk_overlap = max(0, min(self.chunk_words - 1, chunk_overlap))

        self.embed_model_name = embed_model
        self.device = device

        self.embedding_manager = EmbeddingManager(model_name=self.embed_model_name, device=self.device)
        self.vectorstore = VectorStoreFAISS(embedding_dim=self.embedding_manager.dim, persist_directory=self.persist_dir)

        # track source file checksum/mtime to detect changes
        self._source_mtime = None
        self._source_checksum = None

        # attempt to load existing index (if up-to-date it will be used)
        # self._ensure_index_loaded()

        if self.pdf_path:
            self._ensure_index_loaded()
        else:
            # initialize empty index for external chunk ingestion
            if not self.vectorstore.load():
                self.vectorstore.reset()

    # ---------- chunking ----------
    def _chunk_text(self, text: str) -> List[str]:
        words = text.split()
        if not words:
            return []
        chunks = []
        start = 0
        n = len(words)
        while start < n:
            end = min(start + self.chunk_words, n)
            chunk = " ".join(words[start:end])
            chunks.append(chunk)
            start += self.chunk_words - self.chunk_overlap
        return chunks

    def _extract_chunks_from_pdf(self) -> List[Dict[str, Any]]:
        pages = PDFLoader.load_pdf(self.pdf_path)
        all_chunks = []
        uid = 0
        for page_num, page_text in enumerate(pages):
            if not page_text:
                continue
            page_chunks = self._chunk_text(page_text)
            for c in page_chunks:
                meta = {"id": uid, "text": c, "source": os.path.basename(self.pdf_path), "page": page_num}
                all_chunks.append(meta)
                uid += 1
        return all_chunks

    # ---------- index lifecycle ----------
    def _is_index_up_to_date(self) -> bool:
        if not os.path.exists(os.path.join(self.persist_dir, "faiss.index")):
            return False
        mtime = _file_mtime(self.pdf_path)
        checksum = _file_checksum(self.pdf_path)
        if self._source_mtime is None or self._source_checksum is None:
            # try to read stored metadata if exists
            meta_state_file = os.path.join(self.persist_dir, "source_state.pkl")
            if os.path.exists(meta_state_file):
                try:
                    with open(meta_state_file, "rb") as f:
                        state = pickle.load(f)
                        self._source_mtime = state.get("mtime")
                        self._source_checksum = state.get("checksum")
                except Exception:
                    pass
        # if persisted state matches current file -> up-to-date
        return (self._source_mtime == mtime and self._source_checksum == checksum)

    def _write_source_state(self):
        meta_state_file = os.path.join(self.persist_dir, "source_state.pkl")
        with open(meta_state_file, "wb") as f:
            pickle.dump({"mtime": _file_mtime(self.pdf_path), "checksum": _file_checksum(self.pdf_path)}, f)

    def _ensure_index_loaded(self):
        """Load persisted index if available and up-to-date, otherwise build it."""
        # quick checks
        if self.pdf_path and not os.path.exists(self.pdf_path):
            raise FileNotFoundError(f"PDF not found: {self.pdf_path}")

        # if index exists and metadata file exists try load
        loaded = self.vectorstore.load()
        if loaded and self._is_index_up_to_date():
            # loaded and up-to-date: good to go
            return

        # else: (re)build
        self.build_index()

    def build_index(self, rebuild: bool = False):
        """Create the vector index from the PDF and persist it.
           If the PDF hasn't changed and index exists, skip unless rebuild=True.
        """
        if not self.pdf_path:
            raise RuntimeError("build_index() requires a PDF source")

        if not os.path.exists(self.pdf_path):
            raise FileNotFoundError(f"PDF not found: {self.pdf_path}")

        if not rebuild and self.vectorstore.load() and self._is_index_up_to_date():
            # already good
            return

        # extract chunks
        chunks = self._extract_chunks_from_pdf()
        if not chunks:
            raise RuntimeError("No chunks extracted from PDF - empty or failed read")

        # texts = [c["text"] for c in chunks]

        texts = []

        start_id = len(self.vectorstore.metadata)

        for i, c in enumerate(chunks):
            if "text" not in c:
                raise ValueError("Chunk missing 'text' field")
            if "id" not in c:
                c["id"] = start_id + i
            texts.append(c["text"])

        # compute embeddings in batch
        embeddings = self.embedding_manager.generate_embeddings(texts)

        # reset index and add vectors
        self.vectorstore.reset()
        self.vectorstore.add_documents(chunks, embeddings)

        # persist
        self.vectorstore.save()
        self._write_source_state()



    def add_chunks(self, chunks: List[Dict[str, Any]]):
        """
        Add externally generated chunks (e.g., from GitHub repos) into FAISS index.
        Each chunk must contain a 'text' field and metadata.
        """

        if not chunks:
            return

        texts = [c["text"] for c in chunks]

        embeddings = self.embedding_manager.generate_embeddings(texts)

        if self.vectorstore.index is None:
            self.vectorstore.reset()

        self.vectorstore.add_documents(chunks, embeddings)

        self.vectorstore.save()

    # ---------- query ----------
    def search(self, query: str, top_k: int = 3) -> List[Dict[str, Any]]:
        """Embed a single query and run search. Returns list of results with metadata."""
        if not query or not query.strip():
            return []

        # load index if necessary
        if not self.vectorstore._loaded:
            if not self.vectorstore.load():
                raise RuntimeError("Vector index not initialized")

        q_embs = self.embedding_manager.generate_embeddings([query])
        q_emb = q_embs[0]
        results = self.vectorstore.search(q_emb, top_k=top_k)
        return results


# # If module run directly, provide a small demo (won't run in production environments where heavy deps missing)
# if __name__ == "__main__":
#     import argparse
#     parser = argparse.ArgumentParser(description="Build or test FAISS RAG index")
#     parser.add_argument("--pdf", type=str, required=True, help="Path to PDF to index")
#     parser.add_argument("--persist_dir", type=str, default="data/faiss_rag", help="Directory to store index")
#     parser.add_argument("--rebuild", action="store_true", help="Force rebuild index")
#     args = parser.parse_args()

#     rag = RAGIndex(pdf_path=args.pdf, persist_dir=args.persist_dir)
#     if args.rebuild:
#         rag.build_index(rebuild=True)
#     else:
#         print("Index ready. Try searching with rag.search('your question')")
