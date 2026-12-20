# -*- coding: utf-8 -*-
"""群体洞察需求侧预计算（扩展迭代二期）。

120 项词表正则 × 9041 条 JD 的技能频次扫描（重活）只算一次，结果落
job_skill_stats 缓存表；行业聚合由 insights 服务 SQL GROUP BY 现算。
JD 数据更新后需手动重跑本脚本刷新缓存。

产出：
- data/app.db 的 job_skill_stats 表
- outputs/job_skill_stats.csv（有效/无效/空行计数 + 全库技能频次汇总）

运行：python scripts/build_job_stats.py
"""

import csv
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.core.db import ensure_job_skill_stats_table, get_conn  # noqa: E402
from server.app.core.lexicon import get_matcher  # noqa: E402

OUT_FILE = ROOT / "outputs" / "job_skill_stats.csv"


def parse_salary(text: str) -> dict:
    """薪资范围解析（统一折算为 K/月口径）：
    - "15-25K" / "15-25千" → 原值
    - "1.5-2.5万"（万/月）→ ×10
    - "10-20万/年" → 万×10/12 折算月
    - "600-800元/天" → ×22 工作日 → /1000
    - "200-300元/时" → ×8h×22 天 → /1000
    - "8000-10000元/月" → /1000
    无法解析返回 {min:0, max:0}（行业均值过滤 0 值）。
    """
    import re

    if not text:
        return {"min": 0.0, "max": 0.0}
    t = str(text)
    nums = re.findall(r"(\d+(?:\.\d+)?)", t)
    low, high = (float(nums[0]), float(nums[1])) if len(nums) >= 2 else (
        (float(nums[0]), float(nums[0])) if nums else (0.0, 0.0)
    )
    if "万/年" in t or ("万" in t and "年" in t):
        low, high = low * 10 / 12, high * 10 / 12
    elif "万" in t:
        low, high = low * 10, high * 10
    elif "天" in t:
        low, high = low * 22 / 1000, high * 22 / 1000
    elif "时" in t:
        low, high = low * 8 * 22 / 1000, high * 8 * 22 / 1000
    elif "元" in t:
        low, high = low / 1000, high / 1000
    return {"min": round(low, 1), "max": round(high, 1)}


def main() -> None:
    matcher = get_matcher()
    conn = get_conn()
    try:
        ensure_job_skill_stats_table(conn)
        columns = {r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
        source_filter = (
            " AND COALESCE(source_type, 'enterprise_sample') = 'enterprise_sample'"
            if "source_type" in columns else ""
        )
        rows = conn.execute(
            "SELECT 职位编码, 职位名称, 所属行业, 薪资范围, 职位描述 FROM jobs "
            "WHERE 职位编码 IS NOT NULL AND 职位编码 != ''" + source_filter
        ).fetchall()
        # 需求侧统计只保留企业采样口径，避免公开渠道人工小样本改变市场需求分布
        conn.execute("DELETE FROM job_skill_stats")

        valid, empty_desc = 0, 0
        global_freq: Counter = Counter()
        for r in rows:
            desc = r["职位描述"] or ""
            if not desc.strip():
                empty_desc += 1
            hits = matcher.scan(desc)
            freq = dict(Counter(hits))
            global_freq.update(hits)
            salary = parse_salary(r["薪资范围"])
            conn.execute(
                "INSERT OR REPLACE INTO job_skill_stats "
                "(job_code, 职位名称, 所属行业, jd_count, skill_freq_json, salary_json) "
                "VALUES (?, ?, ?, 1, ?, ?)",
                (
                    r["职位编码"], r["职位名称"], r["所属行业"] or "",
                    json.dumps(freq, ensure_ascii=False),
                    json.dumps(salary, ensure_ascii=False),
                ),
            )
            valid += 1
        conn.commit()

        # —— 汇总 CSV（数据检查约定：区分有效/无效/空行） ——
        total_rows = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE 1=1" + source_filter
        ).fetchone()[0]
        with open(OUT_FILE, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["技能", "JD 出现次数", "岗位覆盖率"])
            for skill, cnt in global_freq.most_common():
                writer.writerow([skill, cnt, f"{cnt / valid:.2%}"])
            writer.writerow([])
            writer.writerow(["统计", "数值", "说明"])
            writer.writerow(["总行数", total_rows, "jobs 表全量"])
            writer.writerow(["有效预计算", valid, "含职位编码的岗位"])
            writer.writerow(["空 JD 描述", empty_desc, "技能频次为 0"])
            writer.writerow(["无效行", total_rows - valid, "缺职位编码"])
        print(f"预计算完成：{valid} 岗位入库（空 JD {empty_desc}），全库词表命中 "
              f"{sum(global_freq.values())} 次；CSV：{OUT_FILE}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
