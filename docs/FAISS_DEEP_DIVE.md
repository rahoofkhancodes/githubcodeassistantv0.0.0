# FAISS Deep Dive — GitHub Code Assistant

How Facebook AI Similarity Search works, why we use it, how it is wired into this codebase, and what the research says about its strengths and limitations.

---

## 1. The Core Problem FAISS Solves

Given a large collection of high-dimensional vectors (code chunk embeddings), find the _k_ vectors most similar to a query vector — fast.

A naïve approach computes the distance between the query and every stored vector. For 2,375 chunks (one indexed repo) at 384 dimensions each, that is 2,375 × 384 = **912,000 floating-point operations per query**. On a single CPU this is fast enough. But for 100 repos (237,500 chunks), it becomes 91,200,000 operations — and that is before considering that sentence-transformers encodes queries at ~30–80 ms.

FAISS addresses this with a family of index types that trade exactness for speed. This project uses the **simplest, most exact** type — `IndexFlatIP` — because the dataset is small. The document explains what that means and when to upgrade.

> "FAISS contains algorithms that search in sets of vectors of any size, up to ones that possibly do not fit in RAM. It also contains supporting code for evaluation and parameter tuning."
> — [Johnson et al. 2019, Billion-scale similarity search with GPUs](https://arxiv.org/abs/1702.08734)

---

## 2. What a Vector Embedding Is

Before FAISS can search, text must be turned into a vector.

The embedding model (`all-MiniLM-L6-v2`, loaded in `EmbeddingManager`) maps any piece of text to a point in 384-dimensional space such that **semantically similar texts land near each other**.

```
"How does the repo loader work?"   → [0.021, -0.114, 0.308, ... ]  (384 floats)
"def load_repo(self, url):"        → [0.019, -0.109, 0.312, ... ]  (384 floats)
"def build_index(self):"           → [0.002,  0.541, 0.011, ... ]  (384 floats)
```

The first two vectors are close (high cosine similarity). The third is far away. FAISS returns the first — the `load_repo` function — when the user asks about the repo loader.

The embedding model is trained on natural language tasks. Code-specific models (e.g. `voyage-code-2`, `text-embedding-3-small`) can improve retrieval quality for code but require external API calls.

> Reference: [Reimers & Gurevych 2019, Sentence-BERT](https://arxiv.org/abs/1908.10084)

---

## 3. Cosine Similarity vs. Euclidean Distance

FAISS supports many distance metrics. This project uses **cosine similarity via the inner product with L2 normalization** — the pattern is standard for text retrieval.

### Why cosine, not Euclidean?

Cosine similarity measures the **angle** between vectors, ignoring magnitude. Two chunks about the same topic will be in similar directions in embedding space even if they have different lengths (and therefore different vector norms). Euclidean distance would penalize longer chunks simply for having larger-magnitude vectors.

### How `IndexFlatIP` achieves cosine similarity

`IndexFlatIP` computes **inner product** (dot product) between vectors. For unit vectors, inner product equals cosine similarity:

```
cosine(a, b) = (a · b) / (||a|| × ||b||)
             = a · b   if ||a|| = ||b|| = 1
```

So normalizing all vectors to unit length before adding them to FAISS — and normalizing the query before searching — makes `IndexFlatIP` equivalent to a cosine similarity search.

**In the code** (`app/RAG/FAISS_RAG.py:141-142`):

```python
faiss.normalize_L2(emb_arr)    # normalize chunk vectors before insert
# ...
faiss.normalize_L2(q)          # normalize query vector before search
scores, ids = self.index.search(q, top_k)
```

After normalization, `scores[i]` is a value in `[-1, 1]`, where `1.0` means identical direction (perfect semantic match) and `0.0` means orthogonal (unrelated). In practice, useful matches score between `0.5` and `0.9`.

> Reference: [FAISS Wiki — MetricType](https://github.com/facebookresearch/faiss/wiki/MetricType-and-distances)

---

## 4. Index Types — What We Use and What Exists

FAISS provides a spectrum of index types. Understanding this spectrum explains why we chose `IndexFlatIP` for now and when to upgrade.

### 4a. `IndexFlatIP` (current)

| Property | Value |
|---|---|
| Exactness | **Exact** — guaranteed nearest neighbours |
| Search complexity | O(n × d) — linear scan |
| Build time | O(n × d) — just copies vectors in |
| Memory | 4 bytes × n × d (float32) |
| Requires training | No |
| Suitable up to | ~500k vectors |

For 2,375 chunks at 384 dimensions: 2375 × 384 × 4 bytes = **3.5 MB**. Trivially fits in RAM. Search takes ~1–5 ms on a laptop CPU.

This is the right choice for a team of 5 with 2–3 repos. You do not need approximate search when your dataset fits in L3 cache.

### 4b. `IndexIVFFlat` (next step for scale)

Inverted File Index — divides the vector space into `nlist` Voronoi cells (clusters). At search time, only the `nprobe` nearest cells are searched.

```python
# Example: 100 clusters, search 10 of them
quantizer = faiss.IndexFlatIP(d)
index = faiss.IndexIVFFlat(quantizer, d, nlist=100, faiss.METRIC_INNER_PRODUCT)
index.train(all_vectors)   # required — learns cluster centroids
index.add(all_vectors)
index.nprobe = 10          # search 10 clusters instead of all 100
```

Trade-off: ~10× faster search, but may miss some true nearest neighbours (recall ≈ 0.95 with good `nprobe`). Requires training step on representative data.

Suitable at: **500k – 10M vectors**.

### 4c. `IndexHNSW` (fast approximate, no training)

Hierarchical Navigable Small World graph — stores vectors in a multi-layer graph. Navigation follows graph edges to reach nearby vectors without scanning all of them.

```python
index = faiss.IndexHNSWFlat(d, M=32)   # M = edges per node
# No .train() needed
index.add(all_vectors)
```

Very fast searches (sub-millisecond at millions of vectors), memory-intensive (extra graph structure), no training needed. Used by Qdrant and Weaviate under the hood.

Suitable at: **100k+ vectors**, especially when rebuild time is expensive.

### 4d. `IndexIVFPQ` (maximum compression)

Product Quantization compresses each vector from 384 floats (1,536 bytes) to a compact code (e.g. 64 bytes) by splitting into sub-vectors and quantizing each. Loses some precision but reduces memory by 24×.

Suitable at: **>10M vectors**, or when RAM is constrained.

> Reference: [Jégou, Douze & Schmid 2011, Product Quantization for Nearest Neighbor Search](https://ieeexplore.ieee.org/document/5432202)

### Summary table

| Index type | Exact? | Needs training? | Memory | Best for |
|---|---|---|---|---|
| `IndexFlatIP` | Yes | No | n × d × 4B | < 500k vectors |
| `IndexIVFFlat` | ~95% | Yes | ~same + cluster meta | 500k – 10M |
| `IndexHNSWFlat` | ~99% | No | n × d × 4B + graph | 100k+, fast queries |
| `IndexIVFPQ` | ~90% | Yes | n × d / compression_ratio | > 10M vectors |

---

## 5. How FAISS Is Used in This Codebase

### Layer 1 — `VectorStoreFAISS` (`app/RAG/FAISS_RAG.py`)

The low-level wrapper. Owns the `faiss.Index` object and the `metadata` list (Python list of chunk dicts, aligned 1:1 with the FAISS integer IDs).

Key methods:

| Method | What it does |
|---|---|
| `reset()` | Creates a fresh `IndexFlatIP(384)` — discards all vectors |
| `add_documents(docs, embeddings)` | `normalize_L2` → `index.add()` → `metadata.extend()` |
| `search(query_embedding, top_k)` | `normalize_L2(q)` → `index.search(q, k)` → zip scores with metadata |
| `save()` | `faiss.write_index()` + `pickle.dump(metadata)` |
| `load()` | `faiss.read_index()` + `pickle.load(metadata)` |

**Why metadata is stored separately from FAISS:**

FAISS stores only float32 vectors and integer IDs. It has no concept of file paths, symbol names, or line numbers. Those live in `self.metadata[i]` — a plain Python list where index `i` corresponds exactly to FAISS internal ID `i`. When FAISS returns `ids = [42, 7, 103]`, we look up `metadata[42]`, `metadata[7]`, `metadata[103]`.

```
FAISS index:                metadata list:
  vector 0  ←──────────────→  {"file": "repo_loader.py", "symbol": "load_repo", ...}
  vector 1  ←──────────────→  {"file": "code_chunker.py", "symbol": "chunk_file", ...}
  vector 42 ←──────────────→  {"file": "rag_service.py", "symbol": "search", ...}
```

This alignment is **append-only and must never be broken**. `vectorstore.reset()` is called before a re-index precisely to prevent the vectors and metadata lists from going out of sync.

### Layer 2 — `RAGIndex` (`app/RAG/FAISS_RAG.py`)

The mid-level manager for one repo. Owns an `EmbeddingManager` (the sentence-transformer model) and a `VectorStoreFAISS`. Exposes:

- `add_chunks(chunks)` — calls `EmbeddingManager.generate_embeddings()` in batch, then `vectorstore.add_documents()`
- `search(query, top_k)` — embeds the query string, calls `vectorstore.search()`

**Embedding batch size** is 64 (default in `sentence_transformers`). For 2,375 chunks this means ~38 batches. Each batch runs a forward pass through the 6-layer transformer model and produces a 384-dim vector per text.

### Layer 3 — `RAGService` (`app/services/rag_service.py`)

The service layer. Maintains `_indexes: dict[str, RAGIndex]` — one entry per repo.

**Startup:** `_load_existing_indexes()` scans `data/indexes/` and calls `RAGIndex(persist_dir=...)` for each subdirectory. The persisted `faiss.index` and `meta.pkl` files are loaded into RAM. No re-embedding happens on restart — this is why startup is fast.

**Search (multi-repo):** When no repo is specified, each `RAGIndex.search()` is called with `per_repo_k = max(2, top_k // len(indexes))`. Results from all repos are pooled and globally re-ranked by cosine score. This prevents a large repo from dominating over a small but highly relevant one.

```python
# rag_service.py:175
per_repo_k = max(2, top_k // len(self._indexes))   # budget per repo
# ... search all repos ...
all_results.sort(key=lambda r: r.get("score", 0), reverse=True)
return all_results[:top_k]
```

---

## 6. Persistence Format

After indexing, two files are written per repo under `data/indexes/{repo_name}/`:

```
data/indexes/
└── oeav2/
    ├── faiss.index     ← binary FAISS index (vectors only, 3.5 MB for 2375 chunks)
    └── meta.pkl        ← Python pickle of List[dict] (chunk metadata, ~1 MB)
```

`faiss.write_index` and `faiss.read_index` use FAISS's own cross-platform binary format. It is not human-readable. The `meta.pkl` is a standard Python pickle — readable with `pickle.load()`.

**Why pickle for metadata?**

Pickle is simple and preserves arbitrary Python dicts without a schema. The alternative (JSON) would work too but is slower to read/write for thousands of records. The trade-off is that pickle files are not portable across Python major versions and are a security concern if loaded from untrusted sources. For this use case (data written and read by the same service) pickle is fine.

**Disk space estimates:**

| Chunks | `faiss.index` | `meta.pkl` | Total |
|---|---|---|---|
| 2,375 (1 repo) | 3.5 MB | ~1 MB | ~4.5 MB |
| 10,000 (4 repos) | 14.6 MB | ~4 MB | ~19 MB |
| 50,000 (20 repos) | 73 MB | ~20 MB | ~93 MB |

---

## 7. What FAISS Does Not Do

Understanding the limitations is as important as understanding the capabilities.

### 7a. No semantic understanding in FAISS

FAISS is a pure **numerical search engine**. It does not understand language. All semantic understanding is in the embedding model. If `all-MiniLM-L6-v2` produces similar embeddings for two unrelated texts, FAISS will return them as matches. The quality of retrieval is bounded by the embedding model.

### 7b. No BM25 / keyword matching

FAISS does dense vector search. It will miss results that contain an exact keyword the user typed if that keyword does not create a similar embedding direction. For example, a question about `_IGNORE_DIRS` (a specific variable name) may not retrieve the right chunk if the embedding model does not encode that token distinctly.

**Hybrid search** (dense + sparse BM25) improves recall significantly. Reciprocal Rank Fusion (RRF) is the standard method for combining the two ranked lists:

```
RRF_score(d) = Σ 1 / (k + rank_i(d))    where k = 60
```

> Reference: [Cormack, Clarke & Buettcher 2009, Reciprocal Rank Fusion](https://dl.acm.org/doi/10.1145/1571941.1572114)

Tools that support hybrid search natively: Qdrant, Elasticsearch, Weaviate.

### 7c. No incremental updates (for `IndexFlatIP`)

`IndexFlatIP` supports `add()` (append vectors) but not `remove()` or `update()`. If a function is renamed or deleted in a repo, the old embedding persists in the index until the entire index is rebuilt.

This is why `vectorstore.reset()` is called before every re-index. A full rebuild takes ~10–60 seconds depending on repo size — acceptable for an on-demand `/repos` endpoint.

For true incremental updates, `IndexIDMap` can wrap any flat index and allows deletion by ID, but metadata management becomes more complex.

### 7d. Not distributed

FAISS runs in a single process. It cannot be sharded across machines. The current architecture has one `RAGService` instance per API process, loading all indexes into that process's RAM.

If you need distributed vector search (multiple servers, hundreds of millions of vectors), the right tool is **Qdrant** or **Milvus** — purpose-built distributed vector databases that expose a network API and handle sharding internally.

> Reference: [Qdrant — Architecture Overview](https://qdrant.tech/documentation/concepts/collections/)

---

## 8. Approximate Nearest Neighbours — The Research Foundation

The algorithms FAISS implements are grounded in decades of ANN (Approximate Nearest Neighbour) research. Key papers:

### Inverted File + Product Quantization
Jégou, Douze & Schmid (2011) introduced product quantization for ANN search, enabling billion-scale search on a single machine by compressing 128-dim vectors to 64 bytes. This is the foundation of `IndexIVFPQ`.

### HNSW
Malkov & Yashunin (2018) showed that navigable small world graphs achieve state-of-the-art recall/speed tradeoff for ANN search, outperforming tree-based methods at high dimensions. Used in `IndexHNSWFlat`.

### Billion-scale search on GPUs
Johnson, Douze & Jégou (2019) showed FAISS can search 1 billion vectors in < 1 second on a V100 GPU using `GpuIndexIVFPQ`. The CPU version (`faiss-cpu`) is used in this project because no GPU is available in the Docker environment.

### DPR — why dense retrieval beats keyword search for semantic questions
Karpukhin et al. (2020) showed that dense passage retrieval (embedding-based) outperforms BM25 keyword search on open-domain question answering by 9–19% top-20 accuracy, especially for paraphrased or semantically rephrased queries. This justifies the choice of FAISS over a keyword search approach.

---

## 9. Upgrade Path

When to move beyond the current `IndexFlatIP`:

| Signal | Action |
|---|---|
| > 500k chunks (20+ large repos) | Switch to `IndexIVFFlat` with 512 clusters |
| Search latency > 100 ms | Switch to `IndexHNSWFlat` or deploy on GPU |
| Need to delete individual chunks | Wrap with `IndexIDMap` |
| Need distributed / multi-node | Migrate to Qdrant or Milvus |
| Poor recall on exact variable/function names | Add BM25 hybrid search with RRF merging |

The switch from `IndexFlatIP` to `IndexIVFFlat` requires:
1. A training step (`index.train(sample_vectors)`) — run once on a representative sample
2. Setting `index.nprobe` appropriately (start at `sqrt(nlist)`, tune for recall/speed)
3. No changes to the rest of the pipeline — the `search()` API is the same

---

## References

1. Johnson, J., Douze, M., & Jégou, H. (2019). **Billion-scale similarity search with GPUs**. IEEE TPAMI. https://arxiv.org/abs/1702.08734

2. Jégou, H., Douze, M., & Schmid, C. (2011). **Product Quantization for Nearest Neighbor Search**. IEEE TPAMI, 33(1), 117–128. https://ieeexplore.ieee.org/document/5432202

3. Malkov, Y. A., & Yashunin, D. A. (2018). **Efficient and Robust Approximate Nearest Neighbor Search Using Hierarchical Navigable Small World Graphs**. IEEE TPAMI, 42(4), 824–836. https://arxiv.org/abs/1603.09320

4. Karpukhin, V., et al. (2020). **Dense Passage Retrieval for Open-Domain Question Answering**. EMNLP 2020. https://arxiv.org/abs/2004.04906

5. Reimers, N., & Gurevych, I. (2019). **Sentence-BERT: Sentence Embeddings using Siamese BERT-Networks**. EMNLP 2019. https://arxiv.org/abs/1908.10084

6. Cormack, G. V., Clarke, C. L. A., & Buettcher, S. (2009). **Reciprocal Rank Fusion outperforms Condorcet and individual Rank Learning Methods**. SIGIR 2009. https://dl.acm.org/doi/10.1145/1571941.1572114

7. Lewis, P., et al. (2020). **Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks**. NeurIPS 2020. https://arxiv.org/abs/2005.11401

8. Guo, R., et al. (2022). **Manu: A Cloud Native Vector Database Management System**. VLDB 2022. https://arxiv.org/abs/2206.13843 *(context for distributed vector DB alternatives)*

9. FAISS GitHub Wiki — **Guidelines to choose an index**. https://github.com/facebookresearch/faiss/wiki/Guidelines-to-choose-an-index

10. FAISS GitHub Wiki — **MetricType and distances**. https://github.com/facebookresearch/faiss/wiki/MetricType-and-distances
