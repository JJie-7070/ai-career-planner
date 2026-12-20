# -*- coding: utf-8 -*-
"""T5 消融轴二：v2 选择式学生（候选菜单 + enforce_selection 完整链路）评估。

与 T0（run_distill_ablation_v2.py）的关系：T0 跑的是教师/base/v1 生成式三档；
本脚本补 v2 选择式档，指标与 T0 对齐（同 100 条 val JD，seed=42，同 8 字段
严格/语义一致率、技能 P/R/F1、幻觉率），另增 v2 特有指标：
- 越界尝试率：学生试图输出候选池之外技能/证书的比例（enforce 层剔除并留痕）；
- 教师技能覆盖率：教师技能名被 v2 所选候选名覆盖（子串或 bigram≥0.8）的比例
  ——v2 的"召回"口径（教师名是归纳改写，逐字 P/R 天然偏低，覆盖率才是
  "学生是否抓住了教师结论"的度量）。

推理路径与训练完全一致：SELECT_SYSTEM / SELECT_USER_TEMPLATE（与
build_distill_dataset_v2.py 逐字相同），本地推理 → enforce_selection 组装。

输出：
- outputs/evaluation/distill_ablation_v2_select_detail.csv（逐 JD 明细）
- outputs/evaluation/distill_ablation_v2_select_summary.csv（v2 档汇总）
- outputs/evaluation/distill_ablation_fourarm.csv（teacher/base/lora/v2select 四档合并）

运行：
  set ENABLE_LOCAL_DISTILL=1
  set DISTILL_ADAPTER_DIR=outputs/distill_lora_v2/v1-20261125-224803/checkpoint-1017
  python scripts/run_distill_ablation_v2_select.py --n 100        # 推理 + 合并
  python scripts/run_distill_ablation_v2_select.py --merge-only   # 仅重算合并
"""

import argparse
import csv
import importlib.util
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.core.llm import LLMError, chat_json, estimate_cost, load_dotenv  # noqa: E402
from server.app.rag.candidates import compress_menu, extract_candidates, norm_key, skill_recalled, split_jd_prompt  # noqa: E402
from server.app.services.portrait_v2 import (  # noqa: E402
    SELECT_SYSTEM,
    SELECT_USER_TEMPLATE,
    SkillSelection,
    enforce_selection,
)

# 复用 T0 的字段对比与汇总逻辑（同口径保证）
_spec = importlib.util.spec_from_file_location(
    "ablation_v2", ROOT / "scripts" / "run_distill_ablation_v2.py"
)
_ablation = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_ablation)
compare_fields = _ablation.compare_fields

# 复用数据构造的技能映射逻辑（best_candidate + NON_SKILL），保证条件覆盖率
# 分母（教师技能菜单内条数）与训练目标构造口径完全一致
_bspec = importlib.util.spec_from_file_location(
    "build_v2", ROOT / "scripts" / "build_distill_dataset_v2.py"
)
_build = importlib.util.module_from_spec(_bspec)
_bspec.loader.exec_module(_build)
best_candidate = _build.best_candidate
NON_SKILL = _build.NON_SKILL

VAL_FILE = ROOT / "data" / "processed" / "distill" / "val.jsonl"
OUT_DIR = ROOT / "outputs" / "evaluation"

DETAIL_FIELDS = [
    "arm", "idx", "岗位名称", "provider", "provider有效", "回退", "延迟s",
    "prompt_tokens", "completion_tokens", "成本元",
    "字段严格一致数", "字段语义一致数", "技能命中数", "技能预测数", "技能参考数",
    "幻觉技能数", "技能缺失", "技能多编",
    "越界尝试数", "教师技能覆盖率", "教师技能菜单内数", "教师技能覆盖数", "菜单内覆盖率",
]

FOURARM_FIELDS = ["arm", "样本数", "provider有效率", "回退次数", "字段严格一致率",
                  "字段语义一致率", "技能Precision", "技能Recall", "技能F1",
                  "教师技能覆盖率", "条件覆盖率", "幻觉率", "越界尝试率", "平均延迟s", "总成本元"]


def run_inference(sample_n: int, seed: int, menu_top: int = 0, tag: str = "v2select") -> list[dict]:
    """跑选择式学生推理并写明细 CSV，返回明细行。

    menu_top > 0 时候选菜单压缩（compress_menu），与对应训练数据的菜单口径一致：
    v2select 档对应 v2 训练（全池），v3select 档对应 v3 训练（top-20）。
    参考答案与采样源不变（val.jsonl seed=42 同 100 条），保证与 T0/T5 同口径对比。
    """
    items = [json.loads(l) for l in VAL_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
    sample = random.Random(seed).sample(items, min(sample_n, len(items)))
    print(f"[{tag}] 采样 {len(sample)} 条（seed={seed}），菜单口径={'全池' if not menu_top else f'top-{menu_top}'}，enforce_selection 全链路…")

    rows = []
    t0 = time.perf_counter()
    for i, item in enumerate(sample, 1):
        prompt = item["messages"][1]["content"]
        ref = json.loads(item["messages"][2]["content"])
        title, desc = split_jd_prompt(prompt)
        cands = extract_candidates(desc)
        pool = compress_menu(cands, menu_top) if menu_top else cands["lexicon"] + cands["spans"]
        user = SELECT_USER_TEMPLATE.format(
            title=title or "未说明", desc=desc or "未说明", candidates="、".join(pool) if pool else "（无）"
        )
        row = {"arm": tag, "idx": i, "岗位名称": title[:50], "provider": "", "provider有效": 0,
               "回退": 0, "延迟s": 0.0, "prompt_tokens": 0, "completion_tokens": 0, "成本元": 0.0,
               "字段严格一致数": 0, "字段语义一致数": 0, "技能命中数": 0, "技能预测数": 0,
               "技能参考数": len(ref.get("专业技能", []) or []), "幻觉技能数": 0,
               "技能缺失": "", "技能多编": "", "越界尝试数": 0, "教师技能覆盖率": 0.0,
               "教师技能菜单内数": 0, "教师技能覆盖数": 0, "菜单内覆盖率": 0.0}
        # 条件覆盖率分母：教师技能中可达菜单的条数（与训练目标构造同口径：
        # 非 NON_SKILL + skill_recalled 对本档菜单 covered + best_candidate 存在）
        pool_keys = {norm_key(c): c for c in pool if norm_key(c)}
        pool_list = list(pool_keys.values())
        for raw in ref.get("专业技能", []) or []:
            name = raw.split("：")[0].split(":")[0].strip()
            if name in NON_SKILL:
                continue
            if skill_recalled(name, pool_list)["covered"] and best_candidate(norm_key(name), pool_keys) is not None:
                row["教师技能菜单内数"] += 1
        try:
            parsed, meta = chat_json(
                user, SkillSelection, system=SELECT_SYSTEM, temperature=0,
                cache=False, allow_local=True, thinking=False,
            )
            row["provider"] = meta["provider"]
            row["延迟s"] = meta["latency_s"]
            row["prompt_tokens"] = meta["prompt_tokens"]
            row["completion_tokens"] = meta["completion_tokens"]
            row["provider有效"] = 1 if meta["provider"] == "local-distill" else 0
            row["回退"] = 0 if row["provider有效"] else 1
            if meta["provider"] in ("deepseek", "dashscope"):
                row["成本元"] = round(estimate_cost(meta["prompt_tokens"], meta["completion_tokens"], meta["provider"]), 6)
            if row["provider有效"]:
                portrait, audit = enforce_selection(prompt, title, parsed)
                pred = portrait.model_dump()
                cmp_result = compare_fields(ref, pred, desc)
                row["字段严格一致数"] = cmp_result["strict"]
                row["字段语义一致数"] = cmp_result["semantic"]
                row["技能命中数"] = cmp_result["hit"]
                row["技能预测数"] = cmp_result["n_pred"]
                row["幻觉技能数"] = cmp_result["n_halluc"]
                row["技能缺失"] = cmp_result["missing"]
                row["技能多编"] = cmp_result["halluc"]
                row["越界尝试数"] = audit["剔除技能数"] + len(audit["剔除证书"])
                # v2 召回口径：教师技能名被所选候选名覆盖（子串或 bigram≥0.8）
                selected = [s.split("：")[0] for s in pred.get("专业技能", [])]
                n_ref = len(ref.get("专业技能", []) or [])
                covered = [
                    1 for raw in ref.get("专业技能", []) or []
                    if skill_recalled(raw.split("：")[0].split(":")[0].strip(), selected)["covered"]
                ]
                row["教师技能覆盖数"] = sum(covered)
                row["教师技能覆盖率"] = round(sum(covered) / n_ref, 3) if n_ref else 0.0
                n_menu = row["教师技能菜单内数"]
                row["菜单内覆盖率"] = round(sum(covered) / n_menu, 3) if n_menu else 0.0
        except LLMError as exc:
            row["provider"] = "error"
            print(f"  [{i}] 调用失败：{exc}")
        rows.append(row)
        if i % 10 == 0 or i == len(sample):
            print(f"  进度 {i}/{len(sample)}（{time.perf_counter() - t0:.0f}s）")

    detail_file = OUT_DIR / f"distill_ablation_{tag}_detail.csv"
    with detail_file.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=DETAIL_FIELDS)
        w.writeheader()
        w.writerows(rows)
    print(f"[{tag}] 明细 → {detail_file}")
    return rows


def summarize_v2(rows: list[dict], tag: str = "v2select") -> dict:
    """选择式档汇总（内容指标只对 provider 有效行聚合）。"""
    valid = [r for r in rows if r["provider有效"]]
    n = len(rows)
    summary = {"arm": tag, "样本数": n,
               "provider有效率": round(len(valid) / n, 4) if n else 0.0,
               "回退次数": sum(r["回退"] for r in rows)}
    if valid:
        summary["字段严格一致率"] = round(sum(r["字段严格一致数"] for r in valid) / (8 * len(valid)), 4)
        summary["字段语义一致率"] = round(sum(r["字段语义一致数"] for r in valid) / (8 * len(valid)), 4)
        s_pred = sum(r["技能预测数"] for r in valid)
        s_ref = sum(r["技能参考数"] for r in valid)
        s_hit = sum(r["技能命中数"] for r in valid)
        p = s_hit / s_pred if s_pred else 0.0
        r_ = s_hit / s_ref if s_ref else 0.0
        summary["技能Precision"] = round(p, 4)
        summary["技能Recall"] = round(r_, 4)
        summary["技能F1"] = round(2 * p * r_ / (p + r_) if p + r_ else 0.0, 4)
        summary["教师技能覆盖率"] = round(sum(r["教师技能覆盖数"] for r in valid) / max(1, sum(r["技能参考数"] for r in valid)), 4)
        n_menu_total = sum(r["教师技能菜单内数"] for r in valid)
        summary["条件覆盖率"] = round(sum(r["教师技能覆盖数"] for r in valid) / n_menu_total, 4) if n_menu_total else 0.0
        summary["幻觉率"] = round(sum(r["幻觉技能数"] for r in valid) / s_pred, 4) if s_pred else 0.0
        summary["越界尝试率"] = round(sum(r["越界尝试数"] for r in valid) / s_pred, 4) if s_pred else 0.0
        summary["平均延迟s"] = round(sum(r["延迟s"] for r in valid) / len(valid), 2)
        summary["总成本元"] = round(sum(r["成本元"] for r in rows), 4)
    return summary


def merge_all() -> None:
    """五档合并：teacher/base/lora 取 T0 明细重算，v2select/v3select 读各自 summary。"""
    arms = []
    for arm in ("teacher", "base", "lora"):
        detail = OUT_DIR / f"distill_ablation_v2_detail_{arm}.csv"
        with detail.open(encoding="utf-8-sig") as f:
            arm_rows = list(csv.DictReader(f))
        for r in arm_rows:
            for k in ("provider有效", "回退", "字段严格一致数", "字段语义一致数",
                      "技能命中数", "技能预测数", "技能参考数", "幻觉技能数",
                      "prompt_tokens", "completion_tokens"):
                r[k] = int(float(r[k]))
            r["延迟s"] = float(r["延迟s"])
            r["成本元"] = float(r["成本元"])
        s = _ablation.summarize(arm_rows, arm)
        s.pop("总输出tokens", None)  # 五档表不含该列
        s["教师技能覆盖率"] = ""
        s["条件覆盖率"] = ""
        s["越界尝试率"] = ""
        arms.append(s)
    for select_tag in ("v2select", "v3select"):
        # v2select 兼容 T5 时期的旧文件名（v2_select 带下划线）
        summary_file = None
        for cand_name in (f"distill_ablation_{select_tag}_summary.csv",
                          f"distill_ablation_{select_tag.replace('select', '_select')}_summary.csv"):
            p = OUT_DIR / cand_name
            if p.exists():
                summary_file = p
                break
        if summary_file is None:
            continue
        with summary_file.open(encoding="utf-8-sig") as f:
            arms.append({**{k: "" for k in FOURARM_FIELDS},
                         **next(csv.DictReader(f))})
    out_file = OUT_DIR / "distill_ablation_fivearm.csv"
    with out_file.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=FOURARM_FIELDS)
        w.writeheader()
        w.writerows(arms)
    print(f"五档合并 → {out_file}")


def main() -> None:
    parser = argparse.ArgumentParser(description="选择式学生消融评估（v2/v3 档）")
    parser.add_argument("--n", type=int, default=100)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--menu-top", type=int, default=0, help="候选菜单压缩上限（v3 训练口径=20；0=全池，v2 口径）")
    parser.add_argument("--tag", type=str, default="v2select", help="档位标签（输出文件名与明细 arm 字段）")
    parser.add_argument("--merge-only", action="store_true", help="跳过推理，仅重算多档合并（明细已存在时）")
    args = parser.parse_args()

    load_dotenv()
    if args.merge_only:
        detail_file = OUT_DIR / f"distill_ablation_{args.tag}_detail.csv"
        with detail_file.open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        for r in rows:
            for k in ("idx", "provider有效", "回退", "prompt_tokens", "completion_tokens",
                      "字段严格一致数", "字段语义一致数", "技能命中数", "技能预测数",
                      "技能参考数", "幻觉技能数", "越界尝试数", "教师技能菜单内数", "教师技能覆盖数"):
                r[k] = int(float(r[k]))
            r["延迟s"] = float(r["延迟s"])
            r["成本元"] = float(r["成本元"])
            r["教师技能覆盖率"] = float(r["教师技能覆盖率"] or 0)
    else:
        rows = run_inference(args.n, args.seed, menu_top=args.menu_top, tag=args.tag)

    summary = summarize_v2(rows, tag=args.tag)
    summary_file = OUT_DIR / f"distill_ablation_{args.tag}_summary.csv"
    with summary_file.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(summary.keys()))
        w.writeheader()
        w.writerow(summary)
    print(f"[{args.tag}] 汇总 → {summary_file}")
    merge_all()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
