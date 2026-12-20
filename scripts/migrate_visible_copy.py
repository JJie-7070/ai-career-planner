# -*- coding: utf-8 -*-
"""清理历史数据中暴露在前端的内部术语与开发会话（可重复执行）。

处理范围：
1. reports.content_json：长尾归一/诚实拒绝/unresolved/词表 → 面向学生表述；
   压缩「引用资料/匹配短板/相似岗位案例」等内部来源前缀；修正 READM E 笔误。
2. agent_messages（assistant）：移除内部表名、工具名、记录编号、职位编码等。
3. agent_sessions：删除明显开发/异常会话（test、??、非 done 状态），
   同一学生同名会话仅保留最新 N 条（默认 2），避免侧栏历史被重复测试会话刷屏。

用法：
    python scripts/migrate_visible_copy.py            # 执行迁移
    python scripts/migrate_visible_copy.py --dry-run  # 仅统计不写库
"""

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server.app.core.db import get_conn  # noqa: E402


def _clean_report_text(text: str) -> str:
    origin = text
    replacements = [
        ("简历技能「", "技能「"),
        ("未归一到标准词表，未参与技能评分", "暂未匹配到标准技能，未计入技能评分"),
        ("：未归一（诚实拒绝，不参与评分）", "暂未匹配到标准技能，未计入评分"),
        ("长尾归一中被标记为 unresolved，不参与评分", "技能名称暂未识别，未计入评分"),
        ("长尾归一中被标记为 unresolved", "技能名称暂未识别"),
        ("被标记为 unresolved", "暂未识别"),
        ("长尾归一记录中", "技能名称识别记录中"),
        ("长尾归一记录", "技能名称识别记录"),
        ("长尾归一", "技能名称识别"),
        ("unresolved", "暂未识别"),
        ("未归一", "暂未识别"),
        ("诚实拒绝，", ""),
        ("诚实拒绝", ""),
        ("词表", "标准技能"),
        ("抗压与沟通能力自评均为“中”", "画像中抗压与沟通能力均为“中”"),
        ("在简历中尚未体现", "在画像中尚未体现"),
        ("在简历中未体现", "在画像中未体现"),
        ("简历未体现", "画像未体现"),
        ("READM E", "README"),
        ("README中", "README 中"),
        ("引用资料：", ""),
        ("岗位画像：", "岗位要求："),
        ("岗位画像（", "岗位要求（"),
        ("匹配短板：", "能力差距："),
        ("匹配短板（", "能力差距（"),
        ("相似岗位案例：", "同类岗位参考："),
        ("相似岗位案例（", "同类岗位参考（"),
        ("学生画像：", "个人情况："),
        ("学生画像", "个人情况"),
        ("职业图谱路径：", "发展路径："),
        ("每 4 周", "每 2 周"),
        ("每4周", "每2周"),
    ]
    for old, new in replacements:
        text = text.replace(old, new)
    text = text.replace("」 暂未", "」暂未")
    # 去掉残留的相似度小数与文档扩展名，降低无意义的数值噪音
    text = re.sub(r"（相似度[：: ]?[0-9.]+）", "", text)
    text = re.sub(r"（[0-9]\.[0-9]+）", "", text)
    text = re.sub(r"(\d+-)?([^；。，\s]+)\.md", r"\2", text)
    # 综合匹配得分 56.0 分 → 56 分
    text = re.sub(r"(综合匹配得分\s*)(\d+)\.0(\s*分)", r"\1\2\3", text)
    # 细节：句首/句中偶发重复标点
    text = text.replace("：；", "；").replace("：。", "。")
    return text if text != origin else origin


def _walk_json(obj):
    if isinstance(obj, dict):
        return {k: _walk_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_walk_json(v) for v in obj]
    if isinstance(obj, str):
        return _clean_report_text(obj)
    return obj


AGENT_REPLACEMENTS = [
    (r"match_result\s*#?\d*", "匹配记录"),
    (r"interview_session\s*#?\d*", "模拟面试"),
    (r"report\s*#\d+", "生涯报告"),
    (r"task_id\s*\d+", "任务已提交"),
    (r"（id=\d+，", "（"),
    (r"id=\d+", ""),
    (r"get_match_history", "匹配历史"),
    (r"get_match_detail", "匹配证据"),
    (r"get_student_summary", "画像摘要"),
    (r"get_direction_top", "方向推荐"),
    (r"get_report_status", "报告状态"),
    (r"get_plan_status", "计划进度"),
    (r"get_plan_tasks", "计划任务"),
    (r"get_interview_summary", "面试评估"),
    (r"run_match", "重新匹配"),
    (r"create_report", "生成报告"),
    (r"（确定性口径，allow_llm\s*=\s*False[^）]*）", "（按确定性规则计算）"),
    (r"确定性口径，allow_llm\s*=\s*False", "按确定性规则计算"),
    (r"allow_llm\s*=\s*False", "确定性结果"),
    (r"allow_llm", "确定性"),
    (r"CC(?:L)?[A-Z0-9]{8,}", ""),
    (r"长尾归一", "技能名称识别"),
    (r"未归一", "暂未识别"),
    (r"诚实拒绝，?", ""),
    (r"词表", "标准技能"),
    (r"岗位池", "可推荐岗位"),
    (r"矩阵推荐", "方向推荐"),
    (r"矩阵方向", "方向推荐"),
    (r"中性分", "居中水平"),
    (r"简历未体现", "画像未体现"),
]


def _clean_agent_text(text: str) -> str:
    old = text
    for pat, rep in AGENT_REPLACEMENTS:
        text = re.sub(pat, rep, text)
    return text if text != old else old


def main() -> None:
    dry_run = "--dry-run" in sys.argv
    keep_per_title = 2
    conn = get_conn()
    try:
        # 1. 历史报告正文
        report_changed = 0
        for row in conn.execute("SELECT id, content_json FROM reports").fetchall():
            try:
                data = json.loads(row["content_json"] or "{}")
            except json.JSONDecodeError:
                continue
            cleaned = _walk_json(data)
            new_json = json.dumps(cleaned, ensure_ascii=False)
            if new_json != row["content_json"]:
                report_changed += 1
                if not dry_run:
                    conn.execute(
                        "UPDATE reports SET content_json = ? WHERE id = ?",
                        (new_json, row["id"]),
                    )

        # 2. 历史 Agent 助手消息
        msg_changed = 0
        msg_rows = conn.execute(
            "SELECT id, content FROM agent_messages WHERE role = 'assistant'"
        ).fetchall()
        for row in msg_rows:
            cleaned = _clean_agent_text(row["content"] or "")
            if cleaned != (row["content"] or ""):
                msg_changed += 1
                if not dry_run:
                    conn.execute(
                        "UPDATE agent_messages SET content = ? WHERE id = ?",
                        (cleaned, row["id"]),
                    )

        # 3. 清理开发/卡死会话，并按学生+标题保留最新 N 条
        sess_rows = conn.execute(
            "SELECT s.id, s.student_id, s.status, "
            "(SELECT m.content FROM agent_messages m WHERE m.session_id = s.id AND m.role = 'user' "
            " ORDER BY m.id LIMIT 1) AS title "
            "FROM agent_sessions s ORDER BY s.id DESC"
        ).fetchall()
        keep_ids: set[int] = set()
        title_seen: dict[tuple[int, str], int] = {}
        deleted_sessions = 0
        for row in sess_rows:
            title = str(row["title"] or "").strip()
            normalized = re.sub(r"CC(?:L)?[A-Z0-9]{8,}", "", title)
            normalized = re.sub(r"\s+", " ", normalized).strip() or "(空会话)"
            if row["status"] != "done" or title in ("test", "??", "??") or not title:
                continue  # 删除开发/异常会话（不进 keep_ids）
            key = (row["student_id"], normalized)
            if title_seen.get(key, 0) >= keep_per_title:
                continue
            title_seen[key] = title_seen.get(key, 0) + 1
            keep_ids.add(row["id"])
        delete_ids = [row["id"] for row in sess_rows if row["id"] not in keep_ids]
        deleted_sessions = len(delete_ids)
        if not dry_run and delete_ids:
            placeholders = ",".join("?" * len(delete_ids))
            conn.execute(
                f"DELETE FROM agent_messages WHERE session_id IN ({placeholders})", delete_ids
            )
            conn.execute(
                f"DELETE FROM agent_sessions WHERE id IN ({placeholders})", delete_ids
            )

        if not dry_run:
            conn.commit()
        prefix = "[dry-run] " if dry_run else ""
        print(
            f"{prefix}报告正文更新 {report_changed} 份；Agent 消息清洗 {msg_changed} 条；"
            f"清理会话 {deleted_sessions} 个（保留 {len(keep_ids)} 个）"
        )
    finally:
        conn.close()


if __name__ == "__main__":
    main()
