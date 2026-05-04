# Evaluating the GitHub Code Assistant

A structured guide to measuring whether the system is working correctly and well — covering retrieval quality, answer quality, end-to-end pipeline health, and production monitoring.

---

## Why Evaluation Matters

RAG systems have two independent failure modes that are easy to confuse:

1. **Retrieval failure** — the right code chunks are not returned (FAISS returns irrelevant results).
2. **Generation failure** — the right chunks were returned but the LLM produced a wrong or unhelpful answer.

You must measure both separately, or you will not know which layer to fix.

> "Errors in language model applications can originate from many distinct components.
> Identifying which component is responsible is essential for targeted improvement."
> — [RAGAS: Automated Evaluation of Retrieval Augmented Generation, Es et al. 2023](https://arxiv.org/abs/2309.15217)

---

## 1. Retrieval Evaluation

### What to measure

| Metric | Definition | Target |
|---|---|---|
| **Hit Rate @ k** | Fraction of questions where the correct chunk appears in the top-k results | ≥ 0.85 @ k=5 |
| **MRR** (Mean Reciprocal Rank) | Average of 1/rank of the first correct chunk | ≥ 0.7 |
| **Precision @ k** | Correct chunks / k returned chunks | ≥ 0.6 @ k=5 |
| **Recall @ k** | Correct chunks / all relevant chunks in index | ≥ 0.8 @ k=10 |

### How to build a retrieval test set

1. For each indexed repo, pick 20–40 functions/classes.
2. Write a natural-language question that should retrieve that symbol (e.g. `"How does the repo loader skip node_modules?"` → should return `repo_loader.py` lines containing `_IGNORE_DIRS`).
3. Record the expected chunk (file path + line range).
4. Run `rag_service.search(question, repo=repo, top_k=5)` and check whether the expected chunk appears.

```python
# scripts/eval_retrieval.py  (example skeleton)
from app.services.rag_service import RAGService

TEST_CASES = [
    {
        "repo": "oeav2",
        "question": "How does the repo loader skip node_modules?",
        "expected_file": "app/code_indexer/repo_loader.py",
        "expected_symbol": "_IGNORE_DIRS",
    },
    # ... add more cases
]

rag = RAGService()
hits = 0
for case in TEST_CASES:
    results = rag.search(case["question"], repo=case["repo"], top_k=5)
    matched = any(
        case["expected_file"] in r["file"]
        for r in results
    )
    if matched:
        hits += 1
    else:
        print(f"MISS: {case['question']}")

print(f"Hit Rate @5: {hits}/{len(TEST_CASES)} = {hits/len(TEST_CASES):.2%}")
```

### Embedding model choice

The current model is `all-MiniLM-L6-v2` (384 dimensions, 22 MB). It scores **0.633 Spearman on STS Benchmark** and is the best model at its size/speed tradeoff.

For higher accuracy at the cost of speed/size, consider:
- `all-mpnet-base-v2` — 768-dim, scores **0.690**, ~420 MB
- `text-embedding-3-small` (OpenAI) — strong at code, requires API call
- `voyage-code-2` (Voyage AI) — purpose-built for code retrieval

> Reference: [SBERT Pretrained Models Leaderboard](https://www.sbert.net/docs/sentence_transformer/pretrained_models.html)

---

## 2. Answer Quality Evaluation

### Automatic metrics (no human needed)

#### 2a. RAGAS Framework

RAGAS (Es et al. 2023) provides four LLM-judged metrics requiring only (question, context, answer) triples:

| Metric | What it measures |
|---|---|
| **Faithfulness** | Does the answer contain only claims supported by the retrieved context? |
| **Answer Relevance** | Does the answer address the question asked? |
| **Context Precision** | Is the retrieved context actually used in the answer? |
| **Context Recall** | Does the context contain enough information to answer the question? |

```bash
pip install ragas
```

```python
from ragas import evaluate
from ragas.metrics import faithfulness, answer_relevancy, context_precision
from datasets import Dataset

data = {
    "question": ["What does chunk_file do?"],
    "answer":   ["chunk_file splits a source file into overlapping line windows..."],
    "contexts": [["def chunk_file(self, path): ..."]]   # retrieved chunks
}

result = evaluate(Dataset.from_dict(data), metrics=[faithfulness, answer_relevancy])
print(result)
```

> Reference: [RAGAS paper](https://arxiv.org/abs/2309.15217) | [RAGAS GitHub](https://github.com/explodinggradients/ragas)

#### 2b. G-Eval (LLM-as-judge)

Use an LLM to score answers on a 1–5 scale using a structured prompt. More flexible than RAGAS for custom criteria like "does the answer cite specific function names?".

```python
# Prompt template for G-Eval
GEVAL_PROMPT = """
You are evaluating a code assistant's answer.

Question: {question}
Retrieved code context: {context}
Assistant answer: {answer}

Score the answer on these dimensions (1=poor, 5=excellent):
1. Correctness: Does the answer accurately describe the code?
2. Groundedness: Is every claim in the answer supported by the context?
3. Completeness: Does the answer fully address the question?
4. Conciseness: Is the answer free of irrelevant content?

Respond with JSON: {{"correctness": N, "groundedness": N, "completeness": N, "conciseness": N}}
"""
```

> Reference: [G-Eval: NLG Evaluation using GPT-4, Liu et al. 2023](https://arxiv.org/abs/2303.16634)

### Human evaluation (gold standard)

For your team of 5, run a **blind review** session monthly:

1. Generate 20 answer/source pairs using the system.
2. Present each answer without showing which system produced it.
3. Ask reviewers to rate: Correct / Partially Correct / Wrong.
4. Track pass rate over time. Target: ≥ 80% Correct.

Use a shared Google Sheet or Notion table to collect ratings. Calculate inter-annotator agreement (Cohen's κ ≥ 0.6 is acceptable).

---

## 3. End-to-End Pipeline Evaluation

### Latency budget

The target response time for a good developer experience is **under 4 seconds** total:

| Stage | Expected time | How to measure |
|---|---|---|
| Embedding question | 30–80 ms | `time.perf_counter()` around `encode()` |
| FAISS search (top 5) | < 5 ms | `time.perf_counter()` around `index.search()` |
| Groq LLM call | 500 ms – 2 s | Depends on answer length, ~750 tok/sec |
| Redis read + write | 1–5 ms | Redis `LATENCY HISTORY` command |
| **Total** | **< 3 s** | Log at `app/services/chat_handler.py` |

Add structured timing logs to `ChatHandler.answer()`:

```python
import time

async def answer(self, user_id, question, repo=None):
    t0 = time.perf_counter()
    history = await asyncio.to_thread(self._memory.get_history, user_id)
    t1 = time.perf_counter()
    chunks = await asyncio.to_thread(self._rag.search, question, repo=repo)
    t2 = time.perf_counter()
    answer_text = await asyncio.to_thread(self._model.chat_response, messages)
    t3 = time.perf_counter()

    logger.info(
        "latency user=%s redis=%.0fms faiss=%.0fms groq=%.0fms total=%.0fms",
        user_id,
        (t1-t0)*1000, (t2-t1)*1000, (t3-t2)*1000, (t3-t0)*1000
    )
```

### Regression test suite

Maintain a file `tests/test_e2e.py` that fires real HTTP requests against a local instance and asserts that known questions return answers containing expected keywords:

```python
# tests/test_e2e.py
import httpx, pytest

BASE = "http://localhost:8000"

@pytest.mark.parametrize("question,must_contain", [
    ("What does chunk_file do?",        "window"),
    ("How are FAISS indexes loaded?",   "indexes_dir"),
    ("What model does the LLM use?",    "llama"),
])
def test_ask(question, must_contain):
    r = httpx.post(f"{BASE}/ask", json={"user_id": "test", "question": question})
    assert r.status_code == 200
    assert must_contain.lower() in r.json()["answer"].lower()
```

Run after every code change: `pytest tests/test_e2e.py -v`

---

## 4. Chunking Quality Evaluation

Bad chunks degrade both retrieval and answer quality. Evaluate the chunker directly:

| Check | How |
|---|---|
| No duplicate chunks | Assert `len(chunks) == len({c["text"] for c in chunks})` |
| No empty chunks | Assert all `c["text"].strip() != ""` |
| Reasonable length | Assert 10 ≤ `len(c["text"].splitlines())` ≤ 200 for Python chunks |
| Symbol coverage | For a known file, assert all top-level `def` names appear in chunk symbols |

```bash
python test_code_chunker.py   # already in project root
```

---

## 5. Index Health Monitoring

Add a `GET /health/index` endpoint (or extend `/health/ready`) that reports:

```json
{
  "repos": {
    "oeav2": {
      "chunks": 2375,
      "index_size_mb": 3.5,
      "last_indexed": "2025-04-20T14:32:00Z"
    }
  }
}
```

Track `chunks` over time — a sudden drop means a re-index lost content. A slow growth means new code is being captured.

---

## 6. Evaluation Cadence Recommendation

| Frequency | What to evaluate |
|---|---|
| Every commit | Unit tests for chunker, retrieval test cases |
| Weekly | Run RAGAS on 20 questions sampled from actual usage |
| Monthly | Human blind review of 20 answer samples |
| After re-indexing | Verify chunk count within 10% of previous count |
| After model swap | Full retrieval + answer quality re-run |

---

## References

1. Es, S., James, J., Espinosa-Anke, L., & Schockaert, S. (2023). **RAGAS: Automated Evaluation of Retrieval Augmented Generation**. arXiv:2309.15217. https://arxiv.org/abs/2309.15217

2. Liu, Y., Iter, D., Xu, Y., Wang, S., Xu, R., & Zhu, C. (2023). **G-Eval: NLG Evaluation using GPT-4 with Better Human Alignment**. arXiv:2303.16634. https://arxiv.org/abs/2303.16634

3. Reimers, N., & Gurevych, I. (2019). **Sentence-BERT: Sentence Embeddings using Siamese BERT-Networks**. EMNLP 2019. https://arxiv.org/abs/1908.10084

4. Lewis, P., et al. (2020). **Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks**. NeurIPS 2020. https://arxiv.org/abs/2005.11401

5. Muennighoff, N., et al. (2022). **MTEB: Massive Text Embedding Benchmark**. arXiv:2210.07316. https://arxiv.org/abs/2210.07316 *(use this to compare embedding models)*

6. Gao, Y., et al. (2023). **Retrieval-Augmented Generation for Large Language Models: A Survey**. arXiv:2312.10997. https://arxiv.org/abs/2312.10997

7. Karpukhin, V., et al. (2020). **Dense Passage Retrieval for Open-Domain Question Answering**. EMNLP 2020. https://arxiv.org/abs/2004.04906 *(foundational DPR paper — context for why dense retrieval beats BM25 for code)*
