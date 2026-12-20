# -*- coding: utf-8 -*-
"""岗位画像人工校准工具（SubTask 3.3，方向矩阵代表岗校准扩展）。

实现思路：
1. export：从高频职位名称每个类目取 1 条画像，或按指定职位编码 / 最新方向矩阵代表岗导出到
   outputs/portrait_calibration/（每画像一个 JSON 文件，含岗位信息、画像内容、校准状态与审计字段）。
2. 人工对照 JD 原文编辑 JSON（改画像内容；填写校准人、日期、修改字段、说明；把"校准状态"改为
   "确认"或"修改后确认"）。
3. apply：读取目录下所有 JSON，把"校准状态"为确认类的文件回写 job_portraits
   （portrait_json + is_calibrated=1），并输出 outputs/portrait_calibration_stats.csv。

运行：
  python scripts/calibrate_portraits.py export --count 12
  python scripts/calibrate_portraits.py export --from-matrix
  python scripts/calibrate_portraits.py export --codes PUB-xxx,CCxxx
  python scripts/calibrate_portraits.py apply
"""

import argparse
import csv
import json
import sqlite3
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DB_FILE = ROOT / "data" / "app.db"
CAL_DIR = ROOT / "outputs" / "portrait_calibration"
STATS_FILE = ROOT / "outputs" / "portrait_calibration_stats.csv"

# 校准覆盖的高频类目（每个类目导出 1 条）
TARGET_TITLES = [
    "Java", "前端开发", "测试工程师", "软件测试", "C/C++",
    "技术支持工程师", "实施工程师", "硬件测试",
    "销售工程师", "项目经理/主管", "内容审核", "社区运营",
]
CONFIRMED_MARK = "确认"  # 状态值包含"确认"即视为已校准（兼容"确认（没改动）"等写法）
PORTRAIT_KEYS = ("岗位名称", "专业技能", "证书要求", "创新能力", "学习能力", "抗压能力", "沟通能力", "实习能力", "画像依据")


def _payload_from_row(row: sqlite3.Row) -> dict:
    return {
        "job_code": row["job_code"],
        "岗位信息": {
            "职位名称": row["职位名称"],
            "工作地址": row["工作地址"],
            "薪资范围": row["薪资范围"],
            "所属行业": row["所属行业"],
            "公司全称": row["公司全称"],
            "来源类型": row["source_type"],
        },
        "JD原文": row["职位描述"],
        "岗位画像": json.loads(row["portrait_json"]),
        "校准状态": "待校准",
        "校准人": "",
        "校准日期": date.today().isoformat(),
        "修改字段": [],
        "校准说明": "对照 JD 原文逐字段核对；完成后把校准状态改为'确认'或'修改后确认'，并填写校准人、修改字段与说明",
    }


def _matrix_job_codes(conn: sqlite3.Connection) -> list[str]:
    """最新方向矩阵批次使用的代表岗编码（含未校准岗位，便于导出待校准）。"""
    row = conn.execute(
        "SELECT batch_id FROM match_results WHERE source='matrix' AND batch_id != '' "
        "ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if not row:
        return []
    return [
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT job_code FROM match_results WHERE source='matrix' AND batch_id = ? ORDER BY job_code",
            (row[0],),
        ).fetchall()
    ]


def cmd_export(count: int, codes: list[str] | None = None, from_matrix: bool = False, force: bool = False) -> None:
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    CAL_DIR.mkdir(parents=True, exist_ok=True)

    exported, skipped_files, missing = [], [], []
    if codes or from_matrix:
        if from_matrix:
            codes = _matrix_job_codes(conn)
        for code in codes:
            row = conn.execute(
                "SELECT j.职位编码 AS job_code, j.职位名称, j.工作地址, j.薪资范围, j.所属行业, "
                "j.公司全称, j.source_type, j.职位描述, p.portrait_json "
                "FROM jobs j JOIN job_portraits p ON p.job_code = j.职位编码 WHERE j.职位编码 = ?",
                (code,),
            ).fetchone()
            if row is None:
                missing.append(code)
                continue
            out_file = CAL_DIR / f"{row['job_code']}.json"
            if out_file.exists() and not force:
                skipped_files.append(row["job_code"])
                continue
            out_file.write_text(json.dumps(_payload_from_row(row), ensure_ascii=False, indent=2), encoding="utf-8")
            exported.append({"job_code": row["job_code"], "职位名称": row["职位名称"], "文件": out_file.name})
    else:
        for title in TARGET_TITLES[:count]:
            row = conn.execute(
                "SELECT j.职位编码 AS job_code, j.职位名称, j.工作地址, j.薪资范围, j.所属行业, "
                "j.公司全称, j.source_type, j.职位描述, p.portrait_json "
                "FROM jobs j JOIN job_portraits p ON p.job_code = j.职位编码 "
                "WHERE j.职位名称 = ? ORDER BY p.id LIMIT 1",
                (title,),
            ).fetchone()
            if row is None:
                missing.append(title)
                continue
            out_file = CAL_DIR / f"{row['job_code']}.json"
            if out_file.exists() and not force:
                skipped_files.append(row["job_code"])
                continue
            out_file.write_text(json.dumps(_payload_from_row(row), ensure_ascii=False, indent=2), encoding="utf-8")
            exported.append({"job_code": row["job_code"], "职位名称": row["职位名称"], "文件": out_file.name})

    conn.close()
    print(f"已导出 {len(exported)} 个画像到 {CAL_DIR.relative_to(ROOT)}")
    for e in exported:
        print(f"  {e['职位名称']}  ->  {e['文件']}")
    if skipped_files:
        print(f"已存在跳过 {len(skipped_files)} 个（如需覆盖请加 --force）：{'、'.join(skipped_files)}")
    if missing:
        print(f"以下岗位/类目暂无画像（可能跑批未到或无该类目）：{'、'.join(missing)}")


def cmd_apply() -> None:
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    updated, skipped = 0, 0
    stats_rows: list[dict] = []
    for file in sorted(CAL_DIR.glob("*.json")):
        payload = json.loads(file.read_text(encoding="utf-8"))
        job_code = payload.get("job_code", file.stem)
        info = payload.get("岗位信息") or {}
        status = str(payload.get("校准状态", ""))
        modified = payload.get("修改字段") or []
        if isinstance(modified, str):
            modified = [modified]
        stat = {
            "job_code": job_code,
            "职位名称": info.get("职位名称", ""),
            "来源类型": info.get("来源类型", ""),
            "校准状态": status,
            "校准人": payload.get("校准人", ""),
            "校准日期": payload.get("校准日期", ""),
            "修改字段": "、".join(str(x) for x in modified),
            "校准说明": payload.get("校准说明", ""),
            "是否回写": "否",
        }
        if CONFIRMED_MARK not in status:
            skipped += 1
            stats_rows.append(stat)
            continue
        portrait = payload.get("岗位画像")
        if not isinstance(portrait, dict) or not any(k in portrait for k in PORTRAIT_KEYS):
            print(f"跳过无效校准 JSON：{file.name}")
            skipped += 1
            stats_rows.append(stat)
            continue
        conn.execute(
            "UPDATE job_portraits SET portrait_json = ?, is_calibrated = 1 WHERE job_code = ?",
            (json.dumps(portrait, ensure_ascii=False), job_code),
        )
        stat["是否回写"] = "是"
        updated += 1
        stats_rows.append(stat)
    conn.commit()
    conn.close()

    STATS_FILE.parent.mkdir(parents=True, exist_ok=True)
    with STATS_FILE.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["job_code", "职位名称", "来源类型", "校准状态", "校准人", "校准日期", "修改字段", "校准说明", "是否回写"],
        )
        writer.writeheader()
        writer.writerows(stats_rows)

    print(f"回写完成：已校准入库 {updated} 个；未确认跳过 {skipped} 个（校准状态仍为待校准）")
    print(f"校准统计：{STATS_FILE.relative_to(ROOT)}（共 {len(stats_rows)} 条）")


def main() -> None:
    parser = argparse.ArgumentParser(description="岗位画像人工校准")
    sub = parser.add_subparsers(dest="command", required=True)
    p_export = sub.add_parser("export", help="导出待校准画像")
    p_export.add_argument("--count", type=int, default=12, help="导出数量（按类目取）")
    p_export.add_argument("--codes", default="", help="按职位编码导出（逗号分隔）")
    p_export.add_argument("--from-matrix", action="store_true", help="导出最新方向矩阵批次代表岗")
    p_export.add_argument("--force", action="store_true", help="覆盖已存在的校准 JSON")
    sub.add_parser("apply", help="回写已确认的校准结果")
    args = parser.parse_args()

    if args.command == "export":
        codes = [c.strip() for c in args.codes.split(",") if c.strip()]
        cmd_export(args.count, codes=codes, from_matrix=args.from_matrix, force=args.force)
    else:
        cmd_apply()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
