# -*- coding: utf-8 -*-
"""学习资源候选发现脚本测试（路线 A，全部使用 mock，不真实联网/不调用 LLM）。"""

import csv
import importlib.util
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "discover_learning_resources", ROOT / "scripts" / "discover_learning_resources.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _task(skill: str = "Redis") -> dict:
    return {
        "任务标题": f"学习并掌握 {skill}",
        "事项": "掌握缓存基础并完成练习",
        "验收项": ["完成练习"],
        "技能标签": [skill],
        "目标岗位": "后端开发",
        "资源起点": "",
    }


def _recent_ts(days: int = 30) -> int:
    return int(datetime.now().timestamp()) - days * 86400


def _bili_item(bvid: str, *, duration: str = "20:00", play: int = 200000) -> dict:
    return {
        "bvid": bvid,
        "title": "黑马<em class=\"keyword\">Redis</em>入门到实战",
        "author": "黑马程序员",
        "duration": duration,
        "play": play,
        "pubdate": _recent_ts(),
        "description": "Redis 缓存教程",
    }


def _gh_item(full_name: str = "example/redis-demo", **overrides) -> dict:
    item = {
        "full_name": full_name,
        "html_url": f"https://github.com/{full_name}",
        "description": "Redis tutorial and cache demo",
        "stargazers_count": 2000,
        "license": {"spdx_id": "MIT"},
        "pushed_at": "2026-12-01T00:00:00Z",
        "archived": False,
        "topics": ["redis"],
    }
    item.update(overrides)
    return item


def test_clean_keyword_and_duration_parsing():
    mod = _load_module()
    assert mod.clean_keyword(" Redis 缓存 入门 ") == "Redis 缓存 入门"
    assert mod.clean_keyword("https://evil.example/x") == ""
    assert mod.clean_keyword("看 <b>redis</b>") == ""
    assert mod.clean_keyword("x" * 41) == ""
    assert mod.parse_duration_seconds("12:34") == 754
    assert mod.parse_duration_seconds("1:02:03") == 3723
    assert mod.parse_duration_seconds("600") == 600
    assert mod.parse_duration_seconds(600) == 600


def test_generate_queries_falls_back_when_llm_fails(monkeypatch):
    mod = _load_module()

    def _boom(*args, **kwargs):
        raise RuntimeError("no llm key")

    monkeypatch.setattr(mod, "chat_json", _boom)
    queries = mod.generate_queries(_task())
    assert {q["平台"] for q in queries} == {"bilibili", "github"}
    assert all("http" not in q["关键词"] for q in queries)
    assert any(q["对应技能"] == "Redis" for q in queries)


def test_generate_queries_cleans_llm_output(monkeypatch):
    mod = _load_module()
    draft = mod.SearchQueryDraft(queries=[
        mod.SearchQuery(平台="B站", 关键词=" Redis 教程 ", 对应技能="Redis"),
    ])
    monkeypatch.setattr(mod, "chat_json", lambda *a, **k: (draft, {}))
    queries = mod.generate_queries(_task())
    assert queries == [{"平台": "bilibili", "关键词": "Redis 教程", "对应技能": "Redis"}]

    raw = [
        {"平台": "bilibili", "关键词": "Redis 教程", "对应技能": "Redis"},
        {"平台": "B站", "关键词": "redis 教程", "对应技能": "Redis"},
        {"平台": "github", "关键词": "https://evil.example", "对应技能": "Redis"},
        {"平台": "github", "关键词": "redis tutorial", "对应技能": "Redis"},
        {"平台": "未知平台", "关键词": "redis", "对应技能": "Redis"},
    ]
    cleaned = mod.clean_queries(raw, _task())
    assert len(cleaned) == 2
    assert [q["平台"] for q in cleaned] == ["bilibili", "github"]


def test_search_bilibili_uses_encoded_keyword_and_referer(monkeypatch):
    mod = _load_module()
    captured = {}

    def _fake(url, headers, timeout):
        captured["url"] = url
        captured["headers"] = headers
        return 200, {"code": 0, "data": {"result": [{"bvid": "BV1Test00001"}]}}

    monkeypatch.setattr(mod, "_http_json", _fake)
    items = mod.search_bilibili("Redis 教程")
    assert items == [{"bvid": "BV1Test00001"}]
    assert "keyword=Redis+%E6%95%99%E7%A8%8B" in captured["url"]
    assert captured["headers"]["Referer"] == "https://www.bilibili.com/"

    monkeypatch.setattr(
        mod, "_http_json", lambda *a, **k: (200, {"code": -412, "message": "请求被拦截"})
    )
    with pytest.raises(RuntimeError, match="-412"):
        mod.search_bilibili("Redis 教程")


def test_search_github_builds_params_and_uses_token(monkeypatch):
    mod = _load_module()
    captured = {}

    def _fake(url, headers, timeout):
        captured["url"] = url
        captured["headers"] = headers
        return 200, {"items": [{"full_name": "a/b"}]}

    monkeypatch.setattr(mod, "_http_json", _fake)
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    items = mod.search_github("redis tutorial", per_page=5)
    assert items == [{"full_name": "a/b"}]
    assert "q=redis+tutorial" in captured["url"]
    assert "sort=stars" in captured["url"]
    assert "per_page=5" in captured["url"]
    assert captured["headers"]["Authorization"] == "Bearer test-token"


def test_search_with_retry_retries_once_on_412(monkeypatch):
    mod = _load_module()
    calls = {"n": 0}

    def _fake(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise mod.urllib.error.HTTPError("https://api.bilibili.com", 412, "Precondition Failed", {}, None)
        return [{"bvid": "BV1Test00001"}]

    monkeypatch.setattr(mod, "search_bilibili", _fake)
    monkeypatch.setattr(mod.time, "sleep", lambda seconds: None)
    args = mod._build_parser().parse_args(["--interval", "0"])
    items = mod._search_with_retry("bilibili", "Redis", args, mod._Throttle(0))
    assert calls["n"] == 2
    assert items == [{"bvid": "BV1Test00001"}]


def test_normalize_candidates_and_precheck_thresholds():
    mod = _load_module()
    args = mod._build_parser().parse_args([])
    query = {"平台": "bilibili", "关键词": "Redis 教程", "对应技能": "Redis"}
    bili = mod.normalize_bilibili_item(_bili_item("BV1Test00001"), _task(), query)
    assert bili["候选名称"] == "黑马Redis入门到实战"
    assert bili["_duration"] == 1200
    assert mod.precheck_candidate(bili, args) == ""
    low = mod.normalize_bilibili_item(
        _bili_item("BV1Test00002", duration="05:00", play=500), _task(), query
    )
    assert "时长不足" in mod.precheck_candidate(low, args)

    gh_query = {"平台": "github", "关键词": "redis tutorial", "对应技能": "Redis"}
    gh = mod.normalize_github_item(_gh_item(), _task(), gh_query)
    assert gh["_stars"] == 2000
    assert mod.precheck_candidate(gh, args) == ""
    assert mod.precheck_candidate(
        mod.normalize_github_item(_gh_item(archived=True), _task(), gh_query), args
    ) == "仓库已归档"
    assert "未标注许可证" in mod.precheck_candidate(
        mod.normalize_github_item(_gh_item(license=None), _task(), gh_query), args
    )
    assert "Star 不足" in mod.precheck_candidate(
        mod.normalize_github_item(_gh_item(stargazers_count=10), _task(), gh_query), args
    )


def test_existing_registry_keys_dedup():
    mod = _load_module()
    keys = mod.existing_registry_keys()
    bili_item = next(
        item for item in mod.RESOURCE_REGISTRY if "bilibili.com/video/" in item["链接"]
    )
    bv = mod.link_check.BV_RE.search(bili_item["链接"]).group(1)
    assert f"bilibili:{bv.lower()}" in keys
    gh_item = next(
        item for item in mod.RESOURCE_REGISTRY if "github.com/" in item["链接"]
    )
    repo = mod.link_check.GH_RE.search(gh_item["链接"]).group(1).lower()
    assert f"github:{repo}" in keys


def test_load_tasks_from_skills_and_input_csv(tmp_path):
    mod = _load_module()
    tasks, skipped = mod.load_tasks("Redis,缓存、Docker", None, 2)
    assert [t["技能标签"] for t in tasks] == [["Redis"], ["缓存"]]
    assert skipped == 0

    csv_path = tmp_path / "tasks.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["任务标题", "事项", "验收项", "技能标签", "目标岗位"])
        writer.writerow(["学习 Redis", "掌握缓存", "完成练习；写出笔记", "Redis、缓存", "后端开发"])
        writer.writerow(["", "", "", "", ""])
        writer.writerow(["量子计算入门", "", "", "", "算法"])
    loaded, skipped_blank = mod.load_tasks("", csv_path, 10)
    assert skipped_blank == 1
    assert len(loaded) == 2
    assert loaded[0]["技能标签"] == ["Redis", "缓存"]
    assert loaded[0]["验收项"] == ["完成练习", "写出笔记"]
    assert loaded[0]["目标岗位"] == "后端开发"
    assert loaded[1]["任务标题"] == "量子计算入门"


def test_main_writes_candidates_and_stats(tmp_path, monkeypatch):
    mod = _load_module()
    monkeypatch.setattr(mod, "generate_queries", lambda task: [
        {"平台": "bilibili", "关键词": "Redis 教程", "对应技能": "Redis"},
        {"平台": "github", "关键词": "redis tutorial", "对应技能": "Redis"},
    ])
    monkeypatch.setattr(mod, "search_bilibili", lambda *a, **k: [
        _bili_item("BV1Fake00001"),
        _bili_item("BV1Fake00002", duration="05:00", play=500),
    ])
    monkeypatch.setattr(mod, "search_github", lambda *a, **k: [_gh_item()])
    monkeypatch.setattr(mod, "confirm_candidate", lambda *a, **k: ("可访问", "校验通过"))

    out_file = tmp_path / "候选.csv"
    stats_file = tmp_path / "统计.csv"
    registry_before = list(mod.RESOURCE_REGISTRY)
    rc = mod.main([
        "--skills", "Redis",
        "--interval", "0",
        "--limit", "1",
        "--top", "1",
        "--output", str(out_file),
        "--stats-output", str(stats_file),
    ])
    assert rc == 0
    with out_file.open("r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 3
    assert sum(1 for r in rows if r["校验状态"] == "通过") == 2
    invalid = [r for r in rows if r["校验状态"] == "未通过"]
    assert len(invalid) == 1 and "时长不足" in invalid[0]["未通过原因"]
    assert all(r["发现时间"] for r in rows)

    with stats_file.open("r", encoding="utf-8") as fh:
        stats = {r["指标"]: int(r["数量"]) for r in csv.DictReader(fh)}
    assert stats["有效记录"] == 2
    assert stats["无效记录"] == 1
    assert stats["空行数量"] == 0
    assert stats["输入空行数"] == 0
    assert len(mod.RESOURCE_REGISTRY) == len(registry_before)


def test_main_dry_run_only_writes_queries(tmp_path, monkeypatch):
    mod = _load_module()
    monkeypatch.setattr(mod, "generate_queries", lambda task: [
        {"平台": "bilibili", "关键词": "Redis 教程", "对应技能": "Redis"},
    ])

    def _should_not_call(*args, **kwargs):
        raise AssertionError("dry-run 不应调用搜索接口")

    monkeypatch.setattr(mod, "search_bilibili", _should_not_call)
    monkeypatch.setattr(mod, "search_github", _should_not_call)
    query_file = tmp_path / "搜索词.csv"
    out_file = tmp_path / "候选.csv"
    rc = mod.main([
        "--skills", "Redis",
        "--dry-run",
        "--query-output", str(query_file),
        "--output", str(out_file),
    ])
    assert rc == 0
    assert query_file.exists()
    assert not out_file.exists()
    with query_file.open("r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert rows == [{
        "任务标题": "学习并掌握 Redis",
        "对应技能": "Redis",
        "平台": "bilibili",
        "关键词": "Redis 教程",
    }]
