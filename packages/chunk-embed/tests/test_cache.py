from chunk_embed.cache import CacheEntry, MemoryEmbeddingCache, cache_key


def test_cache_is_scoped_and_returns_immutable_vectors():
    base = dict(
        endpoint="https://x/v1",
        model="m",
        revision=None,
        dimensions=2,
        purpose="query",
        text="hi",
        transforms=(),
        tenant_scope="trusted",
        policy_scope="p",
    )
    key = cache_key(**base)
    cache = MemoryEmbeddingCache(max_entries=2)
    cache.set(key, CacheEntry(vector=(1.0, 2.0), reported_model="m", producer_run_id="run_a"))
    assert cache.get(key).producer_run_id == "run_a"
    for field, value in [
        ("purpose", "document"),
        ("text", "HI"),
        ("tenant_scope", "other"),
        ("dimensions", 3),
    ]:
        assert cache_key(**(base | {field: value})) != key


def test_cache_bounds_storage():
    cache = MemoryEmbeddingCache(max_entries=1)
    cache.set("a", CacheEntry((1.0,), "m", "r"))
    cache.set("b", CacheEntry((2.0,), "m", "r"))
    assert cache.get("a") is None
    assert cache.get("b").vector == (2.0,)
