# -*- coding: utf-8 -*-
"""T0 诊断消融（M10 v2）：base vs +LoRA vs 教师，画像生成任务同口径三档对比。

与旧版 run_distill_ablation.py（长尾判词任务，30 条全负例）的根本区别：
1. 任务 = 训练任务本身（JD → 画像 JSON），val 300 条采样 100 条；
2. 三档对照齐全：原版 Qwen2.5-1.5B（base）、+LoRA（checkpoint-1014）、教师（deepseek-flash）；
3. 脚本内记录 provider，本地档 provider != local-distill 视为回退污染，判失败；
4. 指标：JSON 合法率（=provider 有效率）、字段级一致率（严格/语义两档，8 字段）、
   技能集合 P/R/F1（微平均）、幻觉率（JD 未提却生成）、延迟、成本。

实现思路：
1. 每次调用只跑一档（--arm teacher|base|lora），避免同进程切换 adapter；
   base 与 lora 由调用方用环境变量区分（DISTILL_ADAPTER_DIR 有无）。
2. 统一以 val.jsonl 中教师原始画像为参考答案（训练目标），教师档对比参考
   得到自一致性上界，学生档对比参考得到蒸馏保真度。
3. 全部走生产路径 chat_json（cache=False，temperature=0），不做任何特殊通路。
4. --merge 汇总三档明细 → outputs/evaluation/distill_ablation_v2.csv，
   并在主 ablation_summary.csv 追加 finetune_local_v2 行（幂等，重复执行先删旧行）。

运行：
  # 教师档（云端，约 0.3 元）
  python scripts/run_distill_ablation_v2.py --arm teacher --n 100
  # base 档（本地原版基座）
  set ENABLE_LOCAL_DISTILL=1  （不设 DISTILL_ADAPTER_DIR）
  python scripts/run_distill_ablation_v2.py --arm base --n 100
  # lora 档（本地挂 adapter）
  set ENABLE_LOCAL_DISTILL=1
  set DISTILL_ADAPTER_DIR=outputs/distill_lora/v1-20261124-173632/checkpoint-1014
  python scripts/run_distill_ablation_v2.py --arm lora --n 100
  # 汇总
  python scripts/run_distill_ablation_v2.py --merge
"""

import argparse
import csv
import json
import random
import re
import string
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.core.llm import LLMError, chat_json, estimate_cost, load_dotenv  # noqa: E402
from server.app.models.portrait import JobPortrait  # noqa: E402

VAL_FILE = ROOT / "data" / "processed" / "distill" / "val.jsonl"
OUT_DIR = ROOT / "outputs" / "evaluation"
V2_SUMMARY = OUT_DIR / "distill_ablation_v2.csv"
MAIN_SUMMARY = OUT_DIR / "ablation_summary.csv"

CLOUD_PROVIDERS = {"deepseek", "dashscope"}
# 8 个对照字段：6 个标量字段 + 证书要求（集合） + 专业技能（技能名集合）
SCALAR_FIELDS = ["岗位名称", "创新能力", "学习能力", "抗压能力", "沟通能力", "实习能力"]
N_FIELDS = len(SCALAR_FIELDS) + 2

# 汇总表列（与旧 ablation_summary.csv 对齐，便于归账）
MAIN_FIELDS = [
    "config", "学生数", "技能Precision", "技能Recall", "技能F1", "画像字段一致率",
    "画像均延迟s", "长尾均延迟s", "单条LLM成本元", "单条嵌入成本元", "技能达标(≥0.80)", "画像达标(>0.90)",
]

V2_FIELDS = [
    "arm", "样本数", "provider有效率", "回退次数", "字段严格一致率", "字段语义一致率",
    "技能Precision", "技能Recall", "技能F1", "幻觉率", "平均延迟s", "总成本元", "总输出tokens",
]

DETAIL_FIELDS = [
    "arm", "idx", "岗位名称", "provider", "provider有效", "回退", "延迟s",
    "prompt_tokens", "completion_tokens", "成本元",
    "字段严格一致数", "字段语义一致数", "技能命中数", "技能预测数", "技能参考数",
    "幻觉技能数", "技能缺失", "技能多编",
]


def norm_text(s: str) -> str:
    """语义归一：去空白与标点、转小写，保留字母数字与 CJK。"""
    keep = re.sub(r"[\s%s]" % re.escape(string.punctuation + "。，、；：''\"\"！？（）【】·—…"), "", str(s))
    return keep.lower()


def skill_name(item: str) -> str:
    """'技能名：要求说明' → 技能名。"""
    return str(item).split("：")[0].split(":")[0].strip()


def compare_fields(ref: dict, pred: dict, prompt: str) -> dict:
    """8 字段严格/语义一致计数 + 技能 P/R/F1 分子分母 + 幻觉统计。"""
    strict = 0
    semantic = 0
    for f in SCALAR_FIELDS:
        rv, pv = str(ref.get(f, "")), str(pred.get(f, ""))
        if rv == pv:
            strict += 1
        if norm_text(rv) == norm_text(pv):
            semantic += 1
    ref_cert = {str(x).strip() for x in ref.get("证书要求", []) or []}
    pred_cert = {str(x).strip() for x in pred.get("证书要求", []) or []}
    if ref_cert == pred_cert:
        strict += 1
    if {norm_text(x) for x in ref_cert} == {norm_text(x) for x in pred_cert}:
        semantic += 1

    ref_skills = {skill_name(x) for x in ref.get("专业技能", []) or []} - {""}
    pred_skills = {skill_name(x) for x in pred.get("专业技能", []) or []} - {""}
    if ref_skills == pred_skills:
        strict += 1
    if {norm_text(x) for x in ref_skills} == {norm_text(x) for x in pred_skills}:
        semantic += 1

    hit_norm = {norm_text(x) for x in ref_skills} & {norm_text(x) for x in pred_skills}
    hit = len(hit_norm)

    prompt_norm = norm_text(prompt)
    halluc = sorted(p for p in pred_skills if norm_text(p) not in prompt_norm and norm_text(p) != "")
    missing = sorted(r for r in ref_skills if norm_text(r) not in {norm_text(p) for p in pred_skills})
    return {
        "strict": strict,
        "semantic": semantic,
        "hit": hit,
        "n_pred": len(pred_skills),
        "n_ref": len(ref_skills),
        "n_halluc": len(halluc),
        "missing": "|".join(missing)[:200],
        "halluc": "|".join(halluc)[:200],
    }


def run_arm(arm: str, n: int, seed: int) -> None:
    load_dotenv()
    local = arm in ("base", "lora")
    if local and "ENABLE_LOCAL_DISTILL" not in __import__("os").environ:
        raise SystemExit("本地档需先设置 ENABLE_LOCAL_DISTILL=1（base 不设 DISTILL_ADAPTER_DIR，lora 设置）")
    items = [json.loads(line) for line in VAL_FILE.read_text(encoding="utf-8").splitlines() if line.strip()]
    sample = random.Random(seed).sample(items, min(n, len(items)))
    print(f"[{arm}] 采样 {len(sample)} 条（seed={seed}），开始逐条推理…")

    rows = []
    t0 = time.perf_counter()
    for i, item in enumerate(sample, 1):
        system = item["messages"][0]["content"]
        prompt = item["messages"][1]["content"]
        ref = json.loads(item["messages"][2]["content"])
        title = prompt.split("：", 1)[1].split("\n", 1)[0] if prompt.startswith("岗位名称：") else ""
        row = {"arm": arm, "idx": i, "岗位名称": title[:50], "provider": "", "provider有效": 0,
               "回退": 0, "延迟s": 0.0, "prompt_tokens": 0, "completion_tokens": 0, "成本元": 0.0,
               "字段严格一致数": 0, "字段语义一致数": 0, "技能命中数": 0, "技能预测数": 0,
               "技能参考数": len(ref.get("专业技能", []) or []), "幻觉技能数": 0, "技能缺失": "", "技能多编": ""}
        try:
            start = time.perf_counter()
            parsed, meta = chat_json(
                prompt, JobPortrait, system=system, temperature=0,
                cache=False, allow_local=local, thinking=False,
            )
            row["provider"] = meta["provider"]
            row["延迟s"] = meta["latency_s"]
            row["prompt_tokens"] = meta["prompt_tokens"]
            row["completion_tokens"] = meta["completion_tokens"]
            if arm == "teacher":
                row["provider有效"] = 1 if meta["provider"] in CLOUD_PROVIDERS else 0
            else:
                row["provider有效"] = 1 if meta["provider"] == "local-distill" else 0
                row["回退"] = 0 if row["provider有效"] else 1
            if meta["provider"] in CLOUD_PROVIDERS:
                row["成本元"] = round(estimate_cost(meta["prompt_tokens"], meta["completion_tokens"], meta["provider"]), 6)
            if row["provider有效"]:
                pred = parsed.model_dump()
                cmp_result = compare_fields(ref, pred, prompt)
                row["字段严格一致数"] = cmp_result["strict"]
                row["字段语义一致数"] = cmp_result["semantic"]
                row["技能命中数"] = cmp_result["hit"]
                row["技能预测数"] = cmp_result["n_pred"]
                row["幻觉技能数"] = cmp_result["n_halluc"]
                row["技能缺失"] = cmp_result["missing"]
                row["技能多编"] = cmp_result["halluc"]
        except LLMError as exc:
            row["provider"] = "error"
            print(f"  [{i}] 调用失败：{exc}")
        rows.append(row)
        if i % 10 == 0 or i == len(sample):
            elapsed = time.perf_counter() - t0
            print(f"  进度 {i}/{len(sample)}（{elapsed:.0f}s）")

    detail_file = OUT_DIR / f"distill_ablation_v2_detail_{arm}.csv"
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with detail_file.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=DETAIL_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"[{arm}] 明细 → {detail_file}")
    print(f"[{arm}] 汇总预览：", json.dumps(summarize(rows, arm), ensure_ascii=False))


def summarize(rows: list[dict], arm: str) -> dict:
    """仅对 provider 有效行聚合内容指标；回退/失败单独计数。"""
    n = len(rows)
    valid = [r for r in rows if r["provider有效"]]
    n_valid = len(valid)
    out = {"arm": arm, "样本数": n, "provider有效率": round(n_valid / n, 4) if n else 0.0,
           "回退次数": sum(r["回退"] for r in rows)}
    if n_valid:
        out["字段严格一致率"] = round(sum(r["字段严格一致数"] for r in valid) / (N_FIELDS * n_valid), 4)
        out["字段语义一致率"] = round(sum(r["字段语义一致数"] for r in valid) / (N_FIELDS * n_valid), 4)
        s_pred = sum(r["技能预测数"] for r in valid)
        s_ref = sum(r["技能参考数"] for r in valid)
        s_hit = sum(r["技能命中数"] for r in valid)
        precision = s_hit / s_pred if s_pred else 0.0
        recall = s_hit / s_ref if s_ref else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        out["技能Precision"] = round(precision, 4)
        out["技能Recall"] = round(recall, 4)
        out["技能F1"] = round(f1, 4)
        out["幻觉率"] = round(sum(r["幻觉技能数"] for r in valid) / s_pred, 4) if s_pred else 0.0
        out["平均延迟s"] = round(sum(r["延迟s"] for r in valid) / n_valid, 2)
        out["总成本元"] = round(sum(r["成本元"] for r in rows), 4)
        out["总输出tokens"] = sum(r["completion_tokens"] for r in valid)
    else:
        for k in ("字段严格一致率", "字段语义一致率", "技能Precision", "技能Recall",
                  "技能F1", "幻觉率", "平均延迟s", "总成本元", "总输出tokens"):
            out[k] = 0.0
    return out


def merge() -> None:
    """汇总三档明细 → distill_ablation_v2.csv，并在主表追加 finetune_local_v2 行。"""
    summaries = []
    for arm in ("teacher", "base", "lora"):
        detail = OUT_DIR / f"distill_ablation_v2_detail_{arm}.csv"
        if not detail.exists():
            raise SystemExit(f"缺少明细文件：{detail}（请先跑完三档）")
        with detail.open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        for r in rows:  # CSV 读回后数值列转 int/float
            for k in ("idx", "provider有效", "回退", "prompt_tokens", "completion_tokens",
                      "字段严格一致数", "字段语义一致数", "技能命中数", "技能预测数",
                      "技能参考数", "幻觉技能数"):
                r[k] = int(float(r[k]))
            for k in ("延迟s", "成本元"):
                r[k] = float(r[k])
        summaries.append(summarize(rows, arm))

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with V2_SUMMARY.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=V2_FIELDS)
        writer.writeheader()
        writer.writerows(summaries)
    print(f"三档汇总 → {V2_SUMMARY}")

    # 主表 finetune 行（以 lora 档为准，教师为上界参考；幂等：先删同 config 旧行）
    lora = next(s for s in summaries if s["arm"] == "lora")
    main_row = {
        "config": "finetune_local_v2",
        "学生数": lora["样本数"],
        "技能Precision": lora["技能Precision"],
        "技能Recall": lora["技能Recall"],
        "技能F1": lora["技能F1"],
        "画像字段一致率": lora["字段语义一致率"],
        "画像均延迟s": lora["平均延迟s"],
        "长尾均延迟s": "",
        "单条LLM成本元": 0.0,
        "单条嵌入成本元": "",
        "技能达标(≥0.80)": "通过" if lora["技能F1"] >= 0.80 else "未达标",
        "画像达标(>0.90)": "通过" if lora["字段语义一致率"] > 0.90 else "未达标",
    }
    with MAIN_SUMMARY.open(encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        # 旧文件头可能带多重 BOM，读回时统一剥离，避免 KeyError
        main_fields = [fn.lstrip("\ufeff") for fn in (reader.fieldnames or MAIN_FIELDS)]
        existing = []
        for r in reader:
            r = {(k.lstrip("\ufeff") if k else k): v for k, v in r.items()}
            if r.get("config") != "finetune_local_v2":
                existing.append(r)
    existing.append(main_row)
    with MAIN_SUMMARY.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=main_fields)
        writer.writeheader()
        writer.writerows(existing)
    print(f"主表 finetune_local_v2 行已合入 → {MAIN_SUMMARY}")


def main() -> None:
    parser = argparse.ArgumentParser(description="T0 诊断消融：base vs +LoRA vs 教师（画像生成任务）")
    parser.add_argument("--arm", choices=["teacher", "base", "lora"], help="本轮只跑一档")
    parser.add_argument("--n", type=int, default=100, help="采样条数（默认 100）")
    parser.add_argument("--seed", type=int, default=42, help="采样种子（默认 42，可复现）")
    parser.add_argument("--merge", action="store_true", help="汇总三档明细并合入主表")
    args = parser.parse_args()

    if args.merge:
        merge()
    elif args.arm:
        run_arm(args.arm, args.n, args.seed)
    else:
        parser.error("请指定 --arm 或 --merge")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
