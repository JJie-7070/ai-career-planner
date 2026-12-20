# -*- coding: utf-8 -*-
"""P1-4 回归：嵌入 Provider 可插拔与 RAG 索引元数据版本。"""

import pytest

from server.app.rag import embedder
from server.app.rag.retriever import VectorIndex, _Table


class _FakeProvider(embedder.EmbeddingProvider):
    name = "fake"

    @property
    def default_model(self) -> str:
        return "fake-embed-v1"

    def embed_batch(self, texts, *, max_retries, timeout):
        return [[float(len(t)), 1.0, 0.0] for t in texts], len(texts) * 3


def test_custom_provider_registration_and_selection(monkeypatch):
    embedder.register_embedding_provider("fake", _FakeProvider)
    assert "fake" in embedder.available_embedding_providers()
    monkeypatch.setenv("EMBED_PROVIDER", "fake")
    vectors, meta = embedder.embed_texts(["ab", "cde"])
    assert vectors == [[2.0, 1.0, 0.0], [3.0, 1.0, 0.0]]
    assert meta["provider"] == "fake"
    assert meta["model"] == "fake-embed-v1"
    assert meta["dim"] == 3 and meta["total_tokens"] == 6
    assert meta["cost"] == 0.0  # 非 DashScope Provider 默认零成本


def test_unknown_provider_raises(monkeypatch):
    monkeypatch.setenv("EMBED_PROVIDER", "not-exist")
    with pytest.raises(embedder.EmbedError, match="未注册"):
        embedder.embed_texts(["x"])


def test_empty_input_returns_meta_without_calling_provider(monkeypatch):
    monkeypatch.setenv("EMBED_PROVIDER", "fake")
    vectors, meta = embedder.embed_texts([])
    assert vectors == [] and meta["dim"] == 0 and meta["calls"] == 0


def test_search_skips_dimension_mismatch():
    table = _Table()
    import numpy as np

    table.matrix = np.eye(3, dtype=np.float32)
    table.dim = 3
    table.rows = [{"x": 1}, {"x": 2}, {"x": 3}]
    assert VectorIndex._search(table, [1.0, 0.0], 2) == []
    assert len(VectorIndex._search(table, [1.0, 0.0, 0.0], 2)) == 2


def test_vector_index_reads_meta_version(tmp_path, monkeypatch):
    """索引写入元数据后，meta_info 返回 provider/version/片段数。"""
    import server.app.core.db as db
    from server.app.core.db import db_conn
    from server.app.core.migrations import apply_migrations

    monkeypatch.setattr(db, "DB_FILE", tmp_path / "rag.db")
    with db_conn() as conn:
        apply_migrations(conn)
        conn.execute(
            "INSERT OR REPLACE INTO rag_index_meta "
            "(id, built_at, model, dim, jd_chunk_count, kb_chunk_count, provider, version) "
            "VALUES (1, '2026-01-01 00:00:00', 'fake-embed-v1', 3, 0, 0, 'fake', 2)"
        )
    # 隔离单例：新建实例避免受其他测试缓存影响
    idx = VectorIndex()
    info = idx.meta_info()
    assert info["provider"] == "fake" and info["version"] == 2
    assert info["model"] == "fake-embed-v1"
