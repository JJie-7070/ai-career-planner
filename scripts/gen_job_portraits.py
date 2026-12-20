# -*- coding: utf-8 -*-
"""岗位画像批量生成脚本（SubTask 3.2）。

实现思路：
1. 从 data/app.db 的 jobs 表读取有效岗位（职位描述非空）。
2. 逐条调用 LLM 封装层（DeepSeek 主 / DashScope 备，JSON mode + Pydantic 校验）
   生成结构化画像。
3. 线程池并发，完成即写库（按 job_code 覆盖写入，天然支持断点续跑——
   已有画像的 job_code 默认跳过）。
4. 聚合成本统计：token 用量、估算成本、平均延迟、失败清单，
   输出 outputs/portraits_stats.csv。

运行：
  python scripts/gen_job_portraits.py --limit 5      # 小样本试跑
  python scripts/gen_job_portraits.py                # 全量（断点续跑）
  python scripts/gen_job_portraits.py --workers 8 --force
"""

import argparse
import csv
import sqlite3
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.core.llm import chat_json, estimate_cost  # noqa: E402
from server.app.models.portrait import JobPortrait  # noqa: E402

DB_FILE = ROOT / "data" / "app.db"
STATS_FILE = ROOT / "outputs" / "portraits_stats.csv"
FAIL_FILE = ROOT / "outputs" / "portraits_failures.csv"
DESC_MAX_CHARS = 1500  # 职位描述截断长度，控制输入 token

# 固定指令放 system message：每条请求的 system 前缀完全一致，
# 可被 DeepSeek 自动前缀缓存（Context Caching）命中，降低输入计费
PROMPT_SYSTEM = (
    "你是岗位分析专家。请根据用户提供的岗位 JD，生成结构化岗位画像，"
    "必须严格输出 JSON，字段为：岗位名称(字符串)、专业技能(字符串数组，每项格式为"
    "'技能名：要求说明')、证书要求(字符串数组，JD 未提及则为空数组)、创新能力(字符串)、"
    "学习能力(字符串)、抗压能力(字符串)、沟通能力(字符串)、实习能力(字符串)，"
    "JD 未明确的维度如实写'岗位未明确说明'，不得编造；"
    "画像依据(字符串数组，从岗位描述原文摘录关键句，与画像结论一一对应)。"
    "不要输出 JSON 以外的任何内容。"
)

PROMPT_USER_TEMPLATE = (
    "岗位名称：{title}\n"
    "工作地址：{address}\n"
    "薪资范围：{salary}\n"
    "所属行业：{industry}\n"
    "公司规模：{scale}\n"
    "岗位描述：{desc}"
)


def build_prompt(row: sqlite3.Row) -> str:
    desc = (row["职位描述"] or "")[:DESC_MAX_CHARS]
    return PROMPT_USER_TEMPLATE.format(
        title=row["职位名称"],
        address=row["工作地址"] or "未说明",
        salary=row["薪资范围"] or "未说明",
        industry=row["所属行业"] or "未说明",
        scale=row["人员规模"] or "未说明",
        desc=desc,
    )


def init_index(conn: sqlite3.Connection) -> None:
    """job_code 加唯一索引，保证覆盖写入与断点跳过可靠。"""
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_portraits_job_code ON job_portraits(job_code)"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="岗位画像批量生成")
    parser.add_argument("--limit", type=int, default=0, help="限制处理条数（0=全量）")
    parser.add_argument("--workers", type=int, default=8, help="并发线程数")
    parser.add_argument("--force", action="store_true", help="强制重跑已有画像的岗位")
    args = parser.parse_args()

    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    init_index(conn)

    done_codes = set()
    if not args.force:
        done_codes = {r[0] for r in conn.execute("SELECT job_code FROM job_portraits")}

    jobs = conn.execute(
        "SELECT id, 职位编码 AS job_code, 职位名称, 工作地址, 薪资范围, 所属行业, 人员规模, 职位描述 "
        "FROM jobs WHERE 职位描述 != '' ORDER BY id"
    ).fetchall()
    pending = [j for j in jobs if j["job_code"] not in done_codes]
    if args.limit > 0:
        pending = pending[: args.limit]

    print(f"jobs 表有效岗位 {len(jobs)} 条，已有画像 {len(done_codes)} 条，本次待生成 {len(pending)} 条")

    write_lock = threading.Lock()
    stats = {
        "success": 0, "fail": 0,
        "prompt_tokens": 0, "completion_tokens": 0,
        "cost": 0.0, "latency_total": 0.0,
    }
    failures: list[dict] = []
    processed = 0

    def generate_one(job: sqlite3.Row):
        portrait, meta = chat_json(build_prompt(job), JobPortrait, system=PROMPT_SYSTEM, cache=True)
        return job, portrait, meta

    try:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = {pool.submit(generate_one, job): job for job in pending}
            for future in as_completed(futures):
                job = futures[future]
                processed += 1
                try:
                    job, portrait, meta = future.result()
                    with write_lock:
                        conn.execute(
                            "INSERT OR REPLACE INTO job_portraits (job_code, portrait_json, is_calibrated) "
                            "VALUES (?, ?, 0)",
                            (job["job_code"], portrait.model_dump_json()),
                        )
                        if processed % 20 == 0:
                            conn.commit()
                        stats["success"] += 1
                        stats["prompt_tokens"] += meta["prompt_tokens"]
                        stats["completion_tokens"] += meta["completion_tokens"]
                        stats["cost"] += estimate_cost(
                            meta["prompt_tokens"], meta["completion_tokens"], meta["provider"]
                        )
                        stats["latency_total"] += meta["latency_s"]
                    print(
                        f"[{processed}/{len(pending)}] OK {job['职位名称']} "
                        f"({meta['provider']}, {meta['latency_s']}s)"
                    )
                except Exception as exc:  # 单条失败不阻塞跑批
                    with write_lock:
                        stats["fail"] += 1
                        failures.append({"job_code": job["job_code"], "职位名称": job["职位名称"], "错误": str(exc)})
                    print(f"[{processed}/{len(pending)}] FAIL {job['职位名称']}: {exc}")
    finally:
        conn.commit()
        conn.close()

    # 统计输出
    STATS_FILE.parent.mkdir(parents=True, exist_ok=True)
    avg_latency = stats["latency_total"] / stats["success"] if stats["success"] else 0
    with STATS_FILE.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["指标", "数值"])
        writer.writerow(["本次待生成", len(pending)])
        writer.writerow(["成功", stats["success"]])
        writer.writerow(["失败", stats["fail"]])
        writer.writerow(["输入 tokens", stats["prompt_tokens"]])
        writer.writerow(["输出 tokens", stats["completion_tokens"]])
        writer.writerow([f"估算成本(元, 依据 {len(failures) + stats['success']} 次调用)", round(stats["cost"], 2)])
        writer.writerow(["平均延迟(秒)", round(avg_latency, 2)])
    if failures:
        with FAIL_FILE.open("w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=["job_code", "职位名称", "错误"])
            writer.writeheader()
            writer.writerows(failures)

    print("\n跑批完成：")
    print(f"  成功 {stats['success']} / 失败 {stats['fail']}")
    print(f"  tokens: 输入 {stats['prompt_tokens']} / 输出 {stats['completion_tokens']}")
    print(f"  估算成本: {stats['cost']:.2f} 元；平均延迟 {avg_latency:.2f} 秒")
    print(f"  统计: {STATS_FILE.relative_to(ROOT)}" + (f"；失败明细: {FAIL_FILE.relative_to(ROOT)}" if failures else ""))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
