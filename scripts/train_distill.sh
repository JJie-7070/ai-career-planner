#!/usr/bin/env bash
# 蒸馏微调训练脚本（Task 12 / M7）
# 教师：deepseek-flash（已有 9041 条画像）；学生：Qwen2.5-1.5B-Instruct LoRA
# 环境：conda activate sx3001-ft（ms-swift 4.6.1 + torch 2.11.0+cu128）
# 数据：data/processed/distill/train.jsonl（2700）/ val.jsonl（300），scripts/build_distill_dataset.py 生成
#
# 用法（项目根目录）：
#   conda activate sx3001-ft
#   bash scripts/train_distill.sh
#   # 或在 PowerShell 中直接运行 scripts/train_distill.ps1 同款参数

set -e
cd "$(dirname "$0")/.."

MODEL_DIR="${MODEL_DIR:-models/Qwen2.5-1.5B-Instruct}"
OUT_DIR="${OUT_DIR:-outputs/distill_lora}"

swift sft \
  --model "$MODEL_DIR" \
  --tuner_type lora \
  --lora_rank 16 \
  --lora_alpha 32 \
  --lora_dropout 0.05 \
  --dataset data/processed/distill/train.jsonl \
  --val_dataset data/processed/distill/val.jsonl \
  --num_train_epochs 3 \
  --per_device_train_batch_size 1 \
  --per_device_eval_batch_size 1 \
  --gradient_accumulation_steps 8 \
  --learning_rate 1e-4 \
  --max_length 2048 \
  --bf16 true \
  --gradient_checkpointing true \
  --eval_steps 100 \
  --save_steps 400 \
  --save_total_limit 2 \
  --logging_steps 10 \
  --output_dir "$OUT_DIR" \
  --dataloader_num_workers 2 \
  --report_to none
