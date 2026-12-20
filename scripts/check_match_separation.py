# -*- coding: utf-8 -*-
"""多岗位对比分数区分度实测（扩展迭代一期B 前置验收）。

用 30 份评估学生（技能全在词表内，长尾归一零 LLM 调用）× 同行业岗位组
跑确定性匹配，实测同组岗位的总分极差与维度差，检验对比功能的分数区分度。

流程：
1. 读 data/evaluation/students/*.json 构造画像（简历正文 → profile 映射）
2. 临时插入 students 表（name=SEP_ 前缀），结束后删除（不留痕）
3. 岗位池：有画像的岗位按所属行业分组，取岗位数 ≥2 的行业前 N 组、每组前 K 岗
4. 逐 (学生, 岗位) run_match（默认权重，纯确定性）
5. 输出 outputs/match_separation.csv + 控制台组级达标判定
   （判据：同组总分极差 ≥5 且至少一维均值差 ≥8）

运行：python scripts/check_match_separation.py
"""

import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.core.db import get_conn  # noqa: E402
from server.app.services.matching import DIM_ORDER, run_match  # noqa: E402

STUDENTS_DIR = ROOT / "data" / "evaluation" / "students"
OUT_FILE = ROOT / "outputs" / "match_separation.csv"
TEMP_PREFIX = "SEP_"

MAX_GROUPS = 6       # 最多实测的行业组数
JOBS_PER_GROUP = 3   # 每组最多岗位数
SOFT_DIMS = ("抗压能力", "沟通能力", "学习能力", "创新能力", "实习能力")


def _stringify(items) -> list[str]:
    """评估学生 JSON 的条目可能是 dict（如实习{公司,岗位}），统一拍平为字符串。"""
    out = []
    for it in items or []:
        if isinstance(it, dict):
            out.append("；".join(str(v) for v in it.values() if v))
        else:
            out.append(str(it))
    return out


def build_profile(student: dict) -> dict:
    """评估学生 JSON → run_match 消费的画像 dict（不调 LLM 抽取）。"""
    resume = student.get("简历正文", {})
    truth = student.get("标注真值", {})
    return {
        "学历": student.get("基本信息", {}).get("学历", ""),
        "专业技能": _stringify(resume.get("专业技能")),
        "项目经历": _stringify(resume.get("项目经历")),
        "实习经历": _stringify(resume.get("实习经历")),
        "证书清单": _stringify(resume.get("证书")),
        "维度强度": {k: truth[k] for k in SOFT_DIMS if k in truth},
    }


def load_students() -> list[dict]:
    files = sorted(STUDENTS_DIR.glob("student_*.json"))
    if not files:
        raise SystemExit(f"评估学生不存在：{STUDENTS_DIR}（先运行 scripts/gen_evaluation_students.py）")
    out = []
    for f in files:
        s = json.loads(f.read_text(encoding="utf-8"))
        out.append({"sid": s["student_id"], "name": s.get("姓名", ""), "profile": build_profile(s)})
    return out


def pick_job_groups(conn) -> dict[str, list[dict]]:
    """有画像的岗位按行业分组，返回 {行业: [{编码, 名称}]}（组内按岗位数截断）。"""
    rows = conn.execute(
        "SELECT j.职位编码, j.职位名称, j.所属行业 FROM jobs j "
        "JOIN job_portraits p ON p.job_code = j.职位编码 "
        "WHERE p.portrait_json IS NOT NULL"
    ).fetchall()
    groups: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        industry = (r["所属行业"] or "").strip()
        if industry:
            groups[industry].append({"编码": r["职位编码"], "名称": r["职位名称"]})
    # 行业内去重同名岗位，按岗位数降序取前 MAX_GROUPS 组，每组截断
    ranked = sorted(
        ((ind, jobs) for ind, jobs in groups.items() if len(jobs) >= 2),
        key=lambda kv: -len(kv[1]),
    )
    out: dict[str, list[dict]] = {}
    for ind, jobs in ranked[:MAX_GROUPS]:
        seen_names, picked = set(), []
        for j in jobs:
            if j["名称"] in seen_names:
                continue
            seen_names.add(j["名称"])
            picked.append(j)
            if len(picked) >= JOBS_PER_GROUP:
                break
        out[ind] = picked
    return out


def main() -> None:
    students = load_students()
    conn = get_conn()
    try:
        groups = pick_job_groups(conn)
        if not groups:
            raise SystemExit("无可分组岗位（需 job_portraits 有数据）")

        # 临时插入评估学生（幂等：先清同名临时记录）
        conn.execute("DELETE FROM students WHERE name LIKE ?", (f"{TEMP_PREFIX}%",))
        sid_map: dict[str, int] = {}
        for s in students:
            cur = conn.execute(
                "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness) "
                "VALUES (?, 'evaluation-sep', ?, 0, 0)",
                (f"{TEMP_PREFIX}{s['sid']}", json.dumps(s["profile"], ensure_ascii=False)),
            )
            sid_map[s["sid"]] = int(cur.lastrowid)
        conn.commit()

        valid, failed = 0, 0
        # {行业: {编码: {"名称":, "总分": [...], "维度": {dim: [...]}}}}
        results: dict[str, dict] = defaultdict(lambda: defaultdict(
            lambda: {"名称": "", "总分": [], "维度": defaultdict(list)}
        ))
        total_pairs = sum(len(jobs) * len(students) for jobs in groups.values())
        done = 0
        print(f"实测 {len(students)} 学生 × {sum(len(v) for v in groups.values())} 岗位（{len(groups)} 行业组）= {total_pairs} 次匹配")
        for ind, jobs in groups.items():
            for job in jobs:
                results[ind][job["编码"]]["名称"] = job["名称"]
                for s in students:
                    try:
                        m = run_match(sid_map[s["sid"]], job["编码"], None)
                    except Exception as exc:
                        failed += 1
                        print(f"  [失败] {s['sid']} × {job['名称']}：{type(exc).__name__}: {exc}")
                        continue
                    valid += 1
                    results[ind][job["编码"]]["总分"].append(m["总分"])
                    for d in m["dimensions"]:
                        results[ind][job["编码"]]["维度"][d["维度"]].append(d["得分"])
                done += len(students)
                print(f"  进度 {done}/{total_pairs}：{ind} · {job['名称']}")
    finally:
        conn.execute("DELETE FROM students WHERE name LIKE ?", (f"{TEMP_PREFIX}%",))
        conn.commit()
        conn.close()

    # —— 汇总与达标判定 ——
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    rows_out = []
    print("\n===== 组级区分度（判据：总分极差 ≥5 且至少一维均值差 ≥8） =====")
    all_pass = True
    for ind, jobs in results.items():
        job_stats = []
        for code, stat in jobs.items():
            if not stat["总分"]:
                continue
            dim_means = {d: round(sum(v) / len(v), 1) for d, v in stat["维度"].items() if v}
            job_stats.append({
                "行业": ind, "职位编码": code, "职位名称": stat["名称"],
                "总分均值": round(sum(stat["总分"]) / len(stat["总分"]), 1),
                "总分极差": round(max(stat["总分"]) - min(stat["总分"]), 1),
                **{f"{d}均值": v for d, v in dim_means.items()},
            })
        if len(job_stats) < 2:
            continue
        totals = [j["总分均值"] for j in job_stats]
        group_range = round(max(totals) - min(totals), 1)
        dim_ranges = {
            d: round(max(j.get(f"{d}均值", 0) for j in job_stats)
                     - min(j.get(f"{d}均值", 0) for j in job_stats), 1)
            for d in DIM_ORDER
        }
        best_dim = max(dim_ranges, key=dim_ranges.get)
        passed = group_range >= 5 and dim_ranges[best_dim] >= 8
        all_pass = all_pass and passed
        verdict = "达标" if passed else "不达标"
        print(f"[{verdict}] {ind}：岗位数 {len(job_stats)}，组内总分均值极差 {group_range}，"
              f"最大维度差 {best_dim} {dim_ranges[best_dim]}")
        for j in job_stats:
            rows_out.append({**j, "组内总分极差": group_range,
                             "最大维度差": f"{best_dim} {dim_ranges[best_dim]}", "判定": verdict})

    with open(OUT_FILE, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows_out[0].keys()))
        writer.writeheader()
        writer.writerows(rows_out)

    print(f"\n有效匹配 {valid} 次、失败 {failed} 次；明细 CSV：{OUT_FILE}")
    print(f"总体判定：{'存在达标行业组' if any(r['判定'] == '达标' for r in rows_out) else '全部不达标'}")
    if not all_pass:
        print("提示：不达标组建议从演示岗位组合中剔除，优先选 JD 技能词表命中集差异大的岗位组合。")


if __name__ == "__main__":
    main()
