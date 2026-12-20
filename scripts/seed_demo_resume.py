# -*- coding: utf-8 -*-
"""生成并保存演示用原始简历（供简历优化 Skill 演示）。

用法：
    python scripts/seed_demo_resume.py            # 默认学生 5（李华），已有则跳过
    python scripts/seed_demo_resume.py --force    # 覆盖追加一份

说明：仅写入 resume_uploads，不重新调用 LLM 抽取画像，不改变现有学生画像。
简历内容与演示库学生 5 的既有画像事实保持一致（Java/MySQL/Dubbo、校园项目、实习、CET-4）。
"""

import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from docx import Document  # noqa: E402

from server.app.core.db import get_conn  # noqa: E402
from server.app.services.resume_parser import parse_resume  # noqa: E402
from server.app.services.resume_store import (  # noqa: E402
    commit_resume_upload,
    latest_upload,
    stage_resume_file,
)

DEFAULT_STUDENT_ID = 5

RESUME_SECTIONS = [
    ("李华", None),
    ("求职意向：Java 后端开发（校招/实习均可）", None),
    ("联系方式：138-0000-0000 ｜ 邮箱：lihua@example.com", None),
    ("", None),
    ("教育背景", "heading"),
    ("2022.09 - 2026.06　软件工程　本科", None),
    ("主修课程：数据结构、数据库原理、计算机网络、操作系统、Java 程序设计", None),
    ("", None),
    ("专业技能", "heading"),
    ("Java：熟练掌握面向对象、集合、异常与多线程基础，有后端项目开发经验", None),
    ("MySQL：熟练使用 SQL 与索引设计，能完成表结构设计与多表查询", None),
    ("Dubbo：了解 RPC 服务治理与接口暴露流程", None),
    ("HTML / CSS / JavaScript：掌握语义化标签、表单校验、Flex 与 Grid 布局及 ES6 基础", None),
    ("", None),
    ("项目经历", "heading"),
    ("校园二手交易平台（2023.09 - 2024.01）　后端开发", None),
    ("负责后端接口开发与数据库设计，使用 Java 与 MySQL 实现商品发布、订单查询等核心接口", None),
    ("为订单查询设计分页与统一返回结构，完成核心接口单元测试与接口文档整理", None),
    ("", None),
    ("实习经历", "heading"),
    ("广州某科技公司（2024.07 - 2024.08）　后端开发实习生", None),
    ("参与内部管理系统接口开发，配合完成需求沟通、接口联调与测试问题修复", None),
    ("", None),
    ("校园经历与荣誉", "heading"),
    ("担任班级学习委员，组织 4 次技术分享活动，协调同学完成课程项目组队与进度同步", None),
    ("获得校级二等奖学金、优秀学生干部", None),
    ("", None),
    ("证书", "heading"),
    ("大学英语四级（CET-4）", None),
]


def build_resume_docx() -> bytes:
    doc = Document()
    doc.add_heading("个人简历", level=0)
    for text, style in RESUME_SECTIONS:
        if not text:
            doc.add_paragraph("")
        elif style == "heading":
            doc.add_heading(text, level=1)
        else:
            doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _student_name(student_id: int) -> str:
    conn = get_conn()
    try:
        row = conn.execute("SELECT name FROM students WHERE id = ?", (int(student_id),)).fetchone()
    finally:
        conn.close()
    return row["name"] if row else f"学生{student_id}"


def main() -> None:
    force = "--force" in sys.argv
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    student_id = int(args[0]) if args else DEFAULT_STUDENT_ID
    name = _student_name(student_id)
    if name.startswith("学生") and _student_name(student_id) == f"学生{student_id}":
        raise SystemExit(f"学生不存在：{student_id}")
    if latest_upload(student_id) and not force:
        print(f"学生 {student_id}（{name}）已有原始简历，跳过；如需追加请加 --force")
        return
    data = build_resume_docx()
    filename = f"{name}-软件工程-后端开发简历.docx"
    text = parse_resume(filename, data)
    staged = stage_resume_file(filename, data)
    upload_id = commit_resume_upload(student_id, staged, filename, text)
    print(f"已保存演示简历：upload_id={upload_id} student_id={student_id} file={filename} text_len={len(text)}")


if __name__ == "__main__":
    main()
