# -*- coding: utf-8 -*-
"""岗位关联图谱构建脚本（SubTask 3.4）。

实现思路：
1. 图谱节点全部锚定 jobs 表真实职位名（保证前端点击节点可查看画像/JD）。
2. 垂直晋升链：初级岗 → 库内真实存在的晋升目标（销售线、项目线、法务线、技术转管理）。
3. 换岗路径：≥5 个岗位、每岗 ≥2 条，note 说明转岗逻辑与技能桥梁。
4. 全部节点先校验在库内存在，缺失则报错终止（防止悬空节点）。
5. 写入 graph_edges 表（先清后建），统计输出 outputs/graph_stats.csv。

运行：python scripts/build_job_graph.py
"""

import csv
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_FILE = ROOT / "data" / "app.db"
STATS_FILE = ROOT / "outputs" / "graph_stats.csv"

# ---------------- 垂直晋升链（from → to，note 说明晋升关联） ----------------
PROMOTION_EDGES = [
    ("销售助理", "销售工程师", "熟悉产品与客户资源后转为正式销售岗"),
    ("销售工程师", "大客户代表", "绑定大客户且业绩达标后晋升大客户销售"),
    ("大客户代表", "BD经理", "具备渠道拓展与商务谈判能力后晋升商务拓展管理"),
    ("电话销售", "销售工程师", "电销业绩达标后转为外访/大客户销售序列"),
    ("项目专员/助理", "项目经理/主管", "独立带项目并具备进度/成本管控能力后晋升"),
    ("律师助理", "律师", "通过法律职业资格考试并积累实务经验后晋升"),
    ("前端开发", "项目经理/主管", "技术骨干转项目管理通道"),
    ("测试工程师", "项目经理/主管", "质量骨干转项目管理通道"),
    ("Java", "项目经理/主管", "后端技术骨干转项目管理通道"),
    ("产品专员/助理", "项目经理/主管", "产品线转项目管控通道"),
    ("软件测试", "测试工程师", "从功能/接口测试深化到综合测试与测试方案设计"),
    ("软件测试", "项目经理/主管", "测试骨干转测试管理/项目管理通道"),
]

# ---------------- 换岗路径（每岗 ≥2 条，note 说明转岗逻辑与技能桥梁） ----------------
LATERAL_EDGES = [
    ("前端开发", "Java", "转全栈开发：补齐服务端语言、数据库与接口设计"),
    ("前端开发", "测试工程师", "转测试开发：前端自动化经验可迁移至 UI 自动化测试"),
    ("前端开发", "产品专员/助理", "转产品岗：熟悉交互实现逻辑，补需求分析与用户研究"),
    ("Java", "前端开发", "转全栈开发：补齐前端框架与页面工程化"),
    ("Java", "C/C++", "转底层/高性能方向：补内存管理与系统编程"),
    ("Java", "测试工程师", "转测试开发：单元测试与接口测试经验直接复用"),
    ("Java", "科研人员", "转算法/研究：补机器学习、论文阅读与实验设计"),
    ("软件测试", "测试工程师", "同属测试序列：补自动化与测试开发能力"),
    ("软件测试", "技术支持工程师", "转技术支持：缺陷复现与问题排查能力直接复用"),
    ("软件测试", "质量管理/测试", "转质量工程线：测试经验迁移至质量体系建设"),
    ("科研人员", "技术支持工程师", "科研转技术支持：技术理解与文档能力可迁移"),
    ("科研人员", "Java", "科研转工程开发：补业务系统与工程化经验"),
    ("测试工程师", "质量管理/测试", "转质量工程线：测试经验迁移至质量体系建设"),
    ("测试工程师", "技术支持工程师", "转技术支持：排障与问题复现能力直接复用"),
    ("测试工程师", "硬件测试", "转硬件测试：补电路基础与测试仪器操作"),
    ("技术支持工程师", "实施工程师", "同属交付序列：部署与排障经验互认"),
    ("技术支持工程师", "销售工程师", "转售前方向：产品理解深，补商务沟通"),
    ("实施工程师", "技术支持工程师", "同属交付序列：现场部署经验迁移至售后支持"),
    ("实施工程师", "项目专员/助理", "转项目管理：熟悉交付流程，补文档与协调能力"),
    ("实施工程师", "测试工程师", "转测试：熟悉系统部署与联调，补测试方法学"),
    ("网络客服", "售后客服", "同为客服序列：服务规范直接复用"),
    ("网络客服", "社区运营", "转运营：熟悉用户沟通，补活动策划与内容运营"),
    ("网络客服", "电话销售", "转销售：沟通能力强，补销售话术与抗压训练"),
    ("内容审核", "社区运营", "转运营：熟悉社区规则与用户行为，补内容策划"),
    ("内容审核", "网络客服", "转客服：熟悉平台规则与用户诉求处理"),
    ("社区运营", "游戏运营", "转游戏运营：用户运营方法迁移，补游戏行业认知"),
    ("社区运营", "运营助理/专员", "转通用运营序列：活动与内容经验直接复用"),
    ("运营助理/专员", "产品专员/助理", "转产品：贴近用户与数据，补需求文档能力"),
    ("电话销售", "网络客服", "转客服序列：话术与沟通经验直接复用"),
    ("销售运营", "商务专员", "转商务：熟悉销售数据与流程，补合同与谈判"),
    ("销售运营", "大客户代表", "转大客户销售：熟悉客户结构，补直接销售能力"),
]

EDGE_TYPES = {"晋升": PROMOTION_EDGES, "换岗": LATERAL_EDGES}


def main() -> None:
    conn = sqlite3.connect(DB_FILE)
    titles = {r[0] for r in conn.execute("SELECT DISTINCT 职位名称 FROM jobs")}

    # 节点存在性校验（防悬空节点）
    missing = sorted({t for edges in EDGE_TYPES.values() for e in edges for t in e[:2]} - titles)
    if missing:
        conn.close()
        raise SystemExit(f"以下图谱节点在 jobs 表中不存在，请修正：{'、'.join(missing)}")

    conn.execute("DELETE FROM graph_edges")
    rows = [
        (edge_type, from_job, to_job, note)
        for edge_type, edges in EDGE_TYPES.items()
        for from_job, to_job, note in edges
    ]
    conn.executemany(
        "INSERT INTO graph_edges (edge_type, from_job, to_job, note) VALUES (?, ?, ?, ?)", rows
    )
    conn.commit()

    # 统计：每节点换岗度数（出+入）
    degree: dict[str, int] = {}
    for from_job, to_job, _ in LATERAL_EDGES:
        degree[from_job] = degree.get(from_job, 0) + 1
        degree[to_job] = degree.get(to_job, 0) + 1
    multi = {t: d for t, d in degree.items() if d >= 2}

    STATS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with STATS_FILE.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["指标", "数值"])
        writer.writerow(["晋升边数", len(PROMOTION_EDGES)])
        writer.writerow(["换岗边数", len(LATERAL_EDGES)])
        writer.writerow(["图谱节点数（去重）", len(degree)])
        writer.writerow(["换岗路径 ≥2 条的岗位数", len(multi)])
        for t in sorted(multi):
            writer.writerow([f"  {t}", f"{multi[t]} 条换岗边"])
    conn.close()

    print("图谱构建完成：")
    print(f"  晋升边 {len(PROMOTION_EDGES)} 条，换岗边 {len(LATERAL_EDGES)} 条")
    print(f"  换岗路径 ≥2 条的岗位 {len(multi)} 个（要求 ≥5）：{ '、'.join(sorted(multi)) }")
    print(f"  统计: {STATS_FILE.relative_to(ROOT)}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
