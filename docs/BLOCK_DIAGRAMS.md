# Block Diagrams — GitHub Code Assistant

Renders natively in VS Code, GitHub, and any Markdown viewer that supports Mermaid.
Install the **"Markdown Preview Mermaid Support"** VS Code extension to see these inline.

---

## 1. System Architecture

```mermaid
block-beta
  columns 3

  Client(["👤 Team Member\n(Browser / PowerShell / curl"])

  space

  Admin(["🔑 Admin\n(Indexing repos)"])

  space:3

  block:FastAPI["⚡ FastAPI App  —  localhost:8000"]:3
    AskRoute["/ask\nPOST"]
    ReposRoute["/repos\nPOST · GET"]
    HealthRoute["/health\nGET"]
  end

  space:3

  block:Services["🧠 Services"]:3
    ChatHandler["ChatHandler\n(orchestrator)"]
    RAGService["RAGService\n(multi-repo registry)"]
    MemoryService["MemoryService\n(history)"]
  end

  space:3

  block:Models["🤖 Models & Indexing"]:3
    ChatBotModel["ChatBotModel\n(Groq wrapper)"]
    RAGIndex["RAGIndex\n(FAISS core)"]
    CodeIndexer["Code Indexer\n(chunkers + loader)"]
  end

  space:3

  block:External["☁️ External / Storage"]:3
    Groq[("Groq Cloud\nllama-3.3-70b")]
    Redis[("Redis\nchat history")]
    Disk[("Disk\ndata/indexes/")]
  end

  Client --> AskRoute
  Admin  --> ReposRoute

  AskRoute   --> ChatHandler
  ReposRoute --> RAGService
  HealthRoute --> RAGService

  ChatHandler  --> RAGService
  ChatHandler  --> ChatBotModel
  ChatHandler  --> MemoryService

  RAGService   --> RAGIndex
  RAGService   --> CodeIndexer

  ChatBotModel --> Groq
  MemoryService --> Redis
  RAGIndex     --> Disk
```

---

## 2. POST /ask — Question Answering Flow

```mermaid
flowchart TD
    A(["👤 User\nPOST /ask\n{user_id, question, repo}"])

    B["✅ Validate request\nCheck chat_handler ≠ None"]

    C["📜 Load history\nRedis LRANGE chat:{user_id}"]

    D["🔍 Embed question\nall-MiniLM-L6-v2\n→ 384-dim vector"]

    E{"Repo\nspecified?"}

    F["Search one\nFAISS index"]
    G["Search all indexes\nmerge + re-rank by score"]

    H["📄 Build context block\nfor each chunk:\n[repo] file — symbol L12-34\n``` code text ```"]

    I["💬 Assemble messages\n[system prompt]\n[...history]\n[user: context + question]"]

    J["🤖 Call Groq API\nllama-3.3-70b-versatile"]

    K["💾 Save to Redis\nLPUSH assistant answer\nLPUSH user question\nLTRIM + EXPIRE"]

    L(["✅ Response\n{answer, sources[]}"])

    A --> B --> C --> D --> E
    E -- yes --> F --> H
    E -- no  --> G --> H
    H --> I --> J --> K --> L

    style A fill:#4A90D9,color:#fff
    style L fill:#27AE60,color:#fff
    style J fill:#8E44AD,color:#fff
    style C fill:#E67E22,color:#fff
    style K fill:#E67E22,color:#fff
```

---

## 3. POST /repos — Indexing Pipeline

```mermaid
flowchart TD
    A(["🔑 Admin\nPOST /repos\n{repo_url}"])

    B["🔒 Verify admin token\ncheck ADMIN_TOKEN"]

    C{"Repo already\ncloned locally?"}
    D["git clone repo_url\n→ data/repos/name/"]
    E["git pull\n(update existing)"]

    F["📂 Walk file tree\nskip: node_modules\n__pycache__, venv, .git"]

    G{".py file?"}
    H["PythonCodeChunker\nAST parse → FunctionDef/ClassDef\none chunk per symbol"]
    I["LineChunker\nsliding window\n50 lines, 10 overlap"]

    J["🗑️ vectorstore.reset()\ndiscard old index"]

    K["⚙️ EmbeddingManager\nbatch encode all chunks\nall-MiniLM-L6-v2\n→ float32 numpy array"]

    L["normalize_L2(vectors)\nIndexFlatIP.add()\n≡ cosine similarity"]

    M["💾 Save to disk\ndata/indexes/name/\nfaiss.index + meta.pkl"]

    N["📋 Update in-memory registry\n_indexes[repo_name] = index"]

    O(["✅ Response\n{repo, chunks_indexed: 2375}"])

    A --> B --> C
    C -- no  --> D --> F
    C -- yes --> E --> F
    F --> G
    G -- yes --> H --> J
    G -- no  --> I --> J
    J --> K --> L --> M --> N --> O

    style A fill:#4A90D9,color:#fff
    style O fill:#27AE60,color:#fff
    style K fill:#E67E22,color:#fff
    style B fill:#E74C3C,color:#fff
```

---

## 4. Data Flow — What lives where

```mermaid
flowchart LR
    subgraph Disk["💽 Local Disk"]
        direction TB
        Repos["data/repos/\noeav2/\napi-service/"]
        Indexes["data/indexes/\noeav2/\n  faiss.index\n  meta.pkl"]
        HFCache["~/.cache/huggingface/\nall-MiniLM-L6-v2\n(22 MB, cached after first use)"]
    end

    subgraph Memory["🧠 In-Memory (app process)"]
        direction TB
        IndexRegistry["RAGService._indexes\ndict{name → RAGIndex}"]
        AppState["app.state\nrag / chat_handler"]
    end

    subgraph Redis["🟥 Redis  :6379"]
        direction TB
        ChatHistory["chat:{user_id}\nList of JSON messages\nTTL: 24h\nMax: 20 items"]
    end

    subgraph Groq["☁️ Groq Cloud"]
        LLM["llama-3.3-70b\nstateless inference"]
    end

    Git["🐙 GitHub Remote"] -->|git clone/pull| Repos
    Repos -->|chunk + embed| Indexes
    HFCache -->|load weights| IndexRegistry
    Indexes -->|load on startup| IndexRegistry
    IndexRegistry --> AppState

    User["👤 User question"] -->|LPUSH| ChatHistory
    ChatHistory -->|LRANGE + reversed| AppState
    AppState -->|messages[]| LLM
    LLM -->|answer| User
```

---

## 5. Redis Memory — How history is stored

```mermaid
flowchart TB
    subgraph Write["Writing one exchange"]
        direction LR
        W1["add_message\nassistant, answer"] --> R1["LPUSH\nchat:alice"]
        W2["add_message\nuser, question"] --> R1
    end

    subgraph Redis["Redis List  chat:alice  (newest → oldest)"]
        direction TB
        I0["index 0 → user: 'what does auth do?'   ← newest"]
        I1["index 1 → assistant: 'Auth is in...'"]
        I2["index 2 → user: 'How does this work?'"]
        I3["index 3 → assistant: 'This project...'  ← oldest"]
    end

    subgraph Read["Reading for LLM messages"]
        direction LR
        R2["LRANGE 0 -1\n(newest first)"] --> Rev["reversed()\n(oldest first)"]
        Rev --> Msgs["[{user: How does...},\n {assistant: This project...},\n {user: what does auth...},\n {assistant: Auth is in...}]"]
    end

    Write --> Redis
    Redis --> Read

    style I0 fill:#FADBD8
    style I1 fill:#FDEBD0
    style I2 fill:#D5F5E3
    style I3 fill:#D6EAF8
```

---

## 6. Chunking Strategy — Python vs Everything else

```mermaid
flowchart TD
    File["📄 Source File"]

    Ext{Extension?}

    subgraph PyPath[".py — AST Chunker"]
        P1["ast.parse(source)"]
        P2["iter_child_nodes(tree)\ntop-level only"]
        P3{"Node type?"}
        P4["FunctionDef /\nAsyncFunctionDef\n→ one chunk"]
        P5["ClassDef\n(includes all methods)\n→ one chunk"]
        P6["Other\n(import, assign)\n→ skip"]
        P3 --> P4 & P5 & P6
    end

    subgraph LinePath[".js .ts .go .md etc — Line Chunker"]
        L1["Read all lines"]
        L2["window = 50 lines\noverlap = 10 lines\nstep = 40"]
        L3["Chunk 1: lines 1–50\nChunk 2: lines 41–90\nChunk 3: lines 81–130\n..."]
    end

    subgraph Chunk["Chunk dict"]
        C1["{\n  text:       source code,\n  file:       path/to/file.py,\n  symbol:     function_name,  ← py only\n  type:       function/class/lines,\n  start_line: 12,\n  end_line:   34\n}"]
    end

    File --> Ext
    Ext -- .py --> PyPath
    Ext -- other --> LinePath
    P1 --> P2 --> P3
    L1 --> L2 --> L3
    PyPath --> Chunk
    LinePath --> Chunk
```

---

## 7. Scalability Upgrade Path

```mermaid
block-beta
  columns 3

  block:Now["🟢 Current  (5 users, 3 repos)"]:1
    N1["FAISS\n(in-process)"]
    N2["Redis\n(single node)"]
    N3["Groq free tier\n14,400 req/day"]
    N4["1 uvicorn worker"]
    N5["SQLite\n(removed)"]
  end

  block:Mid["🟡 Mid-scale  (20 users, 10 repos)"]:1
    M1["FAISS\n(still fine)"]
    M2["Redis\n(still fine)"]
    M3["Groq paid\nor Ollama local"]
    M4["4 uvicorn workers\n+ gunicorn"]
    M5["Postgres\n(if orders return)"]
  end

  block:Large["🔴 Large-scale  (100+ users)"]:1
    L1["Qdrant / Milvus\n(dedicated vector DB)"]
    L2["Redis Cluster\nor Redis Sentinel"]
    L3["Self-hosted\nLLaMA on GPU"]
    L4["Docker + Kubernetes\nhorizontal scale"]
    L5["Celery + RabbitMQ\n(async indexing jobs)"]
  end

  N1 --> M1 --> L1
  N2 --> M2 --> L2
  N3 --> M3 --> L3
  N4 --> M4 --> L4
```
