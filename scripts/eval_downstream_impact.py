# -*- coding: utf-8 -*-
"""下游影响实验（M10 后续）：岗位画像来源（教师 vs 学生）对匹配评分的实际影响。

动机：此前所有评估都停在画像层（与教师的一致性），从未测过画像差异传播到
下游匹配评分的实际影响。技能层的"学生与教师不一致"不等于"下游可用性低"。

实验设计（纯确定性计算，无 LLM 调用）：
1. 学生：students 表 3 个真实学生 + 30 份评估档案（标注真值 → profile_json
   规则转换，不落库）——两臂共用同一学生画像，学生侧不影响对比；
2. 岗位：影子批量（shadow_portraits_batch.csv）的 50 个 job_code——
   教师臂 = 库内 job_portraits（JobPortrait），学生臂 = 影子画像
   （PortraitV2 → JobPortrait 兼容映射：五维=dim_rules 三档文本、
   证书=选择证书、技能=选择技能）；
3. 评分：复用 matching.py 的 score_* 函数（与线上 run_match 同一实现）。
   已知消费面：岗位画像只被 职业素养(0.2)/发展潜力(0.2) 消费（五维文本的
   "未明确"判断 + 证书数量加成）；职业技能维度直接扫 JD 原文，不受画像影响。
4. 对比：总分差分布、匹配等级翻转率（75/55 阈值）、唯二受影响维度的分差、
   "未明确"判断差异率。

输出：outputs/evaluation/downstream_impact_detail.csv / downstream_impact_summary.csv
运行：python scripts/eval_downstream_impact.py
"""

import csv
import json
import sqlite3
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.core.lexicon import get_matcher  # noqa: E402
from server.app.services.matching import (  # noqa: E402
    DIM_ORDER,
    DEFAULT_WEIGHTS,
    extract_student_skills,
    score_basic_requirements,
    score_potential,
    score_soft_skills,
    score_vocational_skills,
)

DB_FILE = ROOT / "data" / "app.db"
SHADOW_FILE = ROOT / "outputs" / "evaluation" / "shadow_portraits_batch.csv"
STUDENTS_DIR = ROOT / "data" / "evaluation" / "students"
OUT_DIR = ROOT / "outputs" / "evaluation"
PORTRAIT_DIMS = ["创新能力", "学习能力", "抗压能力", "沟通能力", "实习能力"]


def load_students() -> list[dict]:
    """students 表真实学生 + 评估档案规则转换（无 LLM）。"""
    students = []
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    for r in conn.execute("SELECT id, name, profile_json FROM students"):
        students.append({"sid": f"db:{r['id']}", "姓名": r["name"],
                         "profile": json.loads(r["profile_json"])})
    conn.close()

    for f in sorted(STUDENTS_DIR.glob("student_*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        gt = d["标注真值"]
        resume = d.get("简历正文", {})
        projects = []
        for p in resume.get("项目经历", []) or []:
            if isinstance(p, dict):
                projects.append(f"{p.get('项目名称', '')}：{p.get('角色', '')}，{p.get('职责', p.get('内容', ''))}")
            else:
                projects.append(str(p))
        internships = []
        for p in resume.get("实习经历", []) or []:
            internships.append(p if isinstance(p, str) else json.dumps(p, ensure_ascii=False))
        profile = {
            "姓名": d["姓名"],
            "学历": gt["学历"],
            "专业": gt["专业方向"],
            # 两臂共用同一学生画像，技能条目文本格式保真度不影响对比
            "专业技能": [f"{s}：熟练掌握" for s in gt["技能集合"]],
            "证书清单": gt["证书清单"],
            "项目经历": projects,
            "实习经历": internships,
            "维度强度": gt["维度强度"],
            "维度依据": gt["维度依据"],
        }
        students.append({"sid": d["student_id"], "姓名": d["姓名"], "profile": profile})
    return students


def shadow_to_jobportrait(v2: dict) -> dict:
    """PortraitV2 → JobPortrait 兼容映射（只含匹配引擎消费的字段）。"""
    return {
        "岗位名称": v2.get("岗位名称", ""),
        "专业技能": v2.get("专业技能", []),
        "证书要求": v2.get("证书要求", []),
        **{dim: (v2.get(dim) or "").strip() for dim in PORTRAIT_DIMS},
    }


def main() -> None:
    students = load_students()
    shadow = list(csv.DictReader(SHADOW_FILE.open(encoding="utf-8-sig")))
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    matcher = get_matcher()
    print(f"学生 {len(students)}（真实 3 + 评估 {len(students)-3}）× 岗位 {len(shadow)} = "
          f"{len(students)*len(shadow)} 对匹配，两条臂")

    pairs = []
    jd_texts = {}
    for s in shadow:
        job_code = s["job_code"]
        teacher_row = conn.execute(
            "SELECT portrait_json FROM job_portraits WHERE job_code = ?", (job_code,)).fetchone()
        job_row = conn.execute(
            "SELECT 职位名称, 职位描述 FROM jobs WHERE 职位编码 = ?", (job_code,)).fetchone()
        if not teacher_row or not job_row:
            continue
        teacher = json.loads(teacher_row["portrait_json"])
        student_portrait = shadow_to_jobportrait(json.loads(s["portrait_v2_json"]))
        pairs.append((job_code, teacher, student_portrait, job_row))
        jd_texts[job_code] = job_row["职位描述"] or ""
    conn.close()
    print(f"有效岗位对 {len(pairs)}（缺教师画像的跳过）")

    detail_rows = []
    grade_flip = 0
    total_n = 0
    unclear_diff_count = 0
    unclear_total = 0
    for st in students:
        profile = st["profile"]
        matched, unmatched = extract_student_skills(profile, matcher)
        # 实验 FSM：unmatched 不做长尾归一（两臂同处理，保持纯确定性；
        # 评估档案技能均在词表内，真实学生 unmatched 影响两臂等同）
        for job_code, teacher, student_portrait, job_row in pairs:
            jd_text = jd_texts[job_code]

            basic = score_basic_requirements(jd_text, profile)
            voc = score_vocational_skills(jd_text, matched, [], matcher)
            arm_scores = {}
            arm_unclear = {}
            for arm, portrait in (("teacher", teacher), ("student", student_portrait)):
                soft = score_soft_skills(portrait, profile, ["抗压能力", "沟通能力", "学习能力"], "职业素养")
                pot = score_potential(portrait, profile)
                dims = {"基础要求": basic["score"], "职业技能": voc["score"],
                        "职业素养": soft["score"], "发展潜力": pot["score"]}
                total = round(sum(DEFAULT_WEIGHTS[d] * dims[d] for d in DIM_ORDER), 1)
                grade = "较高" if total >= 75 else ("中等" if total >= 55 else "较低")
                arm_scores[arm] = (total, grade, dims)
                arm_unclear[arm] = {dim: ("未明确" in (portrait.get(dim) or "")) for dim in PORTRAIT_DIMS}
            t_total, t_grade, t_dims = arm_scores["teacher"]
            s_total, s_grade, s_dims = arm_scores["student"]
            if t_grade != s_grade:
                grade_flip += 1
            total_n += 1
            unclear_diff = sum(1 for dim in PORTRAIT_DIMS if arm_unclear["teacher"][dim] != arm_unclear["student"][dim])
            unclear_diff_count += unclear_diff
            unclear_total += len(PORTRAIT_DIMS)
            detail_rows.append({
                "student_id": st["sid"], "姓名": st["姓名"], "job_code": job_code,
                "岗位名称": (job_row["职位名称"] or "")[:30],
                "教师总分": t_total, "学生总分": s_total,
                "总分差": round(s_total - t_total, 1),
                "教师等级": t_grade, "学生等级": s_grade, "等级翻转": 1 if t_grade != s_grade else 0,
                "职业素养分差": round(s_dims["职业素养"] - t_dims["职业素养"], 1),
                "发展潜力分差": round(s_dims["发展潜力"] - t_dims["发展潜力"], 1),
                "未明确判断差异数": unclear_diff,
            })

    diffs = [r["总分差"] for r in detail_rows]
    abs_diffs = [abs(x) for x in diffs]
    summary = {
        "学生数": len(students),
        "岗位数": len(pairs),
        "匹配对数": total_n,
        "总分差均值": round(statistics.mean(diffs), 2),
        "总分差绝对值均值": round(statistics.mean(abs_diffs), 2),
        "总分差最大绝对值": round(max(abs_diffs), 2),
        "总分差为零占比": round(sum(1 for x in diffs if x == 0) / total_n, 4),
        "匹配等级翻转率": round(grade_flip / total_n, 4),
        "五维未明确判断差异率": round(unclear_diff_count / unclear_total, 4),
    }
    detail_file = OUT_DIR / "downstream_impact_detail.csv"
    with detail_file.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(detail_rows[0].keys()))
        w.writeheader()
        w.writerows(detail_rows)
    summary_file = OUT_DIR / "downstream_impact_summary.csv"
    with summary_file.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["指标", "数值"])
        for k, v in summary.items():
            w.writerow([k, v])
    print(f"明细 → {detail_file}")
    print(f"汇总 → {summary_file}")
    for k, v in summary.items():
        print(f"  {k}: {v}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
