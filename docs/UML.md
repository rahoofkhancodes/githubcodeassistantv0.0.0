# UML Diagrams — GitHub Code Assistant

Paste any diagram block into https://www.plantuml.com/plantuml/uml/ to render it.

---

## 1. Class Diagram

```plantuml
@startuml ClassDiagram

skinparam classAttributeIconSize 0
skinparam linetype ortho
skinparam packageStyle rectangle

' ── API Layer ────────────────────────────────────────────────
package "API Layer" {

  class AskRequest {
    + user_id : str
    + question : str
    + repo : str | None
  }

  class AskResponse {
    + answer : str
    + sources : list[SourceRef]
  }

  class SourceRef {
    + repo : str
    + file : str
    + symbol : str
    + lines : str
    + score : float
  }

  class RepoIn {
    + repo_url : str
  }

  class AskRouter {
    + ask(request, body: AskRequest) : AskResponse
  }

  class ReposRouter {
    + add_repo(request, body: RepoIn) : dict
    + list_repos(request) : dict
  }

  class HealthRouter {
    + live() : dict
    + ready(request) : dict
  }
}

' ── Services Layer ───────────────────────────────────────────
package "Services Layer" {

  class ChatHandler {
    - rag : RAGService
    - model : ChatBotModel
    - memory : MemoryService
    --
    + answer(user_id, question, repo) : dict
    - _build_context(results) : str
    - _build_messages(history, context, question) : list
  }

  class RAGService {
    - indexes_dir : str
    - _indexes : dict[str, RAGIndex]
    --
    + index_repo(repo_url) : dict
    + search(query, repo, top_k) : list[dict]
    + list_repos() : list[dict]
    - _load_existing_indexes()
  }

  class MemoryService {
    - max_messages : int
    - ttl : int
    --
    + get_messages(user_id) : list[dict]
    + add_message(user_id, role, content)
    + clear(user_id)
    - _key(user_id) : str
  }
}

' ── Chat Models ──────────────────────────────────────────────
package "Chat Models" {

  class ChatBotModel {
    - client : Groq
    - model : str
    - temperature : float
    --
    + chat_response(messages: list[dict]) : str
  }
}

' ── Code Indexer ─────────────────────────────────────────────
package "Code Indexer" {

  class RepoLoader {
    - base_dir : str
    --
    + clone_repo(repo_url) : str
    + list_source_files(repo_path) : list[str]
    + load_repo(repo_url) : tuple[str, list[str]]
  }

  class PythonCodeChunker {
    + read_file(file_path) : str
    + extract_segment(source_lines, start, end) : str
    + chunk_file(file_path) : list[dict]
    + chunk_files(file_paths) : list[dict]
  }

  class LineChunker {
    - window : int
    - overlap : int
    --
    + chunk_file(file_path) : list[dict]
    + chunk_files(file_paths) : list[dict]
  }
}

' ── RAG Core ─────────────────────────────────────────────────
package "RAG Core (FAISS_RAG)" {

  class RAGIndex {
    - pdf_path : str
    - persist_dir : str
    - chunk_words : int
    - chunk_overlap : int
    - embedding_manager : EmbeddingManager
    - vectorstore : VectorStoreFAISS
    --
    + build_index(rebuild)
    + add_chunks(chunks)
    + search(query, top_k) : list[dict]
    - _ensure_index_loaded()
    - _chunk_text(text) : list[str]
    - _extract_chunks_from_pdf() : list[dict]
  }

  class EmbeddingManager {
    - model_name : str
    - device : str
    - model : SentenceTransformer
    - dim : int
    --
    + generate_embeddings(texts, batch_size) : list[list[float]]
  }

  class VectorStoreFAISS {
    - embedding_dim : int
    - persist_directory : str
    - index : faiss.Index
    - metadata : list[dict]
    --
    + save()
    + load() : bool
    + reset()
    + add_documents(docs, embeddings)
    + search(query_embedding, top_k) : list[dict]
  }

  class PDFLoader {
    + {static} load_pdf(file_path) : list[str]
  }
}

' ── Infrastructure ───────────────────────────────────────────
package "Infrastructure" {
  class Settings {
    + redis_host : str
    + redis_port : int
    + groq_api_token : str
    + indexes_dir : str
    + chat_history_limit : int
    + chat_history_ttl : int
    + admin_token : str
  }

  class RedisClient <<singleton>> {
    + lrange(key, start, end)
    + lpush(key, value)
    + ltrim(key, start, end)
    + expire(key, ttl)
    + delete(key)
  }
}

' ── Relationships ────────────────────────────────────────────

AskRouter ..> ChatHandler : uses via app.state
ReposRouter ..> RAGService : uses via app.state
HealthRouter ..> RAGService : checks via app.state

ChatHandler *-- RAGService : composed with
ChatHandler *-- ChatBotModel : composed with
ChatHandler *-- MemoryService : composed with

RAGService *-- "0..*" RAGIndex : registry dict
RAGService ..> RepoLoader : creates per request
RAGService ..> PythonCodeChunker : creates per request
RAGService ..> LineChunker : creates per request

RAGIndex *-- EmbeddingManager : owns
RAGIndex *-- VectorStoreFAISS : owns
RAGIndex ..> PDFLoader : uses (optional)

MemoryService ..> RedisClient : uses
Settings <.. RedisClient : reads
Settings <.. MemoryService : reads
Settings <.. RAGService : reads

AskResponse *-- "0..*" SourceRef
AskRouter ..> AskRequest : receives
AskRouter ..> AskResponse : returns

ChatBotModel ..> Settings : reads GROQ_API_TOKEN

@enduml
```

---

## 2. Sequence Diagram — POST /ask (Question Answering)

```plantuml
@startuml SequenceAsk

skinparam sequenceMessageAlign center
skinparam sequenceArrowThickness 2

actor       "Team Member"   as User
participant "POST /ask"     as API      #LightBlue
participant "ChatHandler"   as Handler  #LightGreen
participant "MemoryService" as Memory   #LightYellow
participant "RAGService"    as RAG      #LightSalmon
participant "FAISS Index"   as FAISS    #LightGray
participant "EmbeddingMgr"  as Embed    #LightGray
participant "ChatBotModel"  as LLM      #Plum
database    "Redis"         as Redis    #Pink
database    "Groq API"      as Groq     #Plum

User -> API : POST /ask\n{user_id, question, repo}

API -> API : validate request body\ncheck chat_handler != None

note right of API
  asyncio.to_thread() offloads
  the blocking pipeline so the
  event loop stays unblocked
end note

API -> Handler : answer(user_id, question, repo)\n[runs in thread pool]

' Step 1: Load history
Handler -> Memory : get_messages(user_id)
Memory -> Redis : LRANGE chat:{user_id} 0 -1
Redis --> Memory : [raw JSON messages]
Memory --> Handler : history list (oldest-first)

' Step 2: RAG Search
Handler -> RAG : search(question, repo, top_k=5)
RAG -> Embed : generate_embeddings([question])
Embed --> RAG : query_vector [384 dims]
RAG -> FAISS : search(query_vector, top_k=5)
FAISS --> RAG : [(score, idx), ...]
RAG --> Handler : results with text + metadata + repo

' Step 3: Build context
Handler -> Handler : format each chunk as:\n[repo] file — symbol (L12-34)\n```\ncode text\n```

' Step 4: Build messages
Handler -> Handler : messages = [\n  {system: _SYSTEM_PROMPT},\n  ...history,\n  {user: context + question}\n]

' Step 5: Call LLM
Handler -> LLM : chat_response(messages)
LLM -> Groq : POST /chat/completions\nmodel=llama-3.3-70b-versatile
Groq --> LLM : answer text
LLM --> Handler : answer_text

' Step 6: Save to Redis
Handler -> Memory : add_message(user_id, "assistant", answer)
Memory -> Redis : LPUSH chat:{user_id} {assistant: answer}
Handler -> Memory : add_message(user_id, "user", question)
Memory -> Redis : LPUSH chat:{user_id} {user: question}
Redis --> Memory : OK (LTRIM + EXPIRE applied)

' Step 7: Return
Handler --> API : {answer, sources[]}
API --> User : 200 OK\n{answer, sources}

@enduml
```

---

## 3. Sequence Diagram — POST /repos (Repo Indexing)

```plantuml
@startuml SequenceRepos

skinparam sequenceMessageAlign center
skinparam sequenceArrowThickness 2

actor       "Admin"           as Admin
participant "POST /repos"     as API     #LightBlue
participant "RAGService"      as RAG     #LightSalmon
participant "RepoLoader"      as Loader  #LightGreen
participant "PythonChunker"   as PyChunk #LightYellow
participant "LineChunker"     as LnChunk #LightYellow
participant "RAGIndex"        as Index   #LightGray
participant "EmbeddingMgr"    as Embed   #LightGray
participant "VectorStore"     as VS      #LightGray
database    "Git Remote"      as Git     #SkyBlue
database    "HuggingFace"     as HF      #Orange
database    "Disk (indexes/)" as Disk    #Wheat

Admin -> API : POST /repos\n{repo_url}\nAuthorization: Bearer <token>

API -> API : verify admin token\ncheck rag != None

note right of API
  asyncio.to_thread() offloads
  git + embedding — both blocking
end note

API -> RAG : index_repo(repo_url)\n[runs in thread pool]

' Clone / Pull
RAG -> Loader : load_repo(repo_url)
Loader -> Git : git clone <url> OR git pull
Git --> Loader : repo files on disk
Loader -> Loader : walk tree,\nfilter by extension,\nskip node_modules etc.
Loader --> RAG : (repo_path, [file_paths])

' Chunking — parallel per file
loop for each .py file
  RAG -> PyChunk : chunk_file(file_path)
  PyChunk -> PyChunk : ast.parse(source)\niter_child_nodes(tree)\none chunk per function/class
  PyChunk --> RAG : [{text, symbol, type, file, start_line, end_line}]
end

loop for each non-.py file
  RAG -> LnChunk : chunk_file(file_path)
  LnChunk -> LnChunk : sliding window\nwindow=50, overlap=10
  LnChunk --> RAG : [{text, file, type, start_line, end_line}]
end

' Build index
RAG -> Index : RAGIndex(persist_dir)
RAG -> VS : vectorstore.reset()
note right of VS
  Always reset before re-indexing
  to prevent stale chunk accumulation
end note

RAG -> Index : add_chunks(all_chunks)
Index -> Embed : generate_embeddings(texts)\nbatch_size=64
Embed -> HF : download model (first run only)\nall-MiniLM-L6-v2 (22MB)
HF --> Embed : model weights cached locally
Embed -> Embed : encode(texts) → numpy array\n384-dimensional vectors
Embed --> Index : embeddings[]

Index -> VS : add_documents(chunks, embeddings)\nnormalize_L2 → IndexFlatIP.add()
Index -> VS : save()
VS -> Disk : write faiss.index\nwrite meta.pkl
Disk --> VS : OK

RAG -> RAG : _indexes[repo_name] = index
RAG --> API : {repo, chunks_indexed}
API --> Admin : 200 OK\n{repo: "oeav2", chunks_indexed: 2375}

@enduml
```

---

## 4. Component Diagram

```plantuml
@startuml ComponentDiagram

skinparam componentStyle rectangle
skinparam linetype ortho

node "Client (Browser / curl / PowerShell)" as Client {
  component [HTTP Requests] as HTTP
}

node "FastAPI Application\n(localhost:8000)" as App {

  package "API Layer" {
    component [POST /ask]   as AskAPI
    component [POST /repos] as RepoAPI
    component [GET /health] as HealthAPI
  }

  package "Services" {
    component [ChatHandler]   as CH
    component [RAGService]    as RS
    component [MemoryService] as MS
  }

  package "Chat Models" {
    component [ChatBotModel\n(Groq)] as CBM
  }

  package "Code Indexer" {
    component [RepoLoader]        as RL
    component [PythonCodeChunker] as PCC
    component [LineChunker]       as LC
  }

  package "RAG Core" {
    component [RAGIndex]        as RI
    component [EmbeddingManager\n(sentence-transformers)] as EM
    component [VectorStoreFAISS\n(faiss-cpu)] as VSF
  }
}

node "Redis\n(localhost:6379)" as Redis {
  database "Chat History\nchat:{user_id}" as RDB
}

node "FAISS Indexes\n(data/indexes/)" as Disk {
  database "faiss.index\nmeta.pkl" as FDB
}

node "Groq Cloud API" as Groq {
  component [llama-3.3-70b] as GLLM
}

node "HuggingFace Hub" as HF {
  component [all-MiniLM-L6-v2\n(cached after first use)] as MODEL
}

node "GitHub / Git Remote" as GitHub {
  component [Source Repos] as REPO
}

' Connections
HTTP --> AskAPI
HTTP --> RepoAPI
HTTP --> HealthAPI

AskAPI --> CH
RepoAPI --> RS
HealthAPI --> RS

CH --> RS
CH --> CBM
CH --> MS

RS --> RI
RS --> RL
RS --> PCC
RS --> LC

RI --> EM
RI --> VSF

MS --> RDB
CBM --> GLLM
EM --> MODEL
VSF --> FDB
RL --> REPO

@enduml
```

---

## 5. Activity Diagram — RAG Retrieval Pipeline

```plantuml
@startuml ActivityRAG

start

:Receive question + optional repo scope;

if (repo specified?) then (yes)
  :Look up single RAGIndex\nfor that repo;
  if (repo not in _indexes?) then (yes)
    :Raise KeyError → HTTP 404;
    stop
  else (no)
    :Search that index (top_k=5);
  endif
else (no)
  :Calculate per_repo_k\n= max(2, 5 / num_repos);
  :Search all indexes in parallel\n(per_repo_k results each);
  :Merge all results into one list;
  :Sort by cosine similarity score DESC;
  :Keep global top_k=5;
endif

:For each result, build context block:\n[repo] file — symbol (Lstart-end)\n``` code text ```;

:Concatenate blocks with --- separator;

:Assemble LLM messages:\n[system] + [history...] + [user: context+question];

:Call Groq API\n(llama-3.3-70b-versatile);

:Receive answer_text;

:Save to Redis:\n  LPUSH assistant turn\n  LPUSH user turn\n  LTRIM to max_messages\n  EXPIRE ttl;

:Return {answer, sources[]};

stop

@enduml
```

---

## 6. State Diagram — Repo Index Lifecycle

```plantuml
@startuml StateRepo

[*] --> NotIndexed : repo URL submitted

NotIndexed --> Cloning : POST /repos received\nadmin token valid

Cloning --> Chunking : git clone/pull success
Cloning --> NotIndexed : git error

Chunking --> Embedding : chunks extracted > 0
Chunking --> NotIndexed : no indexable files\n(ValueError)

Embedding --> Persisting : embeddings generated
Embedding --> NotIndexed : embedding model error

Persisting --> Ready : faiss.index + meta.pkl\nwritten to disk

Ready --> Cloning : POST /repos called again\n(re-index / refresh)

Ready --> Ready : GET /repos\nPOST /ask (read-only)

@enduml
```

---

## 7. Redis Memory Model

```plantuml
@startuml RedisMemory

skinparam databaseBackgroundColor LightYellow

database "Redis List: chat:{user_id}" as R {

  note as N1
    Stored newest-first (lpush prepends).
    Read with lrange + reversed() to get
    oldest-first for the LLM messages[] array.

    Insertion order per exchange:
      1. LPUSH assistant answer
      2. LPUSH user question

    After lpush:
      index 0 → user question    (newest)
      index 1 → assistant answer
      index 2 → older messages...

    After reversed(lrange(0,-1)):
      [older..., assistant, user] ← chronological ✓
  end note
}

@enduml
```

---

# Research Notes

## Why RAG for Code Q&A

**Problem with pure LLM:**
Large language models have a knowledge cutoff and no access to private repositories. Asking GPT-4 "how does our auth middleware work?" returns a hallucinated or generic answer — it has never seen your codebase.

**RAG solution (Lewis et al., 2020 — "Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks"):**
Ground the LLM answer in documents retrieved at query time. The model only needs to *synthesize* retrieved facts, not *memorize* them. This paper established the foundational architecture used here:
```
query → retriever → top-k docs → generator (LLM) → grounded answer
```

Reference: Lewis, P. et al. (2020). Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks. *NeurIPS 2020*.
https://arxiv.org/abs/2005.11401

---

## Why FAISS for Vector Search

FAISS (Facebook AI Similarity Search) — Johnson et al. (2019) — is the industry-standard library for efficient approximate nearest-neighbour search over dense vector embeddings.

**Why FAISS over alternatives (Pinecone, Weaviate, Chroma):**

| Factor | FAISS | Hosted Vector DB |
|---|---|---|
| Cost | Free, local | $50–$500+/month |
| Privacy | Stays on-premise | Code leaves your network |
| Latency | <5ms local | 50–200ms network round-trip |
| Scale limit | ~10M vectors on single machine | Unlimited |
| Setup | Single pip install | Account + API key + SDK |

For a 5-person team with 2–3 repos (typically < 50k chunks), FAISS on a single machine is more than sufficient and keeps proprietary code off third-party servers.

**Index type used — `IndexFlatIP` with L2 normalisation:**
Normalising vectors before adding to an inner-product index is equivalent to cosine similarity search. Cosine similarity is preferred for semantic search because it measures *angle* (meaning) not *magnitude* (length).

Reference: Johnson, J., Douze, M., & Jégou, H. (2019). Billion-scale similarity search with GPUs. *IEEE Transactions on Big Data*.
https://arxiv.org/abs/1702.08734

---

## Why sentence-transformers (all-MiniLM-L6-v2)

Reimers & Gurevych (2019) introduced Sentence-BERT — transformer models fine-tuned to produce semantically meaningful fixed-size sentence embeddings using siamese/triplet networks.

**`all-MiniLM-L6-v2` specifically:**
- 22MB model (tiny — runs on CPU in milliseconds)
- 384-dimensional vectors
- Trained on 1B+ sentence pairs including code-adjacent text
- Top performer on semantic textual similarity benchmarks at its size class
- Used by LlamaIndex, LangChain, and most open-source RAG stacks as the default embedding model

**Embedding quality for code:**
Natural language questions map reliably to code chunks because function/class names, docstrings, and variable names share vocabulary with natural language queries. "authentication" will score high against a chunk containing `def verify_token`, `jwt.decode`, `Authorization header`.

Reference: Reimers, N. & Gurevych, I. (2019). Sentence-BERT: Sentence Embeddings using Siamese BERT-Networks. *EMNLP 2019*.
https://arxiv.org/abs/1908.10084

---

## Why AST-based chunking for Python

**Problem with naive line/character chunking for code:**
Fixed-size text windows arbitrarily cut functions in half. A 200-character chunk might contain the signature of one function and the body of another — semantically meaningless.

**AST chunking:**
Python's `ast` module parses source into a syntax tree. Each `FunctionDef` and `ClassDef` node has precise `lineno` and `end_lineno` attributes. Chunking at these boundaries produces semantically atomic units that match how developers actually think about code.

**Research support:**
Feng et al. (2020) — CodeBERT — showed that code tokens and natural language queries share a latent semantic space, but only when code is tokenised at function-level granularity. Chunking at file level or arbitrary byte offsets degrades retrieval quality significantly.

Reference: Feng, Z. et al. (2020). CodeBERT: A Pre-Trained Model for Programming and Natural Language. *EMNLP 2020 Findings*.
https://arxiv.org/abs/2002.08155

**Why `iter_child_nodes` not `ast.walk`:**
`ast.walk` visits all nodes recursively. A method `MyClass.do_work` appears as both a `FunctionDef` child of `ClassDef` AND a node reachable during the full walk. Using `iter_child_nodes` on the module gives only top-level symbols, avoiding duplicate indexing of class methods.

---

## Why Groq + LLaMA 3.3 70B

**Groq LPU (Language Processing Unit):**
Groq's custom inference hardware achieves 750+ tokens/second on LLaMA 70B — roughly 10–20× faster than GPU-based inference providers. For a code assistant where response latency affects team productivity, this matters.

**LLaMA 3.3 70B:**
Meta's open-weight model released November 2024. On coding benchmarks (HumanEval, MBPP, SWE-bench) it matches or exceeds GPT-4o at a fraction of the inference cost. The 70B scale provides enough reasoning depth to synthesise multi-file code explanations.

**Free tier:**
Groq offers 14,400 requests/day on the free tier — sufficient for a 5-person team's daily usage.

Reference: Meta AI (2024). The Llama 3 Herd of Models.
https://arxiv.org/abs/2407.21783

---

## Why Redis for Conversation Memory

**Problem:** LLMs are stateless — every API call is independent. To support multi-turn Q&A ("what does auth do?" → "what does it return on failure?"), history must be stored externally and re-sent with every request.

**Why Redis over alternatives:**

| Option | Pros | Cons |
|---|---|---|
| Redis List | O(1) push/pop, built-in TTL, shared across workers | Requires Redis running |
| In-memory dict | Zero setup | Lost on restart, not shared across workers |
| SQLite | Persistent, no extra service | Slower, needs schema, no built-in TTL |
| PostgreSQL | Full-featured | Heavy for a simple key-value list |

Redis `LPUSH` + `LRANGE` + `LTRIM` + `EXPIRE` maps exactly to the operations needed:
- Prepend new messages
- Read last N messages
- Cap list size
- Auto-expire idle conversations

**Research context:**
The importance of conversational memory in task-oriented dialogue was formalised in Xu et al. (2021) — "Beyond Goldfish Memory: Long-Term Open-Domain Conversation." The paper shows that retrieval-based memory significantly outperforms no-memory baselines on multi-turn tasks.

Reference: Xu, J. et al. (2021). Beyond Goldfish Memory: Long-Term Open-Domain Conversation.
https://arxiv.org/abs/2107.07567

---

## System Scalability Notes

| Constraint | Current design handles | Upgrade path |
|---|---|---|
| Concurrent users | ~10 (asyncio.to_thread pool) | Add more uvicorn workers |
| Index size | ~5M chunks (in-memory FAISS) | Migrate to Milvus / Qdrant |
| Repos | 2–10 (one index per repo) | No limit; each index is independent |
| LLM throughput | Groq free tier: 14,400 req/day | Upgrade Groq plan or self-host Ollama |
| Memory backend | Single Redis instance | Redis Cluster or Redis Sentinel |
| Code languages | Python (AST) + 14 extension types | Add tree-sitter parser for any language |
