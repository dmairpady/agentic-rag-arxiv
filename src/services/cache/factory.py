import logging

import redis
import redis.asyncio as aioredis
from src.config import Settings
from src.services.cache.client import CacheClient

logger = logging.getLogger(__name__)


def make_redis_client(settings: Settings) -> aioredis.Redis:
    """Create an async Redis client; verify connectivity once at startup."""
    redis_settings = settings.redis
    params = dict(
        host=redis_settings.host,
        port=redis_settings.port,
        password=redis_settings.password if redis_settings.password else None,
        db=redis_settings.db,
        decode_responses=redis_settings.decode_responses,
        socket_timeout=redis_settings.socket_timeout,
        socket_connect_timeout=redis_settings.socket_connect_timeout,
        retry_on_timeout=True,
        retry_on_error=[redis.ConnectionError, redis.TimeoutError],
    )

    try:
        # Startup health check with a short-lived sync client (this factory runs in sync code)
        probe = redis.Redis(**params)
        probe.ping()
        probe.close()
        logger.info(f"Connected to Redis at {redis_settings.host}:{redis_settings.port}")

        # The app gets the async client, so Redis calls never block the event loop
        return aioredis.Redis(**params)

    except redis.ConnectionError as e:
        logger.error(f"Failed to connect to Redis: {e}")
        raise
    except Exception as e:
        logger.error(f"Unexpected error creating Redis client: {e}")
        raise


def make_cache_client(settings: Settings) -> CacheClient:
    """Create exact match cache client."""
    try:
        redis_client = make_redis_client(settings)
        cache_client = CacheClient(redis_client, settings.redis)
        logger.info("Exact match cache client created successfully")
        return cache_client
    except Exception as e:
        logger.error(f"Failed to create cache client: {e}")
        raise