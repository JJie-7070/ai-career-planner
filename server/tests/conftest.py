# -*- coding: utf-8 -*-
"""pytest 共享夹具：测试库隔离（扩展迭代 P0）。

现有测试曾直接写真实 data/app.db；落库类测试（match_results/learning 等）
会产生大量记录污染演示数据。此文件将 DB_FILE 重定向到 tmp_path 下的
临时库，并预建最小业务 schema（jobs/students/job_portraits/graph_edges，
与 scripts/clean_jd_data.py 的 DDL 精简同构）；其余表由各 ensure_* 函数
幂等自建。task_runner/report 等既有测试行为不变（表结构由 ensure 幂等保证）。
"""

import pytest

import server.app.core.db as db

# 与 scripts/clean_jd_data.py DDL 同构的最小业务表（字段齐全，供 run_match 等使用）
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
    user_id INTEGER DEFAULT NULL,
    remark TEXT DEFAULT '',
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


@pytest.fixture(autouse=True)
def isolated_db(monkeypatch, tmp_path):
    """每个测试用独立临时库；业务 schema 预建，扩展表由 ensure_* 自建。"""
    db_file = tmp_path / "app.db"
    monkeypatch.setattr(db, "DB_FILE", db_file)
    conn = db.get_conn()
    try:
        conn.executescript(BUSINESS_DDL)
        conn.commit()
    finally:
        conn.close()
    yield db_file


@pytest.fixture(autouse=True)
def isolated_resume_storage(monkeypatch, tmp_path):
    """把简历文件存储目录重定向到临时目录，避免删除学生类测试误删项目 data/processed/resumes。"""
    from server.app.services import resume_skill, resume_store

    resume_dir = tmp_path / "resumes"
    monkeypatch.setattr(resume_store, "ROOT", tmp_path)
    monkeypatch.setattr(resume_store, "RESUME_DIR", resume_dir)
    monkeypatch.setattr(resume_skill, "RESUME_DIR", resume_dir)
    yield resume_dir
