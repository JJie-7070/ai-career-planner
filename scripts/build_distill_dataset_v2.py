# -*- coding: utf-8 -*-
"""T2 蒸馏数据集构造 v2（生成改选择）：全量 + groundedness 过滤 + 结构自检。

与 v1（build_distill_dataset.py，教师画像逐字作目标）的根本区别：
1. 任务改选择式：system/user prompt 来自 portrait_v2.SELECT_*（教师与学生的
   任务定义一致、学生输出约束更严，一致性由 schema 保证）；
2. 训练目标结构一致：教师技能名（归纳改写，多数不在候选池）映射到召回它的
   最长候选名——目标名字保证逐字来自候选池，推理时 enforce_selection 不会
   剔除任何学生输出，训练/推理分布不错配；
3. groundedness 过滤：候选池召回不了的教师技能条目剔除（教师改写噪声，
   与 T1 召回评估同一判定），净化蒸馏源；
4. 五维不进训练目标：v2 学生只输出 SkillSelection（专业技能 + 证书要求），
   五维由规则引擎在推理组装时填充，训练目标与推理路径完全一致。

统计写入 outputs/distill_dataset_stats_v2.csv；结构自检（目标技能名 ⊆ 候选池）
违规数必须为 0，否则退出码 1。

运行：
  python scripts/build_distill_dataset_v2.py            # 全量 9041
  python scripts/build_distill_dataset_v2.py --size 500 # 小规模试跑
"""

import argparse
import csv
import json
import random
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.rag.candidates import (  # noqa: E402
    compress_menu,
    extract_candidates,
    norm_key,
    skill_recalled,
    split_jd_prompt,
)
from server.app.services.portrait_v2 import SELECT_SYSTEM, SELECT_USER_TEMPLATE  # noqa: E402

DB_FILE = ROOT / "data" / "app.db"
OUT_DIR = ROOT / "data" / "processed" / "distill"

DESC_MAX_CHARS = 1200  # 候选列表约占 300-500 token，描述截短保证 max_length 2048 内完整
PORTRAIT_FIELDS = ["岗位名称", "专业技能", "证书要求", "创新能力", "学习能力", "抗压能力", "沟通能力", "实习能力", "画像依据"]
NON_SKILL = {"岗位未明确说明", ""}


def best_candidate(name_key: str, pool_keys: dict[str, str]) -> str | None:
    """召回教师技能名的候选（与 T1 素材组装语义一致）。

    1. 优先：候选名 ⊆ 技能名 的最长候选（素材组装的首选锚点）；
    2. 次选：技能名 ⊆ 候选名 的最长候选；
    3. 回退：与技能名 bigram 重叠最多的候选（覆盖判定成立但无子串锚点时，
       取贡献最大素材，保证目标名仍逐字来自候选池）。
    """
    best: tuple[int, str] | None = None  # (规范名长度, 原始候选名)
    for kc, orig in pool_keys.items():
        if kc and kc in name_key and (best is None or len(kc) > best[0]):
            best = (len(kc), orig)
    if best is None:
        for kc, orig in pool_keys.items():
            if name_key and name_key in kc and (best is None or len(kc) > best[0]):
                best = (len(kc), orig)
    if best is None:
        grams = set()
        for m in re.finditer(r"[a-z0-9+#./]+|[\u4e00-\u9fff]", name_key):
            tok = m.group(0)
            if re.fullmatch(r"[\u4e00-\u9fff]", tok) and len(name_key) > 1:
                continue  # 单字不入 grams（bigram 逻辑见下）
            grams.add(tok)
        for i in range(len(name_key) - 1):
            if re.fullmatch(r"[\u4e00-\u9fff]{2}", name_key[i : i + 2]):
                grams.add(name_key[i : i + 2])
        if grams:
            scored = []
            for kc, orig in pool_keys.items():
                if not kc:
                    continue
                overlap = sum(1 for g in grams if g in kc)
                scored.append((overlap, len(kc), orig))
            scored.sort(key=lambda t: (-t[0], -t[1]))
            if scored and scored[0][0] >= 2:
                best = (scored[0][1], scored[0][2])
    return best[1] if best else None


def build_pair(row: sqlite3.Row, stat: dict, *, menu_top: int = 0, keep_empty: float = 1.0,
               rng: random.Random | None = None) -> dict | None:
    """一条选择式指令对；画像 JSON 损坏/字段缺失返回 None。

    menu_top > 0 时候选菜单压缩到 top_k（词典命中优先 + 拉丁 token + 锚定窗口），
    训练目标的候选映射只在压缩菜单内找——菜单里没有的技能本来就不该让学生选，
    groundedness 过滤随之变严，训练/推理菜单严格一致。
    keep_empty < 1.0 时空选择样本按该比例保留（降低学生保守倾向）。
    """
    try:
        portrait = json.loads(row["portrait_json"])
    except (ValueError, TypeError):
        return None
    if not all(f in portrait for f in PORTRAIT_FIELDS):
        return None

    desc = (row["职位描述"] or "")[:DESC_MAX_CHARS]
    title = (row["职位名称"] or "").strip()
    cands = extract_candidates(desc)
    full_pool = cands["lexicon"] + cands["spans"]
    stat["压缩前候选池总大小"] += len(full_pool)
    pool = compress_menu(cands, menu_top) if menu_top else full_pool
    pool_keys = {norm_key(c): c for c in pool if norm_key(c)}
    cert_pool = {norm_key(c) for c in cands["certs"] + pool if norm_key(c)}
    stat["候选池总大小"] += len(pool)

    # 教师技能条目 → 候选名映射改写 + groundedness 过滤
    # 保留判定与 T1 召回评估同口径：对候选池 bigram 覆盖率 ≥0.8（素材可组装）
    pool_list = list(pool_keys.values())
    kept: list[str] = []
    seen_canon: set[str] = set()
    for item in portrait.get("专业技能", []) or []:
        stat["教师技能条目"] += 1
        name = item.split("：")[0].split(":")[0].strip()
        if name in NON_SKILL:
            stat["非技能条目"] += 1
            continue
        rec = skill_recalled(name, pool_list)
        canonical = best_candidate(norm_key(name), pool_keys)
        if not rec["covered"] or canonical is None:
            stat["过滤剔除条目"] += 1
            continue
        stat["过滤保留条目"] += 1
        if norm_key(canonical) in seen_canon:
            stat["合并重复候选"] += 1
            continue
        seen_canon.add(norm_key(canonical))
        desc_part = item.split("：", 1)[1].strip() if ("：" in item or ":" in item) else "岗位要求"
        kept.append(f"{canonical}：{desc_part}")

    # 证书条目：候选池/证书池内保留，否则剔除
    certs: list[str] = []
    for cert in portrait.get("证书要求", []) or []:
        stat["教师证书条目"] += 1
        if cert.strip() and norm_key(cert) in cert_pool:
            stat["证书保留条目"] += 1
            if cert not in certs:
                certs.append(cert.strip())
        else:
            stat["证书剔除条目"] += 1
    if not kept:
        stat["空选择样本"] += 1
        if rng is not None and rng.random() >= keep_empty:
            stat["空选择丢弃"] += 1
            return None

    user = SELECT_USER_TEMPLATE.format(
        title=title or "未说明",
        desc=desc or "未说明",
        candidates="、".join(pool) if pool else "（无）",
    )
    assistant = json.dumps({"专业技能": kept, "证书要求": certs}, ensure_ascii=False)

    # 结构自检：目标技能名必须逐字来自候选池
    for item in kept:
        name = item.split("：")[0].strip()
        if norm_key(name) not in pool_keys:
            stat["结构自检违规"] += 1

    return {
        "messages": [
            {"role": "system", "content": SELECT_SYSTEM},
            {"role": "user", "content": user},
            {"role": "assistant", "content": assistant},
        ]
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="T2 选择式蒸馏数据集构造")
    parser.add_argument("--size", type=int, default=0, help="采样指令对数量（0=全量）")
    parser.add_argument("--seed", type=int, default=42, help="随机种子（复现）")
    parser.add_argument("--menu-top", type=int, default=0, help="候选菜单压缩上限（0=不压缩全池）")
    parser.add_argument("--keep-empty", type=float, default=1.0, help="空选择样本保留比例（1.0=全保留）")
    parser.add_argument("--tag", type=str, default="v2", help="输出文件标签（train_{tag}.jsonl 等）")
    args = parser.parse_args()

    stat = {
        "可用画像总数": 0, "构造成功指令对": 0, "构造失败": 0,
        "教师技能条目": 0, "非技能条目": 0, "过滤保留条目": 0, "过滤剔除条目": 0,
        "合并重复候选": 0, "教师证书条目": 0, "证书保留条目": 0, "证书剔除条目": 0,
        "空选择样本": 0, "空选择丢弃": 0, "压缩前候选池总大小": 0,
        "候选池总大小": 0, "结构自检违规": 0,
    }

    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT j.职位名称, j.职位描述, p.portrait_json"
        " FROM job_portraits p JOIN jobs j ON j.职位编码 = p.job_code"
        " WHERE p.portrait_json IS NOT NULL AND p.portrait_json != ''"
    ).fetchall()
    conn.close()
    stat["可用画像总数"] = len(rows)

    rng_empty = random.Random(args.seed + 1)
    pairs = []
    for r in rows:
        pair = build_pair(r, stat, menu_top=args.menu_top, keep_empty=args.keep_empty, rng=rng_empty)
        if pair is None:
            stat["构造失败"] += 1
        else:
            stat["构造成功指令对"] += 1
            pairs.append(pair)

    random.Random(args.seed).shuffle(pairs)
    if args.size > 0:
        pairs = pairs[: args.size]
    n_val = max(1, int(len(pairs) * 0.1))
    val, train = pairs[:n_val], pairs[n_val:]

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    train_file = OUT_DIR / f"train_{args.tag}.jsonl"
    val_file = OUT_DIR / f"val_{args.tag}.jsonl"
    for file, data in ((train_file, train), (val_file, val)):
        with file.open("w", encoding="utf-8") as f:
            for item in data:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")

    stat["采样后指令对"] = len(pairs)
    stat["训练集条数"] = len(train)
    stat["验证集条数"] = len(val)
    stat["随机种子"] = args.seed

    stats_file = ROOT / "outputs" / f"distill_dataset_stats_{args.tag}.csv"
    with stats_file.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow(["指标", "数值"])
        for k, v in stat.items():
            writer.writerow([k, v])
    n_pool = stat["候选池总大小"] / max(1, stat["构造成功指令对"])
    filter_rate = stat["过滤剔除条目"] / max(1, stat["教师技能条目"] - stat["非技能条目"])
    empty_rate = stat["空选择样本"] / max(1, stat["构造成功指令对"] + stat["空选择丢弃"])

    print(f"可用画像 {stat['可用画像总数']}，构造成功 {stat['构造成功指令对']}（失败 {stat['构造失败']}）")
    print(f"教师技能条目 {stat['教师技能条目']}：保留 {stat['过滤保留条目']} / 剔除 {stat['过滤剔除条目']}"
          f"（过滤率 {filter_rate:.1%}，非技能 {stat['非技能条目']}，合并 {stat['合并重复候选']}）")
    print(f"证书条目 {stat['教师证书条目']}：保留 {stat['证书保留条目']} / 剔除 {stat['证书剔除条目']}")
    print(f"平均菜单 {n_pool:.1f} 条"
          + (f"（压缩前 {stat['压缩前候选池总大小'] / max(1, stat['构造成功指令对']):.1f}）" if args.menu_top else ""))
    print(f"空选择样本 {stat['空选择样本']}（构造时占比 {empty_rate:.1%}，丢弃 {stat['空选择丢弃']}）")
    print(f"训练集 {len(train)} → {train_file}")
    print(f"验证集 {len(val)} → {val_file}")
    if stat["结构自检违规"] > 0:
        print(f"结构自检违规 {stat['结构自检违规']} 条——目标技能名未逐字来自候选池，禁止用于训练", file=sys.stderr)
        sys.exit(1)
    print(f"结构自检通过（违规 0），统计 → {stats_file}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
