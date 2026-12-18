import time
from collections import defaultdict

from fastapi import Request
from redis.exceptions import RedisError

from app.core.exceptions import RateLimitError
from app.core.logging import logger

_MAX_MEMORY_KEYS = 4096

# Bounded in-memory fallbacks used when Redis is unavailable (e.g. isolated tests).
_rate_limit_hits: dict[str, list[float]] = defaultdict(list)
_login_failures: dict[str, tuple[int, float]] = {}  # key -> (count, expires_at_monotonic)
_login_lockouts: dict[str, float] = {}  # key -> locked_until_monotonic


def extract_client_ip(request: Request | None) -> str:
    """Trust only the ASGI client resolved by the server's trusted proxy policy."""
    if request is not None and request.client and request.client.host:
        return request.client.host
    return "unknown"


def _evict_if_needed(store: dict, key: str) -> None:
    if key not in store and len(store) >= _MAX_MEMORY_KEYS:
        store.pop(next(iter(store)))


def _check_memory_rate_limit(redis_key: str, max_requests: int, window_seconds: int) -> bool:
    now = time.monotonic()
    hits = [ts for ts in _rate_limit_hits.get(redis_key, []) if now - ts < window_seconds]
    if len(hits) >= max_requests:
        _rate_limit_hits[redis_key] = hits
        return False
    _evict_if_needed(_rate_limit_hits, redis_key)
    hits.append(now)
    _rate_limit_hits[redis_key] = hits
    return True


def _has_method(redis, name: str) -> bool:
    return redis is not None and callable(getattr(redis, name, None))


async def _increment_window(redis, key: str, seconds: int) -> int:
    # Keep the increment and expiry together, including recovery of old
    # counters left without an expiry by an interrupted request.
    if _has_method(redis, "eval"):
        return int(await redis.eval(
            """
            local n = redis.call('INCR', KEYS[1])
            if n == 1 or redis.call('TTL', KEYS[1]) == -1 then
                redis.call('EXPIRE', KEYS[1], ARGV[1])
            end
            return n
            """, 1, key, seconds,
        ))
    count = await redis.incr(key)
    if count == 1:
        await redis.expire(key, seconds)
    return count


async def enforce_rate_limit(
    redis,
    *,
    bucket: str,
    key: str,
    max_requests: int,
    window_seconds: int,
    detail: str = "Too many requests. Please try again later.",
) -> None:
    """Enforce a fixed-window rate limit using Redis, with bounded in-memory fallback."""
    redis_key = f"rl:{bucket}:{key}"
    if _has_method(redis, "incr") and _has_method(redis, "expire"):
        try:
            count = await _increment_window(redis, redis_key, window_seconds)
            if count > max_requests:
                raise RateLimitError(detail)
            return
        except RateLimitError:
            raise
        except (RedisError, OSError, AttributeError, TypeError) as exc:
            logger.warning("Redis rate limit fallback bucket=%s err=%s", bucket, type(exc).__name__)

    if not _check_memory_rate_limit(redis_key, max_requests, window_seconds):
        raise RateLimitError(detail)


async def check_login_lockout(redis, key: str) -> int:
    """Return remaining lockout seconds for key, or 0 if not locked."""
    lockout_key = f"lockout:{key}"
    if _has_method(redis, "ttl"):
        try:
            ttl = await redis.ttl(lockout_key)
            if isinstance(ttl, int) and ttl > 0:
                return ttl
        except (RedisError, OSError, AttributeError, TypeError) as exc:
            logger.warning("Redis lockout check fallback err=%s", type(exc).__name__)

    locked_until = _login_lockouts.get(lockout_key, 0.0)
    now = time.monotonic()
    if locked_until > now:
        return max(1, int(locked_until - now))
    _login_lockouts.pop(lockout_key, None)
    return 0


async def record_login_failure(
    redis,
    key: str,
    *,
    max_attempts: int = 5,
    lockout_seconds: int = 300,
) -> int:
    """Record a failed login attempt. Returns lockout seconds if newly locked, else 0."""
    fail_key = f"login_fail:{key}"
    lockout_key = f"lockout:{key}"
    if _has_method(redis, "incr") and _has_method(redis, "expire") and _has_method(redis, "setex"):
        try:
            count = await _increment_window(redis, fail_key, lockout_seconds)
            if count >= max_attempts:
                await redis.setex(lockout_key, lockout_seconds, "1")
                logger.warning("Login locked for %ds after %d failed attempts", lockout_seconds, count)
                return lockout_seconds
            return 0
        except (RedisError, OSError, AttributeError, TypeError) as exc:
            logger.warning("Redis login failure fallback err=%s", type(exc).__name__)

    now = time.monotonic()
    count, expires_at = _login_failures.get(fail_key, (0, 0.0))
    if expires_at <= now:
        count, expires_at = 0, now + lockout_seconds
    count += 1
    _evict_if_needed(_login_failures, fail_key)
    _login_failures[fail_key] = (count, expires_at)
    if count >= max_attempts:
        _evict_if_needed(_login_lockouts, lockout_key)
        _login_lockouts[lockout_key] = now + lockout_seconds
        logger.warning("Login locked (memory) for %ds after %d failed attempts", lockout_seconds, count)
        return lockout_seconds
    return 0


async def clear_login_failures(redis, key: str) -> None:
    """Clear failure counter and lockout state for key."""
    fail_key = f"login_fail:{key}"
    lockout_key = f"lockout:{key}"
    _login_failures.pop(fail_key, None)
    _login_lockouts.pop(lockout_key, None)
    if _has_method(redis, "delete") and _has_method(redis, "ttl"):
        try:
            await redis.delete(fail_key)
            await redis.delete(lockout_key)
        except (RedisError, OSError, AttributeError, TypeError) as exc:
            logger.warning("Redis login clear fallback err=%s", type(exc).__name__)


def clear_in_memory_rate_limits() -> None:
    """Reset in-memory fallback stores (for test isolation)."""
    _rate_limit_hits.clear()
    _login_failures.clear()
    _login_lockouts.clear()
