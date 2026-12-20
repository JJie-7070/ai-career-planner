#!/usr/bin/env bash
# T2 选择式蒸馏训练脚本（M10 v2）——与 train_distill.sh 的差异：
# 1. 数据：train_v2.jsonl / val_v2.jsonl（全量 8137/904，选择式任务，候选列表在 user prompt）
# 2. epoch：1（数据量 2.7 倍，v1 的 token acc 在 1.7 epoch 即饱和，全量 1 epoch 看到的
#    独立样本已是 v1 3 epoch 的约 2.7 倍，先跑 1 epoch 评估再决定是否加轮次）
# 3. 产物：outputs/distill_lora_v2/（v1 adapter 保留不动）
#
# 用法（项目根目录）：
#   conda activate sx3001-ft
#   bash scripts/train_distill_v2.sh

set -e
cd "$(dirname "$0")/.."

MODEL_DIR="${MODEL_DIR:-models/Qwen2.5-1.5B-Instruct}"
OUT_DIR="${OUT_DIR:-outputs/distill_lora_v2}"

swift sft \
  --model "$MODEL_DIR" \
  --tuner_type lora \
  --lora_rank 16 \
  --lora_alpha 32 \
  --lora_dropout 0.05 \
  --dataset data/processed/distill/train_v2.jsonl \
  --val_dataset data/processed/distill/val_v2.jsonl \
  --num_train_epochs 1 \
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
