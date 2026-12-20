# -*- coding: utf-8 -*-
"""LLM 工具调用降级链路测试：deepseek-flash 为主，主服务失败后降级 DashScope qwen-plus。"""

import json

import pytest

import server.app.core.llm as llm


@pytest.fixture(autouse=True)
def _env_and_no_sleep(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-deepseek")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-dashscope")
    monkeypatch.setattr(llm.time, "sleep", lambda *_: None)


class _FakeResponse:
    def __init__(self, data):
        self._data = data

    def raise_for_status(self):
        return None

    def json(self):
        return self._data


class _FakeStreamResponse:
    def __init__(self, lines, error_after_lines=None):
        self._lines = lines
        self._error_after_lines = error_after_lines

    def raise_for_status(self):
        return None

    def iter_lines(self):
        for line in self._lines:
            yield line
        if self._error_after_lines is not None:
            raise self._error_after_lines


class _FakeStreamCtx:
    def __init__(self, response=None, enter_error=None):
        self._response = response
        self._enter_error = enter_error

    def __enter__(self):
        if self._enter_error is not None:
            raise self._enter_error
        return self._response

    def __exit__(self, *args):
        return False


def _ok_tool_response(content="", tool_calls=None):
    message = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {"choices": [{"message": message}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


def _tool_call_line(name="get_student_summary", arguments='{"student_id": 5}'):
    chunk = {
        "choices": [{
            "delta": {"tool_calls": [{
                "index": 0, "id": "call_9",
                "function": {"name": name, "arguments": arguments},
            }]},
        }],
    }
    return "data: " + json.dumps(chunk, ensure_ascii=False)


def _usage_line():
    return "data: " + json.dumps({"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 4}})


def test_chat_with_tools_falls_back_to_dashscope(monkeypatch):
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append(json)
        if len(calls) <= 3:
            raise llm.httpx.ConnectError("deepseek down")
        return _FakeResponse(_ok_tool_response(tool_calls=[{
            "id": "call_1", "type": "function",
            "function": {"name": "get_student_summary", "arguments": "{}"},
        }]))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    message, usage = llm.chat_with_tools(
        [{"role": "user", "content": "hi"}],
        [{"type": "function", "function": {"name": "get_student_summary", "parameters": {}}}],
    )

    assert message["tool_calls"][0]["function"]["name"] == "get_student_summary"
    assert usage["provider"] == "dashscope"
    assert usage["model"] == "qwen-plus"
    assert usage["fallback"] is True
    assert len(calls) == 4
    assert calls[0]["model"] == "deepseek-flash"
    assert "thinking" in calls[0]
    assert calls[3]["model"] == "qwen-plus"
    assert "thinking" not in calls[3]


def test_chat_with_tools_primary_success_no_fallback(monkeypatch):
    calls = []

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append(json)
        return _FakeResponse(_ok_tool_response(content="ok"))

    monkeypatch.setattr(llm.httpx, "post", fake_post)
    message, usage = llm.chat_with_tools([{"role": "user", "content": "hi"}], [])

    assert message["content"] == "ok"
    assert usage["provider"] == "deepseek"
    assert usage["fallback"] is False
    assert len(calls) == 1


def test_stream_falls_back_when_primary_fails_before_delta(monkeypatch):
    calls = []

    def fake_stream(method, url, headers=None, json=None, timeout=None):
        calls.append(json)
        if len(calls) <= 3:
            return _FakeStreamCtx(enter_error=llm.httpx.ConnectError("deepseek down"))
        return _FakeStreamCtx(_FakeStreamResponse([
            _tool_call_line(),
            _usage_line(),
            "data: [DONE]",
        ]))

    monkeypatch.setattr(llm.httpx, "stream", fake_stream)
    events = list(llm.chat_with_tools_stream(
        [{"role": "user", "content": "hi"}],
        [{"type": "function", "function": {"name": "get_student_summary", "parameters": {}}}],
    ))

    completed = [e for e in events if e["type"] == "completed"]
    assert len(completed) == 1
    usage = completed[0]["usage"]
    assert usage["provider"] == "dashscope"
    assert usage["model"] == "qwen-plus"
    assert usage["fallback"] is True
    call = completed[0]["message"]["tool_calls"][0]
    assert call["function"]["name"] == "get_student_summary"
    assert call["function"]["arguments"] == '{"student_id": 5}'
    assert len(calls) == 4
    assert calls[0]["model"] == "deepseek-flash"
    assert calls[3]["model"] == "qwen-plus"
    assert calls[3]["stream"] is True


def test_stream_emitted_then_broken_raises_without_fallback(monkeypatch):
    calls = []
    text_line = "data: " + json.dumps({"choices": [{"delta": {"content": "你好"}}]}, ensure_ascii=False)

    def fake_stream(method, url, headers=None, json=None, timeout=None):
        calls.append(json)
        return _FakeStreamCtx(_FakeStreamResponse([text_line], error_after_lines=llm.httpx.ReadError("drop")))

    monkeypatch.setattr(llm.httpx, "stream", fake_stream)
    with pytest.raises(llm.LLMError, match="流式响应中断"):
        list(llm.chat_with_tools_stream([{"role": "user", "content": "hi"}], []))
    assert len(calls) == 1
