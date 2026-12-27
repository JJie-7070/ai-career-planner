# -*- coding: utf-8 -*-
"""成长计划学习资源链接巡检（人工维护清单的可访问性校验）。

校验 server/app/services/learning_resources.py 中全部链接：
- B 站视频：调用官方 view 接口核对 BV 号与标题/UP 主；
- GitHub 仓库：调用 GitHub API 记录 Star、许可证、最近更新与是否归档；
- 其他链接：HTTP 请求检查状态码（HEAD 失败自动回退 GET）。

输出 outputs/学习资源链接检查.csv，便于定期复核与替换失效资源。
运行：python scripts/check_learning_resources.py
"""

import argparse
import csv
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.services.learning_resources import RESOURCE_REGISTRY  # noqa: E402

OUT_FILE = ROOT / "outputs" / "学习资源链接检查.csv"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"
BV_RE = re.compile(r"bilibili\.com/video/(BV[0-9A-Za-z]+)")
GH_RE = re.compile(r"github\.com/([^/]+/[^/#?]+)")


def _request(url: str, timeout: float, method: str = "GET") -> tuple[int, bytes]:
    req = urllib.request.Request(
        url,
        method=method,
        headers={"User-Agent": UA, "Accept": "*/*", "Referer": "https://www.bilibili.com/"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read()


def _check_bilibili(url: str, timeout: float) -> tuple[str, str, str]:
    bv = BV_RE.search(url).group(1)
    api = f"https://api.bilibili.com/x/web-interface/view?bvid={bv}"
    status, body = _request(api, timeout)
    data = json.loads(body.decode("utf-8"))
    if status == 200 and data.get("code") == 0:
        d = data.get("data") or {}
        owner = (d.get("owner") or {}).get("name", "")
        hours = round(float(d.get("duration") or 0) / 3600, 1)
        return "可访问", str(status), f"标题：{d.get('title', '')}｜UP 主：{owner}｜时长约 {hours} 小时"
    return "不可访问", str(status), f"接口返回 code={data.get('code')} {data.get('message', '')}"


def _check_github(url: str, timeout: float) -> tuple[str, str, str]:
    repo = GH_RE.search(url).group(1).removesuffix(".git")
    api = f"https://api.github.com/repos/{repo}"
    headers = {"User-Agent": UA, "Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(api, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status, body = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code not in (403, 429):
            raise
        # 未配置令牌时 GitHub API 限流（60 次/小时）：回退 raw README 校验仓库仍存在
        try:
            raw = f"https://raw.githubusercontent.com/{repo}/HEAD/README.md"
            raw_status, _ = _request(raw, timeout)
            if raw_status < 400:
                return "可访问", str(raw_status), "GitHub API 限流，已改用 raw README 校验（Star/许可证未刷新）"
        except Exception:  # noqa: BLE001
            pass
        return "待复核", str(exc.code), "GitHub API 限流且 raw 校验失败，请稍后复核"
    data = json.loads(body.decode("utf-8"))
    lic = (data.get("license") or {}).get("spdx_id") or "未标注"
    note = (
        f"Star {data.get('stargazers_count', 0)}｜许可证 {lic}｜"
        f"最近更新 {(data.get('pushed_at') or '')[:10]}"
    )
    if data.get("archived"):
        return "已归档", str(status), note + "｜仓库已归档"
    return "可访问", str(status), note


def _check_generic(url: str, timeout: float) -> tuple[str, str, str]:
    try:
        status, _ = _request(url, timeout, method="HEAD")
    except urllib.error.HTTPError as exc:
        if exc.code not in (403, 405, 501):
            return "不可访问", str(exc.code), str(exc.reason)[:120]
        status = 0
    except Exception:
        status = 0
    if status and status < 400:
        return "可访问", str(status), ""
    status, _ = _request(url, timeout, method="GET")
    if status < 400:
        return "可访问", str(status), "HEAD 受限，已改用 GET 校验"
    return "不可访问", str(status), ""


def check_one(item: dict, timeout: float) -> dict:
    url = item["链接"]
    started = time.perf_counter()
    try:
        if "bilibili.com/video/" in url:
            state, code, note = _check_bilibili(url, timeout)
        elif "github.com/" in url:
            state, code, note = _check_github(url, timeout)
        else:
            state, code, note = _check_generic(url, timeout)
    except Exception as exc:  # noqa: BLE001 单条失败不影响整表巡检
        state, code, note = "检查失败", "-", f"{type(exc).__name__}: {str(exc)[:100]}"
    elapsed = int((time.perf_counter() - started) * 1000)
    return {
        "名称": item["名称"],
        "类型": item["类型"],
        "链接": url,
        "状态": state,
        "状态码": code,
        "耗时ms": elapsed,
        "检查时间": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "备注": note,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="巡检成长计划学习资源链接可访问性")
    parser.add_argument("--timeout", type=float, default=10.0, help="单条请求超时秒数（默认 10）")
    parser.add_argument("--workers", type=int, default=8, help="并发线程数（默认 8）")
    parser.add_argument("--output", type=Path, default=OUT_FILE, help="CSV 输出路径")
    args = parser.parse_args()

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        rows = list(pool.map(lambda it: check_one(it, args.timeout), RESOURCE_REGISTRY))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    fields = ["名称", "类型", "链接", "状态", "状态码", "耗时ms", "检查时间", "备注"]
    with args.output.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    ok = sum(1 for r in rows if r["状态"] == "可访问")
    bad = [r for r in rows if r["状态"] != "可访问"]
    print(f"共检查 {len(rows)} 条：可访问 {ok}，异常 {len(bad)}；结果已写入 {args.output}")
    for r in bad:
        print(f"[{r['状态']}] {r['名称']} -> {r['链接']}（{r['备注']}）")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
