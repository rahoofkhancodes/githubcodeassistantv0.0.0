"""Groq-backed chat model.

Thin wrapper around the Groq API. Accepts plain messages[] dicts — the same
format used by OpenAI's Chat Completions API, which Groq is compatible with.

Design decisions:
  - Stateless: no memory is held inside this class. All conversation history
    is managed by MemoryService (Redis). This makes the model swappable and
    keeps concerns separated.
  - Synchronous: the Groq Python SDK is sync. Callers that need async
    behaviour (e.g., FastAPI route handlers) should wrap calls in
    asyncio.to_thread().
  - Raises ValueError at construction if GROQ_API_TOKEN is missing, giving
    a clear startup error rather than a confusing AuthenticationError at
    request time.
"""
import logging
import os

from dotenv import load_dotenv
from groq import Groq

logger = logging.getLogger("code-assistant.groq")


class ChatBotModel:
    """Stateless Groq chat model. Pass the full message history on every call."""

    def __init__(self, model: str = "llama-3.3-70b-versatile", temperature: float = 0.7):
        """Initialise the Groq client.

        Args:
            model:       Groq model ID. llama-3.3-70b-versatile balances quality
                         and speed well for code Q&A. Swap to a smaller model
                         (e.g., llama-3.1-8b-instant) if latency is a concern.
            temperature: Controls response randomness. 0.7 gives fluent answers
                         while staying reasonably deterministic. Lower values
                         (0.0–0.3) produce more literal/conservative answers,
                         which may be preferable for strictly factual code Q&A.
        """
        # Load .env in case this class is used outside the FastAPI app context
        # (e.g., in the build_rag_index script or unit tests).
        load_dotenv(override=True)

        api_token = os.getenv("GROQ_API_TOKEN")
        if not api_token:
            raise ValueError(
                "GROQ_API_TOKEN not found in environment. "
                "Add it to your .env file or set it as an environment variable."
            )

        # The Groq client reuses a single HTTPS connection across calls.
        self.client = Groq(api_key=api_token)
        self.model = model
        self.temperature = temperature
        logger.info("ChatBotModel ready  model=%s  temperature=%s", model, temperature)

    def chat_response(self, messages: list[dict]) -> str:
        """Send a messages array to Groq and return the reply as a plain string.

        Args:
            messages: List of {"role": "system"|"user"|"assistant", "content": str}
                      dicts. The full conversation history (plus system prompt and
                      RAG context) should be included on every call — Groq/LLMs
                      are stateless and have no memory between API calls.

        Returns:
            The assistant's reply as a plain string.
        """
        response = self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            temperature=self.temperature,
        )
        # choices[0] is always present for non-streaming completions
        return response.choices[0].message.content
