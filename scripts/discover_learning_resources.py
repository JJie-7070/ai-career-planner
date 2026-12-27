# -*- coding: utf-8 -*-
"""成长计划学习资源候选发现（路线 A：离线补库，不修改运行时资源清单）。

流程：
1. 输入任务（--skills 直接指定技能，或 --input 读取 CSV 任务/未命中留痕）；
2. LLM 只生成搜索关键词（不输出 URL；失败时回退确定性关键词）；
3. 调用 B 站 / GitHub 官方搜索接口获取真实候选；
4. 复用 check_learning_resources.py 的校验逻辑确认链接可达与元数据；
5. 按相关性、质量门槛、去重与评分筛选，输出候选 CSV 供人工确认后手工写入
   server/app/services/learning_resources.py 的 RESOURCE_REGISTRY。

运行：
  python scripts/discover_learning_resources.py --skills "Redis,缓存"
  python scripts/discover_learning_resources.py --dry-run --skills "Redis"
  python scripts/discover_learning_resources.py --input outputs/学习资源未命中任务.csv

输出：
  outputs/学习资源候选.csv、outputs/学习资源候选统计.csv
  --dry-run 时输出 outputs/学习资源搜索词.csv
"""

import argparse
import csv
import html
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
for _path in (ROOT, SCRIPTS_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import check_learning_resources as link_check  # noqa: E402
from server.app.core.config import load_dotenv  # noqa: E402
from server.app.core.llm import chat_json  # noqa: E402
from server.app.services.learning_resources import RESOURCE_REGISTRY, _hit  # noqa: E402

OUT_FILE = ROOT / "outputs" / "学习资源候选.csv"
STATS_FILE = ROOT / "outputs" / "学习资源候选统计.csv"
QUERY_FILE = ROOT / "outputs" / "学习资源搜索词.csv"

CANDIDATE_FIELDS = [
    "发现时间", "任务标题", "对应技能", "平台", "搜索关键词",
    "候选名称", "链接", "类型建议", "关键指标", "相关性",
    "校验状态", "未通过原因", "评分", "建议说明", "校验备注",
]
QUERY_FIELDS = ["任务标题", "对应技能", "平台", "关键词"]
STATS_FIELDS = ["指标", "数量"]

PLATFORM_ALIASES = {
    "bilibili": "bilibili",
    "bili": "bilibili",
    "b站": "bilibili",
    "哔哩哔哩": "bilibili",
    "github": "github",
    "gh": "github",
}
GENERIC_QUERY_WORDS = {
    "教程", "入门", "实战", "项目", "学习", "课程", "进阶", "零基础",
    "tutorial", "tutorials", "course", "learn", "learning", "guide",
    "project", "projects", "example", "examples", "beginner", "beginners",
}
URL_LIKE_RE = re.compile(r"https?://|www\.|<|>|javascript:", re.IGNORECASE)
HTML_TAG_RE = re.compile(r"<[^>]+>")
SKILL_SPLIT_RE = re.compile(r"[、,，;；|\n]+")
QUERY_TOKEN_SPLIT_RE = re.compile(r"[\s,，、;；/|]+")


class SearchQuery(BaseModel):
    """LLM 生成的单条搜索词（只含关键词，不含 URL）。"""

    平台: str = Field(description="bilibili 或 github")
    关键词: str = Field(min_length=1, max_length=60, description="搜索关键词")
    对应技能: str = Field(default="", max_length=40, description="对应技能标签原文")

    @field_validator("平台")
    @classmethod
    def _normalize_platform(cls, value: str) -> str:
        normalized = _normalize_platform(value)
        if not normalized:
            raise ValueError("平台只能是 bilibili 或 github")
        return normalized


class SearchQueryDraft(BaseModel):
    """LLM 搜索词草稿。"""

    queries: list[SearchQuery] = Field(default_factory=list)


def _normalize_platform(value) -> str:
    raw = str(value or "").strip().lower()
    return PLATFORM_ALIASES.get(raw, "")


def clean_keyword(text) -> str:
    """清洗 LLM 关键词：去引号、拒绝 URL/尖括号与过长文本。"""
    raw = str(text or "").strip()
    if URL_LIKE_RE.search(raw):
        return ""
    raw = HTML_TAG_RE.sub("", raw).strip("\"'“”‘’`").strip()
    raw = re.sub(r"\s+", " ", raw)
    if not raw or len(raw) > 40:
        return ""
    return raw


def clean_queries(raw_queries: list, task: dict) -> list[dict]:
    """清洗 LLM 返回的搜索词：平台合法、去重、每平台最多 3 条、总计最多 6 条。"""
    result: list[dict] = []
    seen: set[tuple[str, str]] = set()
    per_platform = {"bilibili": 0, "github": 0}
    default_skill = ""
    for skill in task.get("技能标签") or []:
        if str(skill or "").strip():
            default_skill = str(skill).strip()
            break
    for raw in raw_queries or []:
        if not isinstance(raw, dict):
            continue
        platform = _normalize_platform(raw.get("平台"))
        keyword = clean_keyword(raw.get("关键词"))
        if not platform or not keyword:
            continue
        dedup_key = (platform, keyword.casefold())
        if dedup_key in seen or per_platform[platform] >= 3:
            continue
        seen.add(dedup_key)
        per_platform[platform] += 1
        skill = clean_keyword(raw.get("对应技能")) or default_skill
        result.append({
            "平台": platform,
            "关键词": keyword,
            "对应技能": skill[:40],
        })
        if len(result) >= 6:
            break
    return result


def fallback_queries(task: dict) -> list[dict]:
    """LLM 不可用时的确定性搜索词：技能（或标题）分别查 B 站与 GitHub。"""
    terms = [str(s).strip() for s in (task.get("技能标签") or []) if str(s).strip()]
    if not terms:
        title = str(task.get("任务标题") or "").strip()
        if title:
            terms = [title]
    result: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for term in terms[:2]:
        term = clean_keyword(term)[:30]
        if not term:
            continue
        for platform, keyword in (
            ("bilibili", f"{term} 教程"[:40]),
            ("github", term),
        ):
            keyword = clean_keyword(keyword)
            if not keyword or (platform, keyword.casefold()) in seen:
                continue
            seen.add((platform, keyword.casefold()))
            result.append({"平台": platform, "关键词": keyword, "对应技能": term})
    return result[:6]


def build_query_prompt(task: dict) -> tuple[str, str]:
    """构造 LLM 搜索词提示词（只允许输出关键词，不输出 URL）。"""
    system = "你是学习资源检索助手。你只输出搜索关键词，不输出任何 URL 或 Markdown。只输出 JSON。"
    skills = "、".join(str(s) for s in (task.get("技能标签") or []) if str(s).strip()) or "未指定"
    acceptance = "；".join(str(i) for i in (task.get("验收项") or []) if str(i).strip()) or "未指定"
    prompt = (
        "请为下面的成长计划任务生成学习资源搜索关键词。\n"
        f"### 目标岗位\n{task.get('目标岗位') or '未指定'}\n"
        f"### 任务标题\n{task.get('任务标题') or ''}\n"
        f"### 任务说明\n{task.get('事项') or ''}\n"
        f"### 验收项\n{acceptance}\n"
        f"### 技能标签\n{skills}\n"
        f"### 资源起点\n{task.get('资源起点') or '未指定'}\n"
        "### 输出要求\n"
        '- 只输出 JSON：{"queries":[{"平台":"bilibili","关键词":"...","对应技能":"..."}]}\n'
        "- 平台只能是 bilibili 或 github；每个平台 2-3 条，总共不超过 6 条；\n"
        "- bilibili 关键词使用中文视频搜索习惯，如“Redis 缓存 入门 实战”；\n"
        "- github 关键词使用仓库搜索习惯，可用英文或常见中文关键词，如“redis tutorial”；\n"
        "- 禁止输出任何 URL、域名、尖括号或 Markdown；\n"
        "- 避免“编程”“学习”等过宽词，关键词要能体现具体技能与学习目标；\n"
        "- 对应技能填写技能标签中的原文，没有对应技能时填空字符串。"
    )
    return system, prompt


def generate_queries(task: dict, use_llm: bool = True) -> list[dict]:
    """生成搜索词：LLM 优先，失败或输出无效时回退确定性关键词。"""
    raw_queries: list = []
    if use_llm:
        try:
            system, prompt = build_query_prompt(task)
            draft, _ = chat_json(
                prompt,
                SearchQueryDraft,
                system=system,
                temperature=0.2,
                thinking=False,
                cache=True,
            )
            raw_queries = [q.model_dump() for q in draft.queries]
        except Exception as exc:  # noqa: BLE001 LLM 不可用时不能阻塞发现脚本
            print(
                f"[LLM] 生成搜索词失败，回退确定性关键词：{type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
    cleaned = clean_queries(raw_queries, task)
    if cleaned:
        return cleaned
    return fallback_queries(task)


class _Throttle:
    """外部接口调用节流，避免触发搜索接口限流/风控。"""

    def __init__(self, interval: float):
        self.interval = max(0.0, float(interval))
        self._last = 0.0

    def wait(self) -> None:
        if self.interval <= 0:
            return
        gap = self.interval - (time.monotonic() - self._last)
        if gap > 0:
            time.sleep(gap)
        self._last = time.monotonic()


def _http_json(url: str, headers: dict, timeout: float) -> tuple[int, dict]:
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8", "replace")
        return resp.status, json.loads(body)


def search_bilibili(keyword: str, timeout: float = 10.0) -> list[dict]:
    """调用 B 站视频搜索接口，返回 data.result 列表。"""
    params = {"search_type": "video", "keyword": keyword, "page": 1}
    url = "https://api.bilibili.com/x/web-interface/search/type?" + urllib.parse.urlencode(params)
    _, payload = _http_json(
        url,
        {"User-Agent": link_check.UA, "Referer": "https://www.bilibili.com/"},
        timeout,
    )
    if payload.get("code") != 0:
        raise RuntimeError(f"B站搜索返回 code={payload.get('code')} {payload.get('message', '')}")
    return (payload.get("data") or {}).get("result") or []


def search_github(keyword: str, per_page: int = 10, timeout: float = 10.0) -> list[dict]:
    """调用 GitHub 仓库搜索接口，返回 items 列表。"""
    params = {
        "q": keyword,
        "sort": "stars",
        "order": "desc",
        "per_page": max(1, min(int(per_page), 100)),
    }
    url = "https://api.github.com/search/repositories?" + urllib.parse.urlencode(params)
    headers = {
        "User-Agent": link_check.UA,
        "Accept": "application/vnd.github+json",
    }
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    _, payload = _http_json(url, headers, timeout)
    return payload.get("items") or []


def _strip_html(text) -> str:
    return html.unescape(HTML_TAG_RE.sub("", str(text or ""))).strip()


def _safe_int(value) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def parse_duration_seconds(value) -> int:
    """解析 B 站时长：支持秒数、mm:ss、hh:mm:ss。"""
    if isinstance(value, (int, float)):
        return max(0, int(value))
    raw = str(value or "").strip()
    if not raw:
        return 0
    if raw.isdigit():
        return int(raw)
    parts = raw.split(":")
    if not parts or not all(p.isdigit() for p in parts):
        return 0
    total = 0
    for part in parts:
        total = total * 60 + int(part)
    return total


def _fmt_timestamp(ts: int) -> str:
    if not ts:
        return "未知"
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
    except (OverflowError, OSError, ValueError):
        return "未知"


def _age_days_from_ts(ts: int) -> int:
    if not ts:
        return 10**6
    try:
        return max(0, (datetime.now() - datetime.fromtimestamp(ts)).days)
    except (OverflowError, OSError, ValueError):
        return 10**6


def _fmt_duration_text(seconds: int) -> str:
    if seconds >= 3600:
        return f"{seconds / 3600:.1f} 小时"
    return f"{seconds / 60:.1f} 分钟"


def _idle_days(iso_time: str) -> int:
    raw = str(iso_time or "").strip()
    if not raw:
        return 10**6
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        now = datetime.now(dt.tzinfo) if dt.tzinfo else datetime.now()
        return max(0, (now - dt).days)
    except ValueError:
        return 10**6


def normalize_bilibili_item(item: dict, task: dict, query: dict) -> dict | None:
    bvid = str(item.get("bvid") or "").strip()
    if not bvid:
        return None
    title = _strip_html(item.get("title"))
    duration = parse_duration_seconds(item.get("duration"))
    play = _safe_int(item.get("play"))
    pubdate = _safe_int(item.get("pubdate"))
    author = str(item.get("author") or "").strip()
    return {
        "平台": "bilibili",
        "任务标题": task.get("任务标题", ""),
        "对应技能": query.get("对应技能", ""),
        "搜索关键词": query.get("关键词", ""),
        "候选名称": title or bvid,
        "链接": f"https://www.bilibili.com/video/{bvid}",
        "类型建议": "视频课程",
        "关键指标": (
            f"时长 {duration} 秒｜播放 {play}｜UP 主 {author or '未知'}｜"
            f"发布 {_fmt_timestamp(pubdate)}"
        ),
        "建议说明": (
            f"B站视频，UP 主 {author or '未知'}，时长约 {_fmt_duration_text(duration)}；"
            "人工复核后填写正式说明"
        ),
        "_key": f"bilibili:{bvid.lower()}",
        "_description": " ".join([title, str(item.get("description") or ""), author]),
        "_duration": duration,
        "_play": play,
        "_pubdate": pubdate,
    }


def normalize_github_item(item: dict, task: dict, query: dict) -> dict | None:
    full_name = str(item.get("full_name") or "").strip()
    if not full_name:
        return None
    license_info = item.get("license") if isinstance(item.get("license"), dict) else {}
    lic = str((license_info or {}).get("spdx_id") or "").strip() or "未标注"
    topics = [str(t) for t in (item.get("topics") or []) if str(t).strip()]
    stars = _safe_int(item.get("stargazers_count"))
    pushed_at = str(item.get("pushed_at") or "")
    description = str(item.get("description") or "").strip()
    return {
        "平台": "github",
        "任务标题": task.get("任务标题", ""),
        "对应技能": query.get("对应技能", ""),
        "搜索关键词": query.get("关键词", ""),
        "候选名称": full_name,
        "链接": f"https://github.com/{full_name}",
        "类型建议": "开源项目",
        "关键指标": f"Star {stars}｜许可证 {lic}｜最近更新 {pushed_at[:10] or '未知'}",
        "建议说明": f"GitHub 仓库 {full_name}，Star {stars}，许可证 {lic}；人工复核后填写正式说明",
        "_key": f"github:{full_name.lower()}",
        "_description": " ".join([full_name, description, " ".join(topics)]),
        "_stars": stars,
        "_license": lic,
        "_pushed_at": pushed_at,
        "_archived": bool(item.get("archived")),
    }


def existing_registry_keys() -> set[str]:
    """已有人工资源清单中的 BV 号与 GitHub 仓库键，用于候选去重。"""
    keys: set[str] = set()
    for item in RESOURCE_REGISTRY:
        url = str(item.get("链接") or "")
        bv_match = link_check.BV_RE.search(url)
        if bv_match:
            keys.add(f"bilibili:{bv_match.group(1).lower()}")
        gh_match = link_check.GH_RE.search(url)
        if gh_match:
            keys.add(f"github:{gh_match.group(1).lower().removesuffix('.git')}")
    return keys


def _query_tokens(keyword: str) -> list[str]:
    tokens = []
    for token in QUERY_TOKEN_SPLIT_RE.split(str(keyword or "").lower()):
        token = token.strip()
        if len(token) >= 2 and token not in GENERIC_QUERY_WORDS:
            tokens.append(token)
    return tokens


def relevance_terms(task: dict, query: dict) -> list[str]:
    """相关性校验词：技能标签优先，另补充搜索词中的非泛化词。"""
    terms: list[str] = []
    seen: set[str] = set()
    raw_terms = list(task.get("技能标签") or []) + [query.get("对应技能") or ""]
    raw_terms += _query_tokens(query.get("关键词") or "")
    for term in raw_terms:
        text = str(term or "").strip()
        key = text.casefold()
        if text and key not in seen:
            seen.add(key)
            terms.append(text)
    return terms


def match_terms(candidate: dict, task: dict, query: dict) -> tuple[list[str], list[str]]:
    """返回 (命中的相关性词, 全部相关性词)。"""
    terms = relevance_terms(task, query)
    text = str(candidate.get("_description") or "").lower()
    hits = [term for term in terms if _hit(text, term)]
    return hits, terms


def precheck_candidate(candidate: dict, args) -> str:
    """质量门槛预检；返回空串表示通过，否则返回未通过原因。"""
    if candidate["平台"] == "bilibili":
        duration = candidate["_duration"]
        play = candidate["_play"]
        if duration < args.min_bili_duration:
            return f"时长不足（{duration} 秒 < {args.min_bili_duration} 秒）"
        if play < args.min_bili_play:
            return f"播放量不足（{play} < {args.min_bili_play}）"
        return ""
    if candidate["_archived"]:
        return "仓库已归档"
    if candidate["_stars"] < args.min_gh_stars:
        return f"Star 不足（{candidate['_stars']} < {args.min_gh_stars}）"
    if candidate["_license"] in {"", "未标注", "NOASSERTION"}:
        return "未标注许可证"
    idle = _idle_days(candidate["_pushed_at"])
    if idle > args.max_gh_idle_days:
        return f"最近更新距今 {idle} 天，超过 {args.max_gh_idle_days} 天"
    return ""


def score_candidate(candidate: dict, hit_count: int, total_terms: int, args) -> float:
    """评分 = 相关性 40 + 质量 30 + 新鲜度 30（确定性、可解释）。"""
    relevance = 40.0 * (hit_count / max(1, total_terms))
    if candidate["平台"] == "bilibili":
        quality = min(candidate["_play"] / 100000.0, 1.0) * 30.0
        freshness = 30.0 if _age_days_from_ts(candidate["_pubdate"]) <= 1095 else 0.0
    else:
        quality = min(math.log10(candidate["_stars"] + 1) / 4.0, 1.0) * 30.0
        freshness = 30.0 if _idle_days(candidate["_pushed_at"]) <= args.max_gh_idle_days else 0.0
    return round(relevance + quality + freshness, 1)


def confirm_candidate(candidate: dict, timeout: float) -> tuple[str, str]:
    """复用巡检脚本校验候选链接，返回 (状态, 备注)。"""
    if candidate["平台"] == "bilibili":
        state, _, note = link_check._check_bilibili(candidate["链接"], timeout)
    else:
        state, _, note = link_check._check_github(candidate["链接"], timeout)
    return state, note


def _candidate_row(candidate: dict, now: str) -> dict:
    row = {field: candidate.get(field, "") for field in CANDIDATE_FIELDS}
    row["发现时间"] = now
    return row


def _search_with_retry(platform: str, keyword: str, args, throttle: "_Throttle") -> list[dict]:
    """调用搜索接口；遇到 403/412/429 限流风控时退避重试一次。"""
    last_exc: Exception | None = None
    for attempt in range(2):
        throttle.wait()
        try:
            if platform == "bilibili":
                return search_bilibili(keyword, args.timeout)
            return search_github(keyword, per_page=args.search_limit, timeout=args.timeout)
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code in (403, 412, 429) and attempt == 0:
                wait_seconds = max(6.0, args.interval * 2)
                print(
                    f"[搜索限流] {platform} · {keyword} 返回 {exc.code}，"
                    f"{wait_seconds:.0f} 秒后重试",
                    file=sys.stderr,
                )
                time.sleep(wait_seconds)
                continue
            raise
    if last_exc:
        raise last_exc
    return []


def _mark_invalid(row: dict, reason: str) -> dict:
    row["校验状态"] = "未通过"
    row["未通过原因"] = reason
    return row


def load_tasks(skills_text: str, input_path: Path | None, limit: int) -> tuple[list[dict], int]:
    """加载任务输入；返回 (任务列表, 跳过空行数)。"""
    tasks: list[dict] = []
    skipped_blank = 0
    for skill in SKILL_SPLIT_RE.split(str(skills_text or "")):
        skill = skill.strip()
        if not skill:
            continue
        tasks.append({
            "任务标题": f"学习并掌握 {skill}",
            "事项": "",
            "验收项": [],
            "技能标签": [skill],
            "目标岗位": "",
            "资源起点": "",
        })
    if input_path is not None:
        with Path(input_path).open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for raw in reader:
                if not any(str(v or "").strip() for v in raw.values()):
                    skipped_blank += 1
                    continue
                title = _pick_field(raw, ("任务标题", "标题", "task_title"))
                skills = _split_values(_pick_field(raw, ("技能标签", "技能", "skill_tags", "skills")))
                if not title and not skills:
                    skipped_blank += 1
                    continue
                tasks.append({
                    "任务标题": title or (skills[0] if skills else ""),
                    "事项": _pick_field(raw, ("事项", "任务说明", "description")),
                    "验收项": _split_values(_pick_field(raw, ("验收项", "验收标准", "acceptance"))),
                    "技能标签": skills,
                    "目标岗位": _pick_field(raw, ("目标岗位", "岗位", "职位名称", "job")),
                    "资源起点": _pick_field(raw, ("资源起点", "resource_hint")),
                })
    if limit and limit > 0:
        tasks = tasks[:limit]
    return tasks, skipped_blank


def _pick_field(row: dict, names: tuple[str, ...]) -> str:
    for name in names:
        value = row.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _split_values(text: str) -> list[str]:
    return [part.strip() for part in SKILL_SPLIT_RE.split(str(text or "")) if part.strip()]


def write_csv(path: Path, rows: list[dict], fields: list[str]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_stats(path: Path, stats: list[tuple[str, int]]) -> None:
    rows = [{"指标": name, "数量": count} for name, count in stats]
    write_csv(path, rows, STATS_FIELDS)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="发现成长计划学习资源候选（离线补库，不自动修改资源清单）")
    parser.add_argument("--skills", default="", help="直接指定技能，多个用逗号/顿号分隔，如 'Redis,缓存'")
    parser.add_argument("--input", type=Path, default=None, help="任务/未命中留痕 CSV 路径")
    parser.add_argument("--output", type=Path, default=OUT_FILE, help="候选 CSV 输出路径")
    parser.add_argument("--stats-output", type=Path, default=STATS_FILE, help="统计 CSV 输出路径")
    parser.add_argument("--query-output", type=Path, default=QUERY_FILE, help="--dry-run 搜索词 CSV 输出路径")
    parser.add_argument("--dry-run", action="store_true", help="只生成搜索词，不调用搜索接口")
    parser.add_argument("--limit", type=int, default=10, help="最多处理任务数，0 表示不限制（默认 10）")
    parser.add_argument("--top", type=int, default=3, help="每个搜索词保留的通过候选数（默认 3）")
    parser.add_argument("--search-limit", type=int, default=10, help="每个搜索词最多校验的搜索返回条数（默认 10）")
    parser.add_argument("--min-bili-duration", type=int, default=600, help="B 站视频最短时长秒数（默认 600）")
    parser.add_argument("--min-bili-play", type=int, default=10000, help="B 站视频最低播放量（默认 10000）")
    parser.add_argument("--min-gh-stars", type=int, default=500, help="GitHub 仓库最低 Star（默认 500）")
    parser.add_argument("--max-gh-idle-days", type=int, default=540, help="GitHub 仓库最近更新最大间隔天数（默认 540）")
    parser.add_argument("--timeout", type=float, default=10.0, help="单次网络请求超时秒数（默认 10）")
    parser.add_argument("--interval", type=float, default=2.0, help="外部接口调用间隔秒数（默认 2，0 表示不等待）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    load_dotenv()
    tasks, skipped_blank = load_tasks(args.skills, args.input, args.limit)
    if not tasks:
        print("没有可处理的技能或任务：请提供 --skills 或 --input。", file=sys.stderr)
        return 2

    if args.dry_run:
        query_rows: list[dict] = []
        for task in tasks:
            for query in generate_queries(task):
                query_rows.append({
                    "任务标题": task.get("任务标题", ""),
                    "对应技能": query.get("对应技能", ""),
                    "平台": query.get("平台", ""),
                    "关键词": query.get("关键词", ""),
                })
        write_csv(args.query_output, query_rows, QUERY_FIELDS)
        print(f"dry-run：生成 {len(query_rows)} 条搜索词，未调用搜索接口；结果已写入 {args.query_output}")
        return 0

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    existing_keys = existing_registry_keys()
    selected_keys: set[str] = set()
    validation_cache: dict[str, tuple[str, str]] = {}
    throttle = _Throttle(args.interval)
    kept_rows: list[dict] = []
    invalid_rows: list[dict] = []
    query_count = 0
    search_candidates = 0
    search_errors = 0
    duplicate_skipped = 0
    dropped = 0

    for task in tasks:
        queries = generate_queries(task)
        query_count += len(queries)
        for query in queries:
            platform = query["平台"]
            keyword = query["关键词"]
            try:
                items = _search_with_retry(platform, keyword, args, throttle)
            except Exception as exc:  # noqa: BLE001 单个关键词失败不影响整批
                search_errors += 1
                print(
                    f"[搜索失败] {platform} · {keyword}：{type(exc).__name__}: {exc}",
                    file=sys.stderr,
                )
                continue

            local_seen: set[str] = set()
            valid_rows: list[dict] = []
            for item in list(items)[: max(1, args.search_limit)]:
                if not isinstance(item, dict):
                    continue
                if platform == "bilibili":
                    candidate = normalize_bilibili_item(item, task, query)
                else:
                    candidate = normalize_github_item(item, task, query)
                if candidate is None:
                    continue
                search_candidates += 1
                if candidate["_key"] in local_seen:
                    continue
                local_seen.add(candidate["_key"])
                row = _candidate_row(candidate, now)

                if candidate["_key"] in existing_keys:
                    invalid_rows.append(_mark_invalid(row, "已存在于资源清单"))
                    continue

                hits, terms = match_terms(candidate, task, query)
                row["相关性"] = "命中：" + "、".join(hits) if hits else "未命中"
                if not hits:
                    need = "、".join(terms) or "任务技能"
                    invalid_rows.append(_mark_invalid(row, f"相关性未命中（需命中：{need}）"))
                    continue

                precheck_reason = precheck_candidate(candidate, args)
                if precheck_reason:
                    invalid_rows.append(_mark_invalid(row, precheck_reason))
                    continue

                if candidate["_key"] in validation_cache:
                    state, note = validation_cache[candidate["_key"]]
                else:
                    try:
                        throttle.wait()
                        state, note = confirm_candidate(candidate, args.timeout)
                    except Exception as exc:  # noqa: BLE001 校验失败按未通过处理
                        state, note = "检查失败", f"{type(exc).__name__}: {str(exc)[:100]}"
                    validation_cache[candidate["_key"]] = (state, note)

                if state != "可访问":
                    invalid_rows.append(_mark_invalid(row, f"校验未通过（{state}）：{note or '无备注'}"))
                    continue

                row["校验状态"] = "通过"
                row["评分"] = score_candidate(candidate, len(hits), len(terms), args)
                row["校验备注"] = note
                row["_key"] = candidate["_key"]
                valid_rows.append(row)

            valid_rows.sort(key=lambda r: (-float(r.get("评分") or 0), r.get("候选名称") or ""))
            kept_for_query = 0
            for row in valid_rows:
                key = row.get("_key", "")
                if key in selected_keys:
                    duplicate_skipped += 1
                    continue
                if kept_for_query >= max(1, args.top):
                    dropped += 1
                    continue
                selected_keys.add(key)
                kept_rows.append(row)
                kept_for_query += 1

    rows = kept_rows + invalid_rows
    write_csv(args.output, rows, CANDIDATE_FIELDS)
    stats = [
        ("输入任务数", len(tasks)),
        ("输入空行数", skipped_blank),
        ("生成搜索词数", query_count),
        ("搜索返回候选数", search_candidates),
        ("有效记录", len(kept_rows)),
        ("无效记录", len(invalid_rows)),
        ("空行数量", 0),
        ("本次重复跳过", duplicate_skipped),
        ("超出Top丢弃", dropped),
        ("搜索失败次数", search_errors),
    ]
    write_stats(args.stats_output, stats)
    print(
        f"完成：输入任务 {len(tasks)}，搜索词 {query_count}，候选 {search_candidates}，"
        f"有效 {len(kept_rows)}，无效 {len(invalid_rows)}，空行 0；"
        f"候选 CSV：{args.output}；统计 CSV：{args.stats_output}"
    )
    print("提示：脚本不会自动修改 RESOURCE_REGISTRY，请人工复核候选后再手工合入并重跑巡检。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
