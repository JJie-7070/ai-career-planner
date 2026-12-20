# -*- coding: utf-8 -*-
"""T5 长尾测试集评估：教师档（deepseek-flash）在正负例均衡测试集上的归一表现。

验收口径（分开报告，替代 T0 时代"一致率 100%"的退化指标）：
- 正例归一率：应归一项被正确归一到期望规范名的比例（≥0.80 为可接受）；
- 负例拒绝率：非技能项被正确拒绝（无等价项）的比例（≥0.90 为可接受）。

走 resolve_longtail_baseline（词典候选 + LLM 判词，与线上兜底同构），
cache=True 幂等可复跑；教师档成本约 ¥0.05 量级。

运行（无需本地模型）：
  python scripts/eval_longtail_testset.py
"""

import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.core.lexicon import get_matcher  # noqa: E402
from server.app.core.llm import load_dotenv  # noqa: E402
from server.app.rag.longtail import resolve_longtail_baseline  # noqa: E402

TESTSET_FILE = ROOT / "data" / "evaluation" / "longtail_testset.jsonl"
OUT_DIR = ROOT / "outputs" / "evaluation"


def main() -> None:
    parser = argparse.ArgumentParser(description="长尾测试集评估（教师档）")
    parser.add_argument("--limit", type=int, default=0, help="限制条数（0=全量）")
    args = parser.parse_args()

    load_dotenv()
    matcher = get_matcher()
    data = [json.loads(l) for l in TESTSET_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
    if args.limit:
        data = data[: args.limit]

    rows = []
    for i, item in enumerate(data, 1):
        result = resolve_longtail_baseline(item["term"], matcher)
        normalized = result.get("normalized") or ""
        if item["type"] == "positive":
            correct = normalized == item["expected"]
        else:
            correct = normalized == ""
        rows.append({
            "类型": item["type"], "术语": item["term"], "期望": item["expected"],
            "实际归一": normalized, "判定正确": int(correct),
            "方法": result.get("method", ""), "候选数": len(_cands_of(result)),
        })
        mark = "✓" if correct else "✗"
        print(f"[{i}/{len(data)}] {mark} {item['type']}: {item['term']} → {normalized or '（拒绝）'}（期望 {item['expected'] or '拒绝'}）")

    pos = [r for r in rows if r["类型"] == "positive"]
    neg = [r for r in rows if r["类型"] == "negative"]
    pos_rate = sum(r["判定正确"] for r in pos) / len(pos) if pos else 0.0
    neg_rate = sum(r["判定正确"] for r in neg) / len(neg) if neg else 0.0
    summary = {
        "口径": ["样本数", "正例数", "负例数", "正例归一率(≥0.80)", "负例拒绝率(≥0.90)"],
        "数值": [len(rows), len(pos), len(neg), round(pos_rate, 4), round(neg_rate, 4)],
        "判定": ["", "", "", "通过" if pos_rate >= 0.80 else "未达标", "通过" if neg_rate >= 0.90 else "未达标"],
    }

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with (OUT_DIR / "longtail_testset_detail.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    with (OUT_DIR / "longtail_testset_summary.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerows(zip(summary["口径"], summary["数值"], summary["判定"]))
    for k, v, j in zip(summary["口径"], summary["数值"], summary["判定"]):
        print(f"{k}: {v} {j}")


def _cands_of(result: dict) -> list:
    """resolve_longtail_baseline 未返回候选列表，此处恒空（占位，便于后续扩展审计）。"""
    return []


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
