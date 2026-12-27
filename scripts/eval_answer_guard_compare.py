# -*- coding: utf-8 -*-
"""M3：回答守卫四系统对比评估（规则 / 规则+sklearn / 规则+Qwen3 zero-shot / 规则+Qwen3 LoRA）。

用法（sx3001 环境）：
  python scripts/eval_answer_guard_compare.py --device cuda
  python scripts/eval_answer_guard_compare.py --skip-qwen   # 仅跑规则与 sklearn

产物：
- outputs/answer_guard_comparison.csv（系统汇总）
- outputs/answer_guard_comparison_detail.csv（逐样本明细）
- outputs/answer_guard_confusion.csv（D 方案混淆矩阵）

口径：
- 规则可定论样本：所有系统直接采用规则结果；
- 规则无法定论的边界样本：A 纯规则保守放行（不拦截），B 现行 sklearn，C/D 调用 Qwen3；
- 仅 `valid` 放行，`noise/uncertain` 均视为拦截（与实时通话 guard 行为一致）；
- Qwen3 输出非法或超时：降级到现行 sklearn 模型并记录 fallback。
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.services import answer_guard  # noqa: E402
from server.app.services.answer_guard_qwen3 import (  # noqa: E402
    DEFAULT_ADAPTER_DIR,
    DEFAULT_MODEL_DIR,
    SYSTEM_PROMPT,
    build_prompt,
    parse_output,
)

DATA_DIR = ROOT / "data" / "processed" / "answer_guard"
OUT_DIR = ROOT / "outputs"
TEST_FILE = DATA_DIR / "test_independent.jsonl"

FEW_SHOT = [
    ("我负责 MySQL 索引优化，把慢查询从 2 秒降到 300 毫秒。", "valid"),
    ("怎么说着说着又没声音了？", "noise"),
    ("那你还有时间一个星期。", "uncertain"),
]


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def rule_decision(text: str) -> dict | None:
    """规则层：返回结果表示可定论；None 表示边界样本。"""
    res = answer_guard._rule_check(text)  # noqa: SLF001 评估复用规则口径
    return None if res is None else res.model_dump()


def sklearn_verdict(text: str) -> dict:
    """现行 sklearn 模型分支（不重复走规则）。"""
    res = answer_guard._model_check(text)  # noqa: SLF001
    return res.model_dump()


def train_sklearn_baseline(rows: list[dict]):
    """在同一训练集上重训的 sklearn 参照基线（B'）。"""
    from sklearn.feature_extraction.text import TfidfVectorizer  # noqa: PLC0415
    from sklearn.linear_model import LogisticRegression  # noqa: PLC0415
    from sklearn.pipeline import Pipeline  # noqa: PLC0415

    X = [r["text"] for r in rows]
    y = [r["label"] for r in rows]
    model = Pipeline([
        ("tfidf", TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), max_features=30000, sublinear_tf=True)),
        ("clf", LogisticRegression(max_iter=1500, C=2.0, class_weight="balanced")),
    ])
    model.fit(X, y)
    return model


def sklearn_baseline_verdict(model, text: str) -> dict:
    pred = str(model.predict([text])[0])
    return {"verdict": pred, "reason": "sklearn_retrained", "source": "sklearn_retrained"}


def qwen_generate(model, tokenizer, text: str, device: str, max_new_tokens: int, few_shot: bool) -> dict:
    import torch  # noqa: PLC0415

    if few_shot:
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        for ex_text, ex_label in FEW_SHOT:
            messages.append({"role": "user", "content": f"转写文本：{ex_text}"})
            messages.append({"role": "assistant", "content": json.dumps(
                {"verdict": ex_label, "reason": "示例"}, ensure_ascii=False)})
        messages.append({"role": "user", "content": f"转写文本：{text}"})
        try:
            prompt = tokenizer.apply_chat_template(
                messages, tokenize=False, add_generation_prompt=True, enable_thinking=False
            )
        except TypeError:
            prompt = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
    else:
        prompt = build_prompt(tokenizer, text)
    inputs = tokenizer(prompt, return_tensors="pt").to(device)
    started = time.perf_counter()
    with torch.no_grad():
        out = model.generate(
            **inputs,
            max_new_tokens=max_new_tokens,
            do_sample=False,
            pad_token_id=tokenizer.eos_token_id,
        )
    latency_ms = (time.perf_counter() - started) * 1000
    raw = tokenizer.decode(out[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True).strip()
    parsed = parse_output(raw)
    return {
        "verdict": parsed.verdict if parsed else None,
        "reason": parsed.reason if parsed else "",
        "raw": raw.replace("\n", " ")[:160],
        "latency_ms": round(latency_ms, 1),
    }


def run_qwen_system(rows: list[dict], system: str, adapter_dir: str | None, device: str,
                    max_new_tokens: int, few_shot: bool) -> dict[str, dict]:
    """对规则边界样本批量运行 Qwen3，返回 text_idx -> 结果。"""
    import torch  # noqa: PLC0415
    from peft import PeftModel  # noqa: PLC0415
    from transformers import AutoModelForCausalLM, AutoTokenizer  # noqa: PLC0415

    tokenizer = AutoTokenizer.from_pretrained(str(DEFAULT_MODEL_DIR))
    model = AutoModelForCausalLM.from_pretrained(
        str(DEFAULT_MODEL_DIR), dtype=torch.bfloat16 if device == "cuda" else torch.float32
    )
    if adapter_dir:
        model = PeftModel.from_pretrained(model, adapter_dir)
        # 合并 adapter 后再推理，避免未合并 LoRA 层带来的额外延迟
        model = model.merge_and_unload()
    model.to(device)
    model.eval()
    results: dict[str, dict] = {}
    for r in rows:
        results[str(r["_idx"])] = qwen_generate(model, tokenizer, r["text"], device, max_new_tokens, few_shot)
    del model
    if device == "cuda":
        torch.cuda.empty_cache()
    print(f"[{system}] qwen done on {len(results)} boundary samples")
    return results


def summarize(name: str, rows: list[dict], decisions: dict[str, dict], model_latencies: list[float]) -> dict:
    """汇总一个系统在全部测试集与各子集上的指标。"""
    n = len(rows)
    acc = 0
    blocked = 0
    valid_n = valid_blocked = 0
    noise_n = noise_blocked = 0
    uncertain_n = uncertain_blocked = 0
    short_n = short_blocked = 0
    trap_n = trap_blocked = 0
    json_valid = 0
    qwen_n = 0
    fallback_n = 0
    subset_stats: dict[str, dict] = {}
    for r in rows:
        d = decisions[str(r["_idx"])]
        pred = d.get("verdict")
        is_blocked = pred != "valid"
        if pred == r["label"]:
            acc += 1
        if is_blocked:
            blocked += 1
        if r["label"] == "valid":
            valid_n += 1
            if is_blocked:
                valid_blocked += 1
        elif r["label"] == "noise":
            noise_n += 1
            if is_blocked:
                noise_blocked += 1
        else:
            uncertain_n += 1
            if is_blocked:
                uncertain_blocked += 1
        if r["subset"] == "explicit_short":
            short_n += 1
            if is_blocked:
                short_blocked += 1
        if r["subset"] == "misclassify_trap":
            trap_n += 1
            if is_blocked:
                trap_blocked += 1
        if str(d.get("source", "")).startswith(("C_", "D_")):
            qwen_n += 1
            if d.get("json_valid"):
                json_valid += 1
            if d.get("fallback"):
                fallback_n += 1
        st = subset_stats.setdefault(r["subset"], {"n": 0, "correct": 0, "valid_n": 0, "valid_blocked": 0,
                                                   "noise_n": 0, "noise_blocked": 0})
        st["n"] += 1
        if pred == r["label"]:
            st["correct"] += 1
        if r["label"] == "valid":
            st["valid_n"] += 1
            if is_blocked:
                st["valid_blocked"] += 1
        if r["label"] == "noise":
            st["noise_n"] += 1
            if is_blocked:
                st["noise_blocked"] += 1

    lat_sorted = sorted(model_latencies)
    def pct(p: float) -> float:
        if not lat_sorted:
            return 0.0
        return round(lat_sorted[min(len(lat_sorted) - 1, int(len(lat_sorted) * p))], 1)

    row = {
        "system": name,
        "n": n,
        "acc": round(acc / max(1, n), 4),
        "block_rate": round(blocked / max(1, n), 4),
        "false_block_rate": round(valid_blocked / max(1, valid_n), 4),
        "noise_block_recall": round(noise_blocked / max(1, noise_n), 4),
        "uncertain_block_rate": round(uncertain_blocked / max(1, uncertain_n), 4),
        "explicit_short_pass_rate": round(1 - short_blocked / max(1, short_n), 4),
        "trap_false_block_rate": round(trap_blocked / max(1, trap_n), 4),
        "qwen_calls": qwen_n,
        "json_valid_rate": round(json_valid / qwen_n, 4) if qwen_n else "",
        "fallback_rate": round(fallback_n / qwen_n, 4) if qwen_n else "",
        "latency_p50_ms": pct(0.50),
        "latency_p95_ms": pct(0.95),
        "latency_max_ms": round(lat_sorted[-1], 1) if lat_sorted else 0.0,
    }
    for sub, st in subset_stats.items():
        row[f"sub_{sub}_acc"] = round(st["correct"] / max(1, st["n"]), 4)
        row[f"sub_{sub}_valid_block"] = round(st["valid_blocked"] / max(1, st["valid_n"]), 4) if st["valid_n"] else ""
        row[f"sub_{sub}_noise_block"] = round(st["noise_blocked"] / max(1, st["noise_n"]), 4) if st["noise_n"] else ""
    return row


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--max-new-tokens", type=int, default=24)
    parser.add_argument("--skip-qwen", action="store_true")
    parser.add_argument("--adapter", default=str(DEFAULT_ADAPTER_DIR))
    args = parser.parse_args()

    rows = load_jsonl(TEST_FILE)
    train_rows = load_jsonl(DATA_DIR / "train.jsonl")
    for i, r in enumerate(rows):
        r["_idx"] = i

    rule_results = {str(i): rule_decision(r["text"]) for i, r in enumerate(rows)}
    boundary_rows = [r for r in rows if rule_results[str(r["_idx"])] is None]
    print(f"test n={len(rows)} boundary={len(boundary_rows)} "
          f"({len(boundary_rows)/max(1,len(rows)):.1%})")

    sklearn_model = train_sklearn_baseline(train_rows)
    systems: dict[str, dict[str, dict]] = {"A_rule_only": {}, "B_rule_sklearn": {},
                                           "B2_rule_sklearn_retrained": {}}
    latencies: dict[str, list[float]] = {k: [] for k in systems}
    if not args.skip_qwen:
        systems["C_rule_qwen3_zeroshot"] = {}
        systems["D_rule_qwen3_lora"] = {}
        latencies.update({"C_rule_qwen3_zeroshot": [], "D_rule_qwen3_lora": []})

    # 规则可定论样本：所有系统共用规则结果
    for r in rows:
        idx = str(r["_idx"])
        rr = rule_results[idx]
        if rr is not None:
            for name in systems:
                systems[name][idx] = {**rr, "source": "rule"}
            continue
        # A：纯规则保守放行（不拦截无法定论的样本）
        systems["A_rule_only"][idx] = {"verdict": "valid", "reason": "规则无法定论，保守放行", "source": "rule_pass"}
        # B：现行 sklearn
        t0 = time.perf_counter()
        b = sklearn_verdict(r["text"])
        latencies["B_rule_sklearn"].append((time.perf_counter() - t0) * 1000)
        systems["B_rule_sklearn"][idx] = b
        # B2：同训练集重训 sklearn
        t0 = time.perf_counter()
        b2 = sklearn_baseline_verdict(sklearn_model, r["text"])
        latencies["B2_rule_sklearn_retrained"].append((time.perf_counter() - t0) * 1000)
        systems["B2_rule_sklearn_retrained"][idx] = b2

    if not args.skip_qwen:
        # C：zero-shot（few-shot 提示）
        c_res = run_qwen_system(boundary_rows, "C_rule_qwen3_zeroshot", None, args.device,
                                args.max_new_tokens, few_shot=True)
        # D：LoRA
        adapter = args.adapter if Path(args.adapter).exists() else None
        if adapter is None:
            print("[warn] 未找到 LoRA adapter，D 系统退化为 zero-shot：", args.adapter)
        d_res = run_qwen_system(boundary_rows, "D_rule_qwen3_lora", adapter, args.device,
                                args.max_new_tokens, few_shot=False)

        for r in boundary_rows:
            idx = str(r["_idx"])
            for name, res in (("C_rule_qwen3_zeroshot", c_res[idx]), ("D_rule_qwen3_lora", d_res[idx])):
                latencies[name].append(res["latency_ms"])
                if res["verdict"] is None:
                    # 非法输出 → 降级到现行 sklearn
                    fb = sklearn_verdict(r["text"])
                    systems[name][idx] = {**fb, "source": name, "json_valid": False, "fallback": True,
                                          "latency_ms": res["latency_ms"], "raw": res["raw"]}
                else:
                    systems[name][idx] = {
                        "verdict": res["verdict"],
                        "reason": res["reason"],
                        "source": name,
                        "json_valid": True,
                        "fallback": False,
                        "latency_ms": res["latency_ms"],
                        "raw": res["raw"],
                    }

    summary_rows = []
    for name in systems:
        summary_rows.append(summarize(name, rows, systems[name], latencies[name]))

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    summary_fields: list[str] = []
    for row in summary_rows:
        for k in row:
            if k not in summary_fields:
                summary_fields.append(k)
    with (OUT_DIR / "answer_guard_comparison.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=summary_fields)
        w.writeheader()
        w.writerows(summary_rows)

    detail_fields = ["idx", "subset", "label", "text", "system", "verdict", "blocked",
                     "correct", "source", "reason", "latency_ms", "json_valid", "fallback", "raw"]
    with (OUT_DIR / "answer_guard_comparison_detail.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=detail_fields)
        w.writeheader()
        for r in rows:
            idx = str(r["_idx"])
            for name in systems:
                d = systems[name][idx]
                pred = d.get("verdict")
                w.writerow({
                    "idx": idx, "subset": r["subset"], "label": r["label"], "text": r["text"],
                    "system": name, "verdict": pred, "blocked": int(pred != "valid"),
                    "correct": int(pred == r["label"]), "source": d.get("source", ""),
                    "reason": d.get("reason", ""), "latency_ms": d.get("latency_ms", ""),
                    "json_valid": d.get("json_valid", ""), "fallback": d.get("fallback", ""),
                    "raw": d.get("raw", ""),
                })

    # D 方案混淆矩阵（按三分类；未定论记入 predicted=None 单独统计）
    labels = ["valid", "noise", "uncertain"]
    confusion = {l: {p: 0 for p in labels + ["invalid"]} for l in labels}
    d_name = "D_rule_qwen3_lora" if "D_rule_qwen3_lora" in systems else "B_rule_sklearn"
    for r in rows:
        pred = systems[d_name][str(r["_idx"])].get("verdict")
        confusion[r["label"]][pred if pred in labels else "invalid"] += 1
    with (OUT_DIR / "answer_guard_confusion.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["true\\pred"] + labels + ["invalid"])
        for l in labels:
            w.writerow([l] + [confusion[l][p] for p in labels + ["invalid"]])

    print("\n=== summary ===")
    for row in summary_rows:
        print({k: row[k] for k in ("system", "acc", "false_block_rate", "noise_block_recall",
                                   "uncertain_block_rate", "explicit_short_pass_rate",
                                   "trap_false_block_rate", "json_valid_rate", "latency_p50_ms",
                                   "latency_p95_ms", "latency_max_ms")})
        print("  subsets:", {k: v for k, v in row.items() if k.startswith("sub_")})
    print("confusion D:", confusion)
    print("saved:", OUT_DIR / "answer_guard_comparison.csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
