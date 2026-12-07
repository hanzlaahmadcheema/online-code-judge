import redis

from app.config import settings

QUEUE_KEY = "cj:submissions:queue"


def get_redis() -> redis.Redis:
    return redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)


def enqueue_submission(submission_id: int) -> None:
    r = get_redis()
    r.rpush(QUEUE_KEY, str(submission_id))


def dequeue_submission(timeout: int = 2) -> int | None:
    r = get_redis()
    item = r.blpop(QUEUE_KEY, timeout=timeout)
    if not item:
        return None
    return int(item[1])


def queue_depth() -> int:
    try:
        return int(get_redis().llen(QUEUE_KEY))
    except Exception:
        return -1
