# -*- coding: utf-8 -*-
"""M2：Qwen3-0.6B LoRA 微调回答守卫（valid / noise / uncertain 三分类 + JSON 输出）。

用法（sx3001 环境）：
  python scripts/train_answer_guard_qwen3.py --epochs 3 --lr 2e-4

产物：
- outputs/answer_guard_qwen3_lora/（LoRA adapter + training_args.json）
- outputs/answer_guard_qwen3_train_metrics.csv

说明：只对 assistant 目标 JSON 计算 loss；训练/推理统一使用
server/app/services/answer_guard_qwen3.py 中的提示与解析逻辑。
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server.app.services.answer_guard_qwen3 import (  # noqa: E402
    DEFAULT_MODEL_DIR,
    SYSTEM_PROMPT,
    assistant_target,
    build_prompt,
    parse_output,
)

DATA_DIR = ROOT / "data" / "processed" / "answer_guard"
OUT_DIR = ROOT / "outputs" / "answer_guard_qwen3_lora"
METRICS_CSV = ROOT / "outputs" / "answer_guard_qwen3_train_metrics.csv"
TARGET_MODULES = ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]


def load_jsonl(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def encode_example(tokenizer, text: str, label: str, max_len: int) -> tuple[list[int], list[int]]:
    """返回 (input_ids, labels)，prompt 部分 labels=-100，仅 assistant 目标计 loss。"""
    prompt = build_prompt(tokenizer, text[:120])
    prompt_ids = tokenizer(prompt, add_special_tokens=False).input_ids
    target_ids = tokenizer(assistant_target(label) + tokenizer.eos_token, add_special_tokens=False).input_ids
    input_ids = (prompt_ids + target_ids)[:max_len]
    labels = ([-100] * len(prompt_ids) + target_ids)[:max_len]
    return input_ids, labels


def collate(batch: list[tuple[list[int], list[int]]], pad_id: int):
    import torch  # noqa: PLC0415

    max_len = max(len(ids) for ids, _ in batch)
    input_ids = torch.full((len(batch), max_len), pad_id, dtype=torch.long)
    labels = torch.full((len(batch), max_len), -100, dtype=torch.long)
    attention = torch.zeros((len(batch), max_len), dtype=torch.long)
    for i, (ids, labs) in enumerate(batch):
        n = len(ids)
        input_ids[i, :n] = torch.tensor(ids, dtype=torch.long)
        labels[i, :n] = torch.tensor(labs, dtype=torch.long)
        attention[i, :n] = 1
    return input_ids, labels, attention


def evaluate(model, tokenizer, rows: list[dict], device: str, max_new_tokens: int = 24) -> dict:
    import torch  # noqa: PLC0415

    model.eval()
    model.config.use_cache = True
    correct = 0
    json_valid = 0
    blocked = 0
    valid_total = 0
    valid_blocked = 0
    noise_total = 0
    noise_blocked = 0
    for row in rows:
        prompt = build_prompt(tokenizer, row["text"][:120])
        inputs = tokenizer(prompt, return_tensors="pt").to(device)
        with torch.no_grad():
            out = model.generate(
                **inputs,
                max_new_tokens=max_new_tokens,
                do_sample=False,
                pad_token_id=tokenizer.eos_token_id,
            )
        raw = tokenizer.decode(out[0][inputs["input_ids"].shape[1]:], skip_special_tokens=True).strip()
        parsed = parse_output(raw)
        pred = parsed.verdict if parsed else None
        if parsed:
            json_valid += 1
        if pred == row["label"]:
            correct += 1
        is_blocked = pred != "valid"
        if is_blocked:
            blocked += 1
        if row["label"] == "valid":
            valid_total += 1
            if is_blocked:
                valid_blocked += 1
        if row["label"] == "noise":
            noise_total += 1
            if is_blocked:
                noise_blocked += 1
    model.config.use_cache = False
    n = max(1, len(rows))
    return {
        "acc": round(correct / n, 4),
        "json_valid_rate": round(json_valid / n, 4),
        "block_rate": round(blocked / n, 4),
        "false_block_rate": round(valid_blocked / max(1, valid_total), 4),
        "noise_block_recall": round(noise_blocked / max(1, noise_total), 4),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--lr", type=float, default=2e-4)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--grad-accum", type=int, default=4)
    parser.add_argument("--max-len", type=int, default=320)
    parser.add_argument("--lora-r", type=int, default=16)
    parser.add_argument("--lora-alpha", type=int, default=32)
    parser.add_argument("--eval-n", type=int, default=80)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--output", default=str(OUT_DIR))
    parser.add_argument("--device", default="cuda")
    args = parser.parse_args()

    import torch  # noqa: PLC0415
    from peft import LoraConfig, get_peft_model  # noqa: PLC0415
    from transformers import AutoModelForCausalLM, AutoTokenizer, get_cosine_schedule_with_warmup  # noqa: PLC0415

    random.seed(args.seed)
    torch.manual_seed(args.seed)
    device = args.device
    out_dir = Path(args.output)
    out_dir.mkdir(parents=True, exist_ok=True)

    tokenizer = AutoTokenizer.from_pretrained(str(DEFAULT_MODEL_DIR))
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    model = AutoModelForCausalLM.from_pretrained(str(DEFAULT_MODEL_DIR), dtype=torch.bfloat16)
    model.config.use_cache = False
    lora = LoraConfig(
        task_type="CAUSAL_LM",
        r=args.lora_r,
        lora_alpha=args.lora_alpha,
        lora_dropout=0.05,
        target_modules=TARGET_MODULES,
        bias="none",
    )
    model = get_peft_model(model, lora)
    model.enable_input_require_grads()
    model.gradient_checkpointing_enable()
    model.to(device)
    model.print_trainable_parameters()

    train_rows = load_jsonl(DATA_DIR / "train.jsonl")
    val_rows = load_jsonl(DATA_DIR / "val.jsonl")
    rng = random.Random(args.seed)
    train_data = [encode_example(tokenizer, r["text"], r["label"], args.max_len) for r in train_rows]
    eval_rows = rng.sample(val_rows, min(args.eval_n, len(val_rows)))

    optimizer = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=args.lr, weight_decay=0.01)
    steps_per_epoch = (len(train_data) + args.batch_size * args.grad_accum - 1) // (args.batch_size * args.grad_accum)
    total_steps = steps_per_epoch * args.epochs
    scheduler = get_cosine_schedule_with_warmup(
        optimizer, num_warmup_steps=max(1, int(total_steps * 0.05)), num_training_steps=total_steps
    )

    metrics: list[dict] = []
    started = time.perf_counter()
    for epoch in range(1, args.epochs + 1):
        model.train()
        rng.shuffle(train_data)
        optimizer.zero_grad()
        running_loss = 0.0
        step_count = 0
        for i in range(0, len(train_data), args.batch_size):
            batch = train_data[i:i + args.batch_size]
            input_ids, labels, attention = collate(batch, tokenizer.pad_token_id)
            input_ids, labels, attention = input_ids.to(device), labels.to(device), attention.to(device)
            with torch.autocast(device_type="cuda", dtype=torch.bfloat16):
                out = model(input_ids=input_ids, attention_mask=attention, labels=labels)
                loss = out.loss / args.grad_accum
            loss.backward()
            running_loss += float(loss.item()) * args.grad_accum
            step_count += 1
            if step_count % args.grad_accum == 0 or i + args.batch_size >= len(train_data):
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                optimizer.step()
                scheduler.step()
                optimizer.zero_grad()
        avg_loss = running_loss / max(1, step_count)
        eval_metrics = evaluate(model, tokenizer, eval_rows, device)
        row = {
            "epoch": epoch,
            "train_loss": round(avg_loss, 4),
            "val_n": len(eval_rows),
            **eval_metrics,
            "elapsed_s": round(time.perf_counter() - started, 1),
        }
        metrics.append(row)
        print("epoch", epoch, row)
        model.save_pretrained(str(out_dir))
        tokenizer.save_pretrained(str(out_dir))

    # 最终在完整 val 上评估
    final_val = evaluate(model, tokenizer, val_rows, device)
    print("final_val:", final_val, "n=", len(val_rows))

    with METRICS_CSV.open("w", newline="", encoding="utf-8") as f:
        fields = ["epoch", "train_loss", "val_n", "acc", "json_valid_rate", "block_rate",
                  "false_block_rate", "noise_block_recall", "elapsed_s"]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(metrics)
    (out_dir / "training_args.json").write_text(
        json.dumps({
            **vars(args),
            "train_n": len(train_rows),
            "val_n": len(val_rows),
            "final_val": final_val,
            "target_modules": TARGET_MODULES,
            "system_prompt": SYSTEM_PROMPT,
        }, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print("saved adapter:", out_dir)
    print("saved metrics:", METRICS_CSV)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
