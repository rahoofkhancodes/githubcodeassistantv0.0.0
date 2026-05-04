# Debugging Guide — GitHub Code Assistant

A step-by-step reference for junior developers. Each section explains what the code is doing, what can go wrong, and exactly how to find and fix it.

---

## How to Read This Guide

The system has six layers that execute in sequence on every request. Bugs almost always live in exactly one layer. Read the symptoms → find the matching section → follow the steps.

```
HTTP Request
    │
    ▼
[1] FastAPI startup & routing        ← ImportError, 503 at boot
    │
    ▼
[2] Repo cloning & chunking          ← git errors, empty index
    │
    ▼
[3] FAISS embedding & index          ← wrong results, index not found
    │
    ▼
[4] Redis chat history               ← ConnectionError, wrong message order
    │
    ▼
[5] Groq LLM call                    ← 401, rate limit, slow response
    │
    ▼
[6] Response assembly                ← missing sources, empty answer
```

---

## Before You Start — The Checklist

Run these five checks first. Most bugs are caught here.

```bash
# 1. Is the server running?
curl http://localhost:8000/health/live
# Expected: {"status": "ok"}

# 2. Is Redis running?
docker ps | grep redis
# Expected: a running container on port 6379

# 3. Are repos indexed?
curl http://localhost:8000/repos
# Expected: {"repos": [{"repo": "...", "chunks": 2375}]}
# If repos list is empty: run POST /repos first

# 4. Do you have a GROQ_API_TOKEN?
# Open .env and confirm GROQ_API_TOKEN is set (not empty, not the example value)

# 5. Are all packages installed?
python -m pip install -r requirements.txt
```

---

## Layer 1 — FastAPI Startup

**File:** [app/main.py](../app/main.py)

### What the code does

`main.py` uses FastAPI's **lifespan** pattern — a special `@asynccontextmanager` function that runs once at startup before the server accepts any requests. It creates four objects in order:

```python
# The order matters: each service depends on the one above it
1. RAGService()      → loads FAISS indexes from disk
2. ChatBotModel()    → connects to Groq, validates the API token
3. MemoryService()   → wraps Redis (connection is lazy — no ping at init)
4. ChatHandler()     → wires the three above together
```

If RAGService or ChatBotModel fail, `app.state.chat_handler` is set to `None` and every `/ask` request returns `503 Service Unavailable`. This is **intentional** — a broken pipeline serves wrong answers, and a 503 is easier to debug than a silent hallucination.

### Common errors

#### `ModuleNotFoundError: No module named 'X'`

```
# What happened: package installed to wrong Python version
# Fix: always install with python -m pip, not just pip
python -m pip install -r requirements.txt

# Verify the right python is being used
python --version
which python     # Unix
where python     # Windows
```

#### `ValidationError: Extra inputs are not permitted`

```
# What happened: .env has variables not defined in Settings class
# Location: app/utils/config.py

# The Settings class uses:
class Config:
    extra = "ignore"   # ← this silently ignores unknown .env variables

# If you removed extra = "ignore" by accident, old .env variables
# (DATABASE_URL, WHATSAPP_ACCESS_TOKEN etc.) will crash startup.
# Fix: add extra = "ignore" back to the Config inner class.
```

#### `ChatHandler unavailable — RAG=FAILED model=FAILED`

```
# Check the log lines above this message — the actual exception
# is always logged before this warning.

# Common causes:
# - GROQ_API_TOKEN missing → ValueError at ChatBotModel.__init__()
# - data/indexes/ doesn't exist → RAGService scan returns empty (not an error)
# - Redis import fails → check ModuleNotFoundError above

# To inspect startup logs:
uvicorn app.main:app --reload 2>&1 | head -50
```

#### `503 on /ask` even though server is running

```
# Means ChatHandler is None. Check:
curl http://localhost:8000/health/ready
# {"status": "initializing"} → startup failed for a service

# Look at uvicorn terminal output for lines like:
# ERROR    code-assistant  RAGService failed to initialise
# ERROR    code-assistant  ChatBotModel failed to initialise — check GROQ_API_TOKEN
```

---

## Layer 2 — Repo Cloning and Chunking

**Files:** [app/code_indexer/repo_loader.py](../app/code_indexer/repo_loader.py), [app/code_indexer/code_chunker.py](../app/code_indexer/code_chunker.py), [app/code_indexer/line_chunker.py](../app/code_indexer/line_chunker.py)

### What the code does

When you `POST /repos`, the system:

1. **Clones** the repo into `data/repos/{repo_name}/` using `subprocess.run(["git", "clone", ...])`. On subsequent calls it runs `git pull` instead.
2. **Walks** the repo tree using `os.walk()`. Directories like `node_modules`, `__pycache__`, and `venv` are pruned **in-place** before `os.walk` descends into them — this is the `dirs[:] = [d for d in dirs if d not in _IGNORE_DIRS]` line. Without the `[:]` (in-place mutation), the pruning would not work.
3. **Chunks** each file — Python files go through `PythonCodeChunker` (AST-based, one chunk per function/class), everything else goes through `LineChunker` (sliding window, 50 lines, 10-line overlap).

**Why AST for Python?**
The AST chunker calls `ast.iter_child_nodes(tree)` — NOT `ast.walk(tree)`. The difference: `ast.walk` visits every node recursively, so a method inside a class would create two chunks (once as part of the ClassDef, once as a standalone FunctionDef). `iter_child_nodes` only visits direct children of the module, so methods are always part of their class chunk and never duplicated.

### Common errors

#### `POST /repos → "Indexing failed"` (500)

```bash
# The detailed error is always in the server terminal, not the HTTP response.
# Look for lines like:
# ERROR    code-assistant.repos   Failed to index repo: https://...

# Most common cause: git not installed or not in PATH
git --version
# If this fails: install git and restart the terminal

# Second most common: private repo with no credentials
# Use a GitHub Personal Access Token in the URL:
# https://YOUR_TOKEN@github.com/org/private-repo
```

#### `POST /repos → {"chunks_indexed": 0}` (success but empty)

```bash
# The repo was cloned but no supported file types were found.
# Check what files are in the repo:
ls data/repos/your-repo-name/

# Supported extensions are in repo_loader.py:
# .py .js .ts .tsx .jsx .go .java .rb .rs .md .yaml .yml .json .toml .sh
# If your repo uses .cs, .php, .cpp etc, they are not indexed.

# Fix: add the extension to _SUPPORTED_EXTENSIONS in repo_loader.py
# and to _LINE_EXTS in rag_service.py
```

#### Chunks seem wrong (wrong line numbers, methods counted twice)

```python
# Check if ast.iter_child_nodes is being used, not ast.walk
# In app/code_indexer/code_chunker.py, line 69:
for node in ast.iter_child_nodes(tree):   # ← correct
# NOT:
for node in ast.walk(tree):               # ← wrong, causes duplicates

# To inspect what a file produces:
from app.code_indexer.code_chunker import PythonCodeChunker
chunks = PythonCodeChunker().chunk_file("app/services/chat_handler.py")
for c in chunks:
    print(c['symbol'], c['start_line'], c['end_line'])
```

#### First indexing takes 2–3 minutes then succeeds

```
# Normal behaviour on first run.
# The sentence-transformers model (all-MiniLM-L6-v2, 22 MB) is being
# downloaded from HuggingFace to ~/.cache/huggingface/
# Subsequent runs load from cache and take seconds.
# Do not restart the server during the download.
```

---

## Layer 3 — FAISS Embedding and Search

**File:** [app/RAG/FAISS_RAG.py](../app/RAG/FAISS_RAG.py)

### What the code does

FAISS is a vector similarity search library. The code uses `IndexFlatIP` — a flat index that computes inner product (dot product) between vectors. To make this equivalent to cosine similarity, **all vectors are L2-normalized before being stored and before every search**:

```python
faiss.normalize_L2(emb_arr)   # normalize chunk vectors at index time
faiss.normalize_L2(q)         # normalize query vector at search time
scores, ids = self.index.search(q, top_k)
```

After normalization, `scores[i]` is a value between -1 and 1, where 1.0 = identical direction = perfect semantic match. A score above 0.5 is generally a good match for code retrieval.

**The metadata alignment rule:**
FAISS stores only vectors and integer IDs. Chunk metadata (file path, symbol, line numbers) is stored in a separate Python list `vectorstore.metadata` where `metadata[i]` corresponds to FAISS vector ID `i`. If you ever add vectors without adding metadata, or delete vectors without removing metadata, results will be wrong. This is why `vectorstore.reset()` is always called before a full re-index — it wipes both the FAISS vectors and the metadata list atomically.

### Common errors

#### Search returns irrelevant results

```python
# Step 1: Check if the index was built successfully
from app.RAG.FAISS_RAG import RAGIndex
idx = RAGIndex(persist_dir="data/indexes/your-repo")
print("Chunks in index:", len(idx.vectorstore.metadata))
# If 0: index is empty — re-run POST /repos

# Step 2: Inspect what the top result actually contains
results = idx.search("your question here", top_k=5)
for r in results:
    print(f"Score: {r['score']:.3f}  File: {r['meta']['file']}")
    print(r['text'][:200])
    print("---")

# Step 3: If scores are all below 0.3, the question is too vague.
# Try more specific language matching the code — function names,
# variable names, or exact phrases from the source.
```

#### `RuntimeError: Index not initialized`

```python
# The FAISS index was not loaded from disk before search was called.
# This happens if:
# - data/indexes/{repo_name}/faiss.index doesn't exist (never indexed)
# - The file is corrupt (partial write during a crash)

# Fix:
import os
os.path.exists("data/indexes/your-repo/faiss.index")   # check
os.path.exists("data/indexes/your-repo/meta.pkl")       # both must exist

# If missing or corrupt: re-index the repo
# curl -X POST http://localhost:8000/repos -H "Authorization: Bearer TOKEN" \
#      -H "Content-Type: application/json" -d '{"repo_url": "..."}'
```

#### Index loads fine but wrong chunks are returned

```python
# Likely cause: metadata and vectors are out of sync.
# This happens if add_chunks() was called multiple times without reset().

from app.RAG.FAISS_RAG import RAGIndex
idx = RAGIndex(persist_dir="data/indexes/your-repo")

faiss_count = idx.vectorstore.index.ntotal
meta_count  = len(idx.vectorstore.metadata)
print(f"FAISS vectors: {faiss_count}, metadata entries: {meta_count}")
# These MUST be equal. If not: re-index the repo.
```

---

## Layer 4 — Redis Chat History

**Files:** [app/services/memory_service.py](../app/services/memory_service.py), [app/infrastructure/redis_client.py](../app/infrastructure/redis_client.py)

### What the code does

Redis stores each user's conversation as a List at key `chat:{user_id}`. The key design choice: `LPUSH` (prepend) is used, so the list is **always newest-first in Redis**. When reading, `LRANGE 0 -1` returns all items newest-first, then `reversed()` converts them to oldest-first (chronological order) before passing to the LLM.

**Insertion order is critical.** Because LPUSH prepends, `add_message("assistant")` is called **before** `add_message("user")` in `chat_handler.py`. This seems backwards but produces the correct chronological order after reversal:

```
LPUSH assistant  → list: [assistant]
LPUSH user       → list: [user, assistant]
reversed()       → [assistant, user]  ← chronological ✓
```

If you swap the order in `chat_handler.py`, the LLM will see questions before answers, which produces confused multi-turn responses.

### Common errors

#### `redis.exceptions.ConnectionError: Error 10061`

```bash
# Redis is not running. This is the most common error.

# Check if Docker is running:
docker ps

# Start Redis:
docker run -d -p 6379:6379 --name redis redis:7

# If container exists but stopped:
docker start redis

# Verify Redis is up:
docker exec redis redis-cli ping
# Expected: PONG
```

#### `ConnectionError` on Windows even though Docker is running

```bash
# Docker Desktop sometimes starts but doesn't forward ports correctly.
# Fix 1: Restart Docker Desktop
# Fix 2: Check REDIS_HOST in .env — must be "localhost" not "redis"
#         ("redis" is the Docker Compose service name — only valid inside Docker network)

# Fix 3: Test the port directly
python -c "import socket; s=socket.create_connection(('localhost',6379), timeout=2); print('OK')"
```

#### Chat history appears mixed up (answers before questions)

```python
# Check insertion order in app/services/chat_handler.py lines 134-135:
self.memory.add_message(user_id, "assistant", answer_text)  # first
self.memory.add_message(user_id, "user", question)           # second

# This is correct. If these two lines are swapped, history comes back wrong.

# Inspect Redis directly:
import redis, json
r = redis.Redis(decode_responses=True)
raw = r.lrange("chat:your_user_id", 0, -1)
for msg in raw:
    print(json.loads(msg))
# newest message should be at index 0
```

#### History not persisting between sessions

```bash
# Redis data is in-memory by default — it's lost when the container stops.
# To persist: start Redis with AOF (append-only file):
docker run -d -p 6379:6379 --name redis redis:7 redis-server --appendonly yes

# Or use docker-compose.yml (already configured with --appendonly yes)
docker compose up -d
```

#### `decode_responses` error / bytes instead of strings

```python
# The redis_client in app/infrastructure/redis_client.py uses:
redis_client = redis.Redis(host=..., port=..., decode_responses=True)
#                                                ^^^^^^^^^^^^^^^^^^^
# Without this, Redis returns bytes: b'{"role": "user"}'
# json.loads() can handle bytes, but explicit decoding is cleaner.
# If you see b'...' prefixed strings anywhere, check this setting.
```

---

## Layer 5 — Groq LLM Call

**File:** [app/chat_models/groq_model.py](../app/chat_models/groq_model.py)

### What the code does

`ChatBotModel` is a **stateless** wrapper around the Groq Python SDK. "Stateless" means the class holds no conversation memory — the entire message history (system prompt + Redis history + RAG context + question) is passed in on every call. The Groq API is synchronous; FastAPI's async route handlers wrap the call with `asyncio.to_thread()` to avoid blocking the event loop.

The model used is `llama-3.3-70b-versatile`. Key fact: this model runs on Groq's custom LPU hardware and produces output at ~750 tokens/second — significantly faster than GPU-based inference.

### Common errors

#### `ValueError: GROQ_API_TOKEN not found in environment`

```bash
# Check your .env file:
cat .env | grep GROQ

# Must look like:
GROQ_API_TOKEN=gsk_...

# Common mistakes:
# - spaces around = sign:  GROQ_API_TOKEN = gsk_...  ← invalid
# - wrong variable name:   GROQ_API_KEY=...          ← wrong name
# - value in quotes but with extra space: "gsk_... " ← trailing space

# After fixing .env, restart uvicorn (dotenv is read at startup)
```

#### `groq.AuthenticationError: 401`

```bash
# Token is set but invalid or expired.
# Get a new token from: https://console.groq.com
# The token format starts with: gsk_
```

#### `groq.RateLimitError: 429`

```
# Free tier limit: 14,400 requests/day, 30 req/min
# During eval runs you can hit the per-minute limit.

# Fixes:
# 1. Add a sleep between eval test cases:
#    time.sleep(2)  in eval/runner.py run_all()

# 2. Switch to a smaller/faster model in groq_model.py:
model = "llama-3.1-8b-instant"   # faster, lower quality

# 3. Upgrade to Groq paid tier
```

#### LLM response is very slow (> 10 seconds)

```
# The LLM call is the slowest part of the pipeline (~500ms–3s).
# If it consistently takes > 5s, check:
# 1. Context window: are you sending too many history messages?
#    settings.chat_history_limit controls the cap (default 20).
#    Reduce to 10 for faster responses.
# 2. Temperature: 0.7 is fine. Very high values (> 1.0) can produce
#    longer rambling answers.
# 3. Network: Groq is a cloud API — latency depends on your connection.
```

#### Answer ignores the retrieved code and makes things up

```
# The system prompt in chat_handler.py instructs the model to only use
# the provided context:
_SYSTEM_PROMPT = (
    "Answer questions using only the code context provided below. "
    "...If the answer is not in the context, say so — do not guess."
)
# If the LLM is still hallucinating, the issue is retrieval (Layer 3)
# — the wrong chunks are being sent to the LLM.
# Debug retrieval first (see Layer 3 above).
```

---

## Layer 6 — Response Assembly

**File:** [app/services/chat_handler.py](../app/services/chat_handler.py)

### What the code does

After the LLM responds, `chat_handler.py` builds the `sources` list that is returned alongside the answer. Each source entry pulls from the chunk's `meta` dict:

```python
sources = [
    {
        "repo":   r.get("repo"),
        "file":   r.get("meta", {}).get("file"),      # absolute path
        "symbol": r.get("meta", {}).get("symbol"),    # None for line chunks
        "lines":  f"{start_line}-{end_line}",
        "score":  round(r.get("score", 0), 4),
    }
    for r in results
]
```

### Common errors

#### Sources list is empty even when an answer is returned

```python
# The RAG search returned results but they were lost.
# Add a temporary debug log in chat_handler.py:
logger.info("RAG results: %d chunks", len(results))
for r in results:
    logger.info("  score=%.3f  file=%s", r.get("score", 0), r.get("meta", {}).get("file"))

# Then make a request and check the uvicorn terminal.
# If results is empty: the question produced no matches above the similarity threshold.
# Try a more specific question.
```

#### `sources[i]["file"]` shows an absolute Windows path

```
# The file path stored in chunk metadata is whatever os.walk returned,
# which on Windows is a backslash path like:
# C:\Users\idesi\...\data\repos\oeav2\app\main.py

# This is cosmetic — the file path is for display only.
# The UI normalises it with .replace("\\", "/") before rendering.
# If you want relative paths in the index, modify repo_loader.py to use:
# os.path.relpath(full_path, start=repo_path)
```

---

## Debugging the Streamlit UI

**File:** [ui/app.py](../ui/app.py)

### Common errors

#### `TypeError: string indices must be integers`

```python
# fetch_repos() in ui/app.py reads GET /repos.
# The endpoint returns {"repos": [...]} not just [...].
# The fix is already in the code:
data = r.json()
return data["repos"] if isinstance(data, dict) else data

# If you see this error again, check that line — it may have been overwritten.
```

#### UI shows "Server offline" in red

```
# The Streamlit app calls GET /health/live.
# If that returns anything other than 200, the badge goes red.
# Start the FastAPI server: uvicorn app.main:app --reload --port 8000
```

#### Repo dropdown is empty

```bash
# Either no repos are indexed, or GET /repos returned an error.
# Check in your browser:
# http://localhost:8000/repos
# If it returns {"detail": "RAG service is not available."}
# → uvicorn started but RAGService failed. Check uvicorn terminal logs.
```

---

## Debugging the Evaluation System

**Files:** [eval/runner.py](../eval/runner.py), [eval/test_cases.json](../eval/test_cases.json)

### Common errors

#### `ConnectionRefusedError` when running `python -m eval.runner`

```bash
# Server is not running.
# The runner now checks connectivity upfront and exits with:
# "ERROR: Cannot reach http://localhost:8000"
# "Start the server first: uvicorn app.main:app --reload --port 8000"

# Start the server, then retry.
```

#### All tests return `status: "error"`

```bash
# Every test hits the same API error.
# Run a single test manually to see the raw error:
curl -X POST http://localhost:8000/ask \
  -H "Content-Type: application/json" \
  -d '{"user_id": "debug", "question": "test"}'

# Common cause: no repos indexed yet.
# POST /repos first, then re-run the eval suite.
```

#### Hit Rate is 0% but the answer looks correct

```
# The expected_files in test_cases.json don't match the actual file paths.
# File paths in the index are absolute paths from the OS, e.g.:
# C:\Users\idesi\...\data\repos\oeav2\app\code_indexer\repo_loader.py

# The runner checks with partial match:
if exp in src_file or exp in meta_file:
# So "repo_loader.py" should match the full path.
# If it still fails, print the actual source files in a test:

from eval.runner import EvalRunner, TestCase
runner = EvalRunner()
tc = TestCase(id="x", name="x", question="How does the repo loader work?")
result = runner.run_one(tc)
for src in result.sources:
    print(src.get("meta", {}).get("file", ""))
# Now update expected_files in test_cases.json to match
```

---

## Reading the Logs

uvicorn prints structured logs. Here is how to read them:

```
2025-04-25 10:23:01 INFO  code-assistant          startup: initialising services…
2025-04-25 10:23:02 INFO  code-assistant.rag       Loaded index: repo=oeav2  chunks=2375
2025-04-25 10:23:02 INFO  code-assistant           RAGService ready. Indexed repos: ['oeav2']
2025-04-25 10:23:03 INFO  code-assistant.groq      ChatBotModel ready  model=llama-3.3-70b-versatile
2025-04-25 10:23:03 INFO  code-assistant           ChatHandler ready — all systems go
                     │          │                   │
                     │          │                   └── Message
                     │          └────────────────────── Logger name (which file/class)
                     └───────────────────────────────── Timestamp
```

Logger names map directly to source files:

| Logger name | File |
|---|---|
| `code-assistant` | `app/main.py` |
| `code-assistant.rag` | `app/services/rag_service.py` |
| `code-assistant.chat_handler` | `app/services/chat_handler.py` |
| `code-assistant.memory` | `app/services/memory_service.py` |
| `code-assistant.groq` | `app/chat_models/groq_model.py` |
| `code-assistant.repos` | `app/api/repos.py` |
| `code-assistant.code_chunker` | `app/code_indexer/code_chunker.py` |
| `code-assistant.repo_loader` | `app/code_indexer/repo_loader.py` |

To increase log verbosity for a specific logger during debugging:

```python
# Add to app/main.py after logging.basicConfig(...)
logging.getLogger("code-assistant.rag").setLevel(logging.DEBUG)
# DEBUG logs include per-chunk details during indexing
```

---

## Quick Diagnostic Script

Save and run this when something is wrong and you are not sure where:

```python
# scripts/diagnose.py
import requests, redis, os, sys
from pathlib import Path

API = "http://localhost:8000"
RED = "\033[91m"; GRN = "\033[92m"; RST = "\033[0m"

def ok(msg):  print(f"{GRN}✓{RST}  {msg}")
def err(msg): print(f"{RED}✗{RST}  {msg}")

# 1. FastAPI
try:
    r = requests.get(f"{API}/health/live", timeout=3)
    ok(f"FastAPI running  ({r.status_code})")
except Exception as e:
    err(f"FastAPI unreachable — {e}")
    err("   → Run: uvicorn app.main:app --reload --port 8000")

# 2. Redis
try:
    rc = redis.Redis(host="localhost", port=6379, decode_responses=True)
    rc.ping()
    ok("Redis running")
except Exception as e:
    err(f"Redis unreachable — {e}")
    err("   → Run: docker run -d -p 6379:6379 --name redis redis:7")

# 3. GROQ_API_TOKEN
from dotenv import load_dotenv
load_dotenv()
token = os.getenv("GROQ_API_TOKEN")
if token and token.startswith("gsk_"):
    ok(f"GROQ_API_TOKEN set  ({token[:8]}...)")
else:
    err("GROQ_API_TOKEN missing or invalid")
    err("   → Add GROQ_API_TOKEN=gsk_... to .env")

# 4. Indexes on disk
idx_dir = Path("data/indexes")
if idx_dir.exists():
    repos = [d.name for d in idx_dir.iterdir() if d.is_dir()]
    if repos:
        ok(f"Indexes on disk: {repos}")
    else:
        err("data/indexes/ is empty — no repos indexed yet")
        err("   → POST /repos with a repo URL")
else:
    err("data/indexes/ does not exist")

# 5. Repos via API (only if server is up)
try:
    r = requests.get(f"{API}/repos", timeout=3)
    data = r.json()
    repos = data.get("repos", []) if isinstance(data, dict) else data
    if repos:
        for repo in repos:
            ok(f"Indexed: {repo['repo']}  ({repo['chunks']} chunks)")
    else:
        err("No repos indexed in running server")
except Exception:
    pass   # already reported FastAPI down above
```

```bash
python scripts/diagnose.py
```

---

## Glossary — Terms Used in the Code

| Term | What it means |
|---|---|
| **RAG** | Retrieval-Augmented Generation — searching a vector index for relevant context before asking an LLM |
| **FAISS** | Facebook AI Similarity Search — the library that stores and searches embedding vectors |
| **IndexFlatIP** | The FAISS index type used here — brute-force inner product search (exact, not approximate) |
| **L2 normalization** | Scaling a vector to length 1 so that inner product == cosine similarity |
| **Embedding** | A 384-dimensional float vector that represents the semantic meaning of a text |
| **Chunk** | A piece of source code (one function, one class, or 50 lines) stored as a dict with `text`, `file`, `symbol`, `start_line`, `end_line` |
| **AST** | Abstract Syntax Tree — Python's built-in parser representation of source code |
| **iter_child_nodes** | Visits only top-level nodes in an AST (not recursive) — avoids indexing methods twice |
| **LPUSH** | Redis command that prepends to a list (inserts at index 0) |
| **LRANGE** | Redis command that reads a slice of a list |
| **LTRIM** | Redis command that trims a list to a maximum length |
| **asyncio.to_thread** | Runs a blocking (synchronous) function in a thread pool so FastAPI's async event loop is not blocked |
| **lifespan** | FastAPI startup/shutdown hook — runs initialization code before the server accepts requests |
| **decode_responses=True** | Redis client setting that returns strings instead of bytes |
| **top_k** | Number of most-similar chunks to retrieve from FAISS |
| **MRR** | Mean Reciprocal Rank — evaluation metric: average of 1/rank of first correct result |
