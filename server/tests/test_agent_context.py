# -*- coding: utf-8 -*-
"""阶段 B：Agent 上下文治理（滚动摘要/按轮次裁剪）与会话质量观测测试。"""

import json

import pytest

from server.app.api.agent import _add_user_message, _new_session
from server.app.core.db import get_conn
from server.app.services import agent as agent_mod
from server.app.services.agent import (
    SessionSummary,
    _compact_context,
    _group_turns,
    _load_message_rows,
    _load_messages,
    drive_session,
)


def _seed_student():
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness)"
            " VALUES ('测试学生', 'test', ?, 80.0, 60)",
            (json.dumps({"姓名": "测试学生", "专业技能": ["Java：熟练"]}, ensure_ascii=False),),
        )
        conn.commit()
        return int(cur.lastrowid)
    finally:
        conn.close()


def _seed_turns(sid, n_turns=3):
    """写入 n 个完整轮次（每轮 user + assistant 文本），返回全部消息 id。"""
    for i in range(n_turns):
        _add_user_message(sid, f"第{i + 1}轮问题")
        agent_mod._add_message(sid, "assistant", content=f"第{i + 1}轮回答")
    return [r["id"] for r in _load_message_rows(sid)]


def test_group_turns_keeps_tool_pair_in_same_turn():
    rows = [
        {"id": 1, "role": "user", "content": "查匹配"},
        {"id": 2, "role": "assistant", "content": "", "tool_args": json.dumps([{"id": "c1", "name": "x", "arguments": "{}"}])},
        {"id": 3, "role": "tool", "tool_result": json.dumps({"tool_call_id": "c1", "content": "{}"})},
        {"id": 4, "role": "assistant", "content": "结果如下"},
        {"id": 5, "role": "user", "content": "下一轮"},
    ]
    groups = _group_turns(rows)
    assert [len(g) for g in groups] == [4, 1]
    assert groups[0][1]["role"] == "assistant" and groups[0][2]["role"] == "tool"


def test_compact_context_summarizes_old_turns_and_keeps_raw(monkeypatch):
    sid = _new_session(_seed_student())
    ids = _seed_turns(sid, 3)
    monkeypatch.setattr(agent_mod, "SUMMARY_TRIGGER_MESSAGES", 4)
    monkeypatch.setattr(agent_mod, "SUMMARY_KEEP_TURNS", 2)
    calls = []

    def fake_chat_json(prompt, model_cls, **kw):
        calls.append(prompt)
        return SessionSummary(summary="前一轮用户询问匹配结果，助手已答复。"), {}

    monkeypatch.setattr(agent_mod, "chat_json", fake_chat_json)
    session = agent_mod._load_session(sid)
    summary, upto = _compact_context(sid, session)

    assert summary.startswith("前一轮")
    assert calls and "第1轮问题" in calls[0]
    # 摘要边界落在第 1 个完整轮次末尾，不拆散轮次
    assert upto == ids[1]
    updated = agent_mod._load_session(sid)
    assert updated["summary"] == summary
    assert updated["summary_upto_id"] == upto
    # 原文不删除（审计可回放）
    assert len(_load_messages(sid)) == 6
    # 摘要后窗口只保留最近 2 轮
    window = _load_messages(sid, after_id=upto)
    assert [m["content"] for m in window] == ["第2轮问题", "第2轮回答", "第3轮问题", "第3轮回答"]


def test_compact_context_keeps_original_when_summary_fails(monkeypatch):
    sid = _new_session(_seed_student())
    _seed_turns(sid, 3)
    monkeypatch.setattr(agent_mod, "SUMMARY_TRIGGER_MESSAGES", 4)
    monkeypatch.setattr(agent_mod, "SUMMARY_KEEP_TURNS", 2)

    def boom(*args, **kwargs):
        raise RuntimeError("llm down")

    monkeypatch.setattr(agent_mod, "chat_json", boom)
    session = agent_mod._load_session(sid)
    summary, upto = _compact_context(sid, session)
    assert summary == "" and upto == 0
    assert agent_mod._load_session(sid)["summary_upto_id"] == 0


def test_drive_session_uses_summary_window_in_prompt(monkeypatch):
    sid = _new_session(_seed_student())
    _seed_turns(sid, 3)
    monkeypatch.setattr(agent_mod, "SUMMARY_TRIGGER_MESSAGES", 4)
    monkeypatch.setattr(agent_mod, "SUMMARY_KEEP_TURNS", 2)
    monkeypatch.setattr(
        agent_mod, "chat_json",
        lambda prompt, model_cls, **kw: (SessionSummary(summary="历史摘要ABC"), {}),
    )
    captured = {}

    def fake_stream(messages, tools, **kw):
        captured["messages"] = messages
        yield {"type": "completed", "message": {"role": "assistant", "content": "好的"}, "usage": {}}

    monkeypatch.setattr(agent_mod, "chat_with_tools_stream", fake_stream)
    events = list(drive_session(sid))
    assert events[-1]["type"] == "final_answer"
    msgs = captured["messages"]
    assert "历史摘要ABC" in msgs[0]["content"]
    contents = [m.get("content") for m in msgs[1:] if m.get("role") == "user"]
    assert "第1轮问题" not in contents
    assert contents == ["第2轮问题", "第3轮问题"]


def test_drive_session_records_quality_metrics(monkeypatch):
    sid = _new_session(_seed_student())
    rounds = {"n": 0}

    def fake_stream(messages, tools, **kw):
        rounds["n"] += 1
        if rounds["n"] == 1:
            call = {
                "id": "call_x", "type": "function",
                "function": {"name": "get_unknown_tool", "arguments": "{}"},
            }
            yield {"type": "completed", "message": {"role": "assistant", "content": None, "tool_calls": [call]}, "usage": {}}
        else:
            yield {"type": "completed", "message": {"role": "assistant", "content": "完成"}, "usage": {}}

    monkeypatch.setattr(agent_mod, "chat_with_tools_stream", fake_stream)
    _add_user_message(sid, "测试")
    events = list(drive_session(sid))
    assert events[-1]["type"] == "final_answer"
    session = agent_mod._load_session(sid)
    assert session["steps"] == 2
    assert session["tool_failures"] == 1
    assert session["elapsed_ms"] >= 0
    assert session["rewrite_count"] == 0


def test_drive_session_counts_contract_rewrite(monkeypatch):
    sid = _new_session(_seed_student())
    _add_user_message(sid, "测试")

    def fake_stream(messages, tools, **kw):
        yield {"type": "completed", "message": {"role": "assistant", "content": "我调用了 get_student_summary 查询"}, "usage": {}}

    monkeypatch.setattr(agent_mod, "chat_with_tools_stream", fake_stream)
    monkeypatch.setattr(
        agent_mod, "chat_with_tools",
        lambda messages, schemas: ({"content": "已查询你的画像", "tool_calls": []}, {}),
    )
    events = list(drive_session(sid))
    assert events[-1]["type"] == "final_answer"
    assert "get_student_summary" not in events[-1]["text"]
    assert agent_mod._load_session(sid)["rewrite_count"] == 1
