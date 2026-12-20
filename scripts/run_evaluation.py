# -*- coding: utf-8 -*-
"""自动评估脚本（SubTask 8.2 / 8.3）。

对 data/evaluation/students/ 下 30 份模拟学生档案运行两档配置消融：
  baseline：纯词典匹配 + LLM 兜底（无 RAG 召回语境）
  rag     ：词典 + RAG 高置信归一（sim≥0.85 附 JD 原文证据）+ LLM 低置信兜底

指标（spec 硬指标：技能匹配准确率 ≥80%、画像关键信息准确率 >90%）：
  1. 技能匹配准确率：系统识别技能集合（词典 + 长尾归一）vs 人工标注技能集合，P/R/F1
  2. 画像关键字段一致率：学历 / 专业方向 / 五维强度，逐字段判定
  3. 单次推理延迟：画像抽取、长尾归一耗时
  4. 单条成本：LLM tokens 折价 + embedding tokens 折价（估算单价）

产出（outputs/evaluation/）：
  profile_consistency.csv        画像逐字段对比明细
  skill_match_baseline.csv       baseline 档逐学生技能匹配明细
  skill_match_rag.csv            rag 档逐学生技能匹配明细
  ablation_summary.csv           两档汇总与达标判定

运行：
  python scripts/run_evaluation.py --limit 3          # 小样本试跑
  python scripts/run_evaluation.py                    # 全量两档（画像抽取带缓存，断点续跑）
  python scripts/run_evaluation.py --config rag       # 只跑某一档
"""

import argparse
import csv
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.core.lexicon import get_matcher  # noqa: E402
from server.app.core.llm import estimate_cost, load_dotenv  # noqa: E402
from server.app.models.student import StudentFormInput  # noqa: E402
from server.app.services.matching import extract_student_skills, resolve_student_longtails  # noqa: E402
from server.app.services.students import extract_from_form  # noqa: E402

EVAL_DIR = ROOT / "data" / "evaluation" / "students"
CACHE_FILE = ROOT / "data" / "evaluation" / "cache" / "profiles.json"
OUT_DIR = ROOT / "outputs" / "evaluation"

PROFILE_FIELDS = (
    [("学历", None), ("专业方向", None)]
    + [(f"维度强度-{d}", d) for d in ["沟通能力", "抗压能力", "学习能力", "创新能力", "实习能力"]]
)
SKILL_PASS = 0.80   # 技能匹配准确率达标线（F1）
PROFILE_PASS = 0.90  # 画像关键字段一致率达标线


def load_students(limit: int | None) -> list[dict]:
    files = sorted(EVAL_DIR.glob("student_*.json"))
    if limit:
        files = files[:limit]
    return [json.loads(f.read_text(encoding="utf-8")) for f in files]


def build_form(data: dict) -> StudentFormInput:
    """评估集结构化简历 → 表单输入（与线上表单录入通道一致）。"""
    resume = data.get("简历正文", {})
    basic = data.get("基本信息", {})
    projects = [f"{p.get('项目名称', '')}：{p.get('项目描述', '')}" for p in resume.get("项目经历", [])]
    interns = [f"{p.get('公司', '')}/{p.get('岗位', '')}：{p.get('内容', '')}" for p in resume.get("实习经历", [])]
    return StudentFormInput(
        姓名=data.get("姓名", ""),
        学历=basic.get("学历", ""),
        专业=basic.get("专业", ""),
        专业技能=[str(s) for s in resume.get("专业技能", [])],
        证书清单=[str(s) for s in resume.get("证书", [])],
        项目经历=projects,
        实习经历=interns,
        校园经历=resume.get("校园经历", ""),
        自我评价=resume.get("自我评价", ""),
    )


def extract_profiles(students: list[dict]) -> dict[str, dict]:
    """画像抽取（LLM），带磁盘缓存断点续跑；返回 {student_id: {profile, llm_meta}}。"""
    cache: dict = {}
    if CACHE_FILE.exists():
        cache = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    for i, s in enumerate(students, 1):
        sid = s["student_id"]
        if sid in cache:
            continue
        print(f"[画像抽取] {i}/{len(students)} {sid}（{s.get('姓名', '')}）…", flush=True)
        result = extract_from_form(build_form(s))
        cache[sid] = {"profile": result["profile"], "llm_meta": result.get("llm_meta", {})}
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    return cache


EDU_SYNONYMS = [{"大专", "专科"}, {"硕士", "研究生"}]  # 同义学历口径


def edu_equal(a: str, b: str) -> bool:
    if a == b:
        return True
    return any({a, b} <= syn for syn in EDU_SYNONYMS)


def profile_consistency_rows(data: dict, profile: dict) -> list[dict]:
    """画像关键字段逐项对比（学历/专业方向/五维强度）。"""
    gold = data["标注真值"]
    rows = []

    gold_edu, pred_edu = gold.get("学历", ""), profile.get("学历", "")
    rows.append({"字段": "学历", "真值": gold_edu, "预测": pred_edu, "一致": edu_equal(gold_edu, pred_edu)})

    gold_major, pred_major = gold.get("专业方向", ""), profile.get("专业", "")
    major_ok = bool(gold_major) and (gold_major in pred_major or pred_major in gold_major)
    rows.append({"字段": "专业方向", "真值": gold_major, "预测": pred_major, "一致": major_ok})

    gold_dims = gold.get("维度强度", {})
    pred_dims = profile.get("维度强度", {})
    for label, dim in PROFILE_FIELDS:
        if dim is None:
            continue
        g, p = gold_dims.get(dim, ""), pred_dims.get(dim, "")
        rows.append({"字段": label, "真值": g, "预测": p, "一致": g == p})
    return rows


def skill_match_one(data: dict, profile: dict, matcher, config: str) -> dict:
    """单个学生：技能识别（词典 + 长尾归一）vs 标注技能集合，附耗时与成本。"""
    matched, unmatched = extract_student_skills(profile, matcher, include_extra_scan=False)
    start = time.perf_counter()
    if unmatched:
        _, records = resolve_student_longtails(unmatched, matcher, mode=config)
    else:
        records = []
    elapsed = round(time.perf_counter() - start, 2)

    pred = set(matched.keys())
    gold = set(data["标注真值"].get("技能集合", []))
    tp = pred & gold
    precision = len(tp) / len(pred) if pred else 0.0
    recall = len(tp) / len(gold) if gold else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0

    llm_cost = sum(
        estimate_cost(
            (r.get("llm_meta") or {}).get("prompt_tokens", 0),
            (r.get("llm_meta") or {}).get("completion_tokens", 0),
            (r.get("llm_meta") or {}).get("provider", "deepseek"),
        )
        for r in records
    )
    embed_cost = sum(float(r.get("embedding_cost") or 0.0) for r in records)
    normalized_count = sum(1 for r in records if r.get("method") in ("rag_high", "llm"))

    return {
        "student_id": data["student_id"],
        "姓名": data.get("姓名", ""),
        "gold_count": len(gold),
        "pred_count": len(pred),
        "tp": len(tp),
        "precision": round(precision, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "长尾术语数": len(records),
        "归一成功数": normalized_count,
        "归一耗时s": elapsed,
        "LLM成本元": round(llm_cost, 6),
        "嵌入成本元": round(embed_cost, 6),
        "预测技能": "；".join(sorted(pred)),
        "缺失技能": "；".join(sorted(gold - pred)),
        "多识别技能": "；".join(sorted(pred - gold)),
    }


def write_csv(path: Path, rows: list[dict], fieldnames: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def run_config(config: str, students: list[dict], profiles: dict[str, dict], matcher) -> dict:
    """跑一档配置，产出明细 CSV，返回该档汇总。"""
    detail_rows, consistency_rows = [], []
    for s in students:
        sid = s["student_id"]
        profile = profiles[sid]["profile"]
        detail_rows.append(skill_match_one(s, profile, matcher, config))
        for row in profile_consistency_rows(s, profile):
            consistency_rows.append({"student_id": sid, "姓名": s.get("姓名", ""), **row})

    # 画像明细（画像抽取与档位无关，内容确定，每次覆盖写出）
    write_csv(
        OUT_DIR / "profile_consistency.csv",
        consistency_rows,
        ["student_id", "姓名", "字段", "真值", "预测", "一致"],
    )

    write_csv(
        OUT_DIR / f"skill_match_{config}.csv",
        detail_rows,
        list(detail_rows[0].keys()) if detail_rows else ["student_id"],
    )

    n = len(detail_rows)
    summary = {
        "config": config,
        "学生数": n,
        "技能Precision": round(sum(r["precision"] for r in detail_rows) / n, 4) if n else 0.0,
        "技能Recall": round(sum(r["recall"] for r in detail_rows) / n, 4) if n else 0.0,
        "技能F1": round(sum(r["f1"] for r in detail_rows) / n, 4) if n else 0.0,
        "画像字段一致率": 0.0,
        "画像均延迟s": 0.0,
        "长尾均延迟s": round(sum(r["归一耗时s"] for r in detail_rows) / n, 2) if n else 0.0,
        "单条LLM成本元": round(sum(r["LLM成本元"] for r in detail_rows) / n, 6) if n else 0.0,
        "单条嵌入成本元": round(sum(r["嵌入成本元"] for r in detail_rows) / n, 6) if n else 0.0,
    }
    if consistency_rows:
        summary["画像字段一致率"] = round(
            sum(1 for r in consistency_rows if r["一致"]) / len(consistency_rows), 4
        )
    profile_meta = [profiles[s["student_id"]]["llm_meta"] for s in students]
    if profile_meta:
        summary["画像均延迟s"] = round(
            sum((m or {}).get("latency_s", 0) for m in profile_meta) / len(profile_meta), 2
        )
    summary["技能达标(≥0.80)"] = "通过" if summary["技能F1"] >= SKILL_PASS else "未通过"
    summary["画像达标(>0.90)"] = "通过" if summary["画像字段一致率"] > PROFILE_PASS else "未通过"
    return summary


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="学生画像 / 技能匹配自动评估（两档消融）")
    parser.add_argument("--config", choices=["baseline", "rag", "both"], default="both")
    parser.add_argument("--limit", type=int, default=None, help="只评估前 N 份档案（试跑用）")
    args = parser.parse_args()

    configs = ["baseline", "rag"] if args.config == "both" else [args.config]
    students = load_students(args.limit)
    if not students:
        print(f"评估集为空：{EVAL_DIR}")
        return
    print(f"评估集 {len(students)} 份档案，配置档：{configs}\n", flush=True)

    profiles = extract_profiles(students)
    matcher = get_matcher()

    summaries = []
    for config in configs:
        print(f"\n===== {config} 档评估 =====", flush=True)
        summary = run_config(config, students, profiles, matcher)
        summaries.append(summary)
        print(
            f"技能 F1={summary['技能F1']}（P={summary['技能Precision']} R={summary['技能Recall']}）"
            f" → {summary['技能达标(≥0.80)']}"
        )
        print(
            f"画像字段一致率={summary['画像字段一致率']} → {summary['画像达标(>0.90)']}"
        )
        print(
            f"画像均延迟 {summary['画像均延迟s']}s；长尾均延迟 {summary['长尾均延迟s']}s；"
            f"单条 LLM 成本 {summary['单条LLM成本元']} 元，嵌入 {summary['单条嵌入成本元']} 元"
        )

    if summaries:
        write_csv(OUT_DIR / "ablation_summary.csv", summaries, list(summaries[0].keys()))
        print(f"\n明细与汇总 CSV 已写入 {OUT_DIR}")
        all_pass = all(
            s["技能达标(≥0.80)"] == "通过" and s["画像达标(>0.90)"] == "通过" for s in summaries
        )
        print("达标判定：" + ("全部通过" if all_pass else "存在未通过档，需迭代 Prompt / 词表"))


if __name__ == "__main__":
    main()
