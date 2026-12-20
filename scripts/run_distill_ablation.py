# -*- coding: utf-8 -*-
"""蒸馏微调消融对比：教师模型（deepseek-flash）vs 学生模型（本地 Qwen2.5-1.5B LoRA）。

任务：长尾技能归一（词典未命中术语 → 归一到词表技能），与线上 LLM 兜底任务同构。

实现思路：
1. 从 data/evaluation/students/ 的模拟简历技能列表中抽取"词典未命中"的长尾术语。
2. 每个术语构造与 resolve_longtail_baseline 相同的判词 prompt（同候选、同 system）。
3. 教师：deepseek-flash（非思考，走 llm_cache）；学生：本地模型（ENABLE_LOCAL_DISTILL=1）。
4. 指标：一致率（学生归一 = 教师归一）、词表有效率、平均延迟、单次成本。
5. 结果 CSV 存 outputs/evaluation/distill_ablation.csv，汇总行追加 ablation_summary.csv。

运行（先完成训练）：
  conda activate sx3001-ft
  set ENABLE_LOCAL_DISTILL=1
  set DISTILL_ADAPTER_DIR=outputs/distill_lora/vX-xxx/checkpoint-XXX
  python scripts/run_distill_ablation.py --limit 30
"""

import argparse
import csv
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.core.lexicon import get_matcher  # noqa: E402
from server.app.core.llm import chat_json, estimate_cost, load_dotenv  # noqa: E402
from server.app.models.longtail import LongTailJudgement  # noqa: E402
from server.app.rag.longtail import BASELINE_JUDGE_SYSTEM, _lexicon_candidates  # noqa: E402

EVAL_DIR = ROOT / "data" / "evaluation" / "students"
OUT_FILE = ROOT / "outputs" / "evaluation" / "distill_ablation.csv"
SUMMARY_FILE = ROOT / "outputs" / "evaluation" / "distill_ablation_summary.csv"

# 从技能串中提取英文技术词（长尾术语主体）
TERM_RE = re.compile(r"[A-Za-z][A-Za-z0-9+#.\-]{1,30}")


def collect_longtail_terms(limit: int) -> list[str]:
    """JD 原文英文术语 → 词典未命中的长尾术语（去重保序，采样岗位描述保证多样性）。"""
    import random
    import sqlite3

    from server.app.core.db import DB_FILE

    matcher = get_matcher()
    conn = sqlite3.connect(DB_FILE)
    try:
        rows = conn.execute(
            "SELECT 职位描述 FROM jobs WHERE 职位描述 != '' ORDER BY RANDOM() LIMIT 400"
        ).fetchall()
    finally:
        conn.close()
    terms: list[str] = []
    seen = {t.lower() for t in terms}
    for (desc,) in rows:
        for tok in TERM_RE.findall(desc or ""):
            if not matcher.scan(tok) and tok.lower() not in seen:
                terms.append(tok)
                seen.add(tok.lower())
                if len(terms) >= limit:
                    return terms
    return terms


def judge_one(term: str, matcher, *, local: bool) -> dict:
    """单术语判词：与 resolve_longtail_baseline 同构的 prompt，分别跑教师/学生。"""
    candidates = _lexicon_candidates(term, matcher)
    prompt = (
        f"待判断技能术语：{term}\n\n候选词表技能：{'、'.join(candidates)}\n\n"
        "请判断该术语是否等价于某个候选技能。"
    )
    start = time.perf_counter()
    parsed, meta = chat_json(
        prompt, LongTailJudgement, system=BASELINE_JUDGE_SYSTEM, cache=True,
        allow_local=local, temperature=0,
    )
    latency = round(time.perf_counter() - start, 2)
    normalized = parsed.等价技能.strip()
    return {
        "term": term,
        "candidates": candidates,
        "normalized": normalized if normalized in candidates else "",
        "latency_s": latency,
        "prompt_tokens": meta["prompt_tokens"],
        "completion_tokens": meta["completion_tokens"],
        "provider": meta["provider"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="蒸馏微调消融对比（长尾归一任务）")
    parser.add_argument("--limit", type=int, default=30, help="长尾术语数量上限")
    args = parser.parse_args()

    load_dotenv()
    if os.environ.get("ENABLE_LOCAL_DISTILL", "") != "1":
        raise SystemExit("请先设置 ENABLE_LOCAL_DISTILL=1（及 DISTILL_ADAPTER_DIR），否则学生模型不生效")
    matcher = get_matcher()
    terms = collect_longtail_terms(args.limit)
    print(f"长尾术语 {len(terms)} 个：{terms[:10]} …")

    rows = []
    for i, term in enumerate(terms, 1):
        print(f"[{i}/{len(terms)}] {term}")
        teacher = judge_one(term, matcher, local=False)
        student = judge_one(term, matcher, local=True)
        teacher_cost = estimate_cost(teacher["prompt_tokens"], teacher["completion_tokens"], "deepseek")
        rows.append({
            "term": term,
            "教师归一": teacher["normalized"],
            "学生归一": student["normalized"],
            "一致": int(teacher["normalized"] == student["normalized"]),
            "教师词表有效": int(bool(teacher["normalized"])),
            "学生词表有效": int(bool(student["normalized"])),
            "教师延迟s": teacher["latency_s"],
            "学生延迟s": student["latency_s"],
            "教师成本元": round(teacher_cost, 5),
            "学生成本元": 0.0,
        })

    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with OUT_FILE.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    n = len(rows)
    agree = sum(r["一致"] for r in rows) / n
    t_valid = sum(r["教师词表有效"] for r in rows) / n
    s_valid = sum(r["学生词表有效"] for r in rows) / n
    t_lat = sum(r["教师延迟s"] for r in rows) / n
    s_lat = sum(r["学生延迟s"] for r in rows) / n
    t_cost = sum(r["教师成本元"] for r in rows)
    s_cost = sum(r["学生成本元"] for r in rows)

    summary = {
        "config": "distill_teacher_vs_student",
        "一致率": round(agree, 4),
        "教师词表有效率": round(t_valid, 4),
        "学生词表有效率": round(s_valid, 4),
        "教师平均延迟s": round(t_lat, 2),
        "学生平均延迟s": round(s_lat, 2),
        "教师总成本元": round(t_cost, 4),
        "学生总成本元": round(s_cost, 4),
        "样本数": n,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))

    with SUMMARY_FILE.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(summary.keys()))
        writer.writeheader()
        writer.writerow(summary)
    print(f"明细: {OUT_FILE}")
    print(f"汇总: {SUMMARY_FILE}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
