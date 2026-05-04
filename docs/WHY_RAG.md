# Why RAG — Not Just Claude

A plain-English explanation of why this system exists, what problems it solves that a direct LLM conversation cannot, and what the costs look like either way.

---

## The Obvious Question

> "Why build all this infrastructure when I can just paste the code into Claude and ask questions?"

For a single developer asking a one-off question — you are right, you do not need RAG. Paste the file, ask, get an answer.

But this assistant is not built for one developer with one question. It is built so that **a team of five can query three codebases, repeatedly, at any time, through any interface, without any of them needing a Claude account or knowing which file to look at.**

That changes the problem entirely.

---

## Problem 1 — Context Window Limits

### The problem

Large Language Models have a maximum context window — a hard ceiling on how much text they can process in a single request.

| Model | Context window |
|---|---|
| Claude Sonnet 4.6 | ~180,000 tokens |
| GPT-4o | ~128,000 tokens |
| llama-3.3-70b (Groq) | 128,000 tokens |

A token is roughly 0.75 words. A typical Python file is 200–500 lines, or 2,000–5,000 tokens. A medium-sized repo (say, 10,000 lines) is ~80,000 tokens. Three repos together easily exceed any model's context window.

Even when content technically fits, **LLMs perform worse over very long contexts.** Research by Liu et al. (2023) demonstrated what they called the *lost in the middle* effect: models reliably use information at the beginning and end of a long prompt but largely ignore content in the middle. For a repo-sized context, the function you are asking about may land in the middle and be effectively ignored.

### The solution

RAG retrieves only the **top 5 most relevant code chunks** for a given question. Instead of sending 80,000 tokens, the system sends ~500 tokens of targeted context. The LLM sees exactly what it needs and nothing else.

```
Without RAG:  [system prompt] + [entire repo, 80k tokens] + [question]
With RAG:     [system prompt] + [5 relevant chunks, ~500 tokens] + [question]
```

> Reference: Liu, N. F., et al. (2023). Lost in the Middle: How Language Models Use Long Contexts. arXiv:2307.03172. https://arxiv.org/abs/2307.03172

---

## Problem 2 — Cost

### The problem

Every token sent to an LLM costs money. Sending an entire codebase with every question is economically wasteful at any meaningful usage scale.

**Cost comparison — one question about a 3-repo codebase:**

Assume three repos totalling 150,000 lines ≈ 1,200,000 tokens (input).

| Approach | Input tokens | Output tokens | Cost per question* |
|---|---|---|---|
| Send full codebase | ~1,200,000 | ~500 | ~$1.80 |
| RAG (top 5 chunks) | ~800 | ~500 | ~$0.002 |
| **Saving** | | | **~900× cheaper** |

*Based on Claude Sonnet 4.6 pricing: $3 / 1M input tokens, $15 / 1M output tokens (April 2025).

For a team of 5 asking 20 questions per day:

| Approach | Daily cost | Monthly cost |
|---|---|---|
| Full codebase | $180 / day | ~$5,400 / month |
| RAG | $0.20 / day | ~$6 / month |

This project uses **Groq's free tier** (llama-3.3-70b), which allows 14,400 requests per day at no cost. That is feasible only because RAG keeps each request small. Sending full repos would exhaust the free tier in seconds and require an expensive paid plan.

> Reference: Groq pricing — https://groq.com/pricing/
> Reference: Anthropic pricing — https://www.anthropic.com/pricing

---

## Problem 3 — Multi-User Access

### The problem

A direct Claude conversation is **one person, one session**. There is no API, no shared access, no way for a teammate to query the codebase without their own account.

A team of 5 needs:
- Simultaneous queries from different people
- No dependency on one person's Claude account
- Integration into existing tools (Slack bot, internal web app, CLI)
- Consistent answers regardless of who asks

### The solution

The RAG system exposes a plain HTTP API (`POST /ask`). Any tool that can make an HTTP request can query it:

```bash
# A developer from the command line
curl -X POST http://assistant.internal/ask \
  -d '{"user_id": "alice", "question": "How does auth work?", "repo": "api-service"}'

# A Slack bot
# A web dashboard
# A CI pipeline step
# A VS Code extension
```

Five people can query simultaneously. The server handles concurrency. No one needs a Claude account.

---

## Problem 4 — The Team Does Not Know the Codebase

### The problem

Querying Claude directly requires you to know which file to share. A new team member onboarding to three repos does not know:
- Which file handles authentication
- Where the database schema is defined
- Which service owns the retry logic

They would need to first explore the repo (defeating the purpose), then share the right file, then ask the question.

### The solution

RAG eliminates the need to know where to look. The user asks a natural-language question. The system retrieves the relevant code automatically.

```
User: "Where is the rate limiting implemented?"

Without RAG: User must find the right file first, then ask.
With RAG:    System searches all indexed code, returns the relevant chunks,
             LLM explains them in plain English.
```

This is especially valuable for:
- Onboarding new team members
- Answering questions about repos you did not write
- Debugging unfamiliar services at 2am

---

## Problem 5 — Availability and Automation

### The problem

A direct Claude conversation requires a human to be present — to open the app, paste the code, type the question. It cannot be called programmatically or run unattended.

### The solution

The API runs 24/7 on a server. It can be queried:
- By automated scripts
- By CI/CD pipelines (`"What changed in this PR and could it break auth?"`)
- By monitoring systems
- By teammates in different time zones without involving you

---

## When Direct Claude Is Better

RAG is not always the right tool. Direct conversation with Claude is better when:

| Situation | Why direct is better |
|---|---|
| Exploratory, open-ended refactoring | You need back-and-forth iteration |
| Writing new code from scratch | No existing code to retrieve |
| Debugging with full runtime context | You can paste logs, tracebacks, relevant files yourself |
| One-off question about a file you have open | Faster to just paste it |
| The question spans the entire codebase | RAG retrieves fragments; full context gives the whole picture |

The right mental model: **RAG is a search engine + answering machine for your codebase. Direct Claude is an interactive pair programmer.** Both have a place.

---

## Summary

| Problem | Direct Claude | This RAG System |
|---|---|---|
| Repo exceeds context window | Fails or degrades | Retrieves only relevant chunks |
| Cost per question (large repo) | ~$1.80 | ~$0.002 |
| Multi-user access | Not possible | REST API, unlimited clients |
| New member doesn't know the codebase | Must find file first | Ask in plain English |
| Available 24/7 / automatable | No | Yes |
| Exploratory pair programming | Excellent | Not the right tool |

---

## References

1. Liu, N. F., Lin, K., Hewitt, J., Paranjape, A., Bevilacqua, M., Petroni, F., & Liang, P. (2023). **Lost in the Middle: How Language Models Use Long Contexts**. arXiv:2307.03172. https://arxiv.org/abs/2307.03172

2. Lewis, P., et al. (2020). **Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks**. NeurIPS 2020. https://arxiv.org/abs/2005.11401

3. Anthropic. (2025). **Claude API Pricing**. https://www.anthropic.com/pricing

4. Groq. (2025). **Groq API Pricing and Rate Limits**. https://groq.com/pricing/

5. Anthropic. (2024). **Claude 3 Model Card — Context Window and Performance**. https://www-cdn.anthropic.com/de8ba9b01c9ab7cbabf5c33b80b7bbc618857627/Model_Card_Claude_3.pdf
