# -*- coding: utf-8 -*-
"""JD 数据清洗与建库脚本（Task 2）。

实现思路：
1. 读取 data/raw 下 JD 采样 xls（9958 行）。
2. 字段映射为命题口径（职位名称/工作地址/薪资范围/公司全称/所属行业/人员规模/
   企业性质/职位编码/职位描述/公司简介），附加更新日期与来源地址。
3. 清洗：去 HTML 标签、空白归一、空值归一、薪资解析为统一"元/月"区间、
   地址去掉 "-None" 尾巴、行业字段内去重、按职位编码去重。
4. 统计有效记录/无效记录/空行数量，输出 outputs/jd_clean_stats.csv。
5. 建库 data/app.db（jobs、job_portraits、graph_edges、students、reports 五表），
   清洗后数据入 jobs 表。
6. 基于种子技能词典在职位描述中统计技能出现岗位数，产出 outputs/skill_lexicon.csv
   （含别名映射，供人岗匹配引擎做确定性匹配）。

运行：python scripts/clean_jd_data.py
"""

import json
import re
import sqlite3
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RAW_FILE = ROOT / "data" / "raw" / "基于AI的大学生职业规划智能体-JD采样数据.xls"
PROCESSED_FILE = ROOT / "data" / "processed" / "jd_clean.csv"
DB_FILE = ROOT / "data" / "app.db"
STATS_FILE = ROOT / "outputs" / "jd_clean_stats.csv"
LEXICON_FILE = ROOT / "outputs" / "skill_lexicon.csv"

COLUMN_MAP = {
    "岗位名称": "职位名称",
    "地址": "工作地址",
    "薪资范围": "薪资范围",
    "公司名称": "公司全称",
    "所属行业": "所属行业",
    "公司规模": "人员规模",
    "公司类型": "企业性质",
    "岗位编码": "职位编码",
    "岗位详情": "职位描述",
    "公司详情": "公司简介",
    "更新日期": "更新日期",
    "岗位来源地址": "岗位来源地址",
}

EMPTY_LIKE = {"", "none", "null", "nan", "无", "暂无"}

HTML_TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")

# 薪资格式：支持 "3000-4000元" "120-150元/天" "1-1.3万" "1万-2万/月" "15-25万/年" "8千-1.2万"
SALARY_PATTERNS = [
    # (正则, 单位倍率, 周期倍率)  单位: 1=元 万=10000 千=1000; 周期: 月=1 天=22工作日 年=/12
    (re.compile(r"(\d+(?:\.\d+)?)\s*[-~至到]\s*(\d+(?:\.\d+)?)\s*万?\s*元?\s*/?\s*年"), 1.0, 1 / 12),
    (re.compile(r"(\d+(?:\.\d+)?)\s*[-~至到]\s*(\d+(?:\.\d+)?)\s*元\s*/\s*天"), 1.0, 22.0),
    (re.compile(r"(\d+(?:\.\d+)?)\s*[-~至到]\s*(\d+(?:\.\d+)?)\s*元\s*/\s*时"), 1.0, 22.0 * 8),
    (re.compile(r"(\d+(?:\.\d+)?)\s*万?\s*[-~至到]\s*(\d+(?:\.\d+)?)\s*万"), 10000.0, 1.0),
    (re.compile(r"(\d+(?:\.\d+)?)\s*千\s*[-~至到]\s*(\d+(?:\.\d+)?)\s*千"), 1000.0, 1.0),
    (re.compile(r"(\d+(?:\.\d+)?)\s*千\s*[-~至到]\s*(\d+(?:\.\d+)?)\s*万"), 1000.0, 1.0),
    (re.compile(r"(\d+(?:\.\d+)?)\s*[-~至到]\s*(\d+(?:\.\d+)?)\s*元"), 1.0, 1.0),
    (re.compile(r"^(\d+(?:\.\d+)?)\s*[-~至到]\s*(\d+(?:\.\d+)?)$"), 1.0, 1.0),
]


def norm_text(value) -> str:
    """空白归一 + 空值归一。"""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    text = WS_RE.sub(" ", str(value)).strip()
    return "" if text.lower() in EMPTY_LIKE else text


def clean_description(text: str) -> str:
    """去 HTML 标签并压缩空白。"""
    text = norm_text(text)
    if not text:
        return ""
    text = HTML_TAG_RE.sub("\n", text)
    text = re.sub(r"\n{2,}", "\n", text)
    return WS_RE.sub(" ", text).strip()


def parse_salary(text: str):
    """把薪资格式统一解析为 (薪资下限, 薪资上限)，单位元/月；无法解析返回 (None, None)。"""
    text = norm_text(text).replace("，", ",").replace(" ", "")
    if not text or "面议" in text:
        return None, None
    for pattern, unit_rate, period_rate in SALARY_PATTERNS:
        match = pattern.search(text)
        if match:
            low = float(match.group(1)) * unit_rate * period_rate
            high = float(match.group(2)) * unit_rate * period_rate
            if low > high:
                low, high = high, low
            return round(low, 1), round(high, 1)
    return None, None


def clean_address(text: str) -> str:
    """去掉 '郑州-None' 一类脏尾巴与多余分隔。"""
    text = norm_text(text)
    return re.sub(r"[-–—]?\s*none\s*$", "", text, flags=re.I).strip(" -–—")


def clean_industry(text: str) -> str:
    """行业字段内去重，保留首次出现顺序。"""
    text = norm_text(text)
    if not text:
        return ""
    seen, result = set(), []
    for part in re.split(r"[,，、;；/]", text):
        part = part.strip()
        if part and part not in seen:
            seen.add(part)
            result.append(part)
    return ",".join(result)


# ---------------- 技能种子词典（技能名 -> 别名列表；中文直接子串，英文按词边界） ----------------

SKILL_LEXICON_SEED: dict[str, list[str]] = {
    # 编程语言
    "Java": ["java"], "Python": ["python"], "JavaScript": ["js", "javascript"],
    "TypeScript": ["ts", "typescript"], "C++": ["c\\+\\+", "cpp"], "C#": ["c#"],
    "Go": ["golang", "go语言"], "PHP": ["php"], "Ruby": ["ruby"], "Swift": ["swift"],
    "Kotlin": ["kotlin"], "Scala": ["scala"], "R": ["r语言"], "Rust": ["rust"],
    "SQL": ["sql"], "Shell": ["shell脚本", "bash"], "HTML": ["html"], "CSS": ["css"],
    # 前端
    # 方向级技能：JD 常以“Web前端页面开发/前端工程师”等短语泛指方向而不点名具体框架，
    # 无此条目时此类 JD 词表扫描为 0 命中，职业技能按中性分失真（缺陷清单 #1）。
    # 别名收窄：裸"前端"会把"配合前端联调"（47.8% 的含前端 JD 职位名称不含前端）与
    # "毫米波雷达前端"等硬件语义误标为 required，故限定典型招聘短语（156 岗命中）。
    "前端开发": ["web前端", "前端开发", "前端页面", "前端工程师"],
    "Vue": ["vue"], "React": ["react"], "Angular": ["angular"], "jQuery": ["jquery"],
    "Node.js": ["node\\.?js", "nodejs"], "微信小程序": ["小程序", "微信小程序"],
    "Uni-app": ["uni-?app"], "HTML5": ["html5", "h5"], "CSS3": ["css3"],
    "Bootstrap": ["bootstrap"], "Webpack": ["webpack"], "Vite": ["vite"],
    "ECharts": ["echarts"], "Ant Design": ["ant-?design", "antd"],
    "Next.js": ["next\\.js", "nextjs"], "Pinia": ["pinia"], "Element Plus": ["element-plus", "element plus", "elementplus"],
    "Axios": ["axios"], "性能优化": ["性能优化", "首屏优化", "加载优化"],
    # 后端框架
    "Spring": ["spring"], "Spring Boot": ["springboot", "spring boot", "spring-boot"],
    "Spring Cloud": ["springcloud", "spring cloud", "spring-cloud"],
    "Spring MVC": ["spring mvc", "springmvc"], "MyBatis-Plus": ["mybatis-plus", "mybatisplus"],
    "JVM": ["jvm", "java虚拟机"], "并发编程": ["并发编程", "多线程"], "分布式事务": ["分布式事务", "seata"],
    "MyBatis": ["mybatis"], "Django": ["django"], "Flask": ["flask"],
    "FastAPI": ["fastapi"], "Laravel": ["laravel"], "ThinkPHP": ["thinkphp"],
    ".NET": ["\\.net", "dotnet"], "Express": ["express"], "Hibernate": ["hibernate"],
    # 数据库
    "MySQL": ["mysql"], "Oracle": ["oracle"], "SQL Server": ["sqlserver", "sql server", "mssql"],
    "PostgreSQL": ["postgres", "postgresql"], "MongoDB": ["mongo", "mongodb"],
    "Redis": ["redis"], "Elasticsearch": ["elastic", "es搜索引擎"], "Hive": ["hive"],
    "HBase": ["hbase"], "ClickHouse": ["clickhouse"], "达梦": ["达梦"], "人大金仓": ["人大金仓"],
    # 大数据
    "Hadoop": ["hadoop"], "Spark": ["spark"], "Flink": ["flink"], "Kafka": ["kafka"],
    "Storm": ["storm"], "DataX": ["datax"], "Sqoop": ["sqoop"],
    # AI / 数据科学
    "PyTorch": ["pytorch"], "TensorFlow": ["tensorflow"], "机器学习": ["机器学习"],
    "深度学习": ["深度学习"], "NLP": ["nlp", "自然语言处理"], "计算机视觉": ["计算机视觉", "cv"],
    "OpenCV": ["opencv"], "大模型": ["大模型", "llm", "gpt"], "RAG": ["rag", "检索增强"],
    "Keras": ["keras"], "Sklearn": ["sklearn", "scikit"], "Pandas": ["pandas"],
    "NumPy": ["numpy"], "YOLO": ["yolo"], "PaddlePaddle": ["paddle", "飞桨"],
    "MindSpore": ["mindspore", "mindspore"], "数据挖掘": ["数据挖掘"], "数据分析": ["数据分析"],
    "Prompt工程": ["prompt工程", "prompt 工程", "prompt设计", "prompt 设计", "提示词工程", "提示词"],
    "Function Calling": ["function calling", "functioncall", "函数调用", "工具调用"],
    "Pydantic": ["pydantic"], "LangChain": ["langchain"], "结构化输出": ["结构化输出"],
    "智能体": ["智能体", "agent开发", "ai agent"], "向量数据库": ["向量数据库", "向量库", "milvus", "faiss"],
    "Embedding": ["embedding", "文本嵌入", "词嵌入"], "模型微调": ["模型微调", "微调", "fine-tun", "lora"],
    "Transformer": ["transformer"], "目标检测": ["目标检测"], "图像分类": ["图像分类"],
    "模型压缩": ["模型压缩", "模型量化"], "推荐系统": ["推荐系统"], "数据标注": ["数据标注"],
    # 云 / 运维
    "Linux": ["linux", "centos", "ubuntu"], "Docker": ["docker"],
    "Kubernetes": ["k8s", "kubernetes"], "Jenkins": ["jenkins"], "Git": ["git"],
    "SVN": ["svn"], "Nginx": ["nginx"], "Tomcat": ["tomcat"], "阿里云": ["阿里云", "aliyun"],
    "腾讯云": ["腾讯云"], "华为云": ["华为云"], "AWS": ["aws"], "CI/CD": ["ci/?cd", "持续集成"],
    "Zabbix": ["zabbix"], "Prometheus": ["prometheus"], "Grafana": ["grafana"],
    "OpenStack": ["openstack"],
    # 测试
    "自动化测试": ["自动化测试"], "性能测试": ["性能测试"], "接口测试": ["接口测试"],
    "功能测试": ["功能测试"], "数据测试": ["数据测试"], "驻场测试": ["驻场测试"],
    "测试开发": ["测试开发"], "测试用例": ["测试用例", "用例设计"], "禅道": ["禅道"],
    "Allure": ["allure"],
    "Selenium": ["selenium"], "JMeter": ["jmeter"], "Postman": ["postman"],
    "LoadRunner": ["loadrunner"], "单元测试": ["单元测试"], "pytest": ["pytest"],
    "运维": ["运维", "sre", "运维开发"],
    # 安全
    "网络安全": ["网络安全"], "渗透测试": ["渗透测试"], "等保": ["等保"], "漏洞扫描": ["漏洞扫描"],
    # 移动端
    "Android": ["android", "安卓"], "iOS": ["ios开发", "ios"], "鸿蒙": ["鸿蒙", "harmonyos"],
    "Flutter": ["flutter"], "React Native": ["react-?native"],
    # 架构与工程
    "微服务": ["微服务"], "分布式": ["分布式"], "高并发": ["高并发"], "消息队列": ["消息队列"],
    "RabbitMQ": ["rabbitmq"], "RocketMQ": ["rocketmq"], "Kafka流": [],
    "GraphQL": ["graphql"], "WebSocket": ["websocket"], "区块链": ["区块链"],
    "爬虫": ["爬虫"], "Scrapy": ["scrapy"], "数据仓库": ["数据仓库"], "数据中台": ["数据中台"],
    "ETL": ["etl"], "BI": ["bi报表", "bi系统"], "Tableau": ["tableau"], "帆软": ["帆软", "finereport"],
    "Axure": ["axure"], "Figma": ["figma"], "Photoshop": ["photoshop", "ps"],
    "UI设计": ["ui设计", "ui设计师"], "项目管理": ["项目管理"], "PMP": ["pmp"], "软考": ["软考"],
    # 嵌入式 / 硬件
    "嵌入式": ["嵌入式"], "汇编": ["汇编"], "AUTOSAR": ["autosar"], "CAN总线": ["can总线", "canoe"],
    "单片机": ["单片机", "stm32", "mcu"],
}


def skill_match_pattern(alias: str) -> re.Pattern:
    """别名匹配编译规则（与 server/app/core/lexicon.compile_alias 口径一致）：
    含反斜杠的别名视为现成正则（如 c\\+\\+）；拉丁别名按词边界；中文别名直接子串。"""
    alias = alias.strip()
    if not alias:
        return re.compile(r"(?!x)x")  # 永不匹配
    if "\\" in alias:
        return re.compile(alias, re.I)
    if re.fullmatch(r"[a-z0-9+#./\-]+", alias):
        return re.compile(rf"(?<![a-z0-9+#]){alias}(?![a-z0-9+#])", re.I)
    return re.compile(re.escape(alias), re.I)


def build_skill_lexicon(descriptions: list[str]) -> pd.DataFrame:
    """统计每个技能（含别名）在职位描述中出现的岗位数与总次数。"""
    rows = []
    for skill, aliases in SKILL_LEXICON_SEED.items():
        if not aliases:
            continue
        patterns = [skill_match_pattern(a) for a in aliases]
        job_count = 0
        total_count = 0
        for desc in descriptions:
            if not desc:
                continue
            hits = sum(len(p.findall(desc)) for p in patterns)
            if hits:
                job_count += 1
                total_count += hits
        if job_count:
            rows.append({"技能名": skill, "别名": "|".join(aliases), "出现岗位数": job_count, "总出现次数": total_count})
    frame = pd.DataFrame(rows).sort_values("出现岗位数", ascending=False).reset_index(drop=True)
    frame.insert(0, "序号", range(1, len(frame) + 1))
    return frame


DDL = """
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


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(DDL)


def main() -> None:
    df = pd.read_excel(RAW_FILE, dtype=str)
    total_rows = len(df)

    # 全空行统计（基于原始 12 列）
    raw_empty_mask = df.apply(lambda r: all(norm_text(v) == "" for v in r), axis=1)
    empty_rows = int(raw_empty_mask.sum())
    df = df[~raw_empty_mask].copy()
    df = df.rename(columns=COLUMN_MAP)

    # 字段清洗
    text_cols = ["职位名称", "公司全称", "人员规模", "企业性质", "更新日期", "岗位来源地址"]
    for col in text_cols:
        df[col] = df[col].map(norm_text)
    df["职位描述"] = df["职位描述"].map(clean_description)
    df["公司简介"] = df["公司简介"].map(norm_text)
    df["工作地址"] = df["工作地址"].map(clean_address)
    df["所属行业"] = df["所属行业"].map(clean_industry)
    salary = df["薪资范围"].map(parse_salary)
    df["薪资下限"] = [s[0] for s in salary]
    df["薪资上限"] = [s[1] for s in salary]
    salary_ok = int(df["薪资下限"].notna().sum())
    salary_fail = int((df["薪资下限"].isna() & df["薪资范围"].map(lambda x: bool(norm_text(x)) and "面议" not in norm_text(x))).sum())

    # 去重（按职位编码，保留首条）与有效性判定
    before_dedupe = len(df)
    df = df.drop_duplicates(subset=["职位编码"], keep="first").reset_index(drop=True)
    dedupe_removed = before_dedupe - len(df)
    valid_mask = (df["职位名称"] != "") & (df["职位编码"] != "") & (df["职位描述"] != "")
    valid_rows = int(valid_mask.sum())
    invalid_rows = len(df) - valid_rows
    df["有效性"] = valid_mask.map({True: "有效", False: "无效"})

    # 输出清洗后数据
    PROCESSED_FILE.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(PROCESSED_FILE, index=False, encoding="utf-8-sig")

    # 统计 CSV
    stats = pd.DataFrame(
        {
            "指标": ["总行数", "空行数", "有效记录数", "无效记录数", "职位编码去重删除数", "薪资解析成功数", "薪资无法解析且非面议数"],
            "数量": [total_rows, empty_rows, valid_rows, invalid_rows, dedupe_removed, salary_ok, salary_fail],
        }
    )
    STATS_FILE.parent.mkdir(parents=True, exist_ok=True)
    stats.to_csv(STATS_FILE, index=False, encoding="utf-8-sig")

    # 建库入库
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_FILE) as conn:
        init_db(conn)
        rows = [
            (
                r["职位名称"], r["工作地址"], r["薪资范围"], r["薪资下限"], r["薪资上限"],
                r["公司全称"], r["所属行业"], r["人员规模"], r["企业性质"], r["职位编码"],
                r["职位描述"], r["公司简介"], r["更新日期"], r["岗位来源地址"],
            )
            for _, r in df[valid_mask].iterrows()
        ]
        conn.executemany(
            "INSERT OR IGNORE INTO jobs (职位名称, 工作地址, 薪资范围, 薪资下限, 薪资上限, 公司全称, "
            "所属行业, 人员规模, 企业性质, 职位编码, 职位描述, 公司简介, 更新日期, 岗位来源地址) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        job_count = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]

    # 技能词表
    lexicon = build_skill_lexicon(df.loc[valid_mask, "职位描述"].tolist())
    lexicon.to_csv(LEXICON_FILE, index=False, encoding="utf-8-sig")

    print("清洗完成：")
    print(stats.to_string(index=False))
    print(f"\nSQLite jobs 表入库岗位数：{job_count}")
    print(f"技能词表：{len(lexicon)} 项技能（前 10：{', '.join(lexicon['技能名'].head(10))}）")
    print(f"\n输出文件：\n  {PROCESSED_FILE}\n  {DB_FILE}\n  {STATS_FILE}\n  {LEXICON_FILE}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
