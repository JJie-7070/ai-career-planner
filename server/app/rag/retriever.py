# -*- coding: utf-8 -*-
"""向量检索服务（SubTask 11.3 / 11.5；P1-4 索引元数据版本）。

numpy 余弦 top-K：懒加载全量向量到内存（约 2 万条 × 1024 维 float32 ≈ 80MB），
rag_index_meta 的 built_at/model/dim/provider/version 变化时自动重建。
索引与业务库通过 job_id 同源关联，每条召回结果携带 job_id / 职位编码 /
职位名称 / 片段原文 / 相似度，证据可回溯。
"""

import logging
import sqlite3
import threading

import numpy as np

from server.app.core.db import db_conn, ensure_rag_tables
from server.app.rag.embedder import embed_texts

_logger = logging.getLogger("app.rag")


class _Table:
    """一张向量表的内存索引。"""

    def __init__(self) -> None:
        self.matrix: np.ndarray | None = None  # (n, dim) 已归一化
        self.rows: list[dict] = []
        self.built_at = ""
        self.dim = 0

    @property
    def ready(self) -> bool:
        return self.matrix is not None and len(self.rows) > 0


class VectorIndex:
    """进程级单例：JD 片段索引 + 知识库片段索引。"""

    _instance: "VectorIndex | None" = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self._jd = _Table()
        self._kb = _Table()
        self._meta: dict = {}

    @classmethod
    def instance(cls) -> "VectorIndex":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    @staticmethod
    def _read_meta(conn: sqlite3.Connection) -> dict:
        """读取索引元数据；老库可能缺少 provider/version 列，降级读取。"""
        try:
            row = conn.execute(
                "SELECT built_at, model, dim, provider, version FROM rag_index_meta WHERE id = 1"
            ).fetchone()
        except sqlite3.OperationalError:
            row = conn.execute(
                "SELECT built_at, model, dim FROM rag_index_meta WHERE id = 1"
            ).fetchone()
        if row is None:
            return {"built_at": "", "model": "", "dim": 0, "provider": "", "version": 0}
        keys = row.keys() if hasattr(row, "keys") else ["built_at", "model", "dim"]
        data = {k: row[k] for k in keys}
        return {
            "built_at": data.get("built_at", ""),
            "model": data.get("model", ""),
            "dim": int(data.get("dim") or 0),
            "provider": data.get("provider", ""),
            "version": int(data.get("version") or 1),
        }

    def reload(self, force: bool = False) -> None:
        """按 rag_index_meta 元数据判断是否重载（force 强制）。

        元数据键 = (built_at, model, provider, version)：任一变化即重建内存索引，
        避免切换嵌入模型/重建索引后仍使用旧向量。
        """
        with self._lock:
            with db_conn() as conn:
                ensure_rag_tables(conn)
                meta = self._read_meta(conn)
                meta_key = (meta["built_at"], meta["model"], meta["provider"], meta["version"])
                current_key = (
                    self._meta.get("built_at", ""),
                    self._meta.get("model", ""),
                    self._meta.get("provider", ""),
                    self._meta.get("version", 0),
                )
                if not force and meta_key == current_key and self._jd.ready:
                    return

                jd_rows = conn.execute(
                    "SELECT e.job_id, e.chunk_text, e.chunk_index, e.embedding, "
                    "j.职位名称, j.职位编码 "
                    "FROM embeddings e JOIN jobs j ON e.job_id = j.id "
                    "WHERE e.embedding IS NOT NULL"
                ).fetchall()
                self._jd = self._build_table(jd_rows, meta["built_at"], lambda r: {
                    "job_id": r["job_id"],
                    "job_code": r["职位编码"],
                    "职位名称": r["职位名称"],
                    "chunk_index": r["chunk_index"],
                    "片段原文": r["chunk_text"],
                })

                kb_rows = conn.execute(
                    "SELECT source_file, source_date, chunk_text, chunk_index, embedding "
                    "FROM kb_chunks WHERE embedding IS NOT NULL"
                ).fetchall()
                self._kb = self._build_table(kb_rows, meta["built_at"], lambda r: {
                    "source_file": r["source_file"],
                    "source_date": r["source_date"],
                    "chunk_index": r["chunk_index"],
                    "片段原文": r["chunk_text"],
                })
                self._meta = meta

    @staticmethod
    def _build_table(rows, built_at: str, mapper) -> _Table:
        table = _Table()
        table.built_at = built_at
        if rows:
            dim = len(rows[0]["embedding"]) // 4
            vectors = np.zeros((len(rows), dim), dtype=np.float32)
            for i, r in enumerate(rows):
                vectors[i] = np.frombuffer(r["embedding"], dtype=np.float32)
            norms = np.linalg.norm(vectors, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            table.matrix = vectors / norms
            table.dim = dim
            table.rows = [mapper(r) for r in rows]
        return table

    @staticmethod
    def _search(table: _Table, query_vector: list[float], top_k: int) -> list[dict]:
        if not table.ready:
            return []
        if table.dim and len(query_vector) != table.dim:
            # 嵌入模型/维度与索引不一致：明确跳过并留诊断日志，避免矩阵乘维度报错
            _logger.warning(
                "查询向量维度 %s 与索引维度 %s 不一致，已跳过检索（请重建索引）",
                len(query_vector),
                table.dim,
            )
            return []
        qv = np.asarray(query_vector, dtype=np.float32)
        qn = np.linalg.norm(qv)
        if qn == 0:
            return []
        sims = table.matrix @ (qv / qn)
        top = np.argsort(-sims)[:top_k]
        results = []
        for i in top:
            item = dict(table.rows[i])
            item["相似度"] = round(float(sims[i]), 4)
            results.append(item)
        return results

    def meta_info(self) -> dict:
        """当前索引元数据快照（诊断/运维用）。"""
        self.reload()
        return {
            **self._meta,
            "jd_chunks": len(self._jd.rows),
            "kb_chunks": len(self._kb.rows),
            "jd_dim": self._jd.dim,
            "kb_dim": self._kb.dim,
        }

    def search_jd(self, query: str, top_k: int = 5, *, query_vector: list[float] | None = None) -> list[dict]:
        """JD 片段检索，返回 {job_id, job_code, 职位名称, 片段原文, 相似度, ...}。"""
        self.reload()
        vec = query_vector if query_vector is not None else embed_texts([query])[0][0]
        return self._search(self._jd, vec, top_k)

    def search_kb(self, query: str, top_k: int = 3, *, query_vector: list[float] | None = None) -> list[dict]:
        """知识库片段检索（SubTask 11.5，供报告生成引用），返回 {source_file, source_date, 片段原文, 相似度}。"""
        self.reload()
        vec = query_vector if query_vector is not None else embed_texts([query])[0][0]
        return self._search(self._kb, vec, top_k)
