# -*- coding: utf-8 -*-
"""T7：消融指标的 bootstrap 置信区间。

对 v3select 档 100 条明细做 10000 次 bootstrap 重采样，给出：
- 字段语义一致率、条件覆盖率、技能 F1 的 95% CI
- base→LoRA schema 有效率差的 CI（finetune_local_v2 行 vs base 行明细）

输出 outputs/evaluation/bootstrap_ci.csv。

运行：python scripts/bootstrap_ci.py
"""

import csv
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "outputs" / "evaluation"


def boot(values: list[float], iters: int = 10000, seed: int = 42) -> tuple[float, float, float]:
    """bootstrap 均值的 95% CI。"""
    rng = random.Random(seed)
    n = len(values)
    means = [sum(rng.choices(values, k=n)) / n for _ in range(iters)]
    means.sort()
    return means[int(0.025 * iters)], sum(values) / n, means[int(0.975 * iters)]


def boot_f1(rows: list[dict], iters: int = 10000, seed: int = 42) -> tuple[float, float, float]:
    """bootstrap 技能 F1（重采样后按聚合 P/R 计算）。"""
    rng = random.Random(seed)
    n = len(rows)
    f1s = []
    for _ in range(iters):
        idx = rng.choices(range(n), k=n)
        hit = sum(rows[i]["技能命中数"] for i in idx)
        pred = sum(rows[i]["技能预测数"] for i in idx)
        ref = sum(rows[i]["技能参考数"] for i in idx)
        p = hit / pred if pred else 0.0
        r = hit / ref if ref else 0.0
        f1s.append(2 * p * r / (p + r) if p + r else 0.0)
    f1s.sort()
    return f1s[int(0.025 * iters)], f1s[int(0.5 * iters)], f1s[int(0.975 * iters)]


def main() -> None:
    rows = list(csv.DictReader(
        (OUT_DIR / "distill_ablation_v3select_detail.csv").open(encoding="utf-8-sig")))
    for r in rows:
        for k in ("字段严格一致数", "字段语义一致数", "技能命中数", "技能预测数",
                  "技能参考数", "教师技能菜单内数", "教师技能覆盖数"):
            r[k] = int(float(r[k]))
    valid = [r for r in rows if int(float(r["provider有效"])) == 1]

    field_vals = [r["字段语义一致数"] / 8 for r in valid]
    cond_vals = [r["教师技能覆盖数"] / r["教师技能菜单内数"] for r in valid if r["教师技能菜单内数"] > 0]
    cov_vals = [r["教师技能覆盖数"] / max(1, r["技能参考数"]) for r in valid]

    results = []
    for name, vals in (("字段语义一致率", field_vals), ("条件覆盖率", cond_vals), ("教师技能覆盖率", cov_vals)):
        lo, mean, hi = boot(vals)
        results.append({"指标": name, "样本数": len(vals), "点估计": round(mean, 4),
                        "CI95下界": round(lo, 4), "CI95上界": round(hi, 4)})
    lo, _, hi = boot_f1(valid)
    results.append({"指标": "技能F1", "样本数": len(valid),
                    "点估计": round(boot_f1(valid)[1], 4), "CI95下界": round(lo, 4), "CI95上界": round(hi, 4)})

    # base vs LoRA schema 有效率差（T0 明细，n=100/100）
    base = list(csv.DictReader((OUT_DIR / "distill_ablation_v2_detail_base.csv").open(encoding="utf-8-sig")))
    lora = list(csv.DictReader((OUT_DIR / "distill_ablation_v2_detail_lora.csv").open(encoding="utf-8-sig")))
    b_eff = [int(float(r["provider有效"])) for r in base]
    l_eff = [int(float(r["provider有效"])) for r in lora]
    rng = random.Random(42)
    diffs = []
    for _ in range(10000):
        bm = sum(rng.choices(b_eff, k=len(b_eff))) / len(b_eff)
        lm = sum(rng.choices(l_eff, k=len(l_eff))) / len(l_eff)
        diffs.append(lm - bm)
    diffs.sort()
    results.append({"指标": "Δschema有效率(LoRA-base)", "样本数": len(lora),
                    "点估计": round(sum(l_eff) / len(lora) - sum(b_eff) / len(base), 4),
                    "CI95下界": round(diffs[int(0.025 * len(diffs))], 4),
                    "CI95上界": round(diffs[int(0.975 * len(diffs))], 4)})

    out = OUT_DIR / "bootstrap_ci.csv"
    with out.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["指标", "样本数", "点估计", "CI95下界", "CI95上界"])
        w.writeheader()
        w.writerows(results)
    print(f"bootstrap CI → {out}")
    for r in results:
        print(f"  {r['指标']}: {r['点估计']} [{r['CI95下界']}, {r['CI95上界']}] (n={r['样本数']})")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
