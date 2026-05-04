"""Per-user chat history backed by Redis.

Storage model
─────────────
Each user's history is stored as a Redis List at key "chat:{user_id}".
Messages are prepended with LPUSH so the list is always newest-first on disk:

    index 0 → most recent message
    index N → oldest message

get_messages reverses the list before returning it so callers always
receive messages in chronological order (oldest first), which is the
format the Groq/OpenAI messages[] API expects.

Insertion order for add_message
────────────────────────────────
Because LPUSH prepends, the *last* lpush call ends up at index 0.
To achieve chronological order after reversed(), we insert assistant
first and user second:

    add_message("assistant", ...)  → list: [assistant]
    add_message("user", ...)       → list: [user, assistant, ...]

    reversed(lrange(0, -1))        → [..., assistant, user]  ✓

If we inserted user first, the pair would come out as (assistant, user)
which would confuse the LLM about who said what last.

Retention
─────────
chat_history_limit caps how many messages are kept per user (default 20).
chat_history_ttl auto-expires the key after inactivity (default 24 h).
Both are configurable via .env / Settings.
"""
import json
import logging

from app.infrastructure.redis_client import redis_client
from app.utils.config import settings

logger = logging.getLogger("code-assistant.memory")


class MemoryService:

    def __init__(self):
        # Caps the number of messages kept in the list (LTRIM after each push)
        self.max_messages = settings.chat_history_limit
        # How long (seconds) before an idle conversation is evicted from Redis
        self.ttl = settings.chat_history_ttl

    def _key(self, user_id: str) -> str:
        """Return the Redis key for a user's conversation history."""
        return f"chat:{user_id}"

    def get_messages(self, user_id: str) -> list[dict]:
        """Return the conversation history for user_id in chronological order.

        Returns an empty list if no history exists yet.
        Each element is {"role": "user"|"assistant", "content": str}.
        """
        key = self._key(user_id)
        # lrange returns all items newest-first; reversed() gives oldest-first
        raw = redis_client.lrange(key, 0, -1)
        messages = [json.loads(m) for m in reversed(raw)]
        logger.debug("Loaded %d messages for user=%s", len(messages), user_id)
        return messages

    def add_message(self, user_id: str, role: str, content: str):
        """Prepend one message to the user's history and refresh the TTL.

        Call order matters — see module docstring for insertion order rules.
        After lpush, ltrim keeps only the N most recent messages so the list
        never grows without bound.
        """
        key = self._key(user_id)
        message_json = json.dumps({"role": role, "content": content})

        redis_client.lpush(key, message_json)

        # Keep only the max_messages most recent items (index 0 to max-1).
        # Items beyond the limit are automatically dropped.
        redis_client.ltrim(key, 0, self.max_messages - 1)

        # Refresh the expiry on every write so active conversations
        # don't expire mid-session.
        redis_client.expire(key, self.ttl)
        logger.debug("Saved role=%s for user=%s", role, user_id)

    def clear(self, user_id: str):
        """Delete all history for a user. Useful in tests or on /reset commands."""
        redis_client.delete(self._key(user_id))
