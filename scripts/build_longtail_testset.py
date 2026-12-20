# -*- coding: utf-8 -*-
"""T5 长尾归一测试集重建（M10，替代 T0 时代 30 条全负例的退化测试集）。

构成（正负例均衡，各 30 条）：
- 正例：skill_lexicon 别名对（别名 ≠ 规范名，如 JS→JavaScript）采样 + 精选项
  （LinuxC→Linux、SpringMVC→Spring 等"应归一"变体）；期望 = 规范名；
- 负例：精选非技能/非词表项（SKU、POS、K-15K…）+ 从 JD 挖掘的词典外英文词
  补充；构建时自动剔除恰好命中词表的项，保证是"真负例"。期望 = 无等价项。

输出：data/evaluation/longtail_testset.jsonl（{term, expected, type}）
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.core.lexicon import get_matcher  # noqa: E402
from server.app.core.db import DB_FILE  # noqa: E402
from server.app.rag.longtail import _lexicon_candidates  # noqa: E402

OUT_FILE = ROOT / "data" / "evaluation" / "longtail_testset.jsonl"

N_POS = 30
N_NEG = 30

# 精选正例（全部人工核验：真长尾 + 期望在词表内 + 有候选；含 2 条已知难例）
# 其中 10 条经前轮教师评估判对；SpringMVC/SpringData 为 LLM 拒判的真实难例，保留作压力项
CURATED_POS = [
    ("LinuxC", "Linux"), ("Vue2", "Vue"), ("reactjs", "React"), ("vue3", "Vue"),
    ("mybatisplus", "MyBatis"), ("node", "Node.js"), ("Java17", "Java"),
    ("MySQL数据库", "MySQL"), ("springboot", "Spring Boot"), ("spring-cloud", "Spring Cloud"),
    ("SpringMVC", "Spring"), ("SpringData", "Spring"),
]
# 精选负例：评审确认的非技能/非词表项（构建时校验是否误命中词表）
CURATED_NEG = ["SKU", "POS", "K-15K", "office", "OKR", "KPI", "A/B测试助手", "白班", "五险"]

TERM_RE = re.compile(r"[A-Za-z][A-Za-z0-9+#.\-]{1,30}")


def main() -> None:
    matcher = get_matcher()
    lexicon_names = set(matcher.patterns.keys())

    def is_true_longtail(term: str) -> bool:
        """生产前置条件：词典归一与扫描都未命中，才算到达长尾层的术语。"""
        return matcher.match_name(term) is None and not matcher.scan(term)

    # 正例：全精选项 + 三重校验（真长尾 + 期望在词表内 + 候选非空）。
    # 挖掘式正例已弃用：自动标签无法保证语义正确（Boot→Spring Boot、query→jQuery 类错误）。
    positives: list[dict] = []
    pos_seen: set[str] = set()
    for term, expected in CURATED_POS:
        low = term.lower()
        if low in pos_seen or not is_true_longtail(term):
            print(f"  [弃用正例] {term}: 词典可归一，非真长尾")
            continue
        if expected not in lexicon_names:
            print(f"  [弃用正例] {term}: 期望 {expected} 不在词表")
            continue
        cands = _lexicon_candidates(term, matcher)
        if not cands:
            print(f"  [弃用正例] {term}: 过滤后无候选")
            continue
        pos_seen.add(low)
        positives.append({"term": term, "expected": expected, "type": "positive", "source": "curated"})

    # 负例：精选项构建时校验（不命中词典归一、无子串候选）才保留，全程去重
    import sqlite3

    negatives: list[dict] = []
    neg_seen: set[str] = set()
    for term in CURATED_NEG:
        low = term.lower()
        if low in neg_seen or matcher.match_name(term) or matcher.scan(term):
            continue
        cands = _lexicon_candidates(term, matcher)
        if cands:
            continue  # 新候选过滤下仍有候选，判词任务"题面不清"，弃用
        neg_seen.add(low)
        negatives.append({"term": term, "expected": "", "type": "negative", "source": "curated"})

    conn = sqlite3.connect(DB_FILE)
    try:
        rows = conn.execute(
            "SELECT 职位描述 FROM jobs WHERE 职位描述 != '' ORDER BY RANDOM() LIMIT 300"
        ).fetchall()
    finally:
        conn.close()

    for (desc,) in rows:
        if len(negatives) >= N_NEG:
            break
        for tok in TERM_RE.findall(desc or ""):
            low = tok.lower()
            if low in neg_seen or len(negatives) >= N_NEG:
                break
            if matcher.match_name(tok) or matcher.scan(tok):
                continue
            cands = _lexicon_candidates(tok, matcher)
            if cands:
                continue  # 过滤后仍有候选 → 可能是未收录的真实技能变体，不当负例
            neg_seen.add(low)
            negatives.append({"term": tok, "expected": "", "type": "negative", "source": "mined"})

    data = positives + negatives
    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with OUT_FILE.open("w", encoding="utf-8") as f:
        for item in data:
            f.write(json.dumps(item, ensure_ascii=False) + "\n")
    mined_pos = sum(1 for d in positives if d["source"] == "mined")
    print(f"测试集 {len(data)} 条（正例 {len(positives)} 全精选项 / 负例 {len(negatives)}）→ {OUT_FILE}")
    print("正例样例:", [f'{d["term"]}→{d["expected"]}' for d in positives[:10]])
    print("负例样例:", [d["term"] for d in negatives[:8]])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
