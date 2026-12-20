# -*- coding: utf-8 -*-
"""T1 验收评估：五维规则引擎与教师画像的一致率（无需 API，纯本地确定性计算）。

口径（val.jsonl 全量 300 条）：
- 存在性一致：规则判定（强/中 = 明确要求，未明确 = 未要求）与教师值
  （"岗位未明确说明"/"无…"前缀 = 未要求）在二分类上是否一致——主指标；
- 教师明确要求率 / 规则明确要求率：观察两侧判定松紧；
- 依据可溯源率：规则非"未明确"输出必带原文片段（构造性 100%，列出以供审计）。

教师五维是自由文本判断（有噪声），规则的目标是存在性层面大体对齐 +
全量可审计，而非逐字复现教师措辞。

输出：outputs/evaluation/dim_rules_agreement.csv（逐 JD 明细）+ dim_rules_summary.csv。
"""

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.services.dim_rules import UNCLEAR, infer_five_dims  # noqa: E402

VAL_FILE = ROOT / "data" / "processed" / "distill" / "val.jsonl"
OUT_DIR = ROOT / "outputs" / "evaluation"
DIMS = ["创新能力", "学习能力", "抗压能力", "沟通能力", "实习能力"]


def teacher_present(v: str) -> bool:
    v = (v or "").strip()
    if not v or v.startswith(("岗位未明确", "未明确")) or v.startswith("无"):
        return False
    return True


def main() -> None:
    items = [json.loads(l) for l in VAL_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
    detail: list[dict] = []
    stat = {d: {"教师明确": 0, "规则明确": 0, "一致": 0, "规则带依据": 0, "规则明确数": 0} for d in DIMS}
    for idx, item in enumerate(items, 1):
        prompt = item["messages"][1]["content"]
        ref = json.loads(item["messages"][2]["content"])
        rules = infer_five_dims(prompt)
        row = {"idx": idx}
        for d in DIMS:
            t_present = teacher_present(ref.get(d, ""))
            r_level = rules[d]["等级"]
            r_present = r_level != UNCLEAR
            ok = t_present == r_present
            row[f"{d}_教师明确"] = int(t_present)
            row[f"{d}_规则等级"] = r_level
            row[f"{d}_一致"] = int(ok)
            stat[d]["教师明确"] += t_present
            stat[d]["规则明确"] += r_present
            stat[d]["一致"] += ok
            if r_present:
                stat[d]["规则明确数"] += 1
                stat[d]["规则带依据"] += 1 if rules[d]["依据"] else 0
        detail.append(row)

    n = len(items)
    summary_rows = []
    print(f"样本数: {n}")
    for d in DIMS:
        s = stat[d]
        acc = s["一致"] / n
        print(
            f"{d}: 存在性一致率 {acc:.2%}（教师明确 {s['教师明确'] / n:.1%} / 规则明确 {s['规则明确'] / n:.1%}，"
            f"依据可溯源 {s['规则带依据']}/{s['规则明确数']}）"
        )
        summary_rows.append({
            "维度": d,
            "存在性一致率": round(acc, 4),
            "教师明确要求率": round(s["教师明确"] / n, 4),
            "规则明确要求率": round(s["规则明确"] / n, 4),
            "依据可溯源": f"{s['规则带依据']}/{s['规则明确数']}",
        })

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with (OUT_DIR / "dim_rules_summary.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(summary_rows[0].keys()))
        w.writeheader()
        w.writerows(summary_rows)
    with (OUT_DIR / "dim_rules_agreement.csv").open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(detail[0].keys()))
        w.writeheader()
        w.writerows(detail)
    print("明细 → outputs/evaluation/dim_rules_agreement.csv")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
