"""Redis 客户端依赖注入。"""
import redis

from app.core.config import settings


redis_client = redis.from_url(settings.redis_url, decode_responses=True)


def get_redis():
    """提供可替换的 Redis 依赖，便于测试注入假客户端。"""
    return redis_client
