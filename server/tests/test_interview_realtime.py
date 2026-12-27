# -*- coding: utf-8 -*-
"""实时语音面试：票据鉴权 / WebSocket 协议 / 状态机 / 打断 / 降级 / 落库测试。"""

import asyncio
import json
import time
from contextlib import suppress

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from server.app.core import realtime_ticket
from server.app.core.db import get_conn
from server.app.core.realtime_ticket import TicketError, issue_ticket, reset_used_tickets, verify_ticket
from server.app.core.redact import redact
from server.app.models.interview import (
    AnswerFeedback,
    DimensionEvaluation,
    InterviewEvaluation,
    InterviewQuestion,
)
from server.app.services import interview as interview_mod
from server.app.services import voice_provider
from server.app.services.interview import (
    SKIPPED_ANSWER,
    create_session,
    ensure_interview_tables,
    finish_session,
    submit_answer,
)
from server.app.services.interview_realtime import RealtimeCall
from server.app.services import interview_realtime as realtime_mod

ANSWER = "我熟悉 Java 集合与并发，做过订单系统优化，响应时间从 500ms 降到 200ms。"
ANSWER2 = "项目里我负责 MySQL 索引优化，把慢查询从 2 秒降到 300 毫秒。"


# ---------- 夹具与 Mock ----------


@pytest.fixture()
def seeded(monkeypatch):
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness)"
            " VALUES ('通话学生', 'resume', ?, 85.0, 70)",
            (json.dumps({
                "姓名": "通话学生", "学历": "本科", "专业": "软件工程",
                "专业技能": ["Java：熟练", "MySQL：熟悉"],
                "项目经历": ["订单系统：负责后端接口优化"],
                "实习经历": [],
            }, ensure_ascii=False),),
        )
        student_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO jobs (职位名称, 公司全称, 职位编码, 职位描述)"
            " VALUES ('Java工程师', '测试公司', 'CC_JAVA', '要求熟悉 Java、Spring Boot 与 MySQL。')"
        )
        conn.execute(
            "INSERT INTO job_portraits (job_code, portrait_json, is_calibrated)"
            " VALUES ('CC_JAVA', ?, 1)",
            (json.dumps({"专业技能": ["Java：熟悉", "MySQL：熟悉"]}, ensure_ascii=False),),
        )
        rcur = conn.execute(
            "INSERT INTO reports (student_id, job_code, title, content_json, completeness_json)"
            " VALUES (?, 'CC_JAVA', '报告', ?, '{}')",
            (student_id, json.dumps({"职业目标与路径": {"目标岗位": "Java工程师"}}, ensure_ascii=False)),
        )
        report_id = int(rcur.lastrowid)
        conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness)"
            " VALUES ('其他学生', 'form', '{}', 50.0, 50)"
        )
        other_id = int(conn.execute("SELECT MAX(id) FROM students").fetchone()[0])
        conn.commit()
        return {"student_id": student_id, "other_id": other_id, "report_id": report_id}
    finally:
        conn.close()


def _fake_llm(stats: dict | None = None, question_delay: float = 0.0):
    counter = {"n": 0}
    stats = stats if stats is not None else {"question": 0, "feedback": 0, "eval": 0}

    def fake_chat_json(prompt, model_cls, **kw):
        if model_cls is InterviewQuestion:
            if question_delay:
                time.sleep(question_delay)
            counter["n"] += 1
            stats["question"] += 1
            return InterviewQuestion(
                reaction="开场白：我们开始吧。" if counter["n"] == 1 else f"你提到第 {counter['n'] - 1} 题的要点，我们继续。",
                question=f"第 {counter['n']} 题：请结合项目谈谈你的实现？",
                question_type="项目",
                focus="Java",
                is_followup=counter["n"] > 1,
            ), {}
        if model_cls is AnswerFeedback:
            stats["feedback"] += 1
            return AnswerFeedback(
                comment="回答覆盖了基本流程，可补充异常与量化结果。",
                hits=["提到并发与优化"],
                missed=["缺少边界条件"],
                tip="按背景-难点-方案-结果组织回答。",
            ), {}
        if model_cls is InterviewEvaluation:
            stats["eval"] += 1
            return InterviewEvaluation(
                dimensions=[
                    {"dimension": "专业准确性", "score": 80, "comment": "技术点回答到位",
                     "evidence_quote": "熟悉 Java 集合与并发", "evidence_turn": 1},
                    {"dimension": "项目深度", "score": 70, "comment": "有量化结果",
                     "evidence_quote": "响应时间从 500ms 降到 200ms", "evidence_turn": 1},
                    {"dimension": "表达结构", "score": 60, "comment": "结构清晰",
                     "evidence_quote": "订单系统优化", "evidence_turn": 1},
                    {"dimension": "岗位契合度", "score": 75, "comment": "贴合岗位",
                     "evidence_quote": "订单系统优化", "evidence_turn": 1},
                ],
                overall_score=99,
                summary="整体表现中等偏上。",
                strengths=["项目有量化结果"],
                weaknesses=["系统性表达不足"],
                weak_skills=["Redis"],
                next_steps=["补充 Redis 缓存实践"],
                question_guidance=[
                    {"seq": 1, "reference_answer": "先讲整体流程，再讲异常与回滚。", "key_points": ["事务边界"], "sources": []}
                ],
            ), {}
        raise AssertionError(f"unexpected model_cls: {model_cls}")

    return fake_chat_json


class FakeAsrStream(voice_provider.AsrStream):
    def __init__(self, loop, env):
        super().__init__(loop)
        self.env = env
        self.pushed: list[bytes] = []
        self.opened = False
        self.finished = 0
        self.cancelled = 0
        self._text = ""

    async def open(self) -> None:
        if self.env.asr_open_error:
            raise voice_provider.VoiceProviderError("asr down")
        self.opened = True

    def push(self, pcm16: bytes) -> None:
        if not self.opened:
            raise voice_provider.VoiceProviderError("not opened")
        self.pushed.append(pcm16)
        self.queue.put_nowait(voice_provider.AsrEvent("partial", "正在识别"))

    async def finish(self) -> str:
        self.finished += 1
        self._text = self.env.asr_texts.pop(0) if self.env.asr_texts else ""
        if self._text:
            self.queue.put_nowait(voice_provider.AsrEvent("final", self._text))
        self.queue.put_nowait(voice_provider.AsrEvent("done"))
        return self._text

    async def cancel(self) -> None:
        self.cancelled += 1

    def result_text(self) -> str:
        return self._text


class FakeTtsStream(voice_provider.TtsStream):
    def __init__(self, loop, env):
        super().__init__(loop)
        self.env = env
        self.text = ""
        self.cancelled = False
        self.warmed = False
        self._task = None

    async def warmup(self) -> None:
        self.warmed = True
        self.env.warmups.append(self)

    async def start(self, text: str) -> None:
        self.text = text
        if self.env.tts_start_error:
            raise voice_provider.VoiceProviderError("tts down")
        self._task = asyncio.create_task(self._produce())

    async def _produce(self) -> None:
        try:
            for i, chunk in enumerate(self.env.tts_chunks):
                if self.env.tts_delay:
                    await asyncio.sleep(self.env.tts_delay)
                if self.env.tts_error_after is not None and i == self.env.tts_error_after:
                    self.queue.put_nowait(("error", "task failed"))
                    return
                self.queue.put_nowait(("audio", chunk))
            self.queue.put_nowait(("done", None))
        except asyncio.CancelledError:
            raise

    def begin_cancel(self) -> None:
        self.cancelled = True
        if self._task is not None and not self._task.done():
            self._task.cancel()

    async def cancel(self) -> None:
        self.begin_cancel()
        self.queue.put_nowait(("done", None))


class FakeVoiceEnv:
    def __init__(
        self,
        *,
        asr: bool = True,
        tts: bool = True,
        tts_chunks: list[bytes] | None = None,
        tts_delay: float = 0.0,
        tts_start_error: bool = False,
        tts_error_after: int | None = None,
        asr_texts: list[str] | None = None,
        asr_open_error: bool = False,
    ):
        self.asr_flag = asr
        self.tts_flag = tts
        self.tts_chunks = list(tts_chunks) if tts_chunks is not None else [b"\x01\x00" * 160, b"\x02\x00" * 160]
        self.tts_delay = tts_delay
        self.tts_start_error = tts_start_error
        self.tts_error_after = tts_error_after
        self.asr_texts = list(asr_texts) if asr_texts is not None else [ANSWER, ANSWER2, ANSWER, ANSWER2, ANSWER, ANSWER2]
        self.asr_open_error = asr_open_error
        self.tts_streams: list[FakeTtsStream] = []
        self.asr_streams: list[FakeAsrStream] = []
        self.warmups: list[FakeTtsStream] = []

    def new_asr(self, loop):
        stream = FakeAsrStream(loop, self)
        self.asr_streams.append(stream)
        return stream

    def new_tts(self, loop):
        stream = FakeTtsStream(loop, self)
        self.tts_streams.append(stream)
        return stream


def _patch_voice(monkeypatch, env: FakeVoiceEnv):
    monkeypatch.setattr(voice_provider, "new_asr", env.new_asr)
    monkeypatch.setattr(voice_provider, "new_tts", env.new_tts)
    monkeypatch.setattr(voice_provider, "asr_available", lambda: env.asr_flag)
    monkeypatch.setattr(voice_provider, "tts_available", lambda: env.tts_flag)


class FakeWS:
    """最小 WebSocket 替身：记录发送事件，接收队列由测试推送。"""

    def __init__(self):
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.sent_texts: list[dict] = []
        self.sent_bytes: list[bytes] = []
        self.closed = False

    async def receive(self):
        return await self.incoming.get()

    async def send_text(self, text: str):
        self.sent_texts.append(json.loads(text))

    async def send_bytes(self, data: bytes):
        self.sent_bytes.append(bytes(data))

    async def close(self, code: int = 1000):
        self.closed = True

    def push_json(self, payload: dict):
        self.incoming.put_nowait({"type": "websocket.receive", "text": json.dumps(payload, ensure_ascii=False)})

    def push_bytes(self, data: bytes):
        self.incoming.put_nowait({"type": "websocket.receive", "bytes": data})


async def _wait_event(ws: FakeWS, name: str, *, start: int = 0, timeout: float = 5.0, pred=None) -> dict:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        for m in ws.sent_texts[start:]:
            if m.get("event") == name and (pred is None or pred(m)):
                return m
        if loop.time() > deadline:
            events = [m.get("event") for m in ws.sent_texts]
            raise AssertionError(f"等待事件超时：{name}；已收到：{events}")
        await asyncio.sleep(0.01)


async def _wait_bytes(ws: FakeWS, count: int = 1, timeout: float = 5.0) -> None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while len(ws.sent_bytes) < count:
        if loop.time() > deadline:
            raise AssertionError("等待音频帧超时")
        await asyncio.sleep(0.01)


async def _start_call(sid: int, uid: int, *, feedback: bool = True):
    ws = FakeWS()
    call = RealtimeCall(ws, sid, uid, want_feedback=feedback)
    task = asyncio.create_task(call.run())
    return ws, call, task


async def _stop_call(ws: FakeWS, task: asyncio.Task) -> None:
    ws.incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})
    with suppress(asyncio.CancelledError, Exception):
        await asyncio.wait_for(task, timeout=3)


def _make_session(seeded, monkeypatch, *, stats: dict | None = None, question_delay: float = 0.0) -> int:
    monkeypatch.setattr(interview_mod, "chat_json", _fake_llm(stats=stats, question_delay=question_delay))
    data = create_session(seeded["student_id"], "CC_JAVA", "technical")
    return int(data["session_id"])


# ---------- 票据与鉴权 ----------


def test_ticket_issue_verify_expire_tamper_replay(monkeypatch):
    reset_used_tickets()
    monkeypatch.setenv("APP_SECRET", "unit-test-secret")
    ticket = issue_ticket(12, 34, engine="cascaded", feedback=True)
    claims = verify_ticket(ticket)
    assert claims["sid"] == 12 and claims["uid"] == 34 and claims["fb"] is True
    # 重放拒绝
    with pytest.raises(TicketError):
        verify_ticket(ticket)
    # 过期
    expired = issue_ticket(12, 34, now=1000, ttl=60)
    with pytest.raises(TicketError, match="过期"):
        verify_ticket(expired, now=1061)
    # 篡改
    body, sig = ticket.split(".")
    with pytest.raises(TicketError):
        verify_ticket(f"{body}.{sig[:-2]}xx")
    with pytest.raises(TicketError):
        verify_ticket("not-a-ticket")


def test_ticket_api_and_realtime_rejects(seeded, monkeypatch):
    from server.app.main import app

    stats = {"question": 0, "feedback": 0, "eval": 0}
    monkeypatch.setattr(interview_mod, "chat_json", _fake_llm(stats=stats))
    data = create_session(seeded["student_id"], "CC_JAVA", "technical")
    sid = data["session_id"]
    uid = seeded["student_id"]
    reset_used_tickets()
    monkeypatch.setenv("APP_SECRET", "unit-test-secret")
    monkeypatch.setattr(voice_provider, "capabilities", lambda: {
        "engine": "cascaded", "available": True, "asr": True, "tts": True,
        "partial_asr": True, "streaming_tts": True, "barge_in": True, "e2e": False,
    })
    client = TestClient(app)
    caps = client.get("/api/interview/realtime-capabilities")
    assert caps.status_code == 200 and caps.json()["engine"] == "cascaded"

    resp = client.post(f"/api/interview/sessions/{sid}/realtime-ticket", params={"student_id": uid})
    assert resp.status_code == 200
    body = resp.json()
    assert body["ticket"] and body["ws_path"].startswith(f"/api/interview/sessions/{sid}/stream?ticket=")
    assert body["audio"]["input"]["sample_rate"] == 16000
    assert body["audio"]["output"]["sample_rate"] == 24000
    assert body["capabilities"]["available"] is True

    # 跨学生拒绝
    r_other = client.post(f"/api/interview/sessions/{sid}/realtime-ticket", params={"student_id": seeded["other_id"]})
    assert r_other.status_code == 403
    # 不存在会话
    r_missing = client.post("/api/interview/sessions/99999/realtime-ticket", params={"student_id": uid})
    assert r_missing.status_code == 404
    # 不支持的引擎
    r_engine = client.post(
        f"/api/interview/sessions/{sid}/realtime-ticket", params={"student_id": uid, "engine": "e2e"}
    )
    assert r_engine.status_code == 400

    # WS：无效票据
    with client.websocket_connect(f"/api/interview/sessions/{sid}/stream?ticket=bad") as ws:
        msg = ws.receive_json()
        assert msg["event"] == "error" and msg["code"] == "invalid_ticket"
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()

    # WS：票据与会话不匹配（拿 A 会话票据连 B 会话）
    other = create_session(seeded["student_id"], "CC_JAVA", "technical")
    other_sid = other["session_id"]
    ticket_a = issue_ticket(sid, uid)
    with client.websocket_connect(f"/api/interview/sessions/{other_sid}/stream?ticket={ticket_a}") as ws:
        msg = ws.receive_json()
        assert msg["event"] == "error" and msg["code"] == "invalid_ticket"
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()

    # 已结束会话不能再取票据
    monkeypatch.setattr(interview_mod, "chat_json", _fake_llm(stats=stats))
    submit_answer(sid, uid, ANSWER, 5)
    finish_session(sid, uid)
    r_finished = client.post(f"/api/interview/sessions/{sid}/realtime-ticket", params={"student_id": uid})
    assert r_finished.status_code == 400


# ---------- 主链路 ----------


def test_realtime_voice_turn_pipeline_and_finish(seeded, monkeypatch):
    env = FakeVoiceEnv()
    _patch_voice(monkeypatch, env)
    stats = {"question": 0, "feedback": 0, "eval": 0}
    sid = _make_session(seeded, monkeypatch, stats=stats)
    uid = seeded["student_id"]

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        q1 = await _wait_event(ws, "question")
        assert q1["seq"] == 1 and "第 1 题" in q1["question"]
        end1 = await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 1)
        assert end1["fallback"] is False
        assert len(ws.sent_bytes) >= 2
        ws.push_json({"event": "playback_done", "seq": 1})
        listening = await _wait_event(
            ws, "session_state", pred=lambda m: m.get("phase") == "listening" and m.get("asr") is True
        )
        assert listening["seq"] == 1
        # 发送音频帧 + 说完
        ws.push_bytes(b"\x01\x02" * 1600)
        await _wait_event(ws, "asr_partial")
        ws.push_json({"event": "speech_end"})
        final = await _wait_event(ws, "asr_final")
        assert final["text"] == ANSWER and final["duration_ms"] >= 0
        saved = await _wait_event(ws, "turn_saved")
        assert saved["seq"] == 1 and saved["answered"] == 1 and saved["total"] == 6 and saved["skipped"] is False
        q2 = await _wait_event(ws, "question", pred=lambda m: m.get("seq") == 2)
        assert "第 2 题" in q2["question"]
        fb = await _wait_event(ws, "feedback", pred=lambda m: m.get("seq") == 1)
        assert fb["feedback"]["comment"]
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 2)
        ws.push_json({"event": "playback_done", "seq": 2})
        # 挂断评估
        ws.push_json({"event": "finish"})
        ev = await _wait_event(ws, "evaluation_ready", timeout=8)
        assert ev["session"]["status"] == "finished"
        assert ev["session"]["evaluation"]["overall_score"] == 71
        await _stop_call(ws, task)

    asyncio.run(scenario())

    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT seq, answer_text, duration_s, answer_source, meta_json, skipped FROM interview_turns"
            " WHERE session_id = ? ORDER BY seq",
            (sid,),
        ).fetchall()
        assert rows[0]["answer_text"] == ANSWER
        assert rows[0]["answer_source"] == "voice"
        assert "cascaded" in rows[0]["meta_json"]
        assert rows[0]["skipped"] == 0
        srow = conn.execute("SELECT voice_engine, status FROM interview_sessions WHERE id = ?", (sid,)).fetchone()
        assert srow["voice_engine"] == "cascaded" and srow["status"] == "finished"
        # 反馈已异步落库
        assert rows[0]["seq"] == 1
        fbrow = conn.execute(
            "SELECT feedback_json FROM interview_turns WHERE session_id = ? AND seq = 1", (sid,)
        ).fetchone()
        assert "回答覆盖了基本流程" in (fbrow["feedback_json"] or "")
    finally:
        conn.close()
    assert stats["feedback"] >= 1 and stats["eval"] >= 1


def test_realtime_barge_in_keeps_same_question(seeded, monkeypatch):
    env = FakeVoiceEnv(tts_chunks=[b"\x01\x00" * 160] * 60, tts_delay=0.03)
    _patch_voice(monkeypatch, env)
    sid = _make_session(seeded, monkeypatch)
    uid = seeded["student_id"]

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        await _wait_event(ws, "question")
        await _wait_bytes(ws, 1)
        mark = len(ws.sent_texts)
        ws.push_json({"event": "interrupt"})
        listening = await _wait_event(
            ws, "session_state", start=mark, pred=lambda m: m.get("phase") == "listening"
        )
        assert listening["seq"] == 1
        assert env.tts_streams[0].cancelled is True
        # 打断后不应补发 audio_end（避免前端误判播报正常结束）
        assert not any(
            m.get("event") == "audio_end" and m.get("seq") == 1 for m in ws.sent_texts[mark:]
        )
        # 同一题继续作答：保存后进入第 2 题，不重新出第 1 题
        ws.push_bytes(b"\x01\x02" * 1600)
        ws.push_json({"event": "speech_end"})
        saved = await _wait_event(ws, "turn_saved", start=mark)
        assert saved["seq"] == 1
        qs = [m for m in ws.sent_texts if m.get("event") == "question"]
        assert [m["seq"] for m in qs].count(1) == 1
        await _wait_event(ws, "question", start=mark, pred=lambda m: m.get("seq") == 2)
        await _wait_event(ws, "audio_end", start=mark, pred=lambda m: m.get("seq") == 2)
        await _stop_call(ws, task)

    asyncio.run(scenario())


def test_realtime_waits_for_playback_done_before_listening(seeded, monkeypatch):
    env = FakeVoiceEnv()
    _patch_voice(monkeypatch, env)
    sid = _make_session(seeded, monkeypatch)
    uid = seeded["student_id"]

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        await _wait_event(ws, "question")
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 1)
        await asyncio.sleep(0.15)
        assert not any(
            m.get("event") == "session_state" and m.get("phase") == "listening"
            for m in ws.sent_texts
        )
        ws.push_json({"event": "playback_done", "seq": 1})
        listening = await _wait_event(
            ws, "session_state", pred=lambda m: m.get("phase") == "listening"
        )
        assert listening["seq"] == 1
        await _stop_call(ws, task)

    asyncio.run(scenario())


def test_realtime_manual_interrupt_during_playback_tail(seeded, monkeypatch):
    env = FakeVoiceEnv()
    _patch_voice(monkeypatch, env)
    sid = _make_session(seeded, monkeypatch)
    uid = seeded["student_id"]

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 1)
        mark = len(ws.sent_texts)
        ws.push_json({"event": "interrupt"})
        listening = await _wait_event(
            ws, "session_state", start=mark, pred=lambda m: m.get("phase") == "listening"
        )
        assert listening["seq"] == 1
        assert not any(
            m.get("event") == "audio_end" for m in ws.sent_texts[mark:]
        )
        await _stop_call(ws, task)

    asyncio.run(scenario())


def test_realtime_answer_guard_blocks_noise_transcript(seeded, monkeypatch):
    env = FakeVoiceEnv(asr_texts=["怎么不播了？", ANSWER])
    _patch_voice(monkeypatch, env)
    sid = _make_session(seeded, monkeypatch)
    uid = seeded["student_id"]

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 1)
        ws.push_json({"event": "playback_done", "seq": 1})
        await _wait_event(ws, "session_state", pred=lambda m: m.get("phase") == "listening")
        ws.push_bytes(b"\x01\x02" * 1200)
        ws.push_json({"event": "speech_end"})
        empty_final = await _wait_event(ws, "asr_final", pred=lambda m: m.get("text") == "")
        assert empty_final["duration_ms"] >= 0
        err = await _wait_event(ws, "error", pred=lambda m: m.get("code") == "asr_unusable")
        assert err["fallback"] == "text"
        assert not any(m.get("event") == "turn_saved" for m in ws.sent_texts)
        await _wait_event(ws, "session_state", pred=lambda m: m.get("phase") == "listening")
        await asyncio.sleep(0.05)
        ws.push_bytes(b"\x03\x04" * 1200)
        ws.push_json({"event": "speech_end"})
        final = await _wait_event(ws, "asr_final", pred=lambda m: m.get("text") == ANSWER)
        assert final["text"] == ANSWER
        saved = await _wait_event(ws, "turn_saved", pred=lambda m: m.get("seq") == 1)
        assert saved["answered"] == 1
        await _stop_call(ws, task)

    asyncio.run(scenario())
    conn = get_conn()
    try:
        meta = conn.execute(
            "SELECT meta_json FROM interview_turns WHERE session_id = ? AND seq = 1", (sid,)
        ).fetchone()[0]
        assert '"guard"' in meta and '"verdict": "valid"' in meta
    finally:
        conn.close()


def test_realtime_warm_connection_idle_discarded(seeded, monkeypatch):
    monkeypatch.setattr(realtime_mod, "TTS_WARM_IDLE_MAX", 0.01)
    env = FakeVoiceEnv()
    _patch_voice(monkeypatch, env)
    sid = _make_session(seeded, monkeypatch)
    uid = seeded["student_id"]

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 1)
        ws.push_json({"event": "playback_done", "seq": 1})
        await _wait_event(ws, "session_state", pred=lambda m: m.get("phase") == "listening")
        await asyncio.sleep(0.05)
        assert len(env.warmups) == 1
        ws.push_bytes(b"\x01\x02" * 1200)
        ws.push_json({"event": "speech_end"})
        await _wait_event(ws, "question", pred=lambda m: m.get("seq") == 2)
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 2)
        assert env.warmups[0].text == ""  # 过期预热连接不应被下一题复用
        await _stop_call(ws, task)

    asyncio.run(scenario())


def test_realtime_reaction_persisted_and_spoken(seeded, monkeypatch):
    env = FakeVoiceEnv()
    _patch_voice(monkeypatch, env)
    calls = {"n": 0}
    base = _fake_llm()

    def fake_chat_json(prompt, model_cls, **kw):
        if model_cls is InterviewQuestion:
            calls["n"] += 1
            n = calls["n"]
            reaction = "开场白：我们开始吧。" if n == 1 else f"你提到第 {n - 1} 题的要点，我们继续。"
            return InterviewQuestion(
                reaction=reaction,
                question=f"第 {n} 题：请结合项目谈谈你的实现？",
                question_type="项目",
                focus="Java",
                is_followup=False,
            ), {}
        return base(prompt, model_cls, **kw)

    monkeypatch.setattr(interview_mod, "chat_json", fake_chat_json)
    data = create_session(seeded["student_id"], "CC_JAVA", "technical")
    sid = int(data["session_id"])
    uid = seeded["student_id"]
    assert data["current_question"]["reaction"] == "开场白：我们开始吧。"

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        q1 = await _wait_event(ws, "question")
        assert q1["reaction"] == "开场白：我们开始吧。"
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 1)
        assert any("开场白：我们开始吧" in s.text for s in env.tts_streams)
        ws.push_json({"event": "playback_done", "seq": 1})
        await _wait_event(ws, "session_state", pred=lambda m: m.get("phase") == "listening")
        ws.push_bytes(b"\x01\x02" * 1200)
        ws.push_json({"event": "speech_end"})
        await _wait_event(ws, "turn_saved", pred=lambda m: m.get("seq") == 1)
        q2 = await _wait_event(ws, "question", pred=lambda m: m.get("seq") == 2)
        assert q2["reaction"].startswith("你提到第 1 题")
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 2)
        assert any("你提到第 1 题" in s.text and "第 2 题" in s.text for s in env.tts_streams)
        await _stop_call(ws, task)

    asyncio.run(scenario())
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT seq, reaction FROM interview_turns WHERE session_id = ? ORDER BY seq", (sid,)
        ).fetchall()
        assert rows[0]["reaction"] == "开场白：我们开始吧。"
        assert rows[1]["reaction"].startswith("你提到第 1 题")
    finally:
        conn.close()


def test_interview_reaction_fallback_and_skip(seeded, monkeypatch):
    base = _fake_llm()
    counter = {"n": 0}

    def empty_reaction(prompt, model_cls, **kw):
        if model_cls is InterviewQuestion:
            counter["n"] += 1
            return InterviewQuestion(
                reaction="",
                question=f"第 {counter['n']} 题：请结合项目谈谈你的实现？",
                question_type="项目",
                focus="Java",
                is_followup=False,
            ), {}
        return base(prompt, model_cls, **kw)

    monkeypatch.setattr(interview_mod, "chat_json", empty_reaction)
    data = create_session(seeded["student_id"], "CC_JAVA", "technical")
    sid = int(data["session_id"])
    uid = seeded["student_id"]
    assert data["current_question"]["reaction"] == interview_mod.OPENING_REACTION
    submit_answer(sid, uid, ANSWER, 5, want_feedback=False)
    payload = interview_mod.session_payload(sid, uid)
    assert payload["current_question"]["reaction"] == interview_mod.FALLBACK_NEXT_REACTION
    submit_answer(sid, uid, "", 0, skipped=True, want_feedback=False)
    payload2 = interview_mod.session_payload(sid, uid)
    assert payload2["current_question"]["reaction"] == interview_mod.FALLBACK_SKIP_REACTION


def test_realtime_closing_after_all_questions(seeded, monkeypatch):
    env = FakeVoiceEnv()
    _patch_voice(monkeypatch, env)
    monkeypatch.setattr(interview_mod, "MAX_QUESTIONS", 1)
    monkeypatch.setattr(interview_mod, "chat_json", _fake_llm())
    sid = int(create_session(seeded["student_id"], "CC_JAVA", "technical")["session_id"])
    uid = seeded["student_id"]

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 1)
        ws.push_json({"event": "playback_done", "seq": 1})
        await _wait_event(ws, "session_state", pred=lambda m: m.get("phase") == "listening")
        ws.push_bytes(b"\x01\x02" * 1200)
        ws.push_json({"event": "speech_end"})
        await _wait_event(ws, "turn_saved", pred=lambda m: m.get("seq") == 1)
        closing = await _wait_event(ws, "closing")
        assert closing["text"] == interview_mod.CLOSING_LINE
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 0)
        assert any(interview_mod.CLOSING_LINE in s.text for s in env.tts_streams)
        ws.push_json({"event": "playback_done", "seq": 0})
        state = await _wait_event(
            ws, "session_state", pred=lambda m: m.get("phase") == "awaiting_finish"
        )
        assert state["closing"] is False
        await _stop_call(ws, task)

    asyncio.run(scenario())


def test_realtime_interrupt_during_thinking_is_ignored(seeded, monkeypatch):
    env = FakeVoiceEnv()
    _patch_voice(monkeypatch, env)
    sid = _make_session(seeded, monkeypatch, question_delay=0.25)
    uid = seeded["student_id"]

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 1)
        ws.push_json({"event": "playback_done", "seq": 1})
        await _wait_event(ws, "session_state", pred=lambda m: m.get("phase") == "listening")
        ws.push_bytes(b"\x01\x02" * 1600)
        ws.push_json({"event": "speech_end"})
        await _wait_event(ws, "turn_saved")
        thinking = await _wait_event(ws, "session_state", pred=lambda m: m.get("phase") == "thinking")
        assert thinking["seq"] == 1
        mark = len(ws.sent_texts)
        ws.push_json({"event": "interrupt"})
        # thinking 阶段打断应被忽略：不会出现重新倾听或重复出题
        await asyncio.sleep(0.15)
        assert not any(
            m.get("event") == "session_state" and m.get("phase") == "listening" for m in ws.sent_texts[mark:]
        )
        q2 = await _wait_event(ws, "question", pred=lambda m: m.get("seq") == 2, timeout=5)
        assert q2["seq"] == 2
        qs = [m for m in ws.sent_texts if m.get("event") == "question"]
        assert [m["seq"] for m in qs].count(1) == 1
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 2)
        await _stop_call(ws, task)

    asyncio.run(scenario())


def test_realtime_skip_and_text_submit(seeded, monkeypatch):
    env = FakeVoiceEnv()
    _patch_voice(monkeypatch, env)
    sid = _make_session(seeded, monkeypatch)
    uid = seeded["student_id"]

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 1)
        ws.push_json({"event": "playback_done", "seq": 1})
        await _wait_event(ws, "session_state", pred=lambda m: m.get("phase") == "listening")
        # 跳过本题
        ws.push_json({"event": "skip"})
        saved = await _wait_event(ws, "turn_saved", pred=lambda m: m.get("seq") == 1)
        assert saved["skipped"] is True
        await _wait_event(ws, "question", pred=lambda m: m.get("seq") == 2)
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 2)
        ws.push_json({"event": "playback_done", "seq": 2})
        await _wait_event(ws, "session_state", pred=lambda m: m.get("phase") == "listening" and m.get("seq") == 2)
        # 文字兜底提交
        ws.push_json({"event": "text_submit", "text": "我是通过文字提交的回答"})
        final = await _wait_event(ws, "asr_final")
        assert final["text"] == "我是通过文字提交的回答"
        saved2 = await _wait_event(ws, "turn_saved", pred=lambda m: m.get("seq") == 2)
        assert saved2["skipped"] is False and saved2["answered"] == 2
        await _wait_event(ws, "question", pred=lambda m: m.get("seq") == 3)
        await _stop_call(ws, task)

    asyncio.run(scenario())
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT seq, answer_text, skipped, answer_source FROM interview_turns WHERE session_id = ? ORDER BY seq",
            (sid,),
        ).fetchall()
        assert rows[0]["skipped"] == 1 and rows[0]["answer_text"] == SKIPPED_ANSWER
        assert rows[1]["answer_text"] == "我是通过文字提交的回答"
        assert rows[1]["answer_source"] == "text"
    finally:
        conn.close()


def test_realtime_tts_prewarm_reused_for_next_question(seeded, monkeypatch):
    env = FakeVoiceEnv()
    _patch_voice(monkeypatch, env)
    sid = _make_session(seeded, monkeypatch)
    uid = seeded["student_id"]

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 1)
        ws.push_json({"event": "playback_done", "seq": 1})
        await _wait_event(ws, "session_state", pred=lambda m: m.get("phase") == "listening")
        await asyncio.sleep(0.05)
        assert len(env.warmups) == 1  # 进入倾听阶段即预热下一题语音连接
        streams_before_q2 = len(env.tts_streams)
        ws.push_bytes(b"\x01\x02" * 1200)
        ws.push_json({"event": "speech_end"})
        await _wait_event(ws, "question", pred=lambda m: m.get("seq") == 2)
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 2)
        warmed = env.warmups[0]
        assert warmed.warmed is True
        assert "第 2 题" in warmed.text
        assert warmed in env.tts_streams[:streams_before_q2]
        await _stop_call(ws, task)

    asyncio.run(scenario())


def test_evaluation_evidence_tolerates_punctuation_but_rejects_altered_text():
    turns = [
        {"seq": 1, "answer_text": "熟悉 Java 集合与并发，做过订单系统优化", "skipped": 0},
    ]
    raw = InterviewEvaluation(
        dimensions=[
            DimensionEvaluation(
                dimension="专业准确性", score=80, evidence_quote="熟悉，Java集合与并发。", evidence_turn=1
            ),
            DimensionEvaluation(
                dimension="项目深度", score=70, evidence_quote="熟悉 Python 集合与并发", evidence_turn=1
            ),
            DimensionEvaluation(
                dimension="表达结构", score=60, evidence_quote="订单系统优化", evidence_turn=1
            ),
            DimensionEvaluation(dimension="岗位契合度", score=50, evidence_quote="", evidence_turn=1),
        ],
        overall_score=99,
    )
    ev, warnings = interview_mod._normalize_evaluation(raw, turns, set())
    dims = {d.dimension: d for d in ev.dimensions}
    # 标点/空白差异不应导致证据失效
    assert dims["专业准确性"].evidence_valid is True and dims["专业准确性"].score == 80
    assert dims["表达结构"].evidence_valid is True and dims["表达结构"].score == 60
    # 改写内容仍必须判为未命中，防止编造引用通过
    assert dims["项目深度"].evidence_valid is False and dims["项目深度"].score == 0
    assert any("项目深度" in w for w in warnings)


def test_realtime_tts_unavailable_falls_back_to_browser(seeded, monkeypatch):
    env = FakeVoiceEnv(tts=False)
    _patch_voice(monkeypatch, env)
    sid = _make_session(seeded, monkeypatch)
    uid = seeded["student_id"]

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        await _wait_event(ws, "question")
        err = await _wait_event(ws, "error", pred=lambda m: m.get("code") == "tts_unavailable")
        assert err["fallback"] == "browser_tts"
        end = await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 1)
        assert end["fallback"] is True
        assert ws.sent_bytes == []
        ws.push_json({"event": "playback_done", "seq": 1})
        await _wait_event(ws, "session_state", pred=lambda m: m.get("phase") == "listening")
        ws.push_bytes(b"\x01\x02" * 1200)
        ws.push_json({"event": "speech_end"})
        await _wait_event(ws, "turn_saved", pred=lambda m: m.get("seq") == 1)
        await _stop_call(ws, task)

    asyncio.run(scenario())
    conn = get_conn()
    try:
        meta = conn.execute("SELECT tts_meta_json FROM interview_sessions WHERE id = ?", (sid,)).fetchone()[0]
        assert '"provider": "browser"' in meta and '"fallback": true' in meta
        assert "tts_unavailable" in meta
    finally:
        conn.close()


def test_realtime_tts_start_failure_falls_back(seeded, monkeypatch):
    env = FakeVoiceEnv(tts_start_error=True)
    _patch_voice(monkeypatch, env)
    sid = _make_session(seeded, monkeypatch)
    uid = seeded["student_id"]

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        err = await _wait_event(ws, "error", pred=lambda m: m.get("code") == "tts_failed")
        assert err["fallback"] == "browser_tts"
        end = await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 1)
        assert end["fallback"] is True
        assert ws.sent_bytes == []
        ws.push_json({"event": "playback_done", "seq": 1})
        await _wait_event(ws, "session_state", pred=lambda m: m.get("phase") == "listening")
        await _stop_call(ws, task)

    asyncio.run(scenario())


def test_realtime_asr_unavailable_allows_text_fallback(seeded, monkeypatch):
    env = FakeVoiceEnv(asr=False)
    _patch_voice(monkeypatch, env)
    sid = _make_session(seeded, monkeypatch)
    uid = seeded["student_id"]

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 1)
        ws.push_json({"event": "playback_done", "seq": 1})
        err = await _wait_event(ws, "error", pred=lambda m: m.get("code") == "asr_unavailable")
        assert err["fallback"] == "text"
        ws.push_json({"event": "text_submit", "text": "没有语音识别时的文字回答"})
        await _wait_event(ws, "asr_final", pred=lambda m: m.get("text") == "没有语音识别时的文字回答")
        await _wait_event(ws, "turn_saved", pred=lambda m: m.get("seq") == 1)
        await _wait_event(ws, "question", pred=lambda m: m.get("seq") == 2)
        await _stop_call(ws, task)

    asyncio.run(scenario())


def test_realtime_empty_asr_returns_to_listening(seeded, monkeypatch):
    env = FakeVoiceEnv(asr_texts=["", ANSWER, ANSWER2])
    _patch_voice(monkeypatch, env)
    sid = _make_session(seeded, monkeypatch)
    uid = seeded["student_id"]

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 1)
        ws.push_json({"event": "playback_done", "seq": 1})
        await _wait_event(ws, "session_state", pred=lambda m: m.get("phase") == "listening")
        ws.push_bytes(b"\x01\x02" * 1200)
        ws.push_json({"event": "speech_end"})
        empty = await _wait_event(ws, "asr_final", pred=lambda m: m.get("text") == "")
        assert empty["duration_ms"] >= 0
        await _wait_event(ws, "error", pred=lambda m: m.get("code") == "asr_empty")
        # 回到倾听并重开识别流
        await _wait_event(ws, "session_state", pred=lambda m: m.get("phase") == "listening")
        await asyncio.sleep(0.05)
        assert len(env.asr_streams) >= 2
        ws.push_bytes(b"\x03\x04" * 1200)
        ws.push_json({"event": "speech_end"})
        final = await _wait_event(ws, "asr_final", pred=lambda m: m.get("text") == ANSWER)
        assert final["text"] == ANSWER
        await _wait_event(ws, "turn_saved", pred=lambda m: m.get("seq") == 1)
        await _stop_call(ws, task)

    asyncio.run(scenario())


def test_realtime_resume_announces_current_question_without_regenerating(seeded, monkeypatch):
    env = FakeVoiceEnv(asr_texts=[ANSWER2, ANSWER])
    _patch_voice(monkeypatch, env)
    stats = {"question": 0, "feedback": 0, "eval": 0}
    sid = _make_session(seeded, monkeypatch, stats=stats)
    uid = seeded["student_id"]
    submit_answer(sid, uid, ANSWER, 8)
    q_calls_before = stats["question"]

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        q = await _wait_event(ws, "question")
        assert q["seq"] == 2
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 2)
        ws.push_json({"event": "playback_done", "seq": 2})
        await _wait_event(ws, "session_state", pred=lambda m: m.get("phase") == "listening" and m.get("answered") == 1)
        await _stop_call(ws, task)

    asyncio.run(scenario())
    assert stats["question"] == q_calls_before


def test_realtime_reports_finished_session(seeded, monkeypatch):
    env = FakeVoiceEnv()
    _patch_voice(monkeypatch, env)
    sid = _make_session(seeded, monkeypatch)
    uid = seeded["student_id"]
    submit_answer(sid, uid, ANSWER, 5)
    finish_session(sid, uid)

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        state = await _wait_event(ws, "session_state")
        assert state["status"] == "finished" and state["phase"] == "finished"
        ev = await _wait_event(ws, "evaluation_ready")
        assert ev["session"]["evaluation"]["overall_score"] == 71
        await _stop_call(ws, task)

    asyncio.run(scenario())


def test_realtime_next_question_failure_and_retry(seeded, monkeypatch):
    env = FakeVoiceEnv()
    _patch_voice(monkeypatch, env)
    calls = {"n": 0}
    base = _fake_llm()

    def flaky_chat_json(prompt, model_cls, **kw):
        if model_cls is InterviewQuestion:
            calls["n"] += 1
            # 第 1 次（创建会话）与第 3 次（重试）成功；第 2 次（回答后的下一题）失败
            if calls["n"] == 2:
                raise RuntimeError("LLM 暂时不可用")
        return base(prompt, model_cls, **kw)

    monkeypatch.setattr(interview_mod, "chat_json", flaky_chat_json)
    sid = int(create_session(seeded["student_id"], "CC_JAVA", "technical")["session_id"])
    uid = seeded["student_id"]

    async def scenario():
        ws, call, task = await _start_call(sid, uid)
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 1)
        ws.push_json({"event": "playback_done", "seq": 1})
        await _wait_event(ws, "session_state", pred=lambda m: m.get("phase") == "listening")
        ws.push_bytes(b"\x01\x02" * 1200)
        ws.push_json({"event": "speech_end"})
        await _wait_event(ws, "turn_saved", pred=lambda m: m.get("seq") == 1)
        err = await _wait_event(ws, "error", pred=lambda m: m.get("code") == "next_question_failed")
        assert err["fallback"] == "retry_next"
        await _wait_event(ws, "session_state", pred=lambda m: m.get("phase") == "awaiting_next")
        ws.push_json({"event": "next"})
        q2 = await _wait_event(ws, "question", pred=lambda m: m.get("seq") == 2)
        assert q2["seq"] == 2
        await _wait_event(ws, "audio_end", pred=lambda m: m.get("seq") == 2)
        await _stop_call(ws, task)

    asyncio.run(scenario())


# ---------- 迁移与脱敏 ----------


def test_realtime_columns_light_migration(seeded):
    conn = get_conn()
    try:
        conn.execute("DROP TABLE IF EXISTS interview_turns")
        conn.execute("DROP TABLE IF EXISTS interview_sessions")
        conn.executescript(
            """
            CREATE TABLE interview_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, student_id INTEGER NOT NULL, job_code TEXT NOT NULL,
                report_id INTEGER DEFAULT 0, mode TEXT NOT NULL DEFAULT 'technical', status TEXT NOT NULL DEFAULT 'in_progress',
                max_questions INTEGER DEFAULT 6, followup_count INTEGER DEFAULT 0, overall_json TEXT DEFAULT '',
                created_at TEXT DEFAULT (datetime('now','localtime')), ended_at TEXT DEFAULT ''
            );
            CREATE TABLE interview_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER NOT NULL, seq INTEGER NOT NULL,
                question TEXT NOT NULL, question_type TEXT DEFAULT '', focus TEXT DEFAULT '', is_followup INTEGER DEFAULT 0,
                answer_text TEXT DEFAULT '', duration_s REAL DEFAULT 0, evaluation_json TEXT DEFAULT '',
                created_at TEXT DEFAULT (datetime('now','localtime'))
            );
            """
        )
        ensure_interview_tables(conn)
        scols = {r[1] for r in conn.execute("PRAGMA table_info(interview_sessions)")}
        tcols = {r[1] for r in conn.execute("PRAGMA table_info(interview_turns)")}
        assert "voice_engine" in scols and "difficulty" in scols
        assert {"answer_source", "meta_json", "skipped", "feedback_json", "reaction"} <= tcols
    finally:
        conn.close()


def test_redact_masks_secrets():
    # 测试样本分段拼接，避免扫描脚本把测试源码误判为真实密钥
    fake_key = "sk-" + "abcdef1234567890"
    fake_bearer = "Bearer " + "abcdefghijklmnop"
    fake_assign = "api_key=" + "xyz987654321"
    text = f"调用失败 key={fake_key} Authorization: {fake_bearer} {fake_assign}"
    cleaned = redact(text)
    assert fake_key not in cleaned
    assert "abcdefghijklmnop" not in cleaned
    assert "xyz987654321" not in cleaned
    assert "***" in cleaned
