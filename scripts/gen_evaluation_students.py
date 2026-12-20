# -*- coding: utf-8 -*-
"""生成 30 份模拟学生档案评估集（Task 8.1）。

实现思路：
1. 按 8 个专业 × 本科/大专/硕士 × 强/中/弱水平 × 8 类意向方向，确定性生成 30 份档案。
2. 每份档案含两部分：简历正文（自然语言，供 LLM 抽取测试）与标注真值
   （技能集合映射 outputs/skill_lexicon.csv 标准名、五维强度含依据、学历/专业/经验），
   供评估脚本做字段级比对。
3. 产出 data/evaluation/students/student_001..030.json 与索引 outputs/evaluation_dataset_index.csv。
4. 校验：标注技能集合必须全部存在于技能词表，否则报错终止。

运行：python scripts/gen_evaluation_students.py
"""

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "data" / "evaluation" / "students"
INDEX_FILE = ROOT / "outputs" / "evaluation_dataset_index.csv"
LEXICON_FILE = ROOT / "outputs" / "skill_lexicon.csv"

# 技能简历短语模板（type: lang=语言/框架 tool=工具 concept=方法论/领域）
PHRASE = {
    "lang": {"强": "熟练掌握{X}，有实际项目应用经验", "中": "熟悉{X}，能独立完成基础开发任务", "弱": "了解{X}基础语法"},
    "tool": {"强": "熟练使用{X}完成日常开发工作", "中": "会使用{X}完成基本操作", "弱": "接触过{X}"},
    "concept": {"强": "系统学习过{X}，有实践经历", "中": "掌握{X}基本方法", "弱": "对{X}有初步认识"},
}
SKILL_TYPE = {
    "Java": "lang", "Python": "lang", "JavaScript": "lang", "HTML": "lang", "CSS": "lang",
    "Vue": "lang", "React": "lang", "Spring": "lang", "Spring Boot": "lang", "MyBatis": "lang",
    "Flask": "lang", "Scrapy": "tool", "Node.js": "lang", "微信小程序": "lang",
    "MySQL": "tool", "Redis": "tool", "SQL": "lang", "Linux": "tool", "Git": "tool",
    "Shell": "lang", "Docker": "tool", "Nginx": "tool", "Jenkins": "tool", "Zabbix": "tool",
    "Prometheus": "tool", "Kubernetes": "tool", "Pandas": "tool", "ECharts": "tool",
    "Tableau": "tool", "帆软": "tool", "Postman": "tool", "Selenium": "tool", "JMeter": "tool",
    "Axure": "tool", "pytest": "tool", "自动化测试": "concept", "接口测试": "concept",
    "性能测试": "concept", "数据分析": "concept", "数据挖掘": "concept", "数据仓库": "concept",
    "ETL": "concept", "网络安全": "concept", "渗透测试": "concept", "等保": "concept",
    "漏洞扫描": "concept", "爬虫": "concept", "项目管理": "concept", "BI": "concept",
    "HTML5": "lang", "CSS3": "lang", "jQuery": "lang",
}

# 各方向：核心技能（按重要性排序）+ 工具技能；项目模板（强/中档用 p1，弱档用 p2 或无项目）
DIRECTION = {
    "Java 后端开发": {
        "core": ["Java", "Spring Boot", "MySQL", "MyBatis", "Redis", "SQL"],
        "tool": ["Linux", "Git"],
        "cert": "软考初级程序员",
        "projects": [
            {"项目名称": "校园二手交易平台", "时间": "2026-03 至 2026-06",
             "项目描述": "基于 Spring Boot + MySQL + Redis 实现商品发布、下单与消息通知，使用 Redis 缓存热点数据，日均承载校内 300+ 次访问",
             "我的职责": "负责后端接口开发与数据库表设计，编写 MyBatis 映射与核心业务逻辑"},
            {"项目名称": "图书借阅管理系统", "时间": "2025-09 至 2025-12",
             "项目描述": "基于 Java + MySQL 实现借阅归还流程与逾期提醒，编写 SQL 统计报表",
             "我的职责": "独立完成后端功能与数据库设计"},
        ],
    },
    "Web 前端开发": {
        "core": ["JavaScript", "Vue", "HTML", "CSS", "ECharts", "HTML5"],
        "tool": ["Git", "Node.js"],
        "cert": "计算机二级",
        "projects": [
            {"项目名称": "校园活动报名页面", "时间": "2026-03 至 2026-06",
             "项目描述": "基于 Vue + Element Plus 实现活动列表、报名表单与状态展示，使用 ECharts 绘制报名统计图",
             "我的职责": "负责页面组件开发与后端接口联调"},
            {"项目名称": "个人博客静态站", "时间": "2025-09 至 2025-12",
             "项目描述": "使用 HTML/CSS/JavaScript 手写响应式布局与轮播组件",
             "我的职责": "独立完成全部页面"},
        ],
    },
    "软件测试": {
        "core": ["自动化测试", "接口测试", "Postman", "Selenium", "性能测试", "JMeter"],
        "tool": ["Python", "Linux"],
        "cert": "计算机二级",
        "projects": [
            {"项目名称": "电商网站功能测试实践", "时间": "2026-03 至 2026-06",
             "项目描述": "针对登录、购物车、下单流程设计 60+ 条测试用例，编写 Selenium 回归脚本，接口用 Postman 做参数化验证",
             "我的职责": "负责用例设计、执行与缺陷提交跟踪"},
            {"项目名称": "学生管理系统接口测试", "时间": "2025-09 至 2025-12",
             "项目描述": "对增删改查接口做参数化测试，用 JMeter 完成 100 并发压测并输出报告",
             "我的职责": "独立完成接口测试与压测报告"},
        ],
    },
    "数据分析": {
        "core": ["Python", "SQL", "数据分析", "Tableau", "数据挖掘", "MySQL"],
        "tool": ["帆软", "Linux"],
        "cert": "计算机二级",
        "projects": [
            {"项目名称": "电商销售数据分析", "时间": "2026-03 至 2026-06",
             "项目描述": "用 Python 及其数据处理库清洗 10 万行订单数据，分析品类销量与复购率，Tableau 制作可视化看板",
             "我的职责": "负责数据清洗、分析与看板搭建"},
            {"项目名称": "校园食堂消费数据分析", "时间": "2025-09 至 2025-12",
             "项目描述": "用 SQL 聚合消费记录，输出高峰时段与档口排行报表",
             "我的职责": "独立完成取数与分析"},
        ],
    },
    "运维工程师": {
        "core": ["Linux", "Docker", "Nginx", "Shell", "Jenkins", "Zabbix"],
        "tool": ["Git", "Prometheus"],
        "cert": "红帽 RHCSA",
        "projects": [
            {"项目名称": "实验室服务器维护", "时间": "2026-03 至 2026-06",
             "项目描述": "用 Docker 部署 5 套实验环境，编写 Shell 巡检脚本监控磁盘与进程，配置 Jenkins 自动构建",
             "我的职责": "负责环境部署与日常巡检"},
            {"项目名称": "个人网站部署实践", "时间": "2025-09 至 2025-12",
             "项目描述": "在云服务器部署静态站点，配置 Nginx 反向代理与 HTTPS",
             "我的职责": "独立完成部署"},
        ],
    },
    "网络安全": {
        "core": ["网络安全", "漏洞扫描", "等保", "Linux", "Python"],
        "tool": ["Git", "Shell"],
        "cert": "NISP 一级",
        "projects": [
            {"项目名称": "校园靶场漏洞扫描实践", "时间": "2026-03 至 2026-06",
             "项目描述": "对校内模拟靶场开展漏洞扫描与弱口令排查，整理加固建议并复测",
             "我的职责": "负责扫描执行与报告撰写"},
            {"项目名称": "Web 安全学习靶场", "时间": "2025-09 至 2025-12",
             "项目描述": "练习 SQL 注入与 XSS 的原理与防护，记录实验笔记",
             "我的职责": "独立完成全部实验"},
        ],
    },
    "Python 数据开发": {
        "core": ["Python", "MySQL", "爬虫", "Flask", "数据仓库", "Linux"],
        "tool": ["Git", "ETL"],
        "cert": "软考初级程序员",
        "projects": [
            {"项目名称": "招聘数据爬取与分析", "时间": "2026-03 至 2026-06",
             "项目描述": "用 Scrapy 爬取招聘岗位数据入库 MySQL，做技能词频统计并输出报表",
             "我的职责": "负责爬虫编写与数据入库"},
            {"项目名称": "天气数据查询小工具", "时间": "2025-09 至 2025-12",
             "项目描述": "定时抓取天气接口入库，用 Flask 提供查询接口",
             "我的职责": "独立开发"},
        ],
    },
    "产品与数据运营": {
        "core": ["项目管理", "Axure", "SQL", "数据分析", "BI", "帆软"],
        "tool": ["Python"],
        "cert": "计算机二级",
        "projects": [
            {"项目名称": "校园二手平台需求分析", "时间": "2026-03 至 2026-06",
             "项目描述": "访谈 20 名同学梳理核心需求，用 Axure 输出原型与业务流程图",
             "我的职责": "负责需求调研与原型文档"},
            {"项目名称": "社团活动数据报表", "时间": "2025-09 至 2025-12",
             "项目描述": "用帆软制作活动参与数据报表，向社团例会汇报运营情况",
             "我的职责": "负责报表制作"},
        ],
    },
}

# 30 份档案的组合计划：(专业, 学历, 院校层次, 水平, 方向, 城市)
PLAN = [
    ("软件工程", "本科", "普通一本", "强", "Java 后端开发", "广州"),
    ("软件工程", "本科", "普通二本", "中", "Web 前端开发", "深圳"),
    ("软件工程", "本科", "普通二本", "弱", "软件测试", "东莞"),
    ("计算机科学与技术", "本科", "普通一本", "强", "数据分析", "杭州"),
    ("计算机科学与技术", "本科", "普通一本", "中", "Java 后端开发", "广州"),
    ("计算机科学与技术", "本科", "普通二本", "弱", "Web 前端开发", "佛山"),
    ("网络工程", "本科", "普通二本", "中", "运维工程师", "深圳"),
    ("网络工程", "本科", "普通二本", "弱", "软件测试", "长沙"),
    ("物联网工程", "本科", "普通二本", "中", "Python 数据开发", "成都"),
    ("物联网工程", "大专", "高职专科", "弱", "运维工程师", "东莞"),
    ("数据科学与大数据技术", "本科", "普通一本", "强", "数据分析", "广州"),
    ("数据科学与大数据技术", "本科", "普通二本", "中", "Python 数据开发", "深圳"),
    ("数据科学与大数据技术", "本科", "普通二本", "弱", "软件测试", "西安"),
    ("信息安全", "本科", "普通一本", "强", "网络安全", "广州"),
    ("信息安全", "本科", "普通二本", "中", "网络安全", "成都"),
    ("信息安全", "本科", "普通二本", "弱", "运维工程师", "长沙"),
    ("人工智能", "硕士", "双一流硕士", "强", "Python 数据开发", "深圳"),
    ("人工智能", "本科", "普通一本", "中", "Python 数据开发", "杭州"),
    ("人工智能", "本科", "普通二本", "弱", "Web 前端开发", "佛山"),
    ("信息管理与信息系统", "本科", "普通二本", "中", "产品与数据运营", "广州"),
    ("信息管理与信息系统", "本科", "普通二本", "弱", "产品与数据运营", "东莞"),
    ("软件工程", "大专", "高职专科", "中", "Java 后端开发", "佛山"),
    ("软件工程", "大专", "高职专科", "弱", "Web 前端开发", "东莞"),
    ("计算机科学与技术", "硕士", "双一流硕士", "强", "Java 后端开发", "深圳"),
    ("计算机科学与技术", "本科", "普通二本", "中", "软件测试", "广州"),
    ("网络工程", "本科", "普通一本", "强", "运维工程师", "深圳"),
    ("数据科学与大数据技术", "大专", "高职专科", "中", "数据分析", "成都"),
    ("软件工程", "本科", "普通一本", "强", "Web 前端开发", "深圳"),
    ("物联网工程", "本科", "普通一本", "强", "软件测试", "广州"),
    ("计算机科学与技术", "本科", "普通二本", "弱", "Java 后端开发", "长沙"),
]

NAMES = [
    "张明远", "李思齐", "王梓涵", "陈嘉航", "刘雨桐", "黄志远", "吴晓彤", "郑博文", "林静怡", "赵天宇",
    "孙悦宁", "周子墨", "何俊杰", "高心怡", "罗俊熙", "谢雨欣", "唐睿哲", "韩雪莹", "冯子豪", "曹语汐",
    "邓浩然", "许若彤", "傅泽宇", "沈曼妮", "曾凯琳", "彭奕辰", "吕佳琪", "苏正豪", "卢晓萌", "蒋文博",
]

LEVEL_SKILL_COUNT = {"强": (6, 8), "中": (3, 5), "弱": (1, 3)}
LEVEL_PROJECTS = {"强": 2, "中": 1, "弱": 1}
LEVEL_INTERN = {"强": True, "中": False, "弱": False}


def skill_phrase(skill: str, level: str) -> str:
    return PHRASE[SKILL_TYPE[skill]][level].format(X=skill)


def pick_skills(direction: dict, level: str) -> list[str]:
    lo, hi = LEVEL_SKILL_COUNT[level]
    pool = direction["core"] + direction["tool"]
    if level == "强":
        return pool[:7]
    if level == "中":
        return pool[:4]
    return pool[:2]


def pick_certs(level: str, index: int, direction: dict) -> list[str]:
    if level == "强":
        certs = ["CET-4", direction["cert"]]
        if index % 3 == 0:
            certs.insert(1, "CET-6")
        return certs
    if level == "中":
        return ["CET-4"]
    return ["CET-4"] if index % 2 == 0 else []


def intern_text(has_intern: bool, direction: str, city: str) -> list[dict]:
    if not has_intern:
        return []
    duty = {
        "Java 后端开发": "参与公司管理系统的接口开发与单元测试",
        "Web 前端开发": "参与官网页面改版，负责 3 个活动页面的开发",
        "软件测试": "参与版本回归测试，执行用例并提交缺陷报告",
        "数据分析": "参与业务周报取数与看板维护",
        "运维工程师": "参与服务器巡检与告警处理",
        "网络安全": "参与安全设备日志审计与基线核查",
        "Python 数据开发": "参与数据脚本维护与报表开发",
        "产品与数据运营": "参与竞品调研与活动数据整理",
    }[direction]
    return [{"公司": f"{city}某科技公司", "时间": "2026-07 至 2026-09", "岗位": "实习生", "内容": duty}]


def soft_strength(level: str, index: int) -> dict:
    """五维强度标注与依据（依据引用简历正文原文）。"""
    if level == "强":
        return {
            "维度强度": {"沟通能力": "强", "抗压能力": "强", "学习能力": "强", "创新能力": "中" if index % 2 else "强", "实习能力": "强"},
            "维度依据": {
                "沟通能力": "校园经历：担任学习委员，组织过 5 次班级技术分享",
                "抗压能力": "自我评价：多任务并行时合理排期，考试周仍按期交付两个课程项目",
                "学习能力": "自我评价：自学新技术并应用到项目（如 Redis 缓存）",
                "创新能力": "项目经历：在项目中主动引入缓存方案优化查询速度",
                "实习能力": "实习经历：完成暑期实习并获转正意向",
            },
        }
    if level == "中":
        return {
            "维度强度": {"沟通能力": "中", "抗压能力": "中", "学习能力": "强", "创新能力": "弱", "实习能力": "弱"},
            "维度依据": {
                "沟通能力": "自我评价：性格随和，能与同学协作完成任务",
                "抗压能力": "自我评价：能承受一定的项目压力",
                "学习能力": "自我评价：遇到问题会主动查资料解决",
                "创新能力": "简历正文：无创新相关事例",
                "实习能力": "简历正文：无实习经历",
            },
        }
    return {
        "维度强度": {"沟通能力": "中", "抗压能力": "弱", "学习能力": "中", "创新能力": "弱", "实习能力": "弱"},
        "维度依据": {
            "沟通能力": "自我评价：性格踏实，愿意沟通",
            "抗压能力": "简历正文：无抗压相关经历佐证",
            "学习能力": "自我评价：愿意学习",
            "创新能力": "简历正文：无创新相关事例",
            "实习能力": "简历正文：无实习经历",
        },
    }


SOFT_EVAL = {
    "强": "责任心强，担任学习委员并组织多次班级技术分享；多任务并行时能合理排期、按时交付；乐于自学新技术并应用到项目中。",
    "中": "性格随和，能与同学协作完成任务；学习态度端正，遇到问题会主动查资料解决；能承受一定的项目压力。",
    "弱": "性格踏实，愿意学习新知识；希望在实习和实际工作中逐步提升自己。",
}
CAMPUS = {
    "强": "担任班级学习委员，组织 5 次技术分享会；参与校内编程社团活动。",
    "中": "参加过校内社团活动，协助组织班级事务。",
    "弱": "",
}


def build_profile(idx: int, name: str, plan: tuple, lexicon_names: set[str]) -> dict:
    major, edu, tier, level, direction, city = plan
    d = DIRECTION[direction]
    skills = pick_skills(d, level)
    missing = set(skills) - lexicon_names
    if missing:
        raise SystemExit(f"student_{idx:03d} 标注技能不在词表中: {missing}")
    projects = d["projects"][: LEVEL_PROJECTS[level]] if level != "弱" or idx % 2 else d["projects"][1:2]
    if level == "弱" and idx % 3 == 0:
        projects = []
    interns = intern_text(LEVEL_INTERN[level], direction, city)
    soft = soft_strength(level, idx)
    resume = {
        "教育背景": f"{tier}，{major}专业，预计 2027-06 毕业",
        "专业技能": [skill_phrase(s, level) for s in skills],
        "证书": pick_certs(level, idx, d),
        "项目经历": projects,
        "实习经历": interns,
        "校园经历": CAMPUS[level],
        "自我评价": SOFT_EVAL[level],
    }
    return {
        "student_id": f"student_{idx:03d}",
        "姓名": name,
        "基本信息": {
            "学历": edu, "专业": major, "院校层次": tier,
            "毕业时间": "2027-06", "意向城市": city, "意向岗位方向": direction,
            "水平档位": level,
        },
        "简历正文": resume,
        "标注真值": {
            "技能集合": skills,
            "学历": edu,
            "专业方向": major,
            "经验年限": 0,
            "证书清单": resume["证书"],
            **soft,
        },
    }


def main() -> None:
    with open(LEXICON_FILE, encoding="utf-8-sig") as f:
        lexicon_names = {row["技能名"] for row in csv.DictReader(f)}

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    INDEX_FILE.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for i, (plan, name) in enumerate(zip(PLAN, NAMES), start=1):
        profile = build_profile(i, name, plan, lexicon_names)
        out_file = OUT_DIR / f"{profile['student_id']}.json"
        out_file.write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
        rows.append({
            "序号": i, "student_id": profile["student_id"], "姓名": name,
            "专业": plan[0], "学历": plan[1], "水平档位": plan[3],
            "意向方向": plan[4], "意向城市": plan[5],
            "技能数": len(profile["标注真值"]["技能集合"]),
            "证书数": len(profile["标注真值"]["证书清单"]),
        })

    with open(INDEX_FILE, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    levels = {}
    for r in rows:
        levels[r["水平档位"]] = levels.get(r["水平档位"], 0) + 1
    print(f"生成 {len(rows)} 份档案 -> {OUT_DIR}")
    print(f"水平分布: {levels}")
    print(f"索引: {INDEX_FILE}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
