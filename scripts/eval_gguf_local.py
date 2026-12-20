# -*- coding: utf-8 -*-
"""T3c：GGUF + GBNF 约束解码本地推理验证。

验证目标（T3 验收）：
1. 部署形态可行：merge → GGUF q8_0 → llama.cpp（llama-cpp-python）加载推理；
2. GBNF 约束解码：技能名从**语法层**枚举候选池——schema 合法率与"技能名 ∈ 菜单"
   双 100% 由语法保证（比 HF-LoRA 档的 enforce 校验层更前置）；
3. 质量无损：同 20 条 val（seed=42，与 v3select 档明细前 20 条对齐）对比
   字段严格/语义一致率、技能命中数、教师技能覆盖率；
4. 资源/延迟：CPU 推理延迟（conda-forge wheel 无 CUDA），记录加载与首条时间。

输出：outputs/evaluation/gguf_local_eval_detail.csv / gguf_local_eval_summary.csv

运行（sx3001-ft 环境，需 llama-cpp-python）：
  python scripts/eval_gguf_local.py --n 20
"""

import argparse
import csv
import importlib.util
import json
import random
import sys
import time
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
from server.app.services.portrait_v2 import (  # noqa: E402
    SELECT_SYSTEM,
    SELECT_USER_TEMPLATE,
    SkillSelection,
    enforce_selection,
)

GGUF_FILE = ROOT / "outputs" / "gguf_v3" / "v3-q8_0.gguf"
VAL_FILE = ROOT / "data" / "processed" / "distill" / "val.jsonl"
OUT_DIR = ROOT / "outputs" / "evaluation"

DETAIL_FIELDS = ["idx", "岗位名称", "json合法", "技能名全在菜单", "字段严格一致数",
                 "字段语义一致数", "技能命中数", "技能预测数", "技能参考数",
                 "教师技能菜单内数", "教师技能覆盖数", "延迟s", "预测技能名", "参考技能名"]

SUMMARY_FIELDS = ["样本数", "json合法率", "技能名全在菜单率", "字段严格一致率", "字段语义一致率",
                  "技能F1", "教师技能覆盖率", "条件覆盖率", "平均延迟s", "总耗时s", "模型体积MB"]


def _load_helpers():
    """加载 build 脚本的 best_candidate / NON_SKILL（条件覆盖率分母与训练口径一致）。"""
    spec = importlib.util.spec_from_file_location(
        "build_v2", ROOT / "scripts" / "build_distill_dataset_v2.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.best_candidate, mod.NON_SKILL


best_candidate, NON_SKILL = _load_helpers()


def _escape(text: str) -> str:
    """GBNF 字面量转义（反斜杠与双引号）。"""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def build_grammar(menu: list[str]) -> str:
    """按候选池生成 GBNF：技能名从语法层枚举，说明部分自由字符串。

    输出 schema 固定为 {"专业技能": ["名：说明", ...], "证书要求": ["...", ...]}。
    注意：数组元素是 JSON 字符串，技能名外层必须带引号（item 规则以 "\"" 开头），
    否则模型的高概率路径（带引号技能名）被 mask，会系统性倒向空数组。
    """
    names = " | ".join(f'"{_escape(m)}"' for m in menu) if menu else '""'
    return f'''
root ::= "{{" ws "\\"专业技能\\"" ws ":" ws "[" ws (item (ws "," ws item)*)? ws "]" ws "," ws "\\"证书要求\\"" ws ":" ws "[" ws (cert (ws "," ws cert)*)? ws "]" ws "}}"
item ::= "\\"" skillname "：" strtail "\\""
cert ::= "\\"" strtail "\\""
skillname ::= {names}
strtail ::= [^"\\\\]*
ws ::= [ \\t\\n]*
'''


def compare_fields(ref: dict, pred: dict) -> dict:
    """与 T0/T5 同口径的 8 字段对比（复用 ablation 脚本的 compare_fields）。"""
    spec = importlib.util.spec_from_file_location(
        "ablation_v2", ROOT / "scripts" / "run_distill_ablation_v2.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.compare_fields(ref, pred, "")


def main() -> None:
    parser = argparse.ArgumentParser(description="T3c：GGUF+GBNF 本地推理验证")
    parser.add_argument("--n", type=int, default=20)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--menu-top", type=int, default=20)
    parser.add_argument("--n-threads", type=int, default=8)
    args = parser.parse_args()

    from llama_cpp import Llama, LlamaGrammar

    items = [json.loads(l) for l in VAL_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
    # 与 HF-LoRA 档（run_distill_ablation_v2_select.py）对齐：sample(items,100) 的前 n 条
    # ——random.sample 不同 n 产生不同序列，必须同 n 再切片才是同批 JD
    sample = random.Random(args.seed).sample(items, min(100, len(items)))[: args.n]
    print(f"[gguf] 采样 {len(sample)} 条（seed={args.seed}，与 HF 档 idx 1-{args.n} 同批），模型 {GGUF_FILE.name}")

    t0 = time.perf_counter()
    llm = Llama(model_path=str(GGUF_FILE), n_ctx=2048, n_threads=args.n_threads,
                verbose=False, logits_all=False)
    load_s = time.perf_counter() - t0
    print(f"[gguf] 模型加载 {load_s:.1f}s")

    rows = []
    t0 = time.perf_counter()
    for i, item in enumerate(sample, 1):
        prompt = item["messages"][1]["content"]
        ref = json.loads(item["messages"][2]["content"])
        title, desc = split_jd_prompt(prompt)
        cands = extract_candidates(desc)
        menu = compress_menu(cands, args.menu_top)
        user = SELECT_USER_TEMPLATE.format(
            title=title or "未说明", desc=desc or "未说明",
            candidates="、".join(menu) if menu else "（无）")
        grammar = build_grammar(menu)

        row = {"idx": i, "岗位名称": title[:50], "json合法": 0, "技能名全在菜单": 0,
               "字段严格一致数": 0, "字段语义一致数": 0, "技能命中数": 0, "技能预测数": 0,
               "技能参考数": len(ref.get("专业技能", []) or []), "教师技能菜单内数": 0,
               "教师技能覆盖数": 0, "延迟s": 0.0, "预测技能名": "", "参考技能名": ""}
        row["参考技能名"] = "|".join(
            s.split("：")[0].split(":")[0].strip() for s in ref.get("专业技能", []) or [])[:150]
        pool_keys = {norm_key(c): c for c in menu if norm_key(c)}
        pool_list = list(pool_keys.values())
        for raw in ref.get("专业技能", []) or []:
            name = raw.split("：")[0].split(":")[0].strip()
            if name in NON_SKILL:
                continue
            if skill_recalled(name, pool_list)["covered"] and best_candidate(norm_key(name), pool_keys) is not None:
                row["教师技能菜单内数"] += 1
        try:
            ts = time.perf_counter()
            out = llm.create_chat_completion(
                messages=[{"role": "system", "content": SELECT_SYSTEM},
                          {"role": "user", "content": user}],
                grammar=LlamaGrammar.from_string(grammar),
                temperature=0, max_tokens=768)
            row["延迟s"] = round(time.perf_counter() - ts, 2)
            text = out["choices"][0]["message"]["content"]
            pred = json.loads(text)
            row["json合法"] = 1
            sel_names = [s.split("：")[0] for s in pred.get("专业技能", [])]
            row["技能名全在菜单"] = 1 if all(norm_key(s) in pool_keys for s in sel_names) else 0
            # 与 HF-LoRA 档同链路：enforce_selection 组装完整画像后再对比
            # （否则五维/学历等规则引擎字段缺失，字段一致率天然坍缩）
            portrait, _audit = enforce_selection(prompt, title, SkillSelection(**pred))
            cmp_result = compare_fields(ref, portrait.model_dump())
            row["字段严格一致数"] = cmp_result["strict"]
            row["字段语义一致数"] = cmp_result["semantic"]
            row["技能命中数"] = cmp_result["hit"]
            row["技能预测数"] = cmp_result["n_pred"]
            covered = [1 for raw in ref.get("专业技能", []) or []
                       if skill_recalled(raw.split("：")[0].split(":")[0].strip(), sel_names)["covered"]]
            row["教师技能覆盖数"] = sum(covered)
            row["预测技能名"] = "|".join(sel_names)[:150]
        except Exception as exc:  # noqa: BLE001
            print(f"  [{i}] 失败：{type(exc).__name__}: {str(exc)[:120]}")
        rows.append(row)
        print(f"  [{i}/{len(sample)}] json={row['json合法']} 菜单={row['技能名全在菜单']} "
              f"命中={row['技能命中数']}/{row['技能预测数']} 菜单内覆盖={row['教师技能覆盖数']}/{row['教师技能菜单内数']} "
              f"{row['延迟s']}s")

    detail_file = OUT_DIR / "gguf_local_eval_detail.csv"
    with detail_file.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=DETAIL_FIELDS)
        w.writeheader()
        w.writerows(rows)

    total = time.perf_counter() - t0
    summary = {"样本数": len(rows),
               "json合法率": round(sum(r["json合法"] for r in rows) / len(rows), 4),
               "技能名全在菜单率": round(sum(r["技能名全在菜单"] for r in rows) / len(rows), 4),
               "字段严格一致率": round(sum(r["字段严格一致数"] for r in rows) / (8 * len(rows)), 4),
               "字段语义一致率": round(sum(r["字段语义一致数"] for r in rows) / (8 * len(rows)), 4)}
    s_pred = sum(r["技能预测数"] for r in rows)
    s_ref = sum(r["技能参考数"] for r in rows)
    s_hit = sum(r["技能命中数"] for r in rows)
    p = s_hit / s_pred if s_pred else 0.0
    r_ = s_hit / s_ref if s_ref else 0.0
    summary["技能F1"] = round(2 * p * r_ / (p + r_) if p + r_ else 0.0, 4)
    n_ref_total = sum(r["技能参考数"] for r in rows)
    summary["教师技能覆盖率"] = round(sum(r["教师技能覆盖数"] for r in rows) / max(1, n_ref_total), 4)
    n_menu_total = sum(r["教师技能菜单内数"] for r in rows)
    summary["条件覆盖率"] = round(sum(r["教师技能覆盖数"] for r in rows) / n_menu_total, 4) if n_menu_total else 0.0
    summary["平均延迟s"] = round(sum(r["延迟s"] for r in rows) / len(rows), 2)
    summary["总耗时s"] = round(total, 1)
    summary["模型体积MB"] = round(GGUF_FILE.stat().st_size / 1024 / 1024)
    summary["加载时间s"] = round(load_s, 1)

    summary_file = OUT_DIR / "gguf_local_eval_summary.csv"
    with summary_file.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(summary.keys()))
        w.writeheader()
        w.writerow(summary)
    print(f"[gguf] 明细 → {detail_file}")
    print(f"[gguf] 汇总 → {summary_file}")
    for k, v in summary.items():
        print(f"  {k}: {v}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
