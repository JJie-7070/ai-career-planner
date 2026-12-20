# -*- coding: utf-8 -*-
"""T1 验收评估：候选提取器对教师技能条目的召回率（无需 API，纯本地确定性计算）。

口径（在 val.jsonl 全量 300 条上计算）：
1. JD 可锚定率：教师技能名对 JD 原文的 bigram 覆盖率 ≥0.8 —— 审计教师标注本身是否忠于 JD；
2. 严格召回率：教师技能名与候选池某项互为子串；
3. 覆盖召回率：教师技能名对候选池 bigram 覆盖率 ≥0.8（全量口径）；
4. 条件覆盖召回率（验收主指标，≥0.90）：仅在"教师技能名可锚定 JD（bigram 覆盖 ≥0.8）"
   的子集上计算——教师标签自身约 11% 的词元不在 JD 原文中（教师改写噪声），
   这部分对候选池不可召回也不应召回，故从验收分母剔除。

"技能名" = 教师画像 专业技能 条目 '技能名：要求说明' 的技能名部分；
"岗位未明确说明" 等非技能条目剔除，不计入分母。

输出：
- outputs/evaluation/candidate_recall.csv      （逐技能明细）
- outputs/evaluation/candidate_recall_summary.csv
- outputs/evaluation/candidate_recall_misses.csv（未召回样例，供迭代）
"""

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.rag.candidates import bigram_coverage, extract_candidates, norm_key, skill_recalled, split_jd_prompt  # noqa: E402

VAL_FILE = ROOT / "data" / "processed" / "distill" / "val.jsonl"
OUT_DIR = ROOT / "outputs" / "evaluation"
NON_SKILL = {"岗位未明确说明", ""}


def main() -> None:
    items = [json.loads(l) for l in VAL_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
    rows: list[dict] = []
    miss_rows: list[dict] = []
    for idx, item in enumerate(items):
        prompt = item["messages"][1]["content"]
        ref = json.loads(item["messages"][2]["content"])
        title = prompt.split("：", 1)[1].split("\n", 1)[0] if prompt.startswith("岗位名称：") else ""
        _, desc = split_jd_prompt(prompt)  # 候选池只挖掘描述正文，与生产用法一致
        cands = extract_candidates(desc)
        pool = cands["lexicon"] + cands["spans"]
        for raw in ref.get("专业技能", []) or []:
            name = raw.split("：")[0].split(":")[0].strip()
            if name in NON_SKILL:
                continue
            jd_cov = bigram_coverage(name, prompt)
            rec = skill_recalled(name, pool)
            row = {
                "岗位名称": title[:40], "技能名": name[:40],
                "JD可锚定": int(jd_cov >= 0.8), "JD覆盖率": round(jd_cov, 3),
                "严格召回": int(rec["strict"]), "覆盖召回": int(rec["covered"]),
                "候选池覆盖率": rec["coverage"],
                "候选池大小": len(pool), "词典命中数": len(cands["lexicon"]),
            }
            rows.append(row)
            if not rec["covered"] and len(miss_rows) < 300:
                miss_rows.append(row)

    n = len(rows)
    jd_anchor = sum(r["JD可锚定"] for r in rows) / n
    strict_recall = sum(r["严格召回"] for r in rows) / n
    covered_recall = sum(r["覆盖召回"] for r in rows) / n
    # 条件覆盖召回：教师技能可锚定 JD 的子集上的召回——剔除教师自身改写噪声
    # （教师标签仅 89% 可锚定 JD，该部分任何候选池都不应召回），验收主指标
    anchored = [r for r in rows if r["JD可锚定"]]
    cond_recall = sum(r["覆盖召回"] for r in anchored) / len(anchored) if anchored else 0.0
    avg_pool = sum(r["候选池大小"] for r in rows) / n
    avg_lex = sum(r["词典命中数"] for r in rows) / n
    summary = {
        "指标": ["技能条目数", "JD可锚定率(教师标签噪声上界)", "严格召回率",
                 "覆盖召回率(全量)", "条件覆盖召回率(验收≥0.90)", "平均候选池大小", "平均词典命中数"],
        "数值": [n, round(jd_anchor, 4), round(strict_recall, 4), round(covered_recall, 4),
                 round(cond_recall, 4), round(avg_pool, 1), round(avg_lex, 1)],
        "判定": ["", "", "", "", "通过" if cond_recall >= 0.90 else "未达标", "", ""],
    }

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with (OUT_DIR / "candidate_recall.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    with (OUT_DIR / "candidate_recall_summary.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerows(zip(summary["指标"], summary["数值"], summary["判定"]))
    if miss_rows:
        with (OUT_DIR / "candidate_recall_misses.csv").open("w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=list(miss_rows[0].keys()))
            w.writeheader()
            w.writerows(miss_rows)

    for k, v, j in zip(summary["指标"], summary["数值"], summary["判定"]):
        print(f"{k}: {v} {j}")
    print("明细 → outputs/evaluation/candidate_recall.csv")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
