# System Design — GitHub Code Assistant

Two diagrams covering code-level structure and full system architecture, followed by engineering notes on design decisions, bottlenecks, and improvements.

---

## Diagram 1 — Project Structure

How the code is organised internally: which modules exist, what each owns, and how they wire together at the import level.

```mermaid
flowchart TB

    subgraph Entry["Entry Point"]
        Main["app/main.py\nFastAPI + lifespan startup"]
    end

    subgraph API["API Layer  ·  app/api/"]
        AskRoute["/ask\nPOST — validate + dispatch"]
        ReposRoute["/repos\nPOST index · GET list"]
        HealthRoute["/health\nlive · ready probes"]
    end

    subgraph Services["Service Layer  ·  app/services/"]
        ChatHandler["ChatHandler\nOrchestrator\nhistory → search → LLM → persist"]
        RAGService["RAGService\nIndex Registry\ndict{repo → RAGIndex}"]
        MemoryService["MemoryService\nChat History\nRedis LPUSH / LRANGE"]
    end

    subgraph LLMLayer["LLM Layer  ·  app/chat_models/"]
        GroqModel["ChatBotModel\nGroq Wrapper\nstateless · sync"]
    end

    subgraph RAGLayer["RAG Layer  ·  app/rag/"]
        RAGIndex["RAGIndex\nIndex Manager\nper-repo lifecycle"]
        EmbeddingMgr["EmbeddingManager\nEncoder\nall-MiniLM-L6-v2 · 384-dim"]
        VectorStore["VectorStoreFAISS\nFAISS Wrapper\nIndexFlatIP + normalize_L2"]
    end

    subgraph IndexingLayer["Indexing Layer  ·  app/code_indexer/"]
        RepoLoader["RepoLoader\ngit clone · git pull\nos.walk + prune"]
        PythonChunker["PythonCodeChunker\nAST Parser\niter_child_nodes · 1 chunk/symbol"]
        LineChunker["LineChunker\nSliding Window\n50 lines · 10 overlap"]
    end

    subgraph Infra["Infrastructure  ·  app/infrastructure/"]
        RedisClient["redis_client\nShared Connection\ndecode_responses=True"]
    end

    subgraph Config["Config  ·  app/utils/"]
        Settings["Settings\npydantic-settings\nreads .env · extra=ignore"]
    end

    %% Entry wires
    Main -->|"mounts routers"| AskRoute
    Main -->|"mounts routers"| ReposRoute
    Main -->|"mounts routers"| HealthRoute
    Main -->|"lifespan creates"| ChatHandler
    Main -->|"lifespan creates"| RAGService
    Main -->|"lifespan creates"| MemoryService
    Main -->|"lifespan creates"| GroqModel

    %% API → Services
    AskRoute -->|"asyncio.to_thread"| ChatHandler
    ReposRoute -->|"asyncio.to_thread"| RAGService
    HealthRoute -->|"checks state"| RAGService

    %% Orchestrator wiring
    ChatHandler --> RAGService
    ChatHandler --> GroqModel
    ChatHandler --> MemoryService

    %% RAG Service → RAG Layer
    RAGService -->|"one per repo"| RAGIndex
    RAGService --> RepoLoader
    RAGService --> PythonChunker
    RAGService --> LineChunker

    %% RAG Layer internals
    RAGIndex --> EmbeddingMgr
    RAGIndex --> VectorStore

    %% Infrastructure
    MemoryService --> RedisClient
    RedisClient --> Settings
    RAGService --> Settings
    GroqModel --> Settings
```

### Notes

#### What each component does

| Component | Responsibility |
|---|---|
| `app/main.py` | Creates the FastAPI app, runs the lifespan startup sequence, mounts the three routers |
| `AskRoute` | Validates the incoming request, checks ChatHandler is available, delegates via `asyncio.to_thread` |
| `ReposRoute` | Verifies the bearer token, delegates to `RAGService.index_repo()` via `asyncio.to_thread` |
| `HealthRoute` | Liveness (`/live`) always returns 200. Readiness (`/ready`) returns 503 until startup completes |
| `ChatHandler` | The only place that knows how RAG + LLM + Memory fit together. Runs the 6-step pipeline on every question |
| `RAGService` | Maintains `dict[repo_name → RAGIndex]` loaded from disk at startup. Routes searches to one or all repos |
| `MemoryService` | Wraps Redis. Stores messages with `LPUSH` (newest-first) and reverses on read for chronological order |
| `ChatBotModel` | Stateless Groq wrapper. Accepts a messages array, returns a string. Validates token at construction |
| `RAGIndex` | Owns one FAISS index for one repo. Handles chunking → embedding → index → persist lifecycle |
| `EmbeddingManager` | Loads `all-MiniLM-L6-v2` once, encodes text in batches of 64 |
| `VectorStoreFAISS` | Wraps `faiss.IndexFlatIP`. Normalises all vectors (L2) before insert and search to achieve cosine similarity |
| `RepoLoader` | Clones or pulls a repo. Walks the file tree pruning ignored dirs in-place |
| `PythonCodeChunker` | Uses `ast.iter_child_nodes` — top-level only, avoids duplicate method chunks |
| `LineChunker` | Sliding window (50 lines, 10 overlap) for non-Python files |
| `redis_client` | Singleton `redis.Redis` instance, thread-safe, shared across all services |
| `Settings` | Single `pydantic-settings` instance read at import time. `extra="ignore"` silences stale `.env` keys |

#### Key design decisions

- **One RAGIndex per repo** — allows scoped search, independent re-indexing, and per-repo chunk count reporting without touching other repos.
- **`asyncio.to_thread` boundary** — the entire service layer is synchronous (FAISS, redis-py, Groq SDK are all sync libraries). Instead of rewriting them as async, `to_thread` keeps the FastAPI event loop unblocked.
- **Metadata stored separately from FAISS** — FAISS only stores vectors and integer IDs. The `metadata` list in `VectorStoreFAISS` maps index `i` → chunk dict. This alignment is strictly append-only; `reset()` is always called before a full re-index to prevent drift.
- **ChatHandler set to `None` on partial startup** — if either RAGService or ChatBotModel fails, `chat_handler` is `None` and every `/ask` returns 503. A broken pipeline silently serving wrong answers is worse than a clear failure.

#### Potential bottlenecks

- `EmbeddingManager` is initialised once but `encode()` is called synchronously inside the thread pool on every `/ask`. If concurrent requests hit the encoder simultaneously they queue up behind each other (sentence-transformers is not thread-safe under concurrent calls to the same model instance).
- `VectorStoreFAISS` search is O(n×d) — fine at 2,375 chunks but degrades linearly as repos are added.

---

## Diagram 2 — System Architecture

Full end-to-end data flow: ingestion pipeline, retrieval pipeline, external services, and storage layers.

```mermaid
flowchart LR

    subgraph Clients["Clients"]
        DevUI["Developer\nStreamlit UI\n:8501"]
        AdminCLI["Admin\ncurl / CLI\nbuild_rag_index.py"]
        TeamAPI["Team Member\nHTTP client\nSlack bot / script"]
    end

    subgraph Gateway["API Gateway\nFastAPI · uvicorn · :8000"]
        AskEndpoint["POST /ask\nValidate · Dispatch"]
        ReposEndpoint["POST /repos\nAuth · Dispatch"]
        HealthEndpoint["GET /health/*\nLive · Ready"]
    end

    subgraph QueryPipeline["Query Pipeline  (per request)"]
        Orchestrator["Chat Orchestrator\nChatHandler"]
        HistoryLoader["History Loader\nRedis LRANGE → reversed"]
        Retriever["Retriever\nRAGService.search()"]
        ContextBuilder["Context Builder\nformat chunks → prompt"]
        LLMCaller["LLM Caller\nChatBotModel.chat_response()"]
        HistoryWriter["History Writer\nRedis LPUSH × 2"]
    end

    subgraph IndexingPipeline["Indexing Pipeline  (on POST /repos)"]
        GitWorker["Git Worker\nRepoLoader\nclone · pull"]
        FileWalker["File Walker\nos.walk + prune\n_IGNORE_DIRS"]
        ASTChunker["AST Chunker\nPythonCodeChunker\n1 chunk / function · class"]
        LineChunkerBox["Line Chunker\nLineChunker\n50 lines · 10 overlap"]
        EmbeddingWorker["Embedding Worker\nEmbeddingManager\nbatch encode · 384-dim"]
        IndexWriter["Index Writer\nVectorStoreFAISS\nnormalize_L2 · FAISS.add()"]
    end

    subgraph Storage["Storage"]
        Redis[("Redis :6379\nchat:{user_id}\nLPUSH · LTRIM · EXPIRE\nTTL 24h · max 20 msgs")]
        FAISSIndex[("Local Disk\ndata/indexes/{repo}/\nfaiss.index\nmeta.pkl")]
        RepoStore[("Local Disk\ndata/repos/{repo}/\ncloned source files")]
    end

    subgraph External["External Services"]
        GitHub["GitHub\nRemote Repository"]
        GroqCloud["Groq Cloud\nllama-3.3-70b-versatile\n~750 tok/sec"]
        HuggingFace["HuggingFace Hub\nall-MiniLM-L6-v2\n22 MB · cached on first run"]
    end

    subgraph EvalLayer["Evaluation Layer"]
        EvalRunner["Eval Runner\neval/runner.py\nHit Rate · MRR · Latency"]
        EvalDashboard["Eval Dashboard\nStreamlit page\n2_Evaluate.py"]
        TestCases["Test Cases\neval/test_cases.json"]
    end

    %% Client → Gateway
    DevUI -->|"POST /ask\nGET /repos"| AskEndpoint
    TeamAPI -->|"POST /ask"| AskEndpoint
    AdminCLI -->|"POST /repos\nBearer token"| ReposEndpoint

    %% Query path
    AskEndpoint -->|"to_thread"| Orchestrator
    Orchestrator --> HistoryLoader
    Orchestrator --> Retriever
    Orchestrator --> ContextBuilder
    Orchestrator --> LLMCaller
    Orchestrator --> HistoryWriter

    HistoryLoader <-->|"LRANGE"| Redis
    Retriever <-->|"FAISS.search()\nnormalize_L2"| FAISSIndex
    LLMCaller <-->|"HTTPS\nchat.completions.create"| GroqCloud
    HistoryWriter -->|"LPUSH × 2\nLTRIM · EXPIRE"| Redis

    %% Indexing path
    ReposEndpoint -->|"to_thread"| GitWorker
    GitWorker <-->|"git clone\ngit pull"| GitHub
    GitWorker -->|"repo path"| FileWalker
    GitWorker --> RepoStore
    FileWalker -->|".py files"| ASTChunker
    FileWalker -->|"other files"| LineChunkerBox
    ASTChunker -->|"chunks[]"| EmbeddingWorker
    LineChunkerBox -->|"chunks[]"| EmbeddingWorker
    EmbeddingWorker <-->|"first run only\ndownload weights"| HuggingFace
    EmbeddingWorker -->|"float32 vectors"| IndexWriter
    IndexWriter -->|"faiss.write_index\npickle.dump"| FAISSIndex

    %% Eval path
    EvalDashboard --> EvalRunner
    EvalRunner -->|"POST /ask"| AskEndpoint
    TestCases --> EvalRunner

    %% Startup load
    FAISSIndex -.->|"loaded at startup\nRAGService._load_existing_indexes"| Retriever
```

### Notes

#### What each component does

| Component | Role |
|---|---|
| **Chat Orchestrator** | Coordinates all 6 steps of the query pipeline. The only place that knows about all three services. |
| **History Loader** | Reads `chat:{user_id}` from Redis. Returns messages oldest-first (reversed LRANGE). Empty list for first-time users. |
| **Retriever** | Searches one or all FAISS indexes. For multi-repo: allocates `max(2, top_k / n_repos)` per repo, then globally re-ranks by cosine score. |
| **Context Builder** | Formats each chunk as a fenced code block with a `[repo] file — symbol (L12-34)` header. Falls back to "No relevant code found" if FAISS returns nothing. |
| **LLM Caller** | Sends `[system prompt, ...history, user+context]` to Groq. Receives a plain string reply. |
| **History Writer** | Writes assistant turn first, then user turn (LPUSH ordering ensures correct chronological read-back after reversal). |
| **Git Worker** | `subprocess.run(["git", "clone"])` or `["git", "pull"]`. Runs in a thread — not async. |
| **File Walker** | `os.walk` with `dirs[:] = [d for d in dirs if d not in _IGNORE_DIRS]` — prunes in-place so walk never descends into `node_modules`, `__pycache__`, etc. |
| **AST Chunker** | `ast.iter_child_nodes(tree)` — top-level only. Avoids the duplicate-method bug that `ast.walk` causes. |
| **Line Chunker** | Sliding window: window=50 lines, step=40, overlap=10. Used for `.js`, `.ts`, `.go`, `.md`, etc. |
| **Embedding Worker** | `SentenceTransformer("all-MiniLM-L6-v2").encode(texts, batch_size=64)`. Downloaded once from HuggingFace and cached at `~/.cache/huggingface/`. |
| **Index Writer** | `faiss.normalize_L2(vectors)` → `index.add()` → `faiss.write_index()` + `pickle.dump(metadata)`. |

#### Key design decisions

**Synchronous services + `asyncio.to_thread`**
All heavy operations (FAISS, sentence-transformers, Groq SDK, redis-py, git) are synchronous libraries. Rather than wrapping each in async, the boundary is drawn at the route handler level. One `to_thread` call offloads the entire pipeline.

**Flat FAISS index (`IndexFlatIP`)**
Exact nearest-neighbour search, no training step, no approximate errors. Correct choice below ~500k vectors. For 3 repos at ~2k chunks each = 6k vectors — linear scan takes < 5ms. No reason to add complexity yet.

**L2 normalisation = cosine similarity**
`faiss.normalize_L2(v)` scales all vectors to unit length. Inner product on unit vectors equals cosine similarity. This lets `IndexFlatIP` (inner product index) behave as a cosine similarity search without switching index types.

**Separate metadata list**
FAISS stores only `float32` arrays and integer row IDs. File paths, symbol names, and line numbers live in a parallel Python list `metadata[i]`. This is simple and fast but requires strict append-only discipline — `reset()` wipes both together.

**Redis LPUSH + reversed**
Prepending to a list and reversing on read is cheaper than sorting. `LTRIM` caps the list at 20 items. `EXPIRE` auto-evicts idle conversations after 24 hours. No manual cleanup needed.

#### Scaling considerations

| What scales | How to scale it |
|---|---|
| More repos / larger indexes | Switch `IndexFlatIP` → `IndexIVFFlat` (needs training, ~10× faster search) or migrate to Qdrant |
| More concurrent users | Add uvicorn workers — BUT FAISS indexes must be read-only at that point (shared volume mount). Keep `reset()`/`add()` behind a lock or serialise re-indexing through a job queue |
| Embedding throughput | Move sentence-transformers to a dedicated GPU worker (Celery + RabbitMQ). API calls embeddings over internal HTTP instead of in-process |
| Redis memory | Redis Cluster or Redis Sentinel for HA. TTL + LTRIM already bounds per-user footprint |
| Groq rate limits | Free tier: 14,400 req/day, 30 req/min. For a team of 5 × 20 queries/day = 100 req/day — well within limits. At scale: Groq paid tier or self-hosted LLaMA on GPU |

#### Potential bottlenecks

1. **Single embedding model instance** — `SentenceTransformer` is not thread-safe for concurrent encode calls. Under load, all threads serialise on the model. Fix: pool multiple model instances or move to a dedicated embedding microservice.

2. **Synchronous git operations** — `git clone` of a large repo can take 30–120 seconds. This blocks one thread-pool worker for the entire duration. Fix: move indexing to a Celery background task, return a job ID immediately from `POST /repos`, poll for completion.

3. **FAISS in-process** — the index lives in the API server's memory. If the process crashes, all in-flight queries fail. The index is rebuilt from disk on restart (fast, <5s for small repos) — but there is no replication. Fix at scale: Qdrant or Milvus with replication.

4. **No request queue** — if 5 users send questions simultaneously, 5 threads all call the embedding model. Under load, P95 latency degrades. Fix: add a request queue (Redis pub/sub or BullMQ) to serialise embedding calls.

#### Suggested improvements

| Priority | Improvement |
|---|---|
| High | Move indexing to a background task (Celery) — POST /repos currently blocks a thread for up to 2 minutes |
| High | Add an embedding model pool (2–3 instances) to support concurrent encode calls |
| Medium | Add hybrid search: FAISS dense + BM25 sparse, merged with Reciprocal Rank Fusion (RRF) — improves recall for exact symbol/variable name queries |
| Medium | Replace `meta.pkl` with SQLite for metadata — enables filtering by repo/file/symbol without loading the full list |
| Low | Swap `IndexFlatIP` for `IndexHNSWFlat` when total chunks exceed 100k — sub-millisecond search, no training step |
| Low | Add a request ID to every log line for end-to-end trace correlation across the pipeline |
