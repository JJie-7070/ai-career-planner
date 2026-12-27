# -*- coding: utf-8 -*-
"""M0：Qwen3-0.6B 回答守卫推理 PoC（延迟、JSON 输出、thinking 关闭、资源占用）。

用法（sx3001 环境）：
  python scripts/answer_guard_qwen3_poc.py --device cuda --n 10
  python scripts/answer_guard_qwen3_poc.py --device cpu --n 3

输出：outputs/answer_guard_qwen3_poc.csv
说明：仅验证推理形态是否可行，不涉及微调。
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
MODEL_DIR = ROOT / "models" / "Qwen3-0.6B"
OUT_CSV = ROOT / "outputs" / "answer_guard_qwen3_poc.csv"

SYSTEM_PROMPT = (
    "你是实时语音面试的回答守卫分类器。判断用户的语音转写文本是否属于有效作答。\n"
    "类别：\n"
    "- valid：确实在回答面试问题，包括答错、答得浅、跑题、带口头禅，以及“不会/不知道/跳过”等显式短回答；\n"
    "- noise：明显不是作答，如纯语气词、重复噪声、ASR 乱码、抱怨设备或环境、背景闲聊碎片；\n"
    "- uncertain：内容过短且无法判断是否在作答。\n"
    "只输出一个 JSON 对象，格式：{\"verdict\": \"valid|noise|uncertain\", \"reason\": \"不超过20字的原因\"}，不要输出其他文字。"
)

SAMPLES = [
    "我熟悉 Java 集合与并发，做过订单系统优化，响应时间从 500ms 降到 200ms。",
    "嗯嗯啊啊",
    "怎么说着说着又没声音了？",
    "不会",
    "那你还有时间一个星期。",
    "项目里处理过音频没声音的问题，最后定位是采样率不匹配。",
    "吃了吗今天天气好热",
    "我负责 MySQL 索引优化，把慢查询从 2 秒降到 300 毫秒。",
    "那个那个那个就是那个",
    "这个我看看",
]


def build_prompt(tokenizer, text: str) -> str:
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"转写文本：{text}"},
    ]
    try:
        return tokenizer.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True, enable_thinking=False
        )
    except TypeError:
        return tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--device", choices=["cuda", "cpu"], default="cuda")
    parser.add_argument("--n", type=int, default=10)
    parser.add_argument("--max-new-tokens", type=int, default=48)
    args = parser.parse_args()

    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    if args.device == "cuda" and not torch.cuda.is_available():
        raise SystemExit("CUDA 不可用")

    t0 = time.perf_counter()
    tokenizer = AutoTokenizer.from_pretrained(str(MODEL_DIR), trust_remote_code=False)
    model = AutoModelForCausalLM.from_pretrained(
        str(MODEL_DIR), dtype=torch.bfloat16 if args.device == "cuda" else torch.float32
    )
    model.to(args.device)
    model.eval()
    load_s = time.perf_counter() - t0
    print(f"loaded device={args.device} load_s={load_s:.2f}")

    rows = []
    latencies = []
    samples = (SAMPLES * ((args.n + len(SAMPLES) - 1) // len(SAMPLES)))[: args.n]
    for i, text in enumerate(samples, 1):
        prompt = build_prompt(tokenizer, text)
        inputs = tokenizer(prompt, return_tensors="pt").to(args.device)
        t1 = time.perf_counter()
        with torch.no_grad():
            out = model.generate(
                **inputs,
                max_new_tokens=args.max_new_tokens,
                do_sample=False,
                pad_token_id=tokenizer.eos_token_id,
            )
        latency_ms = (time.perf_counter() - t1) * 1000
        gen = out[0][inputs["input_ids"].shape[1]:]
        raw = tokenizer.decode(gen, skip_special_tokens=True).strip()
        latencies.append(latency_ms)
        valid_json = False
        verdict = ""
        try:
            # 容忍 ```json 包裹
            body = raw.strip().removeprefix("```json").removesuffix("```").strip()
            obj = json.loads(body)
            valid_json = isinstance(obj, dict) and obj.get("verdict") in ("valid", "noise", "uncertain")
            verdict = str(obj.get("verdict", ""))
        except Exception:  # noqa: BLE001
            pass
        rows.append({
            "idx": i,
            "text": text,
            "raw_output": raw.replace("\n", " "),
            "verdict": verdict,
            "json_valid": int(valid_json),
            "latency_ms": round(latency_ms, 1),
            "device": args.device,
        })
        print(f"[{i}] {latency_ms:.0f}ms json={valid_json} verdict={verdict} raw={raw[:80]}")

    latencies_sorted = sorted(latencies)
    p95 = latencies_sorted[min(len(latencies_sorted) - 1, int(len(latencies_sorted) * 0.95))]
    summary = {
        "device": args.device,
        "load_s": round(load_s, 2),
        "n": len(rows),
        "avg_ms": round(sum(latencies) / len(latencies), 1),
        "p95_ms": round(p95, 1),
        "max_ms": round(max(latencies), 1),
        "json_valid_rate": round(sum(r["json_valid"] for r in rows) / len(rows), 4),
        "peak_mem_mb": round(
            (torch.cuda.max_memory_allocated() / 1024 / 1024) if args.device == "cuda" else 0.0, 1
        ),
    }
    print("summary:", summary)

    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    fields = ["idx", "text", "raw_output", "verdict", "json_valid", "latency_ms", "device"]
    with OUT_CSV.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    with OUT_CSV.with_name("answer_guard_qwen3_poc_summary.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(summary.keys()))
        w.writeheader()
        w.writerow(summary)
    print("saved:", OUT_CSV)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
