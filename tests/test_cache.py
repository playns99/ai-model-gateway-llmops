import time

from gateway.cache import ResponseCache, cache_key
from gateway.schemas import Message, ProviderResult


def _result(text="hi"):
    return ProviderResult(text=text, model="mock-good", provider="mock",
                          prompt_tokens=5, completion_tokens=3)


def _msgs(text="hello"):
    return [Message(role="user", content=text)]


def test_key_is_stable_and_content_sensitive():
    a = cache_key("good", _msgs("hello"), None, None)
    b = cache_key("good", _msgs("hello"), None, None)
    c = cache_key("good", _msgs("goodbye"), None, None)
    assert a == b
    assert a != c


def test_key_changes_with_params():
    base = cache_key("good", _msgs(), None, None)
    assert base != cache_key("good", _msgs(), 100, None)      # max_tokens
    assert base != cache_key("good", _msgs(), None, 0.7)      # temperature
    assert base != cache_key("other", _msgs(), None, None)    # model


def test_hit_and_miss_accounting():
    cache = ResponseCache(ttl_seconds=60)
    assert cache.get("k") is None          # miss
    cache.set("k", _result())
    got = cache.get("k")                   # hit
    assert got is not None and got.text == "hi"
    assert cache.hits == 1 and cache.misses == 1
    assert cache.hit_rate == 0.5


def test_ttl_expiry():
    cache = ResponseCache(ttl_seconds=0)   # expires immediately
    cache.set("k", _result())
    time.sleep(0.01)
    assert cache.get("k") is None


def test_lru_eviction_keeps_max_entries():
    cache = ResponseCache(ttl_seconds=60, max_entries=3)
    for i in range(5):
        cache.set(f"k{i}", _result(str(i)))
    assert cache.stats()["entries"] == 3
    assert cache.get("k0") is None         # oldest evicted
    assert cache.get("k4") is not None     # newest retained


def test_disabled_cache_never_stores():
    cache = ResponseCache(enabled=False)
    cache.set("k", _result())
    assert cache.get("k") is None
    assert cache.stats()["enabled"] is False


def test_clear():
    cache = ResponseCache()
    cache.set("k", _result())
    cache.clear()
    assert cache.get("k") is None
