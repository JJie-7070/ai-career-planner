# -*- coding: utf-8 -*-
"""阶段 D：模拟面试状态机 / 评估引用校验 / 语音转写适配 / Agent 工具注册测试。"""

import io
import json
import wave

import pytest

from server.app.core.db import get_conn
from server.app.models.interview import AnswerFeedback, InterviewEvaluation, InterviewQuestion
from server.app.services import interview as interview_mod
from server.app.services import speech as speech_mod
from server.app.services.agent_tools import TOOLS_BY_NAME
from server.app.services.interview import (
    InterviewError,
    InterviewForbidden,
    InterviewNotFound,
    _normalize_weak_skills,
    create_session,
    delete_session,
    finish_session,
    latest_weak_skills,
    list_sessions,
    session_payload,
    submit_answer,
    transcribe_answer_audio,
)
from server.app.services.interview_export import export_interview_docx
from server.app.services.interview_knowledge import retrieve_knowledge, suggest_questions
from server.app.services.learning_plan import collect_seeds

ANSWER = "我熟悉 Java 集合与并发，做过订单系统优化，响应时间从 500ms 降到 200ms。"
ANSWER2 = "项目里我负责 MySQL 索引优化，把慢查询从 2 秒降到 300 毫秒。"


def _wav_bytes(seconds: float = 1.0, sample_rate: int = 16000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * int(sample_rate * seconds) * channels)
    return buf.getvalue()


@pytest.fixture()
def seeded(monkeypatch):
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO students (name, input_type, profile_json, completeness, competitiveness)"
            " VALUES ('面试学生', 'resume', ?, 85.0, 70)",
            (json.dumps({
                "姓名": "面试学生", "学历": "本科", "专业": "软件工程",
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


def _question_plan():
    counter = {"n": 0}

    def fake_chat_json(prompt, model_cls, **kw):
        if model_cls is InterviewQuestion:
            counter["n"] += 1
            # 始终声明追问，验证服务端追问上限 cap
            return InterviewQuestion(
                reaction="开场白：我们开始吧。" if counter["n"] == 1 else f"你提到第 {counter['n'] - 1} 题的要点，我们继续。",
                question=f"第 {counter['n']} 题：请结合项目谈谈你的实现？",
                question_type="项目",
                focus="Java",
                is_followup=counter["n"] > 1,
            ), {}
        if model_cls is AnswerFeedback:
            return AnswerFeedback(
                comment="回答覆盖了基本流程，可补充异常与量化结果。",
                hits=["提到事务与回滚"],
                missed=["缺少边界条件"],
                tip="按背景-难点-方案-结果组织回答。",
            ), {}
        if model_cls is InterviewEvaluation:
            return InterviewEvaluation(
                dimensions=[
                    {"dimension": "专业准确性", "score": 80, "comment": "技术点回答到位",
                     "evidence_quote": "熟悉 Java 集合与并发", "evidence_turn": 1},
                    {"dimension": "项目深度", "score": 70, "comment": "有量化结果",
                     "evidence_quote": "响应时间从 500ms 降到 200ms", "evidence_turn": 1},
                    {"dimension": "表达结构", "score": 60, "comment": "结构清晰",
                     "evidence_quote": "订单系统优化", "evidence_turn": 1},
                    # 故意给一个不存在的引用，验证服务端归零
                    {"dimension": "岗位契合度", "score": 75, "comment": "贴合岗位",
                     "evidence_quote": "这段引用不存在于任何回答中", "evidence_turn": 1},
                ],
                overall_score=99,
                summary="整体表现中等偏上，项目经历可再量化。",
                strengths=["项目有量化结果"],
                weaknesses=["系统性表达不足"],
                weak_skills=["Redis", "Spring Boot"],
                next_steps=["补充 Redis 缓存实践"],
                question_guidance=[
                    {
                        "seq": 1,
                        "reference_answer": "先讲整体流程，再讲异常与回滚。",
                        "key_points": ["事务边界", "异常回滚"],
                        "sources": ["不存在的知识来源"],
                    }
                ],
            ), {}
        raise AssertionError(f"unexpected model_cls: {model_cls}")

    return fake_chat_json


def test_create_session_and_question_flow(seeded, monkeypatch):
    monkeypatch.setattr(interview_mod, "chat_json", _question_plan())
    data = create_session(seeded["student_id"], "CC_JAVA", "technical", seeded["report_id"])
    assert data["status"] == "in_progress"
    assert data["mode_label"] == "技术面"
    assert data["current_question"]["seq"] == 1
    assert data["max_questions"] == 6
    assert "第 1 题" in data["current_question"]["question"]

    res = submit_answer(data["session_id"], seeded["student_id"], ANSWER, 12.5)
    assert res["finished"] is False
    assert res["next_question"]["seq"] == 2
    assert res["session"]["turns"][0]["answer_text"] == ANSWER

    # 还原会话（刷新可恢复）
    restored = session_payload(data["session_id"], seeded["student_id"])
    assert restored["progress"]["answered"] == 1
    assert restored["current_question"]["seq"] == 2


def test_followup_cap_and_total_question_limit(seeded, monkeypatch):
    monkeypatch.setattr(interview_mod, "chat_json", _question_plan())
    data = create_session(seeded["student_id"], "CC_JAVA", "general")
    sid = data["session_id"]
    first = submit_answer(sid, seeded["student_id"], ANSWER, 5)
    assert first["next_question"]["is_followup"] is True
    second = submit_answer(sid, seeded["student_id"], ANSWER, 5)
    assert second["next_question"]["is_followup"] is True
    third = submit_answer(sid, seeded["student_id"], ANSWER, 5)
    # 模型一直要求追问，但服务端 cap=2：第 3 次起强制按主问题处理
    assert third["next_question"]["is_followup"] is False
    payload = session_payload(sid, seeded["student_id"])
    assert payload["followup_count"] == 2

    # 继续作答直到总题数上限 6：第 6 个回答返回 finished=True 且不再出题
    res = None
    for _ in range(2):
        res = submit_answer(sid, seeded["student_id"], ANSWER2, 6)
        assert res["finished"] is False
    res = submit_answer(sid, seeded["student_id"], ANSWER2, 6)
    assert res["finished"] is True
    assert res["next_question"] is None
    final = session_payload(sid, seeded["student_id"])
    assert len(final["turns"]) == 6
    assert final["progress"]["answered"] == 6
    assert final["current_question"] is None


def test_finish_evaluation_evidence_validation_and_weak_skills(seeded, monkeypatch):
    monkeypatch.setattr(interview_mod, "chat_json", _question_plan())
    data = create_session(seeded["student_id"], "CC_JAVA", "technical")
    sid = data["session_id"]
    submit_answer(sid, seeded["student_id"], ANSWER, 10)
    finished = finish_session(sid, seeded["student_id"])
    assert finished["status"] == "finished"
    ev = finished["evaluation"]
    dims = {d["dimension"]: d for d in ev["dimensions"]}
    assert set(dims) == {"专业准确性", "项目深度", "表达结构", "岗位契合度"}
    assert dims["专业准确性"]["evidence_valid"] is True
    assert dims["专业准确性"]["evidence_quote"] == "熟悉 Java 集合与并发"
    # 未命中作答原文的引用 → 0 分 + 依据不足
    assert dims["岗位契合度"]["score"] == 0
    assert dims["岗位契合度"]["evidence_valid"] is False
    assert dims["岗位契合度"]["evidence_quote"] == ""
    # overall 由四维均值确定性计算：(80+70+60+0)/4 ≈ 53
    assert ev["overall_score"] == 53
    assert "Redis" in ev["weak_skills"]
    assert ev["warnings"]

    # 幂等：重复 finish 返回已落库评估
    again = finish_session(sid, seeded["student_id"])
    assert again["evaluation"]["overall_score"] == 53

    # 薄弱技能进入成长计划播种（DB 持久化，不依赖前端传参）
    assert "Redis" in latest_weak_skills(seeded["student_id"], "CC_JAVA")
    bundle = collect_seeds(seeded["student_id"], "CC_JAVA", None)
    assert any("Redis" in s["事项"] for s in bundle["seeds"])

    # 历史列表包含评分与薄弱技能
    items = list_sessions(seeded["student_id"])
    assert items and items[0]["status"] == "finished"
    assert items[0]["overall_score"] == 53
    assert "Redis" in items[0]["weak_skills"]


def test_ownership_and_validation(seeded, monkeypatch):
    monkeypatch.setattr(interview_mod, "chat_json", _question_plan())
    data = create_session(seeded["student_id"], "CC_JAVA", "technical")
    sid = data["session_id"]
    with pytest.raises(InterviewForbidden):
        session_payload(sid, seeded["other_id"])
    with pytest.raises(InterviewNotFound):
        create_session(seeded["student_id"], "CC_JAVA", "technical", report_id=-1)
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO reports (student_id, job_code, title, content_json, completeness_json)"
            " VALUES (?, 'CC_JAVA', '他人报告', '{}', '{}')",
            (seeded["other_id"],),
        )
        other_report = int(cur.lastrowid)
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(InterviewForbidden):
        create_session(seeded["student_id"], "CC_JAVA", "technical", report_id=other_report)
    with pytest.raises(InterviewNotFound):
        create_session(99999, "CC_JAVA", "technical")
    with pytest.raises(InterviewError):
        create_session(seeded["student_id"], "CC_JAVA", "unknown-mode")
    with pytest.raises(InterviewError):
        finish_session(sid, seeded["student_id"])  # 尚未作答不能评估


def test_transcribe_uses_temp_file_and_rejects_non_wav(seeded, monkeypatch):
    monkeypatch.setattr(interview_mod, "chat_json", _question_plan())
    data = create_session(seeded["student_id"], "CC_JAVA", "technical")
    sid = data["session_id"]
    seen = {}

    def fake_transcribe(path):
        seen["exists_during"] = bool(path)
        seen["path"] = path
        return "语音转写文本"

    monkeypatch.setattr(interview_mod, "transcribe_audio_file", fake_transcribe)
    text = transcribe_answer_audio(sid, seeded["student_id"], "answer.wav", _wav_bytes(1.0))
    assert text == "语音转写文本"
    assert seen["exists_during"] is True
    # 临时文件已删除（不保存音频）
    import os
    assert not os.path.exists(seen["path"])
    with pytest.raises(InterviewError, match="WAV"):
        transcribe_answer_audio(sid, seeded["student_id"], "answer.webm", b"x")


def test_speech_provider_event_parsing(monkeypatch, tmp_path):
    import wave
    import dashscope

    wav_path = tmp_path / "a.wav"
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 1600)

    class FakeClient:
        def __init__(self, api_key=None):
            self.audio = self
            self.asr = self

        def recognize_file(self, path, **kw):
            assert kw["model"] == "paraformer-realtime-v2"
            assert kw["format"] == "wav"
            assert kw["sample_rate"] == 16000
            yield {"header": {"event": "result-generated"}, "payload": {"output": {"sentence": {"sentence_id": 1, "text": "你好"}}}}
            yield {"header": {"event": "result-generated"}, "payload": {"output": {"sentence": {"sentence_id": 1, "text": "你好世界"}}}}
            yield {"header": {"event": "task-finished"}, "payload": {"output": {}}}

    monkeypatch.setattr(dashscope, "Client", FakeClient)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "test-key")
    provider = speech_mod.DashScopeParaformerProvider()
    assert provider.transcribe(str(wav_path), sample_rate=16000) == "你好世界"


def test_agent_tools_registered_with_skill_metadata():
    resume = TOOLS_BY_NAME["optimize_resume"]
    assert resume.requires_confirm and resume.async_task
    assert resume.skill == "简历优化" and resume.artifact == "docx"
    mock = TOOLS_BY_NAME["start_mock_interview"]
    assert mock.requires_confirm and mock.card_type == "navigate"
    assert mock.skill == "模拟面试" and mock.artifact == "interview_session"
    assert TOOLS_BY_NAME["get_interview_summary"].card_type == "interview"


def test_weak_skill_normalization_and_skipped_answer(seeded, monkeypatch):
    normalized, unmapped = _normalize_weak_skills(["Dubbo", "Redis", "分布式系统", "不存在的技能"])
    assert "Redis" in normalized and "分布式" in normalized
    assert "Dubbo" in unmapped and "不存在的技能" in unmapped

    monkeypatch.setattr(interview_mod, "chat_json", _question_plan())
    data = create_session(seeded["student_id"], "CC_JAVA", "technical", difficulty="deep")
    assert data["difficulty_label"] == "深挖面"
    sid = data["session_id"]

    res = submit_answer(sid, seeded["student_id"], "", skipped=True)
    assert res["finished"] is False
    assert res["feedback"]["comment"]
    payload = session_payload(sid, seeded["student_id"])
    turn1 = payload["turns"][0]
    assert turn1["skipped"] is True
    assert turn1["answer_text"] == interview_mod.SKIPPED_ANSWER
    assert turn1["feedback"]["comment"]

    # 追加一条真实回答后可生成评估；跳过题不作为证据来源，逐题参考必须存在且非法来源被过滤
    submit_answer(sid, seeded["student_id"], ANSWER, 4)
    finished = finish_session(sid, seeded["student_id"])
    ev = finished["evaluation"]
    assert ev["question_guidance"] and ev["question_guidance"][0]["seq"] == 1
    assert ev["question_guidance"][0]["reference_answer"]
    assert ev["question_guidance"][0]["sources"] == []
    assert finished["rubric"] and finished["overall_rule"]

    items = list_sessions(seeded["student_id"])
    assert items[0]["difficulty_label"] == "深挖面"
    assert items[0]["skipped_count"] == 1
    assert "专业准确性" in items[0]["dimension_scores"]


def test_stale_question_submit_rejected(seeded, monkeypatch):
    monkeypatch.setattr(interview_mod, "chat_json", _question_plan())
    data = create_session(seeded["student_id"], "CC_JAVA", "technical")
    sid = data["session_id"]
    submit_answer(sid, seeded["student_id"], ANSWER, 5, question_seq=1)
    with pytest.raises(InterviewError, match="题目已更新"):
        submit_answer(sid, seeded["student_id"], ANSWER2, 5, question_seq=1)


def test_transcribe_rejects_over_60s(seeded, monkeypatch):
    monkeypatch.setattr(interview_mod, "chat_json", _question_plan())
    data = create_session(seeded["student_id"], "CC_JAVA", "technical")
    called = {"n": 0}

    def fake_transcribe(path):
        called["n"] += 1
        return "不应被调用"

    monkeypatch.setattr(interview_mod, "transcribe_audio_file", fake_transcribe)
    with pytest.raises(InterviewError, match="60"):
        transcribe_answer_audio(data["session_id"], seeded["student_id"], "answer.wav", _wav_bytes(61.0))
    assert called["n"] == 0
    with pytest.raises(InterviewError, match="单声道"):
        transcribe_answer_audio(
            data["session_id"], seeded["student_id"], "answer.wav", _wav_bytes(1.0, channels=2)
        )


def test_delete_session_and_export_docx(seeded, monkeypatch):
    monkeypatch.setattr(interview_mod, "chat_json", _question_plan())
    data = create_session(seeded["student_id"], "CC_JAVA", "general")
    sid = data["session_id"]
    submit_answer(sid, seeded["student_id"], ANSWER, 12.5)
    finished = finish_session(sid, seeded["student_id"])

    content = export_interview_docx(finished)
    assert content[:2] == b"PK"
    from docx import Document

    doc = Document(io.BytesIO(content))
    text = "\n".join(p.text for p in doc.paragraphs)
    assert "模拟面试报告" in text and "参考答法" in text and "评分标准" in text

    with pytest.raises(InterviewForbidden):
        delete_session(sid, seeded["other_id"])
    assert delete_session(sid, seeded["student_id"])["deleted"] == sid
    with pytest.raises(InterviewNotFound):
        session_payload(sid, seeded["student_id"])
    conn = get_conn()
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM interview_turns WHERE session_id = ?", (sid,)
        ).fetchone()[0] == 0
    finally:
        conn.close()


def test_knowledge_retrieval_and_question_bank():
    hits = retrieve_knowledge("Java MySQL 索引 事务 项目 面试", top_k=3)
    assert hits and any("面试" in h["title"] or "后端" in h["title"] for h in hits)
    assert all(h["text"] for h in hits)
    bank = suggest_questions(["Java", "MySQL"], [], limit=3)
    assert bank and any(b["skill"] in ("Java", "MySQL") for b in bank)
    filtered = suggest_questions(["Java"], [bank[0]["question"]], limit=3)
    assert all(b["question"] != bank[0]["question"] for b in filtered)


def test_empty_quote_falls_back_to_answer_evidence():
    from server.app.models.interview import DimensionEvaluation, InterviewEvaluation
    from server.app.services.interview import _normalize_evaluation

    turns = [{
        "seq": 1,
        "answer_text": "我在实习中负责支付对账接口自动化，基于 pytest 编写 120 多条用例，回归测试从 2 天缩短到 40 分钟。",
        "skipped": False,
    }]
    raw = InterviewEvaluation(
        dimensions=[DimensionEvaluation(
            dimension="岗位契合度", score=75,
            comment="回答体现了接口自动化测试与目标岗位要求的对应关系，有量化结果。",
            evidence_quote="", evidence_turn=0,
        )],
        overall_score=75,
    )
    ev, warnings = _normalize_evaluation(raw, turns)
    dim = next(d for d in ev.dimensions if d.dimension == "岗位契合度")
    assert dim.score == 75 and dim.evidence_valid is True
    assert dim.evidence_quote
    assert any("回填依据" in w for w in warnings)


def test_duplicate_question_guard_and_weak_skill_mapping():
    from server.app.services.interview import _question_too_similar

    q = "你在运营后台首屏性能优化中是怎么拆包并权衡缓存与请求数的？"
    assert _question_too_similar(q, [q])
    assert not _question_too_similar(q, ["请介绍 Vue3 响应式原理与依赖收集过程。"])
    normalized, unmapped = _normalize_weak_skills(["功能测试", "工具调用", "量子计算"])
    assert "功能测试" in normalized and "Function Calling" in normalized
    assert "量子计算" in unmapped
