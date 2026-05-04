"""ChatHandler — the single orchestration point for every user question.

Pipeline for each call to answer():
  1. Load per-user chat history from Redis (oldest-first list of messages).
  2. Search the FAISS index for the top-k most relevant code chunks.
  3. Build an LLM prompt: system instruction + history + RAG context + question.
  4. Call the Groq LLM and receive a reply string.
  5. Persist the new exchange to Redis (user turn, then assistant turn).
  6. Return the answer text and a list of source references.

Why does the handler own the pipeline instead of each service doing it?
  - Keeps each service (RAG, LLM, memory) single-responsibility and testable
    in isolation. The handler is the only place that knows how all three fit
    together. Swapping the LLM or the vector store requires changing only this
    file and the relevant service — nothing else.
"""
import logging
from typing import Optional

from app.chat_models.groq_model import ChatBotModel
from app.services.memory_service import MemoryService
from app.services.rag_service import RAGService

logger = logging.getLogger("code-assistant.chat_handler")

# System prompt sent as the first message in every LLM call.
# Grounding the model to "only the code context provided" reduces hallucination.
# "Cite the file and function name" nudges it towards attributable answers.
_SYSTEM_PROMPT = (
    "You are a helpful code assistant for a software engineering team. "
    "Answer questions using only the code context provided below. "
    "Be concise and precise. Cite the file and function name when relevant. "
    "If the answer is not in the context, say so — do not guess."
)


class ChatHandler:
    def __init__(
        self,
        rag_service: RAGService,
        chat_model: ChatBotModel,
        memory_service: MemoryService,
    ):
        self.rag = rag_service
        self.model = chat_model
        self.memory = memory_service

    def answer(self, user_id: str, question: str, repo: Optional[str] = None) -> dict:
        """Run the full RAG + chat pipeline and return answer + sources.

        Args:
            user_id:  Identifies the user. Used as the Redis key for their
                      conversation history. Any string works (WhatsApp number,
                      username, UUID, etc.).
            question: The user's question as plain text.
            repo:     Optional repo name to scope the FAISS search.
                      Pass None to search across all indexed repos.

        Returns:
            {
              "answer":  str,           # LLM reply
              "sources": list[dict]     # code chunks used to answer
            }
        """
        # ── Step 1: History ──────────────────────────────────────────────
        # Returns messages in chronological order (oldest first), ready to
        # be inserted directly into the LLM messages[] array.
        # Fix: 2026-04-25 | rahoof
        # Cap at last 6 messages (3 turns). Redis stores up to 20 for history
        # display, but sending all of them exceeds the Groq free-tier 12k TPM.
        history = self.memory.get_messages(user_id)[-6:]

        # ── Step 2: RAG search ───────────────────────────────────────────
        # Fix: 2026-04-25 | rahoof
        # Reduced top_k from 5 → 3. top_k=5 was pushing requests over the
        # Groq free-tier 12k TPM limit (error 413).
        results = self.rag.search(question, repo=repo, top_k=3)

        # ── Step 3: Build context block ──────────────────────────────────
        # Fix: 2026-04-25 | rahoof
        # Each chunk is capped at 1,500 characters (~375 tokens) so one large
        # function cannot blow the context budget on its own.
        _CHUNK_CHAR_LIMIT = 1500
        context_parts = []
        for r in results:
            meta = r.get("meta", {})
            repo_label  = r.get("repo", "?")
            file_label  = meta.get("file", "?")
            symbol      = meta.get("symbol")
            start       = meta.get("start_line", "?")
            end         = meta.get("end_line", "?")

            header = f"[{repo_label}] {file_label}"
            if symbol:
                header += f" — {symbol}"
            header += f" (L{start}-{end})"

            text = r["text"]
            if len(text) > _CHUNK_CHAR_LIMIT:
                text = text[:_CHUNK_CHAR_LIMIT] + "\n… (truncated)"

            context_parts.append(f"{header}\n```\n{text}\n```")

        context = (
            "\n\n---\n\n".join(context_parts)
            if context_parts
            else "No relevant code found in the indexed repositories."
        )

        # ── Step 4: Assemble the LLM messages array ──────────────────────
        # Structure:  [system]  [history...]  [user with context+question]
        #
        # The current question is appended as the final user turn, embedding
        # the RAG context inline. This keeps multi-turn context in history
        # and grounds the current turn in retrieved code — without inflating
        # every historical message with repeated context.
        messages = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            *history,   # previous turns from Redis (may be empty list)
            {
                "role": "user",
                "content": f"Code context:\n\n{context}\n\nQuestion: {question}",
            },
        ]

        # ── Step 5: Call the LLM ─────────────────────────────────────────
        # chat_response() is synchronous (Groq SDK). The caller (ask.py)
        # wraps this whole method in asyncio.to_thread() so the event loop
        # is not blocked.
        answer_text = self.model.chat_response(messages)
        logger.info("Answered for user=%s  repo=%s", user_id, repo or "all")

        # ── Step 6: Persist exchange to Redis ────────────────────────────
        # MemoryService uses Redis lpush (prepend) + reversed() on read,
        # so to get chronological order on read we must insert in reverse:
        #   assistant first → user second
        # After lpush: list = [user, assistant, <older messages...>]
        # After reversed lrange: [<older messages...>, assistant, user]
        # Wait — that's still wrong.  The correct explanation:
        #   lpush("assistant") → list: [assistant]
        #   lpush("user")      → list: [user, assistant]
        #   reversed(lrange)   → [assistant, user]   ← chronological ✓
        self.memory.add_message(user_id, "assistant", answer_text)
        self.memory.add_message(user_id, "user", question)

        # ── Step 7: Build source references for the response ─────────────
        sources = [
            {
                "repo":   r.get("repo"),
                "file":   r.get("meta", {}).get("file"),
                "symbol": r.get("meta", {}).get("symbol"),  # None for non-Python
                "lines":  f"{r.get('meta', {}).get('start_line')}-{r.get('meta', {}).get('end_line')}",
                "score":  round(r.get("score", 0), 4),  # cosine similarity [0, 1]
            }
            for r in results
        ]
        return {"answer": answer_text, "sources": sources}
