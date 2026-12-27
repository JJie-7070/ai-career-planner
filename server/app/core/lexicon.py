# -*- coding: utf-8 -*-
r"""技能词典匹配器（SubTask 5.1）。

数据源 outputs/skill_lexicon.csv（Task 2 产出：技能名、别名管道分隔）。
- scan(text)：在文本中做确定性扫描，返回命中的词表技能名（去重保序）——岗位侧与学生侧共用，
  保证匹配口径一致
- match_name(raw)：把学生画像抽取出的技能名（如"Java"/"JS"）归一到词表技能名

编译规则：含反斜杠的别名视为现成正则片段（如 c\+\+）；拉丁别名（含大写技能名）加词边界；
其余别名字面匹配。
"""

import csv
import re
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
LEXICON_FILE = ROOT / "outputs" / "skill_lexicon.csv"

LATIN_RE = re.compile(r"[A-Za-z0-9+#./\- ]+")
# 大小写混排的 ReAct（Agent 推理模式）不等于前端 React 框架，避免误识别为缺失技能
_AMBIGUOUS_CASE_SKIPS = {("React", "ReAct")}


def compile_alias(alias: str) -> re.Pattern:
    alias = alias.strip()
    if not alias:
        return re.compile(r"(?!x)x")  # 永不匹配
    if "\\" in alias:
        return re.compile(alias, re.I)
    if LATIN_RE.fullmatch(alias):
        # 右侧允许版本号（Vue3/Python3/MySQL8），但不允许紧跟字母或 +#，避免 Java 误匹配 JavaScript；
        # 单字母/双字母技能（R/Go）仍要求数字边界，避免 R 误匹配 ARM R52+
        right = r"(?![a-z+#])" if len(alias.strip()) >= 3 else r"(?![a-z0-9+#])"
        return re.compile(rf"(?<![a-z0-9+#]){re.escape(alias)}{right}", re.I)
    return re.compile(re.escape(alias), re.I)


class LexiconMatcher:
    """技能词典：scan（文本扫描）与 match_name（名称归一）。"""

    def __init__(self, lexicon_file: Path | None = None) -> None:
        file = lexicon_file or LEXICON_FILE
        self.patterns: dict[str, list[re.Pattern]] = {}
        with file.open(encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                name = row["技能名"].strip()
                aliases = [row["技能名"]] + (row.get("别名", "") or "").split("|")
                self.patterns[name] = [compile_alias(a) for a in aliases if a.strip()]
        self._flat = [(name, p) for name, pats in self.patterns.items() for p in pats]

    def scan(self, text: str) -> list[str]:
        """确定性扫描文本，返回命中的词表技能名（去重保序）。

        重叠命中取最长：同一文本位置同时命中父子技能（如"Spring Boot"命中
        Spring 与 Spring Boot）时只保留更具体的那个。
        """
        if not text:
            return []
        hits: list[tuple[int, int, str]] = []
        for name, pattern in self._flat:
            for m in pattern.finditer(text):
                if (name, m.group(0)) in _AMBIGUOUS_CASE_SKIPS:
                    continue
                hits.append((m.start(), m.end(), name))
        # 起点 升序、区间更长优先，贪心占用不重叠区间
        hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
        occupied: list[tuple[int, int]] = []
        seen: set[str] = set()
        result: list[str] = []
        for start, end, name in hits:
            if any(not (end <= s or start >= e) for s, e in occupied):
                continue
            if name not in seen:
                seen.add(name)
                result.append(name)
                occupied.append((start, end))
        return result

    def match_name(self, raw: str) -> str | None:
        """把技能名称归一到词表技能名；未命中返回 None。"""
        raw = raw.strip()
        if not raw:
            return None
        if raw in self.patterns:
            return raw
        for name, pattern in self._flat:
            for m in pattern.finditer(raw):
                if (name, m.group(0)) in _AMBIGUOUS_CASE_SKIPS:
                    continue
                return name
        return None


@lru_cache(maxsize=1)
def get_matcher() -> LexiconMatcher:
    return LexiconMatcher()
