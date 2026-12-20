# -*- coding: utf-8 -*-
"""skill_lexicon.csv 增量维护脚本。

背景：词表由 clean_jd_data.py 全量重建（连同建库），重跑成本高且会重建数据库；
种子词典新增条目后用本脚本增量补齐 CSV 行（统计口径与全量构建一致：遍历
data/app.db jobs 职位描述，按 seed 别名统计出现岗位数与总出现次数）。

行为：
- 对 seed 中存在、CSV 中缺失的技能名：追加一行（序号续排）；
- 对 CSV 中已存在的行：不改动（避免覆盖历史统计口径）；
- seed 中 aliases 为空的条目跳过（与全量构建一致）。

运行：python scripts/extend_skill_lexicon.py
"""

import sqlite3
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from clean_jd_data import LEXICON_FILE, SKILL_LEXICON_SEED, skill_match_pattern  # noqa: E402

DB_FILE = ROOT / "data" / "app.db"


def main() -> None:
    conn = sqlite3.connect(DB_FILE)
    try:
        descriptions = [r[0] for r in conn.execute("SELECT 职位描述 FROM jobs")]
    finally:
        conn.close()

    existing = pd.read_csv(LEXICON_FILE, encoding="utf-8-sig")
    known_names = set(existing["技能名"].astype(str).str.strip())

    new_rows = []
    for skill, aliases in SKILL_LEXICON_SEED.items():
        if skill in known_names or not aliases:
            continue
        patterns = [skill_match_pattern(a) for a in aliases]
        job_count = 0
        total_count = 0
        for desc in descriptions:
            if not desc:
                continue
            hits = sum(len(p.findall(desc)) for p in patterns)
            if hits:
                job_count += 1
                total_count += hits
        new_rows.append({
            "序号": len(existing) + len(new_rows) + 1,
            "技能名": skill,
            "别名": "|".join(aliases),
            "出现岗位数": job_count,
            "总出现次数": total_count,
        })
        print(f"新增：{skill}（别名 {'|'.join(aliases)}）→ 出现岗位 {job_count}，总次数 {total_count}")

    if new_rows:
        pd.concat([existing, pd.DataFrame(new_rows)], ignore_index=True).to_csv(
            LEXICON_FILE, index=False, encoding="utf-8-sig"
        )
        print(f"共追加 {len(new_rows)} 行 → {LEXICON_FILE}")
    else:
        print("词表已是最新，无新增。")


if __name__ == "__main__":
    main()
