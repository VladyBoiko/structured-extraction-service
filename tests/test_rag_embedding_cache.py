"""The embedding cache is used from several threads by the block 3 agent: adding and reading must not race."""

import threading

import numpy as np

from src.rag import embeddings as E


def test_concurrent_add_and_get(tmp_path, monkeypatch):
    monkeypatch.setattr(E, "EMBED_CACHE", tmp_path)
    cache = E.EmbeddingCache("test")
    errors = []

    def worker(n):
        try:
            for i in range(30):
                key = f"{n}-{i}"
                cache.add([key], np.full((1, 4), n * 100 + i, dtype=np.float32))
                assert cache.get(key)[0] == n * 100 + i
        except Exception as e:      # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(cache.index) == 180 and cache.vectors.shape == (180, 4)


def test_a_key_added_twice_is_kept_once(tmp_path, monkeypatch):
    monkeypatch.setattr(E, "EMBED_CACHE", tmp_path)
    cache = E.EmbeddingCache("test")
    cache.add(["a"], np.ones((1, 2), dtype=np.float32))
    cache.add(["a", "b"], np.zeros((2, 2), dtype=np.float32))
    assert list(cache.index) == ["a", "b"] and cache.vectors.shape == (2, 2) and cache.get("a")[0] == 1


def test_a_cache_with_more_keys_than_vectors_is_not_used(tmp_path, monkeypatch):
    monkeypatch.setattr(E, "EMBED_CACHE", tmp_path)
    cache = E.EmbeddingCache("test")
    cache.add(["a", "b"], np.ones((2, 2), dtype=np.float32))
    (tmp_path / "test.keys.json").write_text('["a", "b", "c"]')      # what the race left on disk
    again = E.EmbeddingCache("test")
    assert again.index == {} and (tmp_path / "test.npy.broken").exists()
    again.add(["x"], np.zeros((1, 2), dtype=np.float32))
    assert again.get("x") is not None
