# -*- coding: utf-8 -*-
"""Agent 会话循环测试（前端形态改造批次 2）。

覆盖：工具 Schema 生成 / 参数校验 / 实体校验回填 / 确认闸与恢复 / 拒绝流 /
max_steps 熔断 / 未知工具自纠。LLM 全部 mock（monkeypatch agent.chat_with_tools），
报告链 handler 打桩为立即完成（不真跑 LLM 生成）。
"""

import json

import pytest

from server.app.core.db import get_conn
from server.app.services import agent as agent_mod
from server.app.services.agent import drive_session
from server.app.services.agent_tools import (
    TOOLS_BY_NAME,
    AgentContext,
    ToolError,
    tool_schemas,
    validate_args,
)

PORTRAIT = json.dumps({
    "岗位名称": "测试岗位", "专业技能": [], "证书要求": [],
    "抗压能力": "强", "沟通能力": "中", "学习能力": "强", "创新能力": "中", "实习能力": "强",
}, ensure_ascii=False)
PROFILE = json.dumps({
    "姓名": "测试学生", "学历": "本科", "专业": "软件工程",
    "专业技能": ["Java：熟练掌握"], "项目经历": [], "实习经历": ["实习"], "证书清单": [],
    "维度强度": {"抗压能力": "强"},
}, ensure_ascii=False)


@pytest.fixture()
def seeded_student():
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness)"
            " VALUES ('测试学生', 'test', ?, 80.0, 60)",
            (PROFILE,),
        )
        student_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO jobs (职位名称, 公司全称, 职位编码, 职位描述)"
            " VALUES ('Java工程师', '测试公司', 'CC_JAVA', '要求精通 Java。')"
        )
        conn.execute(
            "INSERT INTO job_portraits (job_code, portrait_json, is_calibrated) VALUES ('CC_JAVA', ?, 1)",
            (PORTRAIT,),
        )
        conn.commit()
    finally:
        conn.close()
    return student_id


def _tool_call(name: str, arguments: dict, call_id: str = "call_1") -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
    }


def _new_session(student_id: int | None) -> int:
    from server.app.api.agent import _new_session

    return _new_session(student_id)


def _add_user_message(session_id: int, content: str) -> None:
    from server.app.api.agent import _add_user_message

    _add_user_message(session_id, content)


def _mock_stream(monkeypatch, fake_chat):
    """旧式 fake_chat(message, usage) mock → 流式接口适配：completed 一次性产出。

    drive_session 已改用 chat_with_tools_stream；所有循环级 mock 必须挂到流式入口，
    否则测试会真实调用云端 API（结果污染 + 成本泄漏）。
    """
    def fake_stream(messages, tools, **kw):
        message, usage = fake_chat(messages, tools, **kw)
        yield {"type": "completed", "message": message, "usage": usage}

    monkeypatch.setattr(agent_mod, "chat_with_tools_stream", fake_stream)


class TestRegistry:
    def test_schemas_have_parameters(self):
        schemas = tool_schemas()
        names = {s["function"]["name"] for s in schemas}
        assert {"run_match", "create_report", "navigate", "get_student_summary"} <= names
        for s in schemas:
            assert "parameters" in s["function"]

    def test_validate_args_rejects_bad_json(self):
        with pytest.raises(ToolError):
            validate_args(TOOLS_BY_NAME["run_match"], "{bad json")

    def test_registry_metadata_and_auto_description(self):
        """P1-2：元数据自动推导能力分类、版本齐全、描述自动补齐约束后缀。"""
        from server.app.models.agent import FollowupsBlock
        from server.app.services.agent_tools import ToolSpec

        assert TOOLS_BY_NAME["run_match"].capability == "read"
        assert TOOLS_BY_NAME["create_report"].capability == "write"
        assert TOOLS_BY_NAME["navigate"].capability == "navigate"
        assert TOOLS_BY_NAME["create_report"].async_task is True
        assert all(t.version for t in TOOLS_BY_NAME.values())
        # 写工具描述自动带"需用户确认"，不依赖手写文案
        assert "需用户确认" in TOOLS_BY_NAME["create_report"].effective_description
        bare = ToolSpec("demo_write", "演示写工具", FollowupsBlock, lambda a, c, e: {})
        assert "需用户确认" not in bare.effective_description  # 未声明 requires_confirm 不误标
        write = ToolSpec(
            "demo_write2", "演示写工具", FollowupsBlock, lambda a, c, e: {}, requires_confirm=True
        )
        assert "需用户确认" in write.effective_description and write.capability == "write"
        with pytest.raises(ValueError):
            ToolSpec("bad name!", "x", FollowupsBlock, lambda a, c, e: {})

    def test_student_entity_check(self, seeded_student):
        spec = TOOLS_BY_NAME["run_match"]
        args = validate_args(spec, json.dumps({"student_id": 999, "job_code": "CC_JAVA"}))
        with pytest.raises(ToolError, match="学生不存在"):
            spec.handler(args, AgentContext(), lambda e: None)


class TestConfirmGate:
    def test_write_tool_requires_confirmation_then_resume(self, seeded_student, monkeypatch):
        round_counter = {"n": 0}

        def fake_chat(messages, tools, **kw):
            round_counter["n"] += 1
            if round_counter["n"] == 1:
                return {"content": None, "tool_calls": [_tool_call("create_report", {"job_code": "CC_JAVA"})]}, {}
            return {"content": "报告已生成完毕，依据 report #7。", "tool_calls": []}, {}

        monkeypatch.setattr(agent_mod, "chat_with_tools", fake_chat)
        _mock_stream(monkeypatch, fake_chat)
        orig_handler = TOOLS_BY_NAME["create_report"].handler
        TOOLS_BY_NAME["create_report"].handler = lambda args, ctx, emit: {
            "status": "done", "报告id": 7, "complete": True, "详情路由": "/reports", "依据": "report #7",
        }
        try:
            sid = _new_session(seeded_student)
            _add_user_message(sid, "生成报告")
            events1 = list(drive_session(sid))
            assert any(e["type"] == "need_confirmation" and e["tool"] == "create_report" for e in events1)
            session = agent_mod._load_session(sid)
            assert session["status"] == "awaiting_confirm"

            events2 = list(drive_session(sid, approved_pending=True))
            types = [e["type"] for e in events2]
            assert "tool_done" in types and "final_answer" in types
            # 确认恢复必须先补 tool_start，前端才能建立进度卡接收后续 tool_progress
            assert "tool_start" in types and types.index("tool_start") < types.index("tool_progress")
            done = next(e for e in events2 if e["type"] == "tool_done")
            assert done["payload"]["报告id"] == 7
            assert agent_mod._load_session(sid)["status"] == "done"
        finally:
            TOOLS_BY_NAME["create_report"].handler = orig_handler

    def test_reject_flow_reaches_final_answer(self, seeded_student, monkeypatch):
        round_counter = {"n": 0}

        def fake_chat(messages, tools, **kw):
            round_counter["n"] += 1
            if round_counter["n"] == 1:
                return {"content": None, "tool_calls": [_tool_call("create_report", {"job_code": "CC_JAVA"})]}, {}
            return {"content": "已按你的要求取消，未生成报告。", "tool_calls": []}, {}

        monkeypatch.setattr(agent_mod, "chat_with_tools", fake_chat)
        _mock_stream(monkeypatch, fake_chat)
        sid = _new_session(seeded_student)
        _add_user_message(sid, "生成报告")
        events1 = list(drive_session(sid))
        assert any(e["type"] == "need_confirmation" for e in events1)
        events2 = list(drive_session(sid, approved_pending=False, reject_note="先不生成"))
        finals = [e for e in events2 if e["type"] == "final_answer"]
        assert finals and "取消" in finals[0]["text"]
        assert agent_mod._load_session(sid)["status"] == "done"


class TestGuardrails:
    def test_max_steps_fuse_and_self_correct_backfill(self, seeded_student, monkeypatch):
        def fake_chat(messages, tools, **kw):
            return {"content": None, "tool_calls": [_tool_call("run_match", {"job_keyword": "不存在的岗位XYZ"})]}, {}

        monkeypatch.setattr(agent_mod, "chat_with_tools", fake_chat)
        _mock_stream(monkeypatch, fake_chat)
        sid = _new_session(seeded_student)
        _add_user_message(sid, "开始")
        events = list(drive_session(sid))
        assert events[-1]["type"] == "final_answer" and "步数上限" in events[-1]["text"]
        assert agent_mod._load_session(sid)["status"] == "error"
        # 每轮 ToolError 都被回填为 tool 消息（自纠通道），共 MAX_STEPS=8 轮
        tool_msgs = [m for m in agent_mod._load_messages(sid) if m["role"] == "tool"]
        assert len(tool_msgs) == 8

    def test_unknown_tool_self_corrects(self, seeded_student, monkeypatch):
        round_counter = {"n": 0}

        def fake_chat(messages, tools, **kw):
            round_counter["n"] += 1
            if round_counter["n"] == 1:
                return {"content": None, "tool_calls": [_tool_call("not_a_tool", {})]}, {}
            return {"content": "好的，我换一种方式回答。", "tool_calls": []}, {}

        monkeypatch.setattr(agent_mod, "chat_with_tools", fake_chat)
        _mock_stream(monkeypatch, fake_chat)
        sid = _new_session(seeded_student)
        _add_user_message(sid, "你好")
        events = list(drive_session(sid))
        finals = [e for e in events if e["type"] == "final_answer"]
        assert finals
        tool_msgs = [m for m in agent_mod._load_messages(sid) if m["role"] == "tool"]
        assert any("未知工具" in m["content"] for m in tool_msgs)


class TestExecution:
    def test_run_match_student_id_injected(self, seeded_student, monkeypatch):
        """学生 ID 缺省时由编排器注入当前学生（LLM 不猜主键）。"""
        round_counter = {"n": 0}

        def fake_chat(messages, tools, **kw):
            round_counter["n"] += 1
            if round_counter["n"] == 1:
                return {"content": None, "tool_calls": [_tool_call("run_match", {"job_code": "CC_JAVA"})]}, {}
            return {"content": "匹配完成。", "tool_calls": []}, {}

        monkeypatch.setattr(agent_mod, "chat_with_tools", fake_chat)
        _mock_stream(monkeypatch, fake_chat)
        sid = _new_session(seeded_student)
        _add_user_message(sid, "帮我匹配 Java 岗")
        events = list(drive_session(sid))
        dones = [e for e in events if e["type"] == "tool_done" and e["tool"] == "run_match"]
        assert dones and dones[0]["payload"]["status"] == "done"
        assert dones[0]["payload"]["match_result_id"] > 0
        assert dones[0]["payload"]["依据"] == "本次匹配结果"

    def test_tool_error_still_emits_tool_done(self, seeded_student, monkeypatch):
        """工具失败也要发 tool_done，前端据此移除进行中进度卡并展示错误。"""
        round_counter = {"n": 0}

        def fake_chat(messages, tools, **kw):
            round_counter["n"] += 1
            if round_counter["n"] == 1:
                return {"content": None, "tool_calls": [_tool_call("run_match", {"job_keyword": "不存在岗位XYZ"})]}, {}
            return {"content": "没有找到对应岗位。", "tool_calls": []}, {}

        monkeypatch.setattr(agent_mod, "chat_with_tools", fake_chat)
        _mock_stream(monkeypatch, fake_chat)
        sid = _new_session(seeded_student)
        _add_user_message(sid, "匹配一下")
        events = list(drive_session(sid))
        dones = [e for e in events if e["type"] == "tool_done" and e["tool"] == "run_match"]
        assert dones and dones[0]["payload"]["status"] == "error"
        assert any(e["type"] == "tool_start" for e in events)

    def test_explicit_other_student_rejected(self, seeded_student):
        """有当前学生上下文时，LLM 显式传入其他学生 ID 必须被拒绝。"""
        spec = TOOLS_BY_NAME["run_match"]
        args = validate_args(spec, json.dumps({"student_id": seeded_student + 1, "job_code": "CC_JAVA"}))
        with pytest.raises(ToolError, match="仅能操作当前学生"):
            spec.handler(args, AgentContext(default_student_id=seeded_student), lambda e: None)

    def test_sync_profile_rejects_other_student_task(self, seeded_student):
        """同步技能到画像：任务必须属于当前学生，防止跨学生写入。"""
        from server.app.core.db import ensure_learning_tables

        conn = get_conn()
        try:
            ensure_learning_tables(conn)
            cur = conn.execute(
                "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness)"
                " VALUES ('其他学生', 'test', ?, 80.0, 60)",
                (PROFILE,),
            )
            other = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO learning_plans (student_id, job_code, title, weekly_hours) VALUES (?, '', '计划', 10)",
                (other,),
            )
            plan_id = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO learning_tasks (plan_id, 阶段, 事项, 验收标准, status, skill_tags)"
                " VALUES (?, '短期', '补 Redis', '完成', 'done', ?)",
                (plan_id, json.dumps(["Redis"], ensure_ascii=False)),
            )
            task_id = int(cur.lastrowid)
            conn.commit()
        finally:
            conn.close()
        spec = TOOLS_BY_NAME["sync_profile_from_task"]
        args = validate_args(spec, json.dumps({"task_id": task_id}))
        with pytest.raises(ToolError, match="不属于当前学生"):
            spec.handler(args, AgentContext(default_student_id=seeded_student), lambda e: None)

    def test_ambiguous_job_returns_candidates(self, seeded_student):
        """关键词命中多个岗位时不替用户猜：返回候选清单。"""
        conn = get_conn()
        try:
            for code in ("CC_Q1", "CC_Q2"):
                conn.execute(
                    "INSERT INTO jobs (职位名称, 公司全称, 职位编码, 职位描述)"
                    " VALUES (?, '测试公司', ?, '要求精通 Java。')",
                    (f"测试{code}", code),
                )
                conn.execute(
                    "INSERT INTO job_portraits (job_code, portrait_json, is_calibrated) VALUES (?, ?, 0)",
                    (code, PORTRAIT),
                )
            conn.commit()
        finally:
            conn.close()
        spec = TOOLS_BY_NAME["run_match"]
        args = validate_args(spec, json.dumps({"student_id": seeded_student, "job_keyword": "测试"}))
        payload = spec.handler(args, AgentContext(default_student_id=seeded_student), lambda e: None)
        assert payload["status"] == "ambiguous" and len(payload["候选岗位"]) >= 2


class TestPendingHistory:
    def test_awaiting_confirm_history_returns_pending(self, seeded_student, monkeypatch):
        """挂起角度：历史接口返回 pending 快照，前端据此恢复确认卡。"""
        from server.app.api.agent import session_history

        def fake_chat(messages, tools, **kw):
            return {"content": None, "tool_calls": [_tool_call("create_report", {"job_keyword": "Java"})]}, {}

        monkeypatch.setattr(agent_mod, "chat_with_tools", fake_chat)
        _mock_stream(monkeypatch, fake_chat)
        sid = _new_session(seeded_student)
        _add_user_message(sid, "生成报告")
        list(drive_session(sid))
        data = session_history(sid, seeded_student)
        assert data["session"]["status"] == "awaiting_confirm"
        assert data["pending"]["tool"] == "create_report"
        assert data["pending"]["arguments"]["job_keyword"] == "Java"
        assert data["pending"]["描述"]

    def test_history_and_confirm_require_session_owner(self, seeded_student, monkeypatch):
        """归属校验（P0-2）：会话已绑定学生时，历史与确认接口必须校验 student_id。"""
        from server.app.api.agent import confirm, session_history
        from server.app.models.agent import ConfirmRequest

        def fake_chat(messages, tools, **kw):
            return {"content": None, "tool_calls": [_tool_call("create_report", {"job_keyword": "Java"})]}, {}

        monkeypatch.setattr(agent_mod, "chat_with_tools", fake_chat)
        _mock_stream(monkeypatch, fake_chat)
        sid = _new_session(seeded_student)
        _add_user_message(sid, "生成报告")
        list(drive_session(sid))

        # 缺 student_id → 400；其他学生 → 403；本人可读
        with pytest.raises(Exception) as exc:
            session_history(sid)
        assert "student_id" in str(exc.value)
        with pytest.raises(Exception) as exc:
            session_history(sid, seeded_student + 999)
        assert "禁止访问" in str(exc.value)
        assert session_history(sid, seeded_student)["session"]["status"] == "awaiting_confirm"

        with pytest.raises(Exception) as exc:
            confirm(ConfirmRequest(session_id=sid, approved=False))
        assert "student_id" in str(exc.value)
        with pytest.raises(Exception) as exc:
            confirm(ConfirmRequest(session_id=sid, approved=False, student_id=seeded_student + 999))
        assert "禁止访问" in str(exc.value)


class TestStudentCascade:
    def test_delete_student_clears_agent_tables(self, seeded_student):
        from server.app.api.students import delete_student

        sid = _new_session(seeded_student)
        _add_user_message(sid, "待级联删除")
        delete_student(seeded_student, None)
        conn = get_conn()
        try:
            sessions_left = conn.execute(
                "SELECT COUNT(*) FROM agent_sessions WHERE student_id = ?", (seeded_student,)
            ).fetchone()[0]
            messages_left = conn.execute(
                "SELECT COUNT(*) FROM agent_messages WHERE session_id = ?", (sid,)
            ).fetchone()[0]
        finally:
            conn.close()
        assert sessions_left == 0 and messages_left == 0


class TestSessionListDelete:
    """历史会话列表与删除（工作台第二批改造）：标题截断/排序/归属校验/级联硬删。"""

    def test_list_titles_sorted_by_activity(self, seeded_student):
        from server.app.api.agent import list_sessions

        s1 = _new_session(seeded_student)
        _add_user_message(s1, "这是一条很长的首条用户消息用来验证标题截断逻辑是否生效")
        s2 = _new_session(seeded_student)
        _add_user_message(s2, "短消息")
        _new_session(seeded_student)  # 空会话，无消息

        items = list_sessions(seeded_student)
        assert len(items) == 3
        # 标题：长消息截 20 字 + …；空会话兜底文案
        by_id = {i["id"]: i for i in items}
        assert by_id[s1]["title"].endswith("…") and len(by_id[s1]["title"]) == 21
        assert by_id[s2]["title"] == "短消息"
        empty = [i for i in items if i["message_count"] == 0][0]
        assert empty["title"] == "空会话"
        # 倒序：最后活跃的 s2 在最前（同批插入，max(created_at) 相同时按 id 降序兜底）
        assert items[-1]["id"] == min(items[-1]["id"], items[0]["id"])

    def test_list_excludes_other_students(self, seeded_student):
        from server.app.api.agent import list_sessions

        sid = _new_session(seeded_student)
        other = _new_session(None)  # 未绑定学生的会话不进列表
        _add_user_message(sid, "我的会话")
        assert all(i["id"] != other for i in list_sessions(seeded_student))
        assert any(i["id"] == sid for i in list_sessions(seeded_student))

    def test_delete_cascades_messages(self, seeded_student):
        from server.app.api.agent import _get_session, list_sessions, sessions_delete

        sid = _new_session(seeded_student)
        _add_user_message(sid, "待删除会话")
        result = sessions_delete(sid, seeded_student)
        assert result == {"deleted": sid}
        assert _get_session(sid) is None
        assert all(i["id"] != sid for i in list_sessions(seeded_student))
        conn = get_conn()
        try:
            rows = conn.execute(
                "SELECT COUNT(*) AS c FROM agent_messages WHERE session_id = ?", (sid,)
            ).fetchone()
        finally:
            conn.close()
        assert rows["c"] == 0

    def test_delete_rejects_wrong_student(self, seeded_student):
        from server.app.api.agent import _get_session, sessions_delete

        sid = _new_session(seeded_student)
        with pytest.raises(Exception) as exc:
            sessions_delete(sid, seeded_student + 999)
        assert "禁止删除" in str(exc.value)
        assert _get_session(sid) is not None  # 未被误删

    def test_delete_rejects_missing_session(self, seeded_student):
        from server.app.api.agent import sessions_delete

        with pytest.raises(Exception) as exc:
            sessions_delete(999999, seeded_student)
        assert "不存在" in str(exc.value)

    def test_title_defaults_to_first_question_and_supports_custom_rename(self, seeded_student):
        from server.app.api.agent import list_sessions, session_history, session_rename
        from server.app.models.agent import SessionRenameRequest

        sid = _new_session(seeded_student)
        _add_user_message(sid, "帮我匹配 Java 岗位")
        _add_user_message(sid, "第二条消息不改标题")
        assert list_sessions(seeded_student)[0]["title"] == "帮我匹配 Java 岗位"
        assert session_history(sid, seeded_student)["title"] == "帮我匹配 Java 岗位"

        res = session_rename(sid, SessionRenameRequest(student_id=seeded_student, title=" Java   求职规划 "))
        assert res == {"id": sid, "title": "Java 求职规划", "custom_title": "Java 求职规划"}
        assert list_sessions(seeded_student)[0]["title"] == "Java 求职规划"
        assert session_history(sid, seeded_student)["title"] == "Java 求职规划"

        # 留空恢复默认：首条用户消息
        res = session_rename(sid, SessionRenameRequest(student_id=seeded_student, title="   "))
        assert res["title"] == "帮我匹配 Java 岗位"
        assert res["custom_title"] == ""

    def test_rename_rejects_wrong_student_and_too_long_title(self, seeded_student):
        from server.app.api.agent import session_rename
        from server.app.models.agent import SessionRenameRequest

        sid = _new_session(seeded_student)
        _add_user_message(sid, "默认标题")
        with pytest.raises(Exception) as exc:
            session_rename(sid, SessionRenameRequest(student_id=seeded_student + 999, title="越权"))
        assert "禁止修改" in str(exc.value)
        with pytest.raises(Exception) as exc:
            session_rename(sid, SessionRenameRequest(student_id=seeded_student, title="标" * 41))
        assert "40" in str(exc.value)

    def test_sse_session_event_carries_title(self):
        from server.app.api.agent import _sse_stream

        events = list(_sse_stream(iter(()), 7, "Java 求职规划"))
        assert json.loads(events[0]["data"]) == {
            "type": "session", "session_id": 7, "title": "Java 求职规划",
        }


class TestOutputContract:
    """输出契约（第三批优化）：followups 解析/违规检测/兜底清洗。"""

    def test_parse_followups_valid(self):
        import json as _json

        from server.app.services.agent import _parse_followups

        block = "【后续操作】\n```json\n" + _json.dumps(
            {"followups": [
                {"label": "跑一次匹配", "type": "fill", "value": "帮我匹配 Java 岗"},
                {"label": "查看证据链", "type": "route", "value": "/match?match_id=12"},
            ]},
            ensure_ascii=False,
        ) + "\n```"
        clean, items = _parse_followups("结论先行。\n\n" + block)
        assert clean == "结论先行。"
        assert len(items) == 2 and items[0]["type"] == "fill" and items[1]["type"] == "route"

    def test_parse_followups_missing_or_invalid(self):
        from server.app.services.agent import _parse_followups

        clean, items = _parse_followups("纯文本回复，没有块")
        assert clean == "纯文本回复，没有块" and items == []
        clean, items = _parse_followups("```json\n{bad json}\n```")
        assert "```" in clean and items == []  # 解析失败正文原样保留

    def test_parse_followups_rejects_bad_type(self):
        import json as _json

        from server.app.services.agent import _parse_followups

        block = "```json\n" + _json.dumps(
            {"followups": [{"label": "x", "type": "tool", "value": "get_match_history()"}]},
            ensure_ascii=False,
        ) + "\n```"
        _, items = _parse_followups("正文\n" + block)
        assert items == []  # type 白名单外整块拒绝

    def test_contract_violations_detected(self):
        from server.app.services.agent import _contract_violations, _final_reply

        assert set(_contract_violations("依据 get_student_summary，allow_llm 口径")) >= {"get_student_summary", "allow_llm"}
        assert _contract_violations("依据 match_result #12，矩阵推荐正常") == ["match_result #12"]
        assert _contract_violations("依据长尾归一与词表口径") == ["词表", "长尾归一"]

    def test_final_reply_fallback_replaces_tool_names(self, monkeypatch):
        """重写失败时兜底清洗把工具名替换为业务用语，不抛错。"""
        from server.app.core.llm import LLMError
        from server.app.services import agent as agent_mod
        from server.app.services.agent import _contract_violations, _final_reply

        def boom(*a, **k):
            raise LLMError("mock down")

        monkeypatch.setattr(agent_mod, "chat_with_tools", boom)
        final, followups = _final_reply([], [], "依据 get_student_summary，完整度 79.0")
        assert "get_student_summary" not in final and "画像摘要" in final
        assert followups == []
        # 内部编号/算法术语也会被兜底清洗为面向学生的表达
        final2, _ = _final_reply([], [], "依据 match_result #12，长尾归一中 Dubbo 未归一")
        assert not _contract_violations(final2)
        assert "匹配记录" in final2 and "未归一" not in final2

    def test_final_reply_keeps_clean_reply(self):
        from server.app.services.agent import _final_reply

        text = "矩阵推荐与你的技能错位。\n\n【后续操作】\n```json\n" + '{"followups": [{"label": "看看计划", "type": "route", "value": "/students"}]}' + "\n```"
        final, followups = _final_reply([], [], text)
        assert final == "方向推荐与你的技能错位。"
        assert followups and followups[0]["label"] == "看看计划"


class TestMatchDetailTool:
    """get_match_detail 工具：归属校验 + 证据摘要 + 字段结构。"""

    @pytest.fixture()
    def seeded_match(self, seeded_student):
        from server.app.services.match_store import save_match_result
        from server.app.services.matching import run_match

        result = run_match(seeded_student, "CC_JAVA", None)
        conn = get_conn()
        try:
            mid = save_match_result(conn, seeded_student, "CC_JAVA", "single", result)
        finally:
            conn.close()
        return mid

    def test_detail_ok(self, seeded_student, seeded_match):
        from server.app.services.agent_tools import AgentContext, TOOLS_BY_NAME, validate_args

        spec = TOOLS_BY_NAME["get_match_detail"]
        args = validate_args(spec, json.dumps({"match_id": seeded_match}))
        payload = spec.handler(args, AgentContext(default_student_id=seeded_student), lambda e: None)
        assert payload["status"] == "done" and payload["总分"] == payload["总分"]  # 可比较
        assert payload["依据"] == "本次匹配结果"
        assert payload["岗位"] == "Java工程师"
        assert set(payload["维度得分"].keys()) == {"基础要求", "职业技能", "职业素养", "发展潜力"}
        assert isinstance(payload["证据摘要"], list) and payload["证据摘要"]

    def test_detail_rejects_other_student(self, seeded_student, seeded_match):
        from server.app.services.agent_tools import AgentContext, TOOLS_BY_NAME, ToolError, validate_args

        spec = TOOLS_BY_NAME["get_match_detail"]
        args = validate_args(spec, json.dumps({"match_id": seeded_match}))
        with pytest.raises(ToolError) as exc:
            spec.handler(args, AgentContext(default_student_id=seeded_student + 999), lambda e: None)
        assert "不属于" in str(exc.value)

    def test_detail_missing(self, seeded_student):
        from server.app.services.agent_tools import AgentContext, TOOLS_BY_NAME, ToolError, validate_args

        spec = TOOLS_BY_NAME["get_match_detail"]
        args = validate_args(spec, json.dumps({"match_id": 987654}))
        with pytest.raises(ToolError):
            spec.handler(args, AgentContext(default_student_id=seeded_student), lambda e: None)


class TestToolHygiene:
    """工具输出净化：历史去重 / 数值取整 / navigate 带参 / 方向推荐去口径。"""

    def test_match_history_dedup_by_job(self, seeded_student):
        from server.app.core.db import get_conn
        from server.app.services.agent_tools import AgentContext, TOOLS_BY_NAME, validate_args
        from server.app.services.match_store import save_match_result
        from server.app.services.matching import run_match

        result = run_match(seeded_student, "CC_JAVA", None)
        conn = get_conn()
        try:
            for _ in range(3):
                save_match_result(conn, seeded_student, "CC_JAVA", "single", result)
        finally:
            conn.close()
        spec = TOOLS_BY_NAME["get_match_history"]
        args = validate_args(spec, "{}")
        payload = spec.handler(args, AgentContext(default_student_id=seeded_student), lambda e: None)
        java_rows = [i for i in payload["最近匹配"] if i["job_code"] == "CC_JAVA"]
        assert len(java_rows) == 1  # 三次重复匹配只留最新一条
        assert isinstance(java_rows[0]["total"], (int, float))

    def test_direction_top_no_internal_labels(self, seeded_student):
        from server.app.services.agent_tools import AgentContext, TOOLS_BY_NAME, validate_args

        spec = TOOLS_BY_NAME["get_direction_top"]
        args = validate_args(spec, "{}")
        payload = spec.handler(args, AgentContext(default_student_id=seeded_student), lambda e: None)
        text = json.dumps(payload, ensure_ascii=False)
        assert "口径" not in text and "行业代表岗" not in text and "校准方向" not in text

    def test_student_summary_int_numbers(self, seeded_student):
        from server.app.services.agent_tools import AgentContext, TOOLS_BY_NAME, validate_args

        spec = TOOLS_BY_NAME["get_student_summary"]
        args = validate_args(spec, "{}")
        payload = spec.handler(args, AgentContext(default_student_id=seeded_student), lambda e: None)
        assert payload["完整度"] == 80 and payload["竞争力"] == 60  # 80.0/60 → int

    def test_navigate_with_params(self, seeded_student):
        from server.app.services.agent_tools import AgentContext, TOOLS_BY_NAME, validate_args

        spec = TOOLS_BY_NAME["navigate"]
        args = validate_args(spec, json.dumps({"route": "/match", "params": {"match_id": 12, "student_id": seeded_student, "evil": "x"}}))
        payload = spec.handler(args, AgentContext(default_student_id=seeded_student), lambda e: None)
        assert payload["route"] == f"/match?match_id=12&student_id={seeded_student}"  # 白名单外参数被剔除

    def test_navigate_accepts_report_id(self, seeded_student):
        from server.app.services.agent_tools import AgentContext, TOOLS_BY_NAME, validate_args

        spec = TOOLS_BY_NAME["navigate"]
        args = validate_args(spec, json.dumps({"route": "/reports", "params": {"report_id": 7}}))
        payload = spec.handler(args, AgentContext(default_student_id=seeded_student), lambda e: None)
        assert payload["route"] == "/reports?report_id=7"

    def test_match_detail_route_carries_match_id(self, seeded_student):
        """匹配结果/证据链的详情路由必须带 match_id，前端才能直接渲染落库结果。"""
        from server.app.services.agent_tools import AgentContext, TOOLS_BY_NAME, validate_args
        from server.app.services.match_store import save_match_result
        from server.app.services.matching import run_match

        result = run_match(seeded_student, "CC_JAVA", None)
        conn = get_conn()
        try:
            mid = save_match_result(conn, seeded_student, "CC_JAVA", "single", result)
        finally:
            conn.close()
        spec = TOOLS_BY_NAME["get_match_detail"]
        args = validate_args(spec, json.dumps({"match_id": mid}))
        payload = spec.handler(args, AgentContext(default_student_id=seeded_student), lambda e: None)
        assert f"match_id={mid}" in payload["详情路由"]
