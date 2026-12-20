"""公开渠道人工整理 JD 小样本导入脚本（方案 B）。

合规边界：
- 仅导入人工从公开官网/官方招聘页整理的少量 JD，记录来源 URL 与采集日期；
- 不采集 HR 姓名、手机、邮箱、微信、QQ 等个人联系方式，入库前做确定性脱敏；
- 与原始企业采样数据隔离：source_type 固定为 public_manual，职位编码使用 PUB- 前缀；
- 文件放在 data/raw/manual_public_jd/ 下（_ 开头的模板/说明文件不导入）。

运行：
  python scripts/import_public_jd.py
  python scripts/import_public_jd.py --file data/raw/manual_public_jd/xxx.csv
"""

import argparse
import csv
import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.core.db import get_conn  # noqa: E402

RAW_DIR = ROOT / "data" / "raw" / "manual_public_jd"
STATS_FILE = ROOT / "outputs" / "public_jd_import_stats.csv"

REQUIRED_FIELDS = ("职位名称", "公司全称", "职位描述", "来源网址", "采集日期")
FIELD_ORDER = (
    "职位名称", "公司全称", "所属行业", "工作地址", "薪资范围",
    "职位描述", "来源网址", "采集日期", "备注",
)

HTML_TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
CONTACT_PATTERNS = (
    re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    re.compile(r"(?:微信号?|WeChat|wechat|加微|VX|vx)[:：]?\s*[A-Za-z0-9_-]{4,}"),
    re.compile(r"(?:QQ|qq)[:：]?\s*\d{5,12}"),
    re.compile(r"(?:联系电话|电话|手机|Tel|tel)[:：]?\s*[\d\-（）() ]{7,}"),
)


def norm_text(value) -> str:
    if value is None:
        return ""
    text = WS_RE.sub(" ", str(value)).strip()
    return "" if text.lower() in {"nan", "none", "null"} else text


def clean_description(text: str) -> str:
    text = HTML_TAG_RE.sub("\n", norm_text(text))
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())


def sanitize_contact(text: str) -> str:
    """去除个人联系方式，保留岗位技能与职责内容。"""
    cleaned = text or ""
    for pattern in CONTACT_PATTERNS:
        cleaned = pattern.sub("", cleaned)
    cleaned = re.sub(r"联系人[:：]?\s*", "", cleaned)
    return WS_RE.sub(" ", cleaned).strip()


def make_job_code(company: str, title: str, source_url: str) -> str:
    """确定性公开小样本编码，避免与原企业采样 CC... 编码冲突。"""
    digest = hashlib.sha1(f"{company}|{title}|{source_url}".encode("utf-8")).hexdigest()[:12].upper()
    return f"PUB-{digest}"


def normalize_record(raw: dict) -> tuple[dict | None, str]:
    """校验并清洗单条记录；返回 (规范化记录或 None, 无效原因)。"""
    row = {key: norm_text(raw.get(key)) for key in FIELD_ORDER}
    for field in REQUIRED_FIELDS:
        if not row.get(field):
            return None, f"缺少必填字段：{field}"
    if not row["来源网址"].lower().startswith(("http://", "https://")):
        return None, "来源网址不是 http/https 链接"
    row["职位描述"] = clean_description(row["职位描述"])
    row["职位描述"] = sanitize_contact(row["职位描述"])
    if not row["职位描述"]:
        return None, "职位描述清洗后为空"
    row["公司全称"] = sanitize_contact(row["公司全称"])
    row["薪资范围"] = row["薪资范围"] or "面议"
    row["source_type"] = "public_manual"
    row["source_url"] = row["来源网址"]
    row["collected_at"] = row["采集日期"]
    row["job_code"] = make_job_code(row["公司全称"], row["职位名称"], row["来源网址"])
    return row, ""


def ensure_source_columns(conn) -> None:
    columns = {r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    for name, ddl in (
        ("source_type", "TEXT DEFAULT 'enterprise_sample'"),
        ("source_url", "TEXT DEFAULT ''"),
        ("collected_at", "TEXT DEFAULT ''"),
    ):
        if name not in columns:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {ddl}")


def import_records(conn, raw_rows: list[dict]) -> dict:
    """导入一批原始行，返回统计与已入库编码列表。"""
    ensure_source_columns(conn)
    stats = {
        "总行数": len(raw_rows),
        "空行数": 0,
        "有效记录数": 0,
        "无效记录数": 0,
        "重复跳过数": 0,
        "已入库数": 0,
    }
    existing_codes = {r[0] for r in conn.execute("SELECT 职位编码 FROM jobs").fetchall()}
    existing_urls = {
        (r[0] or "", r[1] or "")
        for r in conn.execute(
            "SELECT source_url, 职位名称 FROM jobs WHERE source_type = 'public_manual'"
        ).fetchall()
    }
    errors: list[str] = []
    inserted_codes: list[str] = []
    seen_batch: set[tuple[str, str]] = set()
    for idx, raw in enumerate(raw_rows, start=1):
        if all(not norm_text(raw.get(k)) for k in FIELD_ORDER):
            stats["空行数"] += 1
            continue
        row, reason = normalize_record(raw)
        if row is None:
            stats["无效记录数"] += 1
            errors.append(f"第{idx}行：{reason}")
            continue
        stats["有效记录数"] += 1
        key = (row["来源网址"], row["职位名称"])
        if row["job_code"] in existing_codes or key in existing_urls or key in seen_batch:
            stats["重复跳过数"] += 1
            continue
        conn.execute(
            "INSERT OR IGNORE INTO jobs (职位名称, 工作地址, 薪资范围, 公司全称, 所属行业, "
            "职位编码, 职位描述, 更新日期, source_type, source_url, collected_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'public_manual', ?, ?)",
            (
                row["职位名称"], row["工作地址"], row["薪资范围"], row["公司全称"], row["所属行业"],
                row["job_code"], row["职位描述"], row["采集日期"], row["来源网址"], row["采集日期"],
            ),
        )
        existing_codes.add(row["job_code"])
        seen_batch.add(key)
        inserted_codes.append(row["job_code"])
        stats["已入库数"] += 1
    conn.commit()
    stats["已入库编码"] = inserted_codes
    stats["错误明细"] = errors
    return stats


def read_csv_rows(path: Path) -> list[dict]:
    for encoding in ("utf-8-sig", "gbk"):
        try:
            with path.open("r", encoding=encoding, newline="") as f:
                return [dict(r) for r in csv.DictReader(f)]
        except UnicodeDecodeError:
            continue
    raise ValueError(f"无法识别文件编码：{path}")


def read_rows(path: Path) -> list[dict]:
    if path.suffix.lower() == ".csv":
        return read_csv_rows(path)
    if path.suffix.lower() in (".xlsx", ".xls"):
        import pandas as pd

        df = pd.read_excel(path, dtype=str)
        return df.to_dict(orient="records")
    return []


def write_stats(stats: dict) -> None:
    STATS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with STATS_FILE.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["指标", "数量"])
        for key in ("总行数", "空行数", "有效记录数", "无效记录数", "重复跳过数", "已入库数"):
            writer.writerow([key, stats.get(key, 0)])


def main() -> None:
    parser = argparse.ArgumentParser(description="公开渠道人工整理 JD 小样本导入")
    parser.add_argument("--file", action="append", default=[], help="指定导入文件（可多次传入）")
    parser.add_argument("--dry-run", action="store_true", help="只校验与统计，不写入数据库")
    args = parser.parse_args()

    files = [Path(p) for p in args.file] if args.file else sorted(
        p for p in RAW_DIR.glob("*")
        if p.is_file() and p.suffix.lower() in (".csv", ".xlsx", ".xls") and not p.name.startswith(("_", "~$"))
    )
    if not files:
        print(f"未找到待导入文件：{RAW_DIR}（模板文件以 _ 开头会被忽略）")
        return

    raw_rows: list[dict] = []
    for path in files:
        rows = read_rows(path)
        print(f"读取 {path.name}：{len(rows)} 行")
        raw_rows.extend(rows)

    conn = get_conn()
    try:
        if args.dry_run:
            rows = [normalize_record(r)[0] for r in raw_rows]
            print(f"校验模式：总 {len(raw_rows)} 行，可规范化 {sum(1 for r in rows if r)} 行")
            return
        stats = import_records(conn, raw_rows)
    finally:
        conn.close()
    write_stats(stats)
    print(
        f"导入完成：总 {stats['总行数']} 行，空行 {stats['空行数']}，"
        f"有效 {stats['有效记录数']}，无效 {stats['无效记录数']}，"
        f"重复 {stats['重复跳过数']}，已入库 {stats['已入库数']}"
    )
    for err in stats["错误明细"][:10]:
        print("  -", err)
    print(f"统计输出：{STATS_FILE}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
