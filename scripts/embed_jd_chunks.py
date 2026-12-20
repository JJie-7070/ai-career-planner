# -*- coding: utf-8 -*-
"""JD 与知识库分块嵌入脚本（SubTask 11.2）。

实现思路：
1. JD 分块：jobs 表职位描述按句子边界累积成 300-500 字片段，关联 job_id。
2. 知识库分块：docs/knowledge/*.md 按同样规则分块，顶部元数据解析
   "来源：" 与 "更新日期："，随片段入库（供报告引用溯源）。
3. 调用 DashScope text-embedding-v3 批量嵌入（10 条/次），float32 BLOB 入库。
4. 断点续跑：已有片段的 job_id / source_file 跳过（--force 全量重跑）。
5. rag_index_meta 记录构建时间戳、模型、维度、片段数；统计 CSV 存 outputs。

运行：
  python scripts/embed_jd_chunks.py --limit 3      # 小样本试跑
  python scripts/embed_jd_chunks.py                # 全量（断点续跑）
  python scripts/embed_jd_chunks.py --kb-only      # 只嵌入知识库
"""

import argparse
import csv
import json
import re
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.core.db import ensure_rag_tables, get_conn  # noqa: E402
from server.app.rag.embedder import RAG_INDEX_VERSION, active_provider_name, embed_texts  # noqa: E402

KB_DIR = ROOT / "docs" / "knowledge"
STATS_FILE = ROOT / "outputs" / "rag_embed_stats.csv"
CHUNK_TARGET = 400  # 目标片段长度（字）
CHUNK_MAX = 500     # 硬上限，超出硬切
GROUP_SIZE = 500    # 每组调用嵌入并入库的片段数

SENT_SPLIT_RE = re.compile(r"(?<=[。！？；;!?])")
META_SOURCE_RE = re.compile(r"^来源[：:]\s*(.+)$")
META_DATE_RE = re.compile(r"^更新日期[：:]\s*(.+)$")


def split_chunks(text: str) -> list[str]:
    """按句子边界累积到目标长度；单句超限硬切；过滤退化片段（有效字符 <10）。"""
    parts = [p.strip() for p in SENT_SPLIT_RE.split(text or "") if p.strip()]
    chunks: list[str] = []
    buf = ""
    for part in parts:
        if not buf:
            buf = part
        elif len(buf) + len(part) <= CHUNK_TARGET:
            buf += part
        else:
            chunks.append(buf)
            buf = part
        while len(buf) > CHUNK_MAX:
            chunks.append(buf[:CHUNK_MAX])
            buf = buf[CHUNK_MAX:]
    if buf:
        chunks.append(buf)
    # 过滤去空白/零宽字符后有效长度不足的退化片段
    return [c for c in chunks if len(re.sub(r"[\s\u200b\u2060\ufeff]+", "", c)) >= 10]


def parse_kb_meta(text: str) -> tuple[str, str]:
    """解析 md 顶部元数据（前 10 行内的 来源：/更新日期：）。"""
    source, date = "", ""
    for line in text.splitlines()[:10]:
        line = line.strip().lstrip("#").strip()
        if not source:
            m = META_SOURCE_RE.match(line)
            if m:
                source = m.group(1).strip()
                continue
        if not date:
            m = META_DATE_RE.match(line)
            if m:
                date = m.group(1).strip()
    return source, date


def rows_to_vectors(rows: list[tuple], meta_dim: int) -> list[tuple]:
    """(参数元组, 向量) -> 追加 dim 与 float32 BLOB。"""
    out = []
    for params, vector in rows:
        out.append((*params, meta_dim, np.asarray(vector, dtype=np.float32).tobytes()))
    return out


def embed_jd(conn: sqlite3.Connection, limit: int = 0, force: bool = False) -> dict:
    """JD 分块嵌入。返回统计 dict。"""
    done_ids = set()
    if not force:
        done_ids = {r[0] for r in conn.execute("SELECT DISTINCT job_id FROM embeddings")}
    jobs = conn.execute("SELECT id, 职位描述 FROM jobs WHERE 职位描述 != '' ORDER BY id").fetchall()
    pending = [j for j in jobs if j["id"] not in done_ids]
    if limit > 0:
        pending = pending[:limit]

    stats = {"jd_jobs": len(pending), "jd_chunks": 0, "jd_tokens": 0, "jd_cost": 0.0, "jd_fail": 0}
    for group_start in range(0, len(pending), GROUP_SIZE):
        group = pending[group_start : group_start + GROUP_SIZE]
        items: list[tuple[int, int, str, str]] = []  # (job_id, chunk_index, text, 职位名称)
        job_titles = dict(
            conn.execute(
                f"SELECT id, 职位名称 FROM jobs WHERE id IN ({','.join('?' * len(group))})",
                [j["id"] for j in group],
            ).fetchall()
        )
        for job in group:
            for idx, chunk in enumerate(split_chunks(job["职位描述"])):
                items.append((job["id"], idx, chunk, job_titles.get(job["id"], "")))
        if not items:
            continue
        try:
            vectors, meta = embed_texts([it[2] for it in items])
        except Exception as exc:
            print(f"  组 {group_start} 嵌入失败，跳过：{exc}")
            stats["jd_fail"] += len(items)
            continue
        stats["model"] = meta["model"]
        stats["dim"] = meta["dim"]
        rows = rows_to_vectors([((it[0], it[2], it[1]), v) for it, v in zip(items, vectors)], meta["dim"])
        conn.executemany(
            "INSERT INTO embeddings (job_id, chunk_text, chunk_index, dim, embedding) VALUES (?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
        stats["jd_chunks"] += len(items)
        stats["jd_tokens"] += meta["total_tokens"]
        stats["jd_cost"] += meta["cost"]
        print(
            f"  JD {group_start + len(group)}/{len(pending)} 岗位，"
            f"累计 {stats['jd_chunks']} 片段 / {stats['jd_tokens']} tokens / {stats['jd_cost']:.2f} 元"
        )
    return stats


def embed_kb(conn: sqlite3.Connection, force: bool = False) -> dict:
    """知识库分块嵌入。docs/knowledge 为空时跳过。"""
    stats = {"kb_files": 0, "kb_chunks": 0, "kb_tokens": 0, "kb_cost": 0.0}
    if not KB_DIR.exists():
        print("  docs/knowledge 不存在，知识库嵌入跳过（Task 10.6 资料定稿后补跑 --kb-only）")
        return stats
    done_files = set()
    if not force:
        done_files = {r[0] for r in conn.execute("SELECT DISTINCT source_file FROM kb_chunks")}
    md_files = sorted(KB_DIR.glob("*.md"))
    for md in md_files:
        rel = md.relative_to(ROOT).as_posix()
        if rel in done_files:
            continue
        text = md.read_text(encoding="utf-8")
        source, date = parse_kb_meta(text)
        chunks = split_chunks(text)
        if not chunks:
            continue
        vectors, meta = embed_texts(chunks)
        stats["model"] = meta["model"]
        stats["dim"] = meta["dim"]
        rows = rows_to_vectors(
            [((rel, date, c, i), v) for i, (c, v) in enumerate(zip(chunks, vectors))], meta["dim"]
        )
        conn.executemany(
            "INSERT INTO kb_chunks (source_file, source_date, chunk_text, chunk_index, dim, embedding) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
        stats["kb_files"] += 1
        stats["kb_chunks"] += len(chunks)
        stats["kb_tokens"] += meta["total_tokens"]
        stats["kb_cost"] += meta["cost"]
        print(f"  KB {rel}：{len(chunks)} 片段（来源：{source or '未标注'}）")
    return stats


def update_meta(conn: sqlite3.Connection, model: str, dim: int) -> None:
    jd_count = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
    kb_count = conn.execute("SELECT COUNT(*) FROM kb_chunks").fetchone()[0]
    cols = {r[1] for r in conn.execute("PRAGMA table_info(rag_index_meta)")}
    if "provider" in cols and "version" in cols:
        conn.execute(
            "INSERT OR REPLACE INTO rag_index_meta "
            "(id, built_at, model, dim, jd_chunk_count, kb_chunk_count, provider, version) "
            "VALUES (1, datetime('now', 'localtime'), ?, ?, ?, ?, ?, ?)",
            (model, dim, jd_count, kb_count, active_provider_name(), RAG_INDEX_VERSION),
        )
    else:  # 老库未迁移时的兼容写入
        conn.execute(
            "INSERT OR REPLACE INTO rag_index_meta (id, built_at, model, dim, jd_chunk_count, kb_chunk_count) "
            "VALUES (1, datetime('now', 'localtime'), ?, ?, ?, ?)",
            (model, dim, jd_count, kb_count),
        )
    conn.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description="JD 与知识库分块嵌入")
    parser.add_argument("--limit", type=int, default=0, help="限制 JD 岗位数（0=全量）")
    parser.add_argument("--force", action="store_true", help="清空后全量重嵌")
    parser.add_argument("--kb-only", action="store_true", help="只跑知识库嵌入")
    args = parser.parse_args()

    conn = get_conn()
    ensure_rag_tables(conn)
    if args.force:
        conn.execute("DELETE FROM embeddings")
        conn.execute("DELETE FROM kb_chunks")
        conn.commit()

    start = time.perf_counter()
    stats = {"jd_jobs": 0, "jd_chunks": 0, "jd_tokens": 0, "jd_cost": 0.0, "jd_fail": 0,
             "kb_files": 0, "kb_chunks": 0, "kb_tokens": 0, "kb_cost": 0.0}
    if not args.kb_only:
        stats.update(embed_jd(conn, args.limit, args.force))
    stats.update(embed_kb(conn, args.force))

    update_meta(conn, stats.get("model", ""), stats.get("dim", 0))
    elapsed = time.perf_counter() - start
    conn.close()

    STATS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with STATS_FILE.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["指标", "数值"])
        for key, value in stats.items():
            writer.writerow([key, round(value, 2) if isinstance(value, float) else value])
        writer.writerow(["耗时(秒)", round(elapsed, 1)])

    print("\n嵌入完成：")
    print(f"  JD：{stats['jd_jobs']} 岗位 / {stats['jd_chunks']} 片段 / {stats['jd_cost']:.2f} 元"
          + (f" / 失败 {stats['jd_fail']} 片段" if stats["jd_fail"] else ""))
    print(f"  KB：{stats['kb_files']} 文件 / {stats['kb_chunks']} 片段 / {stats['kb_cost']:.2f} 元")
    print(f"  耗时 {elapsed:.1f} 秒；统计: {STATS_FILE.relative_to(ROOT)}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
