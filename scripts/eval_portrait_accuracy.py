# -*- coding: utf-8 -*-
"""岗位画像抽样准确率评估（独立留出抽样，不包含已人工校准岗位）。

思路：
1. 按来源分层抽样：企业采样 20 条 + 公开人工样本 10 条（固定随机种子，可复现），
   仅从 is_calibrated=0 的岗位中抽取，避免用校准集自证。
2. 对每条岗位画像逐字段与 JD 原文核对：
   - 专业技能 / 证书要求：断言项中的关键技术词或中文词须能在 JD 原文找到；
   - 软能力（创新/学习/抗压/沟通/实习）：非“岗位未明确说明”的断言须有 JD 关键词支撑；
   - 画像依据：去掉标点空白后，与 JD 原文的最长公共子串须不少于 6 字（短句整体命中）。
   “岗位未明确说明”/空值视为不杜撰的弃权项，不计入断言分母，但单独统计。
3. 输出 outputs/portrait_accuracy_eval.csv（逐岗）与 outputs/portrait_accuracy_summary.csv（汇总），
   对照命题“岗位画像抽样评估关键信息准确率 >90%”。

运行：python scripts/eval_portrait_accuracy.py
"""

import csv
import json
import random
import re
import sqlite3
import sys
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_FILE = ROOT / "data" / "app.db"
EVAL_FILE = ROOT / "outputs" / "portrait_accuracy_eval.csv"
SUMMARY_FILE = ROOT / "outputs" / "portrait_accuracy_summary.csv"
SAMPLE_ENTERPRISE = 20
SAMPLE_PUBLIC = 10
RANDOM_SEED = 20261220
PASS_THRESHOLD = 0.90
SOFT_DIMS = ("创新能力", "学习能力", "抗压能力", "沟通能力", "实习能力")
GENERIC_WORDS = (
    "熟练掌握", "熟练使用", "熟悉", "掌握", "了解", "使用", "具备", "负责", "参与", "进行",
    "具有", "能够", "较强", "良好", "优先", "经验", "能力", "相关", "扎实", "独立", "拥有",
    "以及", "或者", "包括", "工作", "基础", "要求", "者优先",
)
PUNCT_RE = re.compile(r"[\s\u200b\u2060\ufeff，。；：:,.;、/\\()（）【】\[\]{}<>“”\"'‘’！!？?·\-—_]+")
ASCII_TOKEN_RE = re.compile(r"[a-z][a-z0-9+#._/\-]{1,}")


def norm(text: str) -> str:
    return PUNCT_RE.sub("", (text or "").lower())


def extract_tokens(text: str) -> list[str]:
    """提取用于核对的技术词/中文关键词（去除泛化动词与标点）。"""
    low = (text or "").lower()
    tokens = [t for t in ASCII_TOKEN_RE.findall(PUNCT_RE.sub(" ", low)) if len(t) >= 2]
    cleaned = low
    for w in GENERIC_WORDS:
        cleaned = cleaned.replace(w, " ")
    for part in PUNCT_RE.sub(" ", cleaned).split():
        if re.fullmatch(r"[a-z0-9+#._\-]+", part):
            continue
        # 中文词按 2-6 字滑窗保留可核对词段（避免整句过长导致永远无法命中）
        if len(part) >= 2:
            tokens.append(part)
            for size in (6, 4, 3, 2):
                if len(part) >= size:
                    tokens.append(part[:size])
                    tokens.append(part[-size:])
    seen, ordered = set(), []
    for t in tokens:
        if len(t) >= 2 and t not in seen:
            seen.add(t)
            ordered.append(t)
    return ordered


def assertion_supported(text: str, jd_norm: str) -> bool:
    """断言是否能从 JD 原文找到关键词支撑（至少一个非泛化技术词/中文词命中）。"""
    item_norm = norm(text)
    if not item_norm:
        return True
    if item_norm in jd_norm:
        return True
    return any(t in jd_norm for t in extract_tokens(text))


def evidence_supported(text: str, jd_norm: str) -> bool:
    """画像依据须能在 JD 原文找到连续原文片段（去标点空白后 LCS ≥ 6；短句允许整体包含）。"""
    ev = norm(text)
    if not ev:
        return True
    if len(ev) < 6:
        return ev in jd_norm
    if ev in jd_norm:
        return True
    match = SequenceMatcher(None, ev, jd_norm, autojunk=False).find_longest_match(0, len(ev), 0, len(jd_norm))
    return match.size >= 6


def is_abstain(value) -> bool:
    if value is None:
        return True
    if isinstance(value, list):
        text = " ".join(str(x) for x in value).strip()
    else:
        text = str(value).strip()
    return (not text) or ("未明确" in text) or text in ("无", "[]", "暂无")


def sample_jobs(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    rng = random.Random(RANDOM_SEED)
    result = []
    for source_type, size in (("enterprise_sample", SAMPLE_ENTERPRISE), ("public_manual", SAMPLE_PUBLIC)):
        rows = conn.execute(
            "SELECT j.职位编码, j.职位名称, j.公司全称, j.所属行业, j.职位描述, j.source_type, p.portrait_json "
            "FROM jobs j JOIN job_portraits p ON p.job_code = j.职位编码 "
            "WHERE j.source_type = ? AND p.is_calibrated = 0 ORDER BY j.id",
            (source_type,),
        ).fetchall()
        picked = rng.sample(rows, min(size, len(rows)))
        result.extend(picked)
    return result


def evaluate_job(row: sqlite3.Row) -> dict:
    portrait = json.loads(row["portrait_json"])
    jd_norm = norm(row["职位描述"] or "")
    problems: list[str] = []

    # 专业技能
    skills = [str(x) for x in (portrait.get("专业技能") or []) if not is_abstain(x)]
    skill_ok = 0
    for item in skills:
        if assertion_supported(item, jd_norm):
            skill_ok += 1
        else:
            problems.append(f"专业技能未找到JD依据：{item[:40]}")
    # 证书要求
    certs = [str(x) for x in (portrait.get("证书要求") or []) if not is_abstain(x)]
    cert_ok = sum(1 for item in certs if assertion_supported(item, jd_norm))
    for item in certs:
        if not assertion_supported(item, jd_norm):
            problems.append(f"证书要求未找到JD依据：{item[:40]}")
    # 软能力
    soft = []
    for dim in SOFT_DIMS:
        value = portrait.get(dim)
        if not is_abstain(value):
            soft.append((dim, str(value)))
    soft_ok = 0
    for dim, value in soft:
        if assertion_supported(value, jd_norm) or dim in jd_norm:
            soft_ok += 1
        else:
            problems.append(f"软能力未找到JD依据：{dim}={value[:40]}")
    # 画像依据
    basis = [str(x) for x in (portrait.get("画像依据") or []) if not is_abstain(x)]
    basis_ok = 0
    for item in basis:
        if evidence_supported(item, jd_norm):
            basis_ok += 1
        else:
            problems.append(f"画像依据非JD原文片段：{item[:40]}")

    total = len(skills) + len(certs) + len(soft) + len(basis)
    hit = skill_ok + cert_ok + soft_ok + basis_ok
    return {
        "职位编码": row["职位编码"],
        "来源类型": row["source_type"],
        "职位名称": row["职位名称"],
        "公司全称": row["公司全称"] or "",
        "JD字符数": len(row["职位描述"] or ""),
        "技能断言数": len(skills),
        "技能命中数": skill_ok,
        "证书断言数": len(certs),
        "证书命中数": cert_ok,
        "软能力断言数": len(soft),
        "软能力命中数": soft_ok,
        "依据断言数": len(basis),
        "依据命中数": basis_ok,
        "断言总数": total,
        "命中总数": hit,
        "岗位准确率": round(hit / total, 4) if total else 1.0,
        "问题说明": "；".join(problems[:5]),
    }


def main() -> None:
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    rows = sample_jobs(conn)
    conn.close()
    results = [evaluate_job(r) for r in rows]

    fields = [
        "职位编码", "来源类型", "职位名称", "公司全称", "JD字符数",
        "技能断言数", "技能命中数", "证书断言数", "证书命中数",
        "软能力断言数", "软能力命中数", "依据断言数", "依据命中数",
        "断言总数", "命中总数", "岗位准确率", "问题说明",
    ]
    EVAL_FILE.parent.mkdir(parents=True, exist_ok=True)
    with EVAL_FILE.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(results)

    total = sum(r["断言总数"] for r in results)
    hit = sum(r["命中总数"] for r in results)
    accuracy = round(hit / total, 4) if total else 0.0
    summary = {
        "抽样总数": len(results),
        "企业采样样本": sum(1 for r in results if r["来源类型"] == "enterprise_sample"),
        "公开人工样本": sum(1 for r in results if r["来源类型"] == "public_manual"),
        "抽样范围": "排除 is_calibrated=1 的留出样本（固定种子 20261220）",
        "评估方式": "规则核对（技能/证书/软能力关键词 + 画像依据原文片段对照 JD；AI辅助抽样评估）",
        "断言总数": total,
        "命中总数": hit,
        "准确率": accuracy,
        "达标阈值": PASS_THRESHOLD,
        "是否达标": "是" if accuracy >= PASS_THRESHOLD else "否",
    }
    with SUMMARY_FILE.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(summary.keys()))
        writer.writeheader()
        writer.writerow(summary)

    print(f"抽样 {len(results)} 条（企业 {summary['企业采样样本']} / 公开 {summary['公开人工样本']}）")
    print(f"断言 {total} 项，命中 {hit} 项，准确率 {accuracy:.2%}，阈值 {PASS_THRESHOLD:.0%}，达标：{summary['是否达标']}")
    print(f"明细：{EVAL_FILE.relative_to(ROOT)}")
    print(f"汇总：{SUMMARY_FILE.relative_to(ROOT)}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
