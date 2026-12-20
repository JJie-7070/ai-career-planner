# -*- coding: utf-8 -*-
"""蒸馏微调数据集构造（Task 12 / M7）。

实现思路：
1. 从 job_portraits 抽取已有画像，与 jobs 表联查还原 JD 原文输入。
2. 指令对格式与教师任务完全一致（gen_job_portraits.py 的 system/user prompt），
   学生模型（Qwen2.5-1.5B LoRA）学的是同一映射：JD 原文 → 结构化画像 JSON。
3. 采样 --size 条（默认 3000，固定随机种子可复现），9:1 切分 train/val。
4. 输出 ms-swift messages 格式 JSONL：data/processed/distill/train.jsonl / val.jsonl。
5. 统计 CSV 存 outputs/distill_dataset_stats.csv。

运行：
  python scripts/build_distill_dataset.py            # 默认采样 3000 条
  python scripts/build_distill_dataset.py --size 500 # 小规模试跑
"""

import argparse
import csv
import json
import random
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DB_FILE = ROOT / "data" / "app.db"
OUT_DIR = ROOT / "data" / "processed" / "distill"
STATS_FILE = ROOT / "outputs" / "distill_dataset_stats.csv"

# 与 gen_job_portraits.py 保持一致：学生模型学习与教师完全相同的任务定义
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
DESC_MAX_CHARS = 1500

PORTRAIT_FIELDS = ["岗位名称", "专业技能", "证书要求", "创新能力", "学习能力", "抗压能力", "沟通能力", "实习能力", "画像依据"]


def build_pair(row: sqlite3.Row) -> dict | None:
    """一条 (JD 原文 → 画像 JSON) 指令对；画像缺失字段或 JSON 损坏返回 None。"""
    try:
        portrait = json.loads(row["portrait_json"])
    except (ValueError, TypeError):
        return None
    if not all(f in portrait for f in PORTRAIT_FIELDS):
        return None
    user = PROMPT_USER_TEMPLATE.format(
        title=row["职位名称"],
        address=row["工作地址"] or "未说明",
        salary=row["薪资范围"] or "未说明",
        industry=row["所属行业"] or "未说明",
        scale=row["人员规模"] or "未说明",
        desc=(row["职位描述"] or "")[:DESC_MAX_CHARS],
    )
    assistant = json.dumps({f: portrait[f] for f in PORTRAIT_FIELDS}, ensure_ascii=False)
    return {
        "messages": [
            {"role": "system", "content": PROMPT_SYSTEM},
            {"role": "user", "content": user},
            {"role": "assistant", "content": assistant},
        ]
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="蒸馏数据集构造")
    parser.add_argument("--size", type=int, default=3000, help="采样指令对数量（0=全量）")
    parser.add_argument("--seed", type=int, default=42, help="随机种子（复现）")
    args = parser.parse_args()

    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT j.职位名称, j.工作地址, j.薪资范围, j.所属行业, j.人员规模, j.职位描述, p.portrait_json"
        " FROM job_portraits p JOIN jobs j ON j.职位编码 = p.job_code"
        " WHERE p.portrait_json IS NOT NULL AND p.portrait_json != ''"
    ).fetchall()
    conn.close()

    pairs = [p for p in (build_pair(r) for r in rows) if p]
    failed = len(rows) - len(pairs)
    built_total = len(pairs)
    random.Random(args.seed).shuffle(pairs)
    if args.size > 0:
        pairs = pairs[: args.size]
    n_val = max(1, int(len(pairs) * 0.1))
    val, train = pairs[:n_val], pairs[n_val:]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    train_file = OUT_DIR / "train.jsonl"
    val_file = OUT_DIR / "val.jsonl"
    for file, data in ((train_file, train), (val_file, val)):
        with file.open("w", encoding="utf-8") as f:
            for item in data:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")

    STATS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with STATS_FILE.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["指标", "数值"])
        writer.writerow(["可用画像总数", len(rows)])
        writer.writerow(["构造成功指令对（采样前）", built_total])
        writer.writerow(["构造失败（字段缺失/JSON损坏）", failed])
        writer.writerow(["采样后指令对", len(pairs)])
        writer.writerow(["训练集条数", len(train)])
        writer.writerow(["验证集条数", len(val)])
        writer.writerow(["随机种子", args.seed])

    print(f"可用画像 {len(rows)}，构造成功 {built_total}（失败 {failed}），采样 {len(pairs)}")
    print(f"训练集 {len(train)} 条 → {train_file}")
    print(f"验证集 {len(val)} 条 → {val_file}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
