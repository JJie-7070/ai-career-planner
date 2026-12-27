# -*- coding: utf-8 -*-
"""数据库版本化迁移（P0-5）。

- schema_migrations 记录已应用的版本号，重复执行幂等；
- v1 基线收拢既有建表逻辑（业务表 + 各 ensure_* 表），作为空库从 0 建到最新的入口；
- 后续结构变更按版本号追加到 MIGRATIONS，不再依赖隐式补列；
- 应用启动时自动执行未应用迁移，也可手动运行 `python scripts/migrate_db.py`。
"""

import logging
import sqlite3

_logger = logging.getLogger("app.migrations")

SCHEMA_MIGRATIONS_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT DEFAULT (datetime('now', 'localtime'))
);
"""

# 业务主表（与 scripts/clean_jd_data.py / server/tests/conftest.py 同构）
BUSINESS_DDL = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    职位名称 TEXT NOT NULL,
    工作地址 TEXT DEFAULT '',
    薪资范围 TEXT DEFAULT '',
    薪资下限 REAL,
    薪资上限 REAL,
    公司全称 TEXT DEFAULT '',
    所属行业 TEXT DEFAULT '',
    人员规模 TEXT DEFAULT '',
    企业性质 TEXT DEFAULT '',
    职位编码 TEXT UNIQUE,
    职位描述 TEXT DEFAULT '',
    公司简介 TEXT DEFAULT '',
    更新日期 TEXT DEFAULT '',
    岗位来源地址 TEXT DEFAULT '',
    source_type TEXT DEFAULT 'enterprise_sample',
    source_url TEXT DEFAULT '',
    collected_at TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS job_portraits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_code TEXT NOT NULL,
    portrait_json TEXT NOT NULL,
    is_calibrated INTEGER DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS graph_edges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    edge_type TEXT NOT NULL,
    from_job TEXT NOT NULL,
    to_job TEXT NOT NULL,
    note TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS students (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT DEFAULT '',
    input_type TEXT NOT NULL,
    profile_json TEXT NOT NULL,
    completeness REAL,
    competitiveness REAL,
    created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL,
    job_code TEXT NOT NULL,
    title TEXT DEFAULT '',
    content_json TEXT NOT NULL,
    completeness_json TEXT DEFAULT '',
    created_at TEXT DEFAULT (datetime('now', 'localtime')),
    updated_at TEXT DEFAULT (datetime('now', 'localtime'))
);
"""


def _baseline(conn: sqlite3.Connection) -> None:
    """v1 基线：业务主表 + 所有 ensure_* 扩展表（全部 CREATE IF NOT EXISTS，幂等）。"""
    from server.app.core.db import (
        ensure_agent_tables,
        ensure_job_portraits_local_table,
        ensure_job_skill_stats_table,
        ensure_learning_tables,
        ensure_llm_cache_table,
        ensure_match_results_table,
        ensure_rag_tables,
        ensure_tasks_table,
    )
    from server.app.services.interview import ensure_interview_tables
    from server.app.services.resume_store import ensure_resume_tables

    conn.executescript(BUSINESS_DDL)
    ensure_rag_tables(conn)
    ensure_llm_cache_table(conn)
    ensure_tasks_table(conn)
    ensure_match_results_table(conn)
    ensure_job_skill_stats_table(conn)
    ensure_learning_tables(conn)
    ensure_agent_tables(conn)
    ensure_job_portraits_local_table(conn)
    ensure_interview_tables(conn)
    ensure_resume_tables(conn)


def _rag_index_meta_provider_version(conn: sqlite3.Connection) -> None:
    """v2：RAG 索引元数据补充 provider 与索引版本号（兼容老库无该列）。"""
    from server.app.core.db import ensure_rag_tables

    ensure_rag_tables(conn)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(rag_index_meta)")}
    if "provider" not in cols:
        conn.execute("ALTER TABLE rag_index_meta ADD COLUMN provider TEXT DEFAULT ''")
    if "version" not in cols:
        conn.execute("ALTER TABLE rag_index_meta ADD COLUMN version INTEGER DEFAULT 1")


def _users_and_student_owner(conn: sqlite3.Connection) -> None:
    """v3：最小用户体系（users 表 + students.user_id 归属列）。"""
    from server.app.core.auth import ensure_auth_tables

    ensure_auth_tables(conn)


def _llm_calls_table(conn: sqlite3.Connection) -> None:
    """v4：LLM 调用观测埋点表。"""
    from server.app.core.db import ensure_llm_calls_table

    ensure_llm_calls_table(conn)


def _report_versions_table(conn: sqlite3.Connection) -> None:
    """v5：报告版本快照表（P2-3）。"""
    from server.app.core.db import ensure_report_versions_table

    ensure_report_versions_table(conn)


def _learning_task_structure(conn: sqlite3.Connection) -> None:
    """v6：成长计划任务结构化字段（标题/工时/验收项），兼容老库补列。"""
    from server.app.core.db import ensure_learning_tables

    ensure_learning_tables(conn)


def _job_source_fields(conn: sqlite3.Connection) -> None:
    """v7：岗位来源字段（区分企业采样/公开渠道人工小样本），兼容老库补列。"""
    columns = {r[1] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    for name, ddl in (
        ("source_type", "TEXT DEFAULT 'enterprise_sample'"),
        ("source_url", "TEXT DEFAULT ''"),
        ("collected_at", "TEXT DEFAULT ''"),
    ):
        if name not in columns:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {name} {ddl}")
    conn.execute("UPDATE jobs SET source_type = 'enterprise_sample' WHERE source_type IS NULL OR source_type = ''")


def _profile_remark_and_plan_lifecycle(conn: sqlite3.Connection) -> None:
    """v8：学生档案备注列、成长计划版本/归档字段、画像历史来源字段。"""
    from server.app.core.auth import ensure_auth_tables
    from server.app.core.db import ensure_learning_tables

    ensure_auth_tables(conn)
    ensure_learning_tables(conn)


def _agent_user_and_attachments(conn: sqlite3.Connection) -> None:
    """v9：Agent 会话用户归属列、附件暂存表，并回填历史会话归属。"""
    from server.app.core.db import ensure_agent_tables

    ensure_agent_tables(conn)
    conn.execute(
        "UPDATE agent_sessions SET user_id = ("
        " SELECT s.user_id FROM students s WHERE s.id = agent_sessions.student_id"
        ") WHERE user_id IS NULL AND student_id IS NOT NULL"
    )


def _agent_message_meta(conn: sqlite3.Connection) -> None:
    """v10：Agent 消息附加结构化元数据（预测提问 / 快捷跳转），用于历史重放。"""
    from server.app.core.db import ensure_agent_tables

    ensure_agent_tables(conn)


def _plan_task_sources(conn: sqlite3.Connection) -> None:
    """v11：成长计划生成依据与任务来源字段（报告/面试/匹配/探方向）。"""
    from server.app.core.db import ensure_learning_tables

    ensure_learning_tables(conn)


# (version, name, apply_fn)：版本号严格递增，已应用的版本不会再执行
MIGRATIONS: list[tuple[int, str, object]] = [
    (1, "baseline_all_tables", _baseline),
    (2, "rag_index_meta_provider_version", _rag_index_meta_provider_version),
    (3, "users_and_student_owner", _users_and_student_owner),
    (4, "llm_calls_observability", _llm_calls_table),
    (5, "report_versions_table", _report_versions_table),
    (6, "learning_task_structure", _learning_task_structure),
    (7, "job_source_fields", _job_source_fields),
    (8, "profile_remark_and_plan_lifecycle", _profile_remark_and_plan_lifecycle),
    (9, "agent_user_and_attachments", _agent_user_and_attachments),
    (10, "agent_message_meta", _agent_message_meta),
    (11, "plan_task_sources", _plan_task_sources),
]


def ensure_migrations_table(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_MIGRATIONS_DDL)


def applied_versions(conn: sqlite3.Connection) -> set[int]:
    ensure_migrations_table(conn)
    rows = conn.execute("SELECT version FROM schema_migrations").fetchall()
    return {int(r[0]) for r in rows}


def current_version(conn: sqlite3.Connection) -> int:
    versions = applied_versions(conn)
    return max(versions) if versions else 0


def latest_version() -> int:
    return max(v for v, _, _ in MIGRATIONS)


def apply_migrations(conn: sqlite3.Connection) -> list[int]:
    """按版本号顺序应用未执行迁移，返回本次新应用的版本列表。"""
    ensure_migrations_table(conn)
    done = applied_versions(conn)
    applied: list[int] = []
    for version, name, fn in sorted(MIGRATIONS, key=lambda item: item[0]):
        if version in done:
            continue
        try:
            fn(conn)
            conn.execute(
                "INSERT INTO schema_migrations (version, name) VALUES (?, ?)", (version, name)
            )
            conn.commit()
            applied.append(version)
            _logger.info("已应用数据库迁移 v%s：%s", version, name)
        except Exception:
            conn.rollback()
            _logger.exception("数据库迁移失败 v%s：%s", version, name)
            raise
    return applied
