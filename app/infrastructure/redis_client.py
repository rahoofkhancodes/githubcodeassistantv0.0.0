"""Shared Redis client instance.

A single redis.Redis() object is created at import time and reused across
all services. The redis-py client is thread-safe, so sharing one instance
across the thread-pool workers (used by asyncio.to_thread) is safe.

Configuration is read from app.utils.config.Settings, which in turn reads
REDIS_HOST and REDIS_PORT from the environment / .env file.

decode_responses=True:
  Returns strings instead of bytes for all Redis commands.
  Without this, lrange() would return [b'{"role": "user", ...}'] instead of
  ['{"role": "user", ...}'], requiring an extra .decode() everywhere.
"""
import redis

from app.utils.config import settings

redis_client = redis.Redis(
    host=settings.redis_host,
    port=settings.redis_port,
    decode_responses=True,   # return str not bytes
)
