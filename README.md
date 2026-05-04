# GitHub Code Assistant

A self-hosted RAG (Retrieval-Augmented Generation) API that lets your team ask natural-language questions about your GitHub repositories. Answers are grounded in actual source code — not hallucinated — and include citations back to the exact file and line numbers used.

Built for small engineering teams (up to ~10 people) managing 2–5 repos.

---

## How it works

```
User sends a question
        │
        ▼
  POST /ask  {"user_id": "alice", "question": "How does auth work?", "repo": "api-service"}
        │
        ▼
┌───────────────────────────────────────────────────────────┐
│  ChatHandler                                              │
│                                                           │
│  1. Load history   ←  Redis  (last N messages for user)  │
│  2. Search code    ←  FAISS  (top-5 relevant chunks)     │
│  3. Build prompt   ←  system + history + context + Q     │
│  4. Call LLM       ←  Groq   (llama-3.3-70b-versatile)  │
│  5. Save exchange  →  Redis  (user msg + assistant reply) │
│  6. Return answer + source citations                      │
└───────────────────────────────────────────────────────────┘
        │
        ▼
  {"answer": "Auth is handled in...", "sources": [...]}
```

### Indexing pipeline

Before questions can be answered, repos must be indexed:

```
POST /repos  {"repo_url": "https://github.com/org/repo"}
        │
        ▼
  RepoLoader          →  git clone / git pull
        │
        ▼
  PythonCodeChunker   →  AST-based chunks per function/class  (.py files)
  LineChunker         →  sliding-window chunks                (all other files)
        │
        ▼
  EmbeddingManager    →  sentence-transformers (all-MiniLM-L6-v2)
        │
        ▼
  VectorStoreFAISS    →  persisted to  data/indexes/{repo_name}/
```

Indexes survive restarts. On startup the app automatically loads all indexes from disk.

---

## Architecture

```
app/
├── main.py                     Application entry point + ASGI lifespan
│
├── api/
│   ├── ask.py                  POST /ask       — user questions
│   ├── repos.py                POST/GET /repos — repo management (admin)
│   └── health.py               GET /health/live|ready
│
├── services/
│   ├── chat_handler.py         Orchestrates: memory → RAG → LLM → save
│   ├── rag_service.py          Multi-repo FAISS registry + search
│   └── memory_service.py       Per-user chat history (Redis)
│
├── chat_models/
│   └── groq_model.py           Groq API wrapper (stateless)
│
├── code_indexer/
│   ├── repo_loader.py          git clone/pull + file discovery
│   ├── code_chunker.py         AST-based Python chunker
│   └── line_chunker.py         Sliding-window chunker for other languages
│
├── RAG/
│   └── FAISS_RAG.py            FAISS index + embedding manager (core RAG logic)
│
├── infrastructure/
│   └── redis_client.py         Shared Redis client
│
└── utils/
    └── config.py               Pydantic settings (reads .env)

scripts/
└── build_rag_index.py          CLI tool to index repos from the command line

data/
└── indexes/
    └── {repo-name}/            FAISS index files for each indexed repo
        ├── faiss.index
        └── meta.pkl
```

---

## Prerequisites

| Dependency | Version | Purpose |
|---|---|---|
| Python | 3.11+ | runtime |
| Redis | 7+ | conversation memory |
| Git | any | repo cloning |
| Groq API key | — | LLM inference (free tier available) |

---

## Setup

### 1. Clone this repo

```bash
git clone https://github.com/your-org/GitHubCodeAssistant
cd GitHubCodeAssistant
```

### 2. Create a virtual environment

```bash
python -m venv venv
source venv/bin/activate      # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 3. Configure environment variables

Create a `.env` file in the project root:

```env
# Required
GROQ_API_TOKEN=gsk_your_groq_api_token_here

# Redis (defaults work with docker-compose)
REDIS_HOST=localhost
REDIS_PORT=6379

# Storage
INDEXES_DIR=data/indexes

# Chat memory
CHAT_HISTORY_LIMIT=20      # max messages per user
CHAT_HISTORY_TTL=86400     # seconds before idle history expires (24h)

# Admin endpoint protection (set this in shared environments)
ADMIN_TOKEN=your_secret_token
```

Get a free Groq API key at https://console.groq.com.

### 4. Start Redis

**With Docker (recommended):**

```bash
docker-compose up redis -d
```

**Or locally (macOS):**

```bash
brew install redis && brew services start redis
```

### 5. Start the application

```bash
uvicorn app.main:app --reload
```

The app starts at `http://localhost:8000`.
Open `http://localhost:8000/docs` for the interactive Swagger UI.

---

## Running with Docker Compose

```bash
docker-compose up --build
```

This starts both the app (port 8000) and Redis (port 6379).

---

## Indexing repos

### Option A — HTTP API

```bash
curl -X POST http://localhost:8000/repos \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer your_secret_token" \
  -d '{"repo_url": "https://github.com/your-org/your-repo"}'
```

Response:
```json
{"repo": "your-repo", "chunks_indexed": 843}
```

### Option B — CLI script

```bash
# Index one repo
python -m scripts.build_rag_index https://github.com/your-org/api-service

# Index multiple repos at once
python -m scripts.build_rag_index \
  https://github.com/your-org/api-service \
  https://github.com/your-org/frontend \
  https://github.com/your-org/shared-libs
```

### Check what is indexed

```bash
curl http://localhost:8000/repos
```

Response:
```json
{
  "repos": [
    {"repo": "api-service",  "chunks": 843},
    {"repo": "frontend",     "chunks": 1204},
    {"repo": "shared-libs",  "chunks": 312}
  ]
}
```

---

## API Reference

### `POST /ask`

Ask a question about the indexed codebase.

**Request body:**

```json
{
  "user_id":  "alice",
  "question": "How does the authentication middleware work?",
  "repo":     "api-service"
}
```

| Field | Type | Required | Description |
|---|---|---|---|
| `user_id` | string | yes | Identifies the user. Used as the Redis key for conversation history. Any stable string works: username, UUID, email. |
| `question` | string | yes | The question in plain natural language. |
| `repo` | string | no | Scope the search to one repo. Omit to search all indexed repos. |

**Response:**

```json
{
  "answer": "Authentication is handled by the `verify_token` function in `app/auth.py`. It validates a JWT from the Authorization header using PyJWT. If validation fails, it raises HTTP 401...",
  "sources": [
    {
      "repo":   "api-service",
      "file":   "app/auth.py",
      "symbol": "verify_token",
      "lines":  "12-34",
      "score":  0.8923
    },
    {
      "repo":   "api-service",
      "file":   "app/middleware.py",
      "symbol": "AuthMiddleware",
      "lines":  "45-89",
      "score":  0.7641
    }
  ]
}
```

| Response field | Description |
|---|---|
| `answer` | LLM-generated answer grounded in the retrieved code. |
| `sources[].repo` | Which repository the chunk came from. |
| `sources[].file` | File path inside the repo. |
| `sources[].symbol` | Function or class name (null for non-Python files). |
| `sources[].lines` | Line range used, e.g. `"12-34"`. |
| `sources[].score` | Cosine similarity score 0.0–1.0. Higher = more relevant. |

**Error codes:**

| Status | Meaning |
|---|---|
| 404 | The `repo` you specified is not indexed yet. Use `POST /repos` first. |
| 503 | The chat service failed to start. Check server logs for startup errors. |
| 500 | Unexpected error. Check server logs. |

---

### `POST /repos`

Index a new repository or refresh an existing one.

**Headers:**
```
Authorization: Bearer <ADMIN_TOKEN>
```
Not required if `ADMIN_TOKEN` is unset in `.env`.

**Request body:**
```json
{"repo_url": "https://github.com/your-org/your-repo"}
```

**Response:**
```json
{"repo": "your-repo", "chunks_indexed": 843}
```

What this operation does:
1. Clones the repo to `data/repos/{repo_name}/` (or runs `git pull` if already cloned).
2. Walks all source files, skipping `node_modules`, `__pycache__`, `venv`, etc.
3. Chunks Python files with AST (one chunk per function/class).
4. Chunks all other supported files with a sliding window (50 lines, 10-line overlap).
5. Generates embeddings using `sentence-transformers/all-MiniLM-L6-v2`.
6. Saves the FAISS index to `data/indexes/{repo_name}/`.
7. Updates the in-memory registry — no restart needed.

Re-indexing the same repo is safe. The old index is fully replaced.

---

### `GET /repos`

List all indexed repositories and their chunk counts.

**Response:**
```json
{
  "repos": [
    {"repo": "api-service", "chunks": 843},
    {"repo": "frontend",    "chunks": 1204}
  ]
}
```

---

### `GET /health/live`

Liveness probe — always 200 if the process is running.
```json
{"status": "ok"}
```

### `GET /health/ready`

Readiness probe — 200 when both RAG and chat services are ready; 503 otherwise.
```json
{"status": "ready"}
```

---

## Multi-turn conversations

The assistant remembers conversation history per `user_id`. Follow-up questions work without repeating context:

```bash
# First question
curl -X POST http://localhost:8000/ask \
  -d '{"user_id": "alice", "question": "How does auth work?", "repo": "api-service"}'

# Follow-up — no need to repeat the context
curl -X POST http://localhost:8000/ask \
  -d '{"user_id": "alice", "question": "What does it return on failure?"}'
```

History is stored in Redis, keyed by `user_id`. It persists across server restarts.
Use distinct user IDs for distinct team members.

**Memory configuration:**
- `CHAT_HISTORY_LIMIT=20` — max messages stored per user (older ones are dropped)
- `CHAT_HISTORY_TTL=86400` — seconds before idle history is auto-deleted (24 h)

---

## Supported file types

| Extension | Chunker | Notes |
|---|---|---|
| `.py` | AST (PythonCodeChunker) | One chunk per top-level function or class. Most precise for Python. |
| `.js` `.ts` `.tsx` `.jsx` | Line (LineChunker) | 50-line window, 10-line overlap. |
| `.go` `.java` `.rb` `.rs` | Line | Same sliding-window approach. |
| `.md` `.yaml` `.yml` | Line | Documentation and config files. |
| `.json` `.toml` `.sh` | Line | Config and scripts. |

To add support for a new extension:
1. Add it to `_LINE_EXTS` in `app/services/rag_service.py`.
2. Add it to `_SUPPORTED_EXTENSIONS` in `app/code_indexer/repo_loader.py`.

---

## Configuration reference

| Variable | Default | Description |
|---|---|---|
| `GROQ_API_TOKEN` | — | **Required.** Groq API key from console.groq.com. |
| `REDIS_HOST` | `localhost` | Redis host. Use `redis` when running in Docker Compose. |
| `REDIS_PORT` | `6379` | Redis port. |
| `INDEXES_DIR` | `data/indexes` | Directory where FAISS indexes are persisted on disk. |
| `CHAT_HISTORY_LIMIT` | `20` | Max messages stored per user in Redis. |
| `CHAT_HISTORY_TTL` | `86400` | Seconds (24 h) before an idle user's history is deleted from Redis. |
| `ADMIN_TOKEN` | — | Bearer token for `POST /repos`. Leave unset for local dev only. |

---

## Key design decisions

| Decision | Rationale |
|---|---|
| One FAISS index per repo | Independent re-indexing; scoped search; clear per-repo metrics |
| No intent classifier | Every question is a code question — routing adds latency without benefit |
| `asyncio.to_thread()` for blocking calls | FAISS + embeddings + Groq SDK are synchronous; offloading keeps the event loop free |
| Stateless LLM model | Memory lives in Redis, not in the model — survives restarts, shareable across workers |
| `ast.iter_child_nodes` not `ast.walk` | Prevents methods being indexed twice (once standalone and once inside their class chunk) |
| Redis `lpush` + `reversed()` for history | O(1) prepend per write; reading in reverse gives correct chronological order for the LLM |
| Always reset before re-indexing | Prevents stale or deleted chunks from accumulating across multiple index runs |

---

## Local development tips

```bash
# Start app with auto-reload
uvicorn app.main:app --reload --log-level info

# Interactive API docs
open http://localhost:8000/docs

# Check a user's Redis history
redis-cli lrange chat:alice 0 -1

# Clear a user's history
redis-cli del chat:alice

# Index a repo from the command line
python -m scripts.build_rag_index https://github.com/your-org/repo
```
