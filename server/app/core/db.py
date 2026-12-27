# -*- coding: utf-8 -*-
"""SQLite 连接助手：统一 row_factory、库路径与连接级 PRAGMA。

- get_conn()：原始连接（兼容既有调用方，调用方负责 close）
- db_conn()：上下文管理器，自动 commit / rollback / close（新代码优先使用）
- 所有连接统一启用 WAL 与 busy_timeout，缓解后台任务与请求并发写锁冲突
"""

import logging
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

ROOT = Path(__file__).resolve().parents[3]
DB_FILE = ROOT / "data" / "app.db"

BUSY_TIMEOUT_MS = 5000
_logger = logging.getLogger("app.db")

# RAG 向量基础设施（SubTask 11.1）
RAG_DDL = """
CREATE TABLE IF NOT EXISTS embeddings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL,
    chunk_text TEXT NOT NULL,
    chunk_index INTEGER NOT NULL,
    dim INTEGER DEFAULT 0,
    embedding BLOB,
    embedded_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_embeddings_job ON embeddings(job_id);
CREATE TABLE IF NOT EXISTS kb_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_file TEXT NOT NULL,
    source_date TEXT DEFAULT '',
    chunk_text TEXT NOT NULL,
    chunk_index INTEGER NOT NULL,
    dim INTEGER DEFAULT 0,
    embedding BLOB,
    embedded_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_kb_source ON kb_chunks(source_file);
CREATE TABLE IF NOT EXISTS rag_index_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    built_at TEXT DEFAULT '',
    model TEXT DEFAULT '',
    dim INTEGER DEFAULT 0,
    jd_chunk_count INTEGER DEFAULT 0,
    kb_chunk_count INTEGER DEFAULT 0,
    provider TEXT DEFAULT '',
    version INTEGER DEFAULT 1
);
"""


# 生涯报告持久化（SubTask 6.2 / 6.3）
REPORT_DDL = """
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL,
    job_code TEXT NOT NULL,
    match_result_id INTEGER DEFAULT 0,
    title TEXT DEFAULT '',
    content_json TEXT NOT NULL,
    completeness_json TEXT DEFAULT '',
    created_at TEXT DEFAULT (datetime('now', 'localtime')),
    updated_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_reports_student ON reports(student_id);
"""


# 报告版本快照（P2-3）：每次编辑/润色前快照旧内容，支持版本列表与对比
REPORT_VERSIONS_DDL = """
CREATE TABLE IF NOT EXISTS report_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id INTEGER NOT NULL,
    title TEXT DEFAULT '',
    content_json TEXT NOT NULL,
    completeness_json TEXT DEFAULT '',
    source TEXT DEFAULT '',
    created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_rv_report ON report_versions(report_id, id);
"""


def ensure_report_versions_table(conn: sqlite3.Connection) -> None:
    """确保报告版本表存在（幂等）。"""
    conn.executescript(REPORT_VERSIONS_DDL)


# LLM 幂等请求缓存（M1：同 模型/思考开关/温度/提示词/Schema 的请求复用结果）
LLM_CACHE_DDL = """
CREATE TABLE IF NOT EXISTS llm_cache (
    cache_key TEXT PRIMARY KEY,
    model TEXT DEFAULT '',
    content TEXT NOT NULL,
    prompt_tokens INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
"""


# LLM 调用观测埋点（P2-4）：每次模型调用记录 provider/model/耗时/token/成本/降级/缓存
LLM_CALLS_DDL = """
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL DEFAULT 'chat_json',
    provider TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    fallback INTEGER DEFAULT 0,
    cached INTEGER DEFAULT 0,
    ok INTEGER DEFAULT 1,
    latency_s REAL DEFAULT 0,
    prompt_tokens INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    cost REAL DEFAULT 0,
    error TEXT DEFAULT '',
    created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_llm_calls_created ON llm_calls(created_at);
"""


def ensure_llm_calls_table(conn: sqlite3.Connection) -> None:
    """确保 llm_calls 观测表存在（幂等）。"""
    conn.executescript(LLM_CALLS_DDL)


# 异步任务表（M2：画像/报告等长耗时任务的状态与真实进度）
TASKS_DDL = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,
    status TEXT DEFAULT 'pending',
    progress INTEGER DEFAULT 0,
    stage TEXT DEFAULT '',
    payload_json TEXT DEFAULT '',
    result_json TEXT DEFAULT '',
    error TEXT DEFAULT '',
    created_at TEXT DEFAULT (datetime('now', 'localtime')),
    updated_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
"""


# 学生画像（本地蒸馏模型产物）影子表（M10 分级落地）
# 与主表 job_portraits（教师画像）分存：job_code 唯一索引会互相覆盖，故不共用。
# 读取分级约定：匹配评分 教师优先/local 回落；画像展示与报告生成 只读主表。
JOB_PORTRAITS_LOCAL_DDL = """
CREATE TABLE IF NOT EXISTS job_portraits_local (
    job_code TEXT PRIMARY KEY,
    portrait_json TEXT NOT NULL,
    model_tag TEXT DEFAULT 'local-distill-v3',
    created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_jpl_model ON job_portraits_local(model_tag);
"""


def _configure_conn(conn: sqlite3.Connection) -> None:
    """连接级 PRAGMA：先设锁等待，再尽力切 WAL（WAL 失败不阻断业务）。"""
    conn.execute(f"PRAGMA busy_timeout = {int(BUSY_TIMEOUT_MS)}")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
    except sqlite3.Error as exc:  # noqa: BLE001 文件系统不支持 WAL 时退回默认日志模式
        _logger.warning("SQLite WAL 未启用，回退默认 journal 模式：%s", exc)


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_FILE, timeout=BUSY_TIMEOUT_MS / 1000.0)
    conn.row_factory = sqlite3.Row
    _configure_conn(conn)
    return conn


@contextmanager
def db_conn() -> Iterator[sqlite3.Connection]:
    """自动提交/回滚/关闭的连接上下文：新代码优先使用，避免遗漏 close 与事务边界。"""
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def ensure_rag_tables(conn: sqlite3.Connection) -> None:
    """确保 RAG 三表存在（幂等）。"""
    conn.executescript(RAG_DDL)


def ensure_report_table(conn: sqlite3.Connection) -> None:
    """确保 reports 表存在（幂等），并为存量库补齐 match_result_id 列。"""
    conn.executescript(REPORT_DDL)
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(reports)")}
    except Exception:  # noqa: BLE001 测试替身连接不支持 PRAGMA 时跳过补列
        return
    if "match_result_id" not in cols:
        conn.execute("ALTER TABLE reports ADD COLUMN match_result_id INTEGER DEFAULT 0")


def ensure_llm_cache_table(conn: sqlite3.Connection) -> None:
    """确保 llm_cache 表存在（幂等）。"""
    conn.executescript(LLM_CACHE_DDL)


def ensure_tasks_table(conn: sqlite3.Connection) -> None:
    """确保 tasks 表存在（幂等）。"""
    conn.executescript(TASKS_DDL)


def ensure_job_portraits_local_table(conn: sqlite3.Connection) -> None:
    """确保学生画像影子表存在（幂等）。

    影子表仅由影子批量管线（run_shadow_batch.py --persist）写入，供
    影子观测与评估使用，不参与主链路读取；主表 job_portraits（教师画像）
    语义不变。"""
    conn.executescript(JOB_PORTRAITS_LOCAL_DDL)


# 匹配结果持久化（扩展迭代 P0）：单次匹配/对比/矩阵预计算的统一落库
# source：single（POST /api/match）/ compare（多岗位对比任务）/ matrix（群体洞察预计算）
# batch_id：matrix 批次标识（= tasks.id），single/compare 写空串；读取默认排除 matrix
MATCH_RESULTS_DDL = """
CREATE TABLE IF NOT EXISTS match_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL,
    job_code TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'single',
    batch_id TEXT DEFAULT '',
    weights_json TEXT NOT NULL,
    result_json TEXT NOT NULL,
    total REAL NOT NULL,
    grade TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_mr_student_job ON match_results(student_id, job_code, id);
CREATE INDEX IF NOT EXISTS idx_mr_source ON match_results(source);
"""


def ensure_match_results_table(conn: sqlite3.Connection) -> None:
    """确保 match_results 表存在（幂等）。"""
    conn.executescript(MATCH_RESULTS_DDL)


# 群体洞察需求侧预计算缓存（扩展迭代二期）：120 正则 × 9041 JD 的重活只算一次
# 行业聚合（行业×岗位数×薪资）直接 SQL GROUP BY 现算，不落此表
JOB_SKILL_STATS_DDL = """
CREATE TABLE IF NOT EXISTS job_skill_stats (
    job_code TEXT PRIMARY KEY,
    职位名称 TEXT DEFAULT '',
    所属行业 TEXT DEFAULT '',
    jd_count INTEGER DEFAULT 0,
    skill_freq_json TEXT NOT NULL,
    salary_json TEXT DEFAULT '',
    built_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_jss_industry ON job_skill_stats(所属行业);
"""


def ensure_job_skill_stats_table(conn: sqlite3.Connection) -> None:
    """确保 job_skill_stats 表存在（幂等）。"""
    conn.executescript(JOB_SKILL_STATS_DDL)


# 学习计划与学生资产（扩展迭代三期 3.3）：计划是学生资产，与报告解耦
# （播种时复制行动计划文本为任务快照，报告编辑/删除不影响计划）
LEARNING_DDL = """
CREATE TABLE IF NOT EXISTS learning_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL,
    job_code TEXT DEFAULT '',
    title TEXT DEFAULT '',
    weekly_hours INTEGER DEFAULT 0,
    status TEXT DEFAULT 'active',
    based_on_profile_at TEXT DEFAULT '',
    seed_sources TEXT DEFAULT '[]',
    archived_at TEXT DEFAULT '',
    created_at TEXT DEFAULT (datetime('now', 'localtime')),
    updated_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_lp_student ON learning_plans(student_id);
CREATE TABLE IF NOT EXISTS learning_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id INTEGER NOT NULL,
    阶段 TEXT DEFAULT '短期',
    事项 TEXT NOT NULL,
    title TEXT DEFAULT '',
    预计投入 TEXT DEFAULT '',
    estimated_hours REAL DEFAULT 0,
    estimated_weeks REAL DEFAULT 0,
    验收标准 TEXT DEFAULT '',
    acceptance_items TEXT DEFAULT '',
    资源起点 TEXT DEFAULT '',
    status TEXT DEFAULT 'pending',
    sort INTEGER DEFAULT 0,
    skill_tags TEXT DEFAULT '[]',
    synced_at TEXT DEFAULT '',
    source_type TEXT DEFAULT '',
    source_ref_id INTEGER DEFAULT 0,
    source_skill TEXT DEFAULT '',
    created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_lt_plan ON learning_tasks(plan_id);
CREATE TABLE IF NOT EXISTS profile_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER NOT NULL,
    profile_json TEXT NOT NULL,
    completeness REAL,
    competitiveness REAL,
    source TEXT DEFAULT '',
    plan_id INTEGER DEFAULT 0,
    archived_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_ph_student ON profile_history(student_id);
"""


def ensure_learning_tables(conn: sqlite3.Connection) -> None:
    """确保学习计划三表存在（幂等）；老库轻迁移补列（D5 任务→画像同步 / 结构化任务字段）。"""
    conn.executescript(LEARNING_DDL)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(learning_tasks)")}
    if "skill_tags" not in cols:
        conn.execute("ALTER TABLE learning_tasks ADD COLUMN skill_tags TEXT DEFAULT '[]'")
    if "synced_at" not in cols:
        conn.execute("ALTER TABLE learning_tasks ADD COLUMN synced_at TEXT DEFAULT ''")
    if "title" not in cols:
        conn.execute("ALTER TABLE learning_tasks ADD COLUMN title TEXT DEFAULT ''")
    if "estimated_hours" not in cols:
        conn.execute("ALTER TABLE learning_tasks ADD COLUMN estimated_hours REAL DEFAULT 0")
    if "estimated_weeks" not in cols:
        conn.execute("ALTER TABLE learning_tasks ADD COLUMN estimated_weeks REAL DEFAULT 0")
    if "acceptance_items" not in cols:
        conn.execute("ALTER TABLE learning_tasks ADD COLUMN acceptance_items TEXT DEFAULT ''")
    if "source_type" not in cols:
        conn.execute("ALTER TABLE learning_tasks ADD COLUMN source_type TEXT DEFAULT ''")
    if "source_ref_id" not in cols:
        conn.execute("ALTER TABLE learning_tasks ADD COLUMN source_ref_id INTEGER DEFAULT 0")
    if "source_skill" not in cols:
        conn.execute("ALTER TABLE learning_tasks ADD COLUMN source_skill TEXT DEFAULT ''")
    plan_cols = {r[1] for r in conn.execute("PRAGMA table_info(learning_plans)")}
    if "based_on_profile_at" not in plan_cols:
        conn.execute("ALTER TABLE learning_plans ADD COLUMN based_on_profile_at TEXT DEFAULT ''")
    if "seed_sources" not in plan_cols:
        conn.execute("ALTER TABLE learning_plans ADD COLUMN seed_sources TEXT DEFAULT '[]'")
    if "archived_at" not in plan_cols:
        conn.execute("ALTER TABLE learning_plans ADD COLUMN archived_at TEXT DEFAULT ''")
    history_cols = {r[1] for r in conn.execute("PRAGMA table_info(profile_history)")}
    if "source" not in history_cols:
        conn.execute("ALTER TABLE profile_history ADD COLUMN source TEXT DEFAULT ''")
    if "plan_id" not in history_cols:
        conn.execute("ALTER TABLE profile_history ADD COLUMN plan_id INTEGER DEFAULT 0")


# Agent 会话持久化（前端形态改造批次 2）：循环状态机可跨请求恢复
# 状态：running（循环中）/ awaiting_confirm（写操作确认暂停）/ done / error
# pending 确认上下文存 tool_name/tool_args，恢复时由 confirm 端点继续循环
AGENT_DDL = """
CREATE TABLE IF NOT EXISTS agent_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id INTEGER,
    user_id INTEGER DEFAULT NULL,
    title TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'running',
    pending_tool TEXT DEFAULT '',
    pending_args TEXT DEFAULT '',
    error TEXT DEFAULT '',
    summary TEXT DEFAULT '',
    summary_upto_id INTEGER DEFAULT 0,
    steps INTEGER DEFAULT 0,
    tool_failures INTEGER DEFAULT 0,
    rewrite_count INTEGER DEFAULT 0,
    elapsed_ms INTEGER DEFAULT 0,
    created_at TEXT DEFAULT (datetime('now', 'localtime')),
    updated_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE TABLE IF NOT EXISTS agent_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT DEFAULT '',
    tool_name TEXT DEFAULT '',
    tool_args TEXT DEFAULT '',
    tool_result TEXT DEFAULT '',
    meta_json TEXT DEFAULT '',
    created_at TEXT DEFAULT (datetime('now', 'localtime'))
);
CREATE INDEX IF NOT EXISTS idx_am_session ON agent_messages(session_id, id);
CREATE TABLE IF NOT EXISTS agent_attachments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    user_id INTEGER DEFAULT NULL,
    file_name TEXT DEFAULT '',
    file_path TEXT DEFAULT '',
    text_json TEXT DEFAULT '',
    mode TEXT DEFAULT 'new',
    student_id INTEGER DEFAULT 0,
    status TEXT DEFAULT 'staged',
    created_at TEXT DEFAULT (datetime('now', 'localtime')),
    consumed_at TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_aa_session ON agent_attachments(session_id, id);
"""

# 老库轻迁移：上下文治理与会话质量观测列（阶段 B）+ 会话用户归属
_AGENT_SESSION_MIGRATIONS = (
    ("user_id", "INTEGER DEFAULT NULL"),
    ("title", "TEXT DEFAULT ''"),
    ("summary", "TEXT DEFAULT ''"),
    ("summary_upto_id", "INTEGER DEFAULT 0"),
    ("steps", "INTEGER DEFAULT 0"),
    ("tool_failures", "INTEGER DEFAULT 0"),
    ("rewrite_count", "INTEGER DEFAULT 0"),
    ("elapsed_ms", "INTEGER DEFAULT 0"),
)


def ensure_agent_tables(conn: sqlite3.Connection) -> None:
    """确保 Agent 会话/消息/附件表存在（幂等）；老库补摘要、观测与归属列。"""
    conn.executescript(AGENT_DDL)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_sessions)")}
    for name, ddl in _AGENT_SESSION_MIGRATIONS:
        if name not in cols:
            conn.execute(f"ALTER TABLE agent_sessions ADD COLUMN {name} {ddl}")
    msg_cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_messages)")}
    if "meta_json" not in msg_cols:
        conn.execute("ALTER TABLE agent_messages ADD COLUMN meta_json TEXT DEFAULT ''")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_as_user ON agent_sessions(user_id, updated_at)"
    )
