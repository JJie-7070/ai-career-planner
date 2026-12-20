# -*- coding: utf-8 -*-
"""RAG 索引全量重建脚本（SubTask 11.6）。

实现思路：
1. 清空 embeddings / kb_chunks / rag_index_meta 三表。
2. 复用 embed_jd_chunks 的分块嵌入管道全量重嵌（JD + 知识库）。
3. rag_index_meta 写入新的构建时间戳——检索服务按该时间戳自动重载内存索引，
   保证索引与业务库一致。

适用时机：JD 数据更新 / 画像重生成 / 知识库资料定稿后。

运行：python scripts/rebuild_rag_index.py
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from server.app.core.db import ensure_rag_tables, get_conn  # noqa: E402
import embed_jd_chunks as embedder  # noqa: E402


def main() -> None:
    conn = get_conn()
    ensure_rag_tables(conn)
    print("[1/3] 清空旧索引 ...")
    conn.execute("DELETE FROM embeddings")
    conn.execute("DELETE FROM kb_chunks")
    conn.execute("DELETE FROM rag_index_meta")
    conn.commit()

    print("[2/3] 全量重嵌 JD 分块 ...")
    stats = embedder.embed_jd(conn, limit=0, force=True)
    print("[3/3] 全量重嵌知识库分块 ...")
    stats.update(embedder.embed_kb(conn, force=True))
    embedder.update_meta(conn, stats.get("model", ""), stats.get("dim", 0))

    meta = conn.execute("SELECT built_at, jd_chunk_count, kb_chunk_count FROM rag_index_meta WHERE id = 1").fetchone()
    conn.close()
    print(f"\n重建完成：built_at={meta['built_at']}，JD 片段 {meta['jd_chunk_count']}，KB 片段 {meta['kb_chunk_count']}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
