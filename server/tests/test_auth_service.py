from concurrent.futures import ThreadPoolExecutor
from threading import Lock

import pytest

from app.core.responses import BizError
from app.services.auth_service import issue_refresh_token, revoke_refresh_token, rotate_refresh_token


class _FakePipeline:
    def __init__(self, redis):
        self.redis = redis
        self.ops = []

    def incr(self, key):
        self.ops.append(lambda: self.redis.incr(key))
        return self

    def expire(self, key, ttl):
        self.ops.append(lambda: self.redis.expire(key, ttl))
        return self

    def execute(self):
        return [op() for op in self.ops]


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.sets = {}
        self.lock = Lock()

    def set(self, key, value, ex=None, nx=False, xx=False):
        with self.lock:
            exists = key in self.values or key in self.sets
            if nx and exists:
                return None
            if xx and not exists:
                return None
            self.values[key] = value
            return True

    def get(self, key):
        with self.lock:
            return self.values.get(key)

    def getdel(self, key):
        with self.lock:
            return self.values.pop(key, None)

    def delete(self, key):
        with self.lock:
            self.values.pop(key, None)
            self.sets.pop(key, None)

    def exists(self, key):
        with self.lock:
            return key in self.values or key in self.sets

    def incr(self, key):
        with self.lock:
            value = int(self.values.get(key, 0)) + 1
            self.values[key] = str(value)
            return value

    def expire(self, key, ttl):
        return True

    def pipeline(self):
        return _FakePipeline(self)

    def sadd(self, key, value):
        with self.lock:
            self.sets.setdefault(key, set()).add(value)

    def smembers(self, key):
        with self.lock:
            return set(self.sets.get(key, set()))

    def ping(self):
        return True


def test_refresh_rotation_invalidates_old_token():
    redis = FakeRedis()
    raw, _ = issue_refresh_token(redis, "user-1", True)
    user_id, new_raw, _ = rotate_refresh_token(redis, raw)
    assert user_id == "user-1"
    assert new_raw != raw
    with pytest.raises(BizError):
        rotate_refresh_token(redis, raw)
    revoke_refresh_token(redis, new_raw)
    with pytest.raises(BizError):
        rotate_refresh_token(redis, new_raw)


def test_concurrent_refresh_only_succeeds_once():
    redis = FakeRedis()
    raw, _ = issue_refresh_token(redis, "user-1", False)

    def attempt():
        try:
            return rotate_refresh_token(redis, raw)
        except BizError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    assert sum(isinstance(result, tuple) for result in results) == 1
    assert sum(isinstance(result, BizError) for result in results) == 1
