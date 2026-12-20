# -*- coding: utf-8 -*-
"""T4a：本地批量画像影子模式——教师库 vs 学生批量重生成的实践对比。

定位（不替换主链路）：学生模型以"影子模式"对真实管线同源 JD 批量生成画像，
产物只落盘（outputs/shadow_portraits_*.csv）不写库——教师库零污染；
这是"微调价值有过实现和验证"的生产侧实践证据。

设计要点：
1. JD 来源：jobs 表中**已有教师画像**的岗位随机采样（seed=43，避开训练/验证
   采样口径），gold = 库内 job_portraits（教师产物，零额外 API 成本）；
2. 学生链路：SELECT_SYSTEM + compress_menu(20) + 本地推理 + enforce_selection
   ——与 v3 训练、T5 评估完全同构（选择式任务，杜绝任务错位）；
3. 对比口径（教师 JobPortrait vs 学生 PortraitV2，schema 不同不比字段、比内容）：
   - 技能层：教师技能条目（非 NON_SKILL）被学生所选候选名覆盖的比例
     （skill_recalled 同 T1 口径）+ 条件覆盖率（可达菜单子集）；
   - 证书层：集合交集；
   - 结构层：本地输出 Pydantic 校验通过率（enforce 前后）；
   - 吞吐：批量总耗时、平均延迟、成本（本地=0）。

运行（需 ENABLE_LOCAL_DISTILL=1 + DISTILL_ADAPTER_DIR 指向 v3 checkpoint）：
  set ENABLE_LOCAL_DISTILL=1
  set DISTILL_ADAPTER_DIR=outputs/distill_lora_v3/v0-20261126-181202/checkpoint-1676
  python scripts/run_shadow_batch.py --n 50
"""

import argparse
import csv
import json
import random
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.core.llm import LLMError, chat_json, load_dotenv  # noqa: E402
from server.app.rag.candidates import (  # noqa: E402
    compress_menu,
    extract_candidates,
    norm_key,
    skill_recalled,
    split_jd_prompt,
)
from server.app.services.portrait_v2 import (  # noqa: E402
    SELECT_SYSTEM,
    SELECT_USER_TEMPLATE,
    SkillSelection,
    enforce_selection,
)

# 复用构造口径的映射判定
import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "build_v2", ROOT / "scripts" / "build_distill_dataset_v2.py"
)
_build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_build)
best_candidate = _build.best_candidate
NON_SKILL = _build.NON_SKILL

DB_FILE = ROOT / "data" / "app.db"
OUT_DIR = ROOT / "outputs" / "evaluation"
DESC_MAX_CHARS = 1200

DETAIL_FIELDS = ["job_code", "岗位名称", "json合法", "教师技能数", "学生选择数",
                 "技能覆盖数", "菜单内数", "条件覆盖", "证书交集数", "教师证书数",
                 "学生证书数", "延迟s"]


def main() -> None:
    parser = argparse.ArgumentParser(description="T4a：影子批量画像（本地学生 vs 教师库）")
    parser.add_argument("--n", type=int, default=50)
    parser.add_argument("--seed", type=int, default=43)
    parser.add_argument("--menu-top", type=int, default=20)
    parser.add_argument("--persist", action="store_true",
                        help="写影子表 job_portraits_local（分级读取：评分可回落用；主表教师画像永不覆盖）")
    args = parser.parse_args()

    load_dotenv()
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT j.职位编码 AS job_code, j.职位名称, j.职位描述, p.portrait_json"
        " FROM job_portraits p JOIN jobs j ON j.职位编码 = p.job_code"
        " WHERE p.portrait_json IS NOT NULL AND p.portrait_json != ''"
        " AND j.职位描述 IS NOT NULL AND j.职位描述 != ''"
    ).fetchall()
    conn.close()
    sample = random.Random(args.seed).sample(rows, min(args.n, len(rows)))
    print(f"[shadow] 库内可对比岗位 {len(rows)}，采样 {len(sample)} 条（seed={args.seed}）")

    detail = []
    shadow_rows = []
    t0 = time.perf_counter()
    fail = 0
    for i, r in enumerate(sample, 1):
        title = (r["职位名称"] or "").strip()
        desc = (r["职位描述"] or "")[:DESC_MAX_CHARS]
        try:
            gold = json.loads(r["portrait_json"])
        except (ValueError, TypeError):
            continue
        cands = extract_candidates(desc)
        menu = compress_menu(cands, args.menu_top)
        user = SELECT_USER_TEMPLATE.format(
            title=title or "未说明", desc=desc or "未说明",
            candidates="、".join(menu) if menu else "（无）")

        row = {"job_code": r["job_code"], "岗位名称": title[:50], "json合法": 0,
               "教师技能数": 0, "学生选择数": 0, "技能覆盖数": 0, "菜单内数": 0,
               "条件覆盖": 0.0, "证书交集数": 0, "教师证书数": 0, "学生证书数": 0, "延迟s": 0.0}

        pool_keys = {norm_key(c): c for c in menu if norm_key(c)}
        pool_list = list(pool_keys.values())
        teacher_skills = []
        for raw in gold.get("专业技能", []) or []:
            name = raw.split("：")[0].split(":")[0].strip()
            if name and name not in NON_SKILL:
                teacher_skills.append(name)
                if skill_recalled(name, pool_list)["covered"] and \
                        best_candidate(norm_key(name), pool_keys) is not None:
                    row["菜单内数"] += 1
        row["教师技能数"] = len(teacher_skills)
        row["教师证书数"] = len(gold.get("证书要求", []) or [])

        try:
            parsed, meta = chat_json(
                user, SkillSelection, system=SELECT_SYSTEM, temperature=0,
                cache=False, allow_local=True, thinking=False)
            row["延迟s"] = meta["latency_s"]
            row["json合法"] = 1 if meta["provider"] == "local-distill" else 0
            portrait, _audit = enforce_selection(r["职位描述"] or "", title, parsed)
            pred = portrait.model_dump()
            shadow_rows.append({"job_code": r["job_code"],
                                "岗位名称": title,
                                "portrait_v2_json": json.dumps(pred, ensure_ascii=False)})
            sel = [s.split("：")[0] for s in pred.get("专业技能", [])]
            row["学生选择数"] = len(sel)
            row["技能覆盖数"] = sum(
                1 for name in teacher_skills if skill_recalled(name, sel)["covered"])
            n_menu = row["菜单内数"]
            row["条件覆盖"] = round(row["技能覆盖数"] / n_menu, 3) if n_menu else 0.0
            gcert = {norm_key(c) for c in gold.get("证书要求", []) or [] if c.strip()}
            pcert = {norm_key(c) for c in pred.get("证书要求", []) or [] if c.strip()}
            row["证书交集数"] = len(gcert & pcert)
            row["学生证书数"] = len(pcert)
        except LLMError as exc:
            fail += 1
            print(f"  [{i}] 失败：{str(exc)[:100]}")
        detail.append(row)
        if i % 10 == 0 or i == len(sample):
            print(f"  进度 {i}/{len(sample)}（{time.perf_counter() - t0:.0f}s）")

    total_s = time.perf_counter() - t0
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    detail_file = OUT_DIR / "shadow_batch_detail.csv"
    with detail_file.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=DETAIL_FIELDS)
        w.writeheader()
        w.writerows(detail)
    shadow_file = OUT_DIR / "shadow_portraits_batch.csv"
    with shadow_file.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["job_code", "岗位名称", "portrait_v2_json"])
        w.writeheader()
        w.writerows(shadow_rows)

    valid = [r for r in detail if r["json合法"]]
    n_tskill = sum(r["教师技能数"] for r in valid)
    n_menu = sum(r["菜单内数"] for r in valid)
    n_cov = sum(r["技能覆盖数"] for r in valid)
    summary = {
        "采样数": len(sample),
        "本地json合法率": round(len(valid) / max(1, len(sample)), 4),
        "教师技能条目": n_tskill,
        "可达菜单条目": n_menu,
        "学生覆盖条目": n_cov,
        "条件覆盖率": round(n_cov / n_menu, 4) if n_menu else 0.0,
        "全分母覆盖率": round(n_cov / max(1, n_tskill), 4),
        "学生平均选择数": round(sum(r["学生选择数"] for r in valid) / max(1, len(valid)), 2),
        "教师平均技能数": round(n_tskill / max(1, len(valid)), 2),
        "证书交集率": round(sum(r["证书交集数"] for r in valid) / max(1, sum(r["教师证书数"] for r in valid)), 4),
        "平均延迟s": round(sum(r["延迟s"] for r in valid) / max(1, len(valid)), 2),
        "批量总耗时s": round(total_s, 1),
        "总成本元": 0,
        "失败数": fail,
    }
    summary_file = OUT_DIR / "shadow_batch_summary.csv"
    with summary_file.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["指标", "数值"])
        for k, v in summary.items():
            w.writerow([k, v])
    print(f"[shadow] 明细 → {detail_file}")
    print(f"[shadow] 影子画像 → {shadow_file}{' + 已入库 job_portraits_local' if args.persist else '（未写库）'}")
    print(f"[shadow] 汇总 → {summary_file}")

    if args.persist and shadow_rows:
        from server.app.core.db import ensure_job_portraits_local_table, get_conn

        conn = get_conn()
        ensure_job_portraits_local_table(conn)
        conn.executemany(
            "INSERT OR REPLACE INTO job_portraits_local (job_code, portrait_json, model_tag)"
            " VALUES (?, ?, 'local-distill-v3')",
            [(r["job_code"], r["portrait_v2_json"]) for r in shadow_rows],
        )
        conn.commit()
        conn.close()
        print(f"[shadow] 已写入 job_portraits_local {len(shadow_rows)} 条（主表教师画像不受影响）")
    for k, v in summary.items():
        print(f"  {k}: {v}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
