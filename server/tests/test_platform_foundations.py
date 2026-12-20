# -*- coding: utf-8 -*-
"""P0 扩展底座回归：连接上下文、错误脱敏、配置集中化、版本化迁移。"""

import pytest

from server.app.core import config, migrations
from server.app.core.db import db_conn, get_conn
from server.app.core.errors import service_error


class TestDbConn:
    def test_wal_and_busy_timeout_enabled(self):
        with db_conn() as conn:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0].lower()
            timeout = conn.execute("PRAGMA busy_timeout").fetchone()[0]
        assert mode == "wal"
        assert int(timeout) >= 5000

    def test_rollback_on_exception(self):
        with pytest.raises(RuntimeError):
            with db_conn() as conn:
                conn.execute(
                    "INSERT INTO students (name, input_type, profile_json) VALUES ('回滚测试', 'form', '{}')"
                )
                raise RuntimeError("boom")
        conn = get_conn()
        try:
            row = conn.execute("SELECT 1 FROM students WHERE name = '回滚测试'").fetchone()
        finally:
            conn.close()
        assert row is None

    def test_commit_on_success(self):
        with db_conn() as conn:
            conn.execute(
                "INSERT INTO students (name, input_type, profile_json) VALUES ('提交测试', 'form', '{}')"
            )
        conn = get_conn()
        try:
            row = conn.execute("SELECT 1 FROM students WHERE name = '提交测试'").fetchone()
        finally:
            conn.close()
        assert row is not None


class TestServiceError:
    def test_detail_is_sanitized(self):
        exc = service_error("匹配执行失败", RuntimeError("upstream " + "sk-" + "abcdefgh12345678" + " failed"))
        assert exc.status_code == 502
        assert exc.detail == "匹配执行失败，请稍后重试"
        assert "sk-" not in exc.detail


class TestConfig:
    def test_get_bool_and_int(self, monkeypatch):
        monkeypatch.setenv("TEST_FLAG", "0")
        monkeypatch.setenv("TEST_NUM", "12")
        assert config.get_bool("TEST_FLAG", True) is False
        assert config.get_bool("TEST_MISSING", True) is True
        assert config.get_int("TEST_NUM", 3) == 12
        assert config.get_int("TEST_BAD", 7) == 7

    def test_provider_order_and_overrides(self, monkeypatch):
        monkeypatch.setenv("DEEPSEEK_MODEL", "deepseek-v4-pro")
        monkeypatch.setenv("LLM_PROVIDER_ORDER", "dashscope,deepseek")
        monkeypatch.delenv("LLM_PROVIDERS_JSON", raising=False)
        providers = config.load_llm_providers()
        names = [p["name"] for p in providers]
        assert names[0] == "dashscope" and names[1] == "deepseek"
        assert next(p for p in providers if p["name"] == "deepseek")["model"] == "deepseek-v4-pro"

    def test_custom_provider_json(self, monkeypatch):
        monkeypatch.setenv(
            "LLM_PROVIDERS_JSON",
            '[{"name":"mock","url":"http://x/v1","model":"m","key_env":"MOCK_KEY"}]',
        )
        monkeypatch.delenv("LLM_PROVIDER_ORDER", raising=False)
        providers = config.load_llm_providers()
        mock = next(p for p in providers if p["name"] == "mock")
        assert mock["url"] == "http://x/v1" and mock["model"] == "m"

    def test_validate_config_reports_missing_secret(self, monkeypatch):
        monkeypatch.delenv("APP_SECRET", raising=False)
        warnings = config.validate_config()
        assert any("APP_SECRET" in w for w in warnings)


class TestMigrations:
    def test_fresh_db_baseline_and_idempotent(self, tmp_path, monkeypatch):
        import server.app.core.db as db

        monkeypatch.setattr(db, "DB_FILE", tmp_path / "fresh.db")
        with db_conn() as conn:
            applied = migrations.apply_migrations(conn)
        assert applied == [v for v, _, _ in sorted(migrations.MIGRATIONS, key=lambda m: m[0])]
        with db_conn() as conn:
            tables = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
            }
            for expected in ("jobs", "students", "reports", "tasks", "agent_sessions", "interview_sessions"):
                assert expected in tables
            assert migrations.current_version(conn) == migrations.latest_version()
            assert migrations.apply_migrations(conn) == []

    def test_v2_adds_rag_meta_columns_to_legacy_db(self, tmp_path, monkeypatch):
        """老库（无 schema_migrations / rag_index_meta 无 provider/version）升级后补列。"""
        import server.app.core.db as db

        monkeypatch.setattr(db, "DB_FILE", tmp_path / "legacy.db")
        with db_conn() as conn:
            conn.executescript(
                "CREATE TABLE rag_index_meta (id INTEGER PRIMARY KEY CHECK (id = 1), built_at TEXT DEFAULT '',"
                " model TEXT DEFAULT '', dim INTEGER DEFAULT 0, jd_chunk_count INTEGER DEFAULT 0,"
                " kb_chunk_count INTEGER DEFAULT 0)"
            )
        with db_conn() as conn:
            migrations.apply_migrations(conn)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(rag_index_meta)")}
        assert {"provider", "version"}.issubset(cols)

    def test_v6_adds_learning_task_structured_columns_to_legacy_db(self, tmp_path, monkeypatch):
        import server.app.core.db as db

        monkeypatch.setattr(db, "DB_FILE", tmp_path / "legacy_plan.db")
        with db_conn() as conn:
            conn.executescript(
                "CREATE TABLE learning_tasks ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT, plan_id INTEGER NOT NULL,"
                " 阶段 TEXT DEFAULT '短期', 事项 TEXT NOT NULL, 预计投入 TEXT DEFAULT '',"
                " 验收标准 TEXT DEFAULT '', 资源起点 TEXT DEFAULT '', status TEXT DEFAULT 'pending',"
                " sort INTEGER DEFAULT 0)"
            )
            conn.execute(
                "INSERT INTO learning_tasks (plan_id, 阶段, 事项) VALUES (1, '短期', '旧任务')"
            )
            conn.commit()
        with db_conn() as conn:
            migrations.apply_migrations(conn)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(learning_tasks)")}
        assert {"title", "estimated_hours", "estimated_weeks", "acceptance_items"}.issubset(cols)
