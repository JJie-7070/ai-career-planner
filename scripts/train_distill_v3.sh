#!/usr/bin/env bash
# T1/T2 迭代再训（v3）：菜单压缩 top-20 + 空选择降占比 + 2 epoch
# 数据：train_v3.jsonl（6701）/ val_v3.jsonl（744），构造参数 --menu-top 20 --keep-empty 0.05
# 与 v2（outputs/distill_lora_v2/）的差异仅：数据 v3、2 epoch；LoRA 配置不变
#
# 用法（项目根目录）：
#   conda activate sx3001-ft
#   bash scripts/train_distill_v3.sh

set -e
cd "$(dirname "$0")/.."

MODEL_DIR="${MODEL_DIR:-models/Qwen2.5-1.5B-Instruct}"
OUT_DIR="${OUT_DIR:-outputs/distill_lora_v3}"

swift sft \
  --model "$MODEL_DIR" \
  --tuner_type lora \
  --lora_rank 16 \
  --lora_alpha 32 \
  --lora_dropout 0.05 \
  --dataset data/processed/distill/train_v3.jsonl \
  --val_dataset data/processed/distill/val_v3.jsonl \
  --num_train_epochs 2 \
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
