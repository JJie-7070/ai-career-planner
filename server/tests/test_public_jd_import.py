"""公开渠道人工小样本 JD 导入脚本测试（确定性、临时库隔离）。"""

import importlib.util
from pathlib import Path

from server.app.core.db import get_conn

ROOT = Path(__file__).resolve().parents[2]


def _load_module():
    spec = importlib.util.spec_from_file_location(
        "import_public_jd", ROOT / "scripts" / "import_public_jd.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _valid_raw(**overrides):
    raw = {
        "职位名称": "大模型应用开发工程师",
        "公司全称": "示例科技有限公司",
        "所属行业": "互联网",
        "工作地址": "北京",
        "薪资范围": "面议",
        "职位描述": "负责大模型应用开发，熟悉 Python、RAG 与 LangChain。联系邮箱 hr@example.com，电话 13800138000，微信：abc12345。",
        "来源网址": "https://example.com/jobs/1",
        "采集日期": "2026-12-20",
        "备注": "",
    }
    raw.update(overrides)
    return raw


def test_normalize_sanitizes_contacts_and_builds_public_code():
    mod = _load_module()
    row, reason = mod.normalize_record(_valid_raw())
    assert reason == ""
    assert row is not None
    assert row["job_code"].startswith("PUB-")
    assert row["source_type"] == "public_manual"
    assert "hr@example.com" not in row["职位描述"]
    assert "13800138000" not in row["职位描述"]
    assert "abc12345" not in row["职位描述"]
    assert "Python" in row["职位描述"]


def test_normalize_rejects_missing_fields_and_bad_url():
    mod = _load_module()
    row, reason = mod.normalize_record({"职位名称": "算法工程师"})
    assert row is None and "缺少必填字段" in reason
    row, reason = mod.normalize_record(_valid_raw(来源网址="ftp://example.com/job/1"))
    assert row is None and "http" in reason


def test_import_records_dedupes_and_sets_source_fields():
    mod = _load_module()
    conn = get_conn()
    try:
        stats = mod.import_records(conn, [_valid_raw(), _valid_raw()])
        assert stats["总行数"] == 2
        assert stats["有效记录数"] == 2
        assert stats["重复跳过数"] == 1
        assert stats["已入库数"] == 1
        row = conn.execute(
            "SELECT 职位名称, source_type, source_url, collected_at FROM jobs WHERE source_type='public_manual'"
        ).fetchone()
        assert row is not None
        assert row["职位名称"] == "大模型应用开发工程师"
        assert row["source_url"] == "https://example.com/jobs/1"
        assert row["collected_at"] == "2026-12-20"
    finally:
        conn.close()
