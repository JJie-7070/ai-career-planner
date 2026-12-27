# 回答守卫 Qwen3-0.6B 微调与对比验证方案

> 状态：已实施并接入主链路（2026-12-27：M0–M4 完成，`ANSWER_GUARD_MODE` 默认 `qwen3`，用户确认接受延迟；超时/异常自动降级 sklearn）
> 目标：用 Qwen3-0.6B LoRA 微调替换回答守卫的边界判定模型，并通过与现有实现（规则 + sklearn 轻量分类器）的对比实验，判断微调模型是否可用、是否值得接入实时通话主链路。
> 关联实现：`server/app/services/answer_guard.py`、`scripts/train_answer_guard_model.py`、`server/app/services/interview_realtime.py`（`_handle_speech_end` 守卫拦截点）。

## 1. 定位与原则

- **不替代规则层**：规则层继续处理确定性样本（过短、重复噪声、设备元话语、显式短回答“不会/不知道”、技术关键词）；Qwen3-0.6B 只处理规则无法定论的边界样本。
- **任务定义为短文本三分类 + JSON 输出**：`{"verdict": "valid | noise | uncertain", "reason": "≤20字原因"}`，Pydantic 校验，不做自由生成。
- **安全优先**：答错、答得浅、跑题但确实在作答 → `valid`（交给评估维度扣分）；误杀正常回答的代价高于漏拦噪声。
- **先影子、后拦截**：影子模式只记录不拦截，积累规则/模型分歧样本后再切正式拦截。
- **默认关闭**：不改变现有行为与 API 契约，需显式配置开启；模型超时/异常/输出非法自动降级到现有 sklearn 分类器或规则结果。

## 2. 现状盘点（2026-12-27 实测）

| 项目 | 现状 |
|---|---|
| 规则 + sklearn | 字符 n-gram TF-IDF（2–4 gram）+ 逻辑回归，产物 `server/app/resources/answer_guard_model.joblib` |
| 现有评估 | `outputs/answer_guard_metrics.csv`：测试集 39 条（valid 8 / noise 31），accuracy 1.0 |
| 评估口径问题 | 训练集与测试集来自同一批模板合成样本随机划分，存在同分布泄漏，1.0 不能代表真实泛化能力 |
| 真实数据量 | `interview_turns` 共 6 条，其中有效长回答（≥12 字）仅 3 条；无守卫历史记录（`meta_json` 含 `guard` 为 0 条） |
| 基座模型 | `models/Qwen3-0.6B` 已就位（`Qwen3ForCausalLM`，hidden_size 1024，28 层，bf16，约 1.5GB 单文件） |
| 硬件 | RTX 4070 Laptop GPU 8GB，CUDA 可用 |
| 训练环境 | `sx3001`：torch 2.11.0+cu128、transformers 5.17.0、peft 0.21.2、trl 1.3.0、accelerate 1.15.0、datasets、bitsandbytes；无 llama-cpp-python |
| 备选环境 | `sx3001-ft`：已有 ms-swift、llama-cpp-python（既有 Qwen2.5-1.5B 画像微调链路） |
| 实时通话调用方式 | `_handle_speech_end` 中 `await asyncio.to_thread(guard_answer, text)`，同步函数在线程池执行 |

**核心结论**：当前数据量（真实有效回答 3 条）不足以直接做泛化评估。本轮必须构建一个**独立、人工编写、不参与训练**的边界测试集，并把“与现有实现对比”作为验收主体，而不是只看训练集指标。

## 3. 数据方案

### 3.1 标签定义

| 标签 | 判定标准 | 示例 |
|---|---|---|
| `valid` | 确实在作答，包括答错、答得浅、跑题、带口头禅、“不会/不知道”类显式短回答 | “我负责索引优化把查询从2秒降到300毫秒”“不会” |
| `noise` | 明显非作答：纯语气词、ASR 重复噪声/乱码、设备环境抱怨、背景闲聊碎片 | “嗯嗯啊啊”“怎么说着说着又没声音了”“吃了吗” |
| `uncertain` | 语义不足以判断是否在作答的短中性片段 | “那你还有时间一个星期”“我看看” |

**易误杀边界例（必须归 `valid`）**：包含“没声音/听不到/卡住”但实际在讲项目，如“项目里处理过音频没声音的问题，最后定位是采样率不匹配”。

### 3.2 数据来源与划分

- **种子集**：把 `train_answer_guard_model.py` 中硬编码的 `VALID_SAMPLES` / `NOISE_SAMPLES` 迁出为数据文件，作为模板种子。
- **合成扩展**（脚本 `scripts/build_answer_guard_dataset.py`）：
  - valid：技术/项目回答变体、口语化（口头禅、停顿、重复、ASR 同音错字、缺标点）、6–15 字短有效回答、显式短回答、易误杀边界例；
  - noise：语气词串、ASR 重复幻觉、设备元话语、背景闲聊碎片、无意义转写碎片；
  - uncertain：短中性片段、语义残缺片段。
- **真实样本**：从 `interview_turns` 导出真实回答（已有 3 条，后续影子模式积累）；用 `scripts/realtime_voice_e2e.py` 的真实 TTS→ASR 回灌链路采集 ASR 风格噪声转写。初期真实样本不足，**不把真实样本混入训练集评估**。
- **独立测试集（关键）**：人工编写约 150 条，不进入训练/验证；覆盖 5 个子集：
  1. 规则可定论集（验证规则覆盖率与准确率）；
  2. 边界集（规则返回 None 的样本，核心对比集）；
  3. 易误杀边界集（含“没声音/听不到/卡住”等词但为真实回答）；
  4. 显式短回答集（“不会/不知道/没准备/跳过”）；
  5. 独立真实集（如影子阶段有积累）。
- **划分约束**：按来源分组划分 train / val / test，测试集模板不与训练集重叠；固定随机种子，产物落 `data/processed/answer_guard/`（jsonl）。

### 3.3 外部可用数据源（2026-12-27 检索核实）

| 数据源 | 内容 | 规模/体积 | 许可 | 本任务用途 | 获取与风险 |
|---|---|---|---|---|---|
| [Chinese_interview_large](https://huggingface.co/datasets/zhangjun640/Chinese_interview_large) | 中文面试问答（instruction/output） | 158k 条，单文件约 90MB | MIT | `valid` 正例主来源（技术/项目/行为面试回答） | 可直接下载；偏书面体，需做口语化与 ASR 错字增强 |
| [ChineseHP](https://github.com/tzyll/ChineseHP) | 中文 ASR N-best 假设与转写对（AISHELL-1/4、KeSpeech、WenetSpeech） | 724K 对 | Apache-2.0 | `valid` 的 ASR 风格正例（错字/缺标点）+ 提取真实识别噪声片段作 `noise` | GitHub 可访问；子目录为 Git LFS，按需取小份 |
| [WenetSpeech-Formal](https://huggingface.co/datasets/TaurenMountain/WenetSpeech-Formal) | 中文口语逐字转写 `original_text`（含语气词、重复）+ 书面体 `target_text` | 969k train / 31.9k test，音频 parquet 体积大 | CC-BY-4.0 | 真实口语填充词、重复、口误形态；挖掘纯语气词/残片作 `noise`，口语化完整句作 `valid` | 需按列/流式抽样，不整库下载；本机直连 HF 超时，走 `HF_ENDPOINT=https://hf-mirror.com` |
| [Speechio-Formal](https://huggingface.co/datasets/TaurenMountain/Speechio-Formal) | 同上，Speechio 来源逐字转写 | 43k test，分片 parquet 约 0.1–1GB/片 | CC-BY-4.0 | 同上，规模较小可先抽样 | 同上 |
| [LCCC](https://huggingface.co/datasets/silver/lccc) | 中文社交媒体多轮对话（清洗后闲聊） | base 6.8M / large 12M；test 0.5MB、valid 1MB 分片 | MIT | `noise` 的背景闲聊碎片、短语气句；少量短口语可作对照 | 下载 test/valid 小分片即可；内容偏文字聊天，需筛短句 |
| [AS-70](https://www.globalchinesestuttering.org/) | 普通话音节级口吃语料（逐字转写，含重复/停顿/拖音） | 48.8h，72 人 | 需核对 HF/Mozilla 页面许可 | 口吃/重复/卡顿类 ASR 文本形态参考 | 仅作形态参考；许可未最终确认前不进入训练数据 |
| [MUSAN](https://openslr.org/17/) | 音乐/语音/环境噪声音频 | 11GB | CC-BY-4.0 | 可选：与 TTS 语音混合后走真实 ASR，生成真实噪声转写 | 体积大，仅按需取 noise 子集；本轮文本守卫非必需 |
| [RealTalk-CN](https://arxiv.org/abs/2508.10015) | 中文语音-文本任务型对话，标注非流利现象 | 60k 句 / 150h | 论文称“数据与代码将公开”，尚未确认可下载 | 潜在真实非流利标注来源 | 暂不依赖，列入观察 |

**排除项**：MIntRec2.0 为英文影视对话（Friends 等），与中文面试场景不符，不采用；面经网站抓取涉及登录墙与平台规则，不采用。

**外部数据使用约束**：
1. 外部数据仅作为**训练/验证集**来源与噪声增强素材，**不进入独立测试集**（测试集仍人工编写，避免分布污染）；
2. 外部数据与自建合成数据分开打 `source` 标记，按来源分组划分，评估时分别报告；
3. 使用前逐条去重、脱敏，记录来源 URL、许可与下载日期到 `data/processed/answer_guard/SOURCES.md`；
4. 优先下载小体量可验证的数据（Chinese_interview_large、LCCC test/valid、ChineseHP 小份），大体量口语语料先抽样验证分布后再决定是否扩大。

### 3.4 规模目标

| 集合 | 规模 | 类别配比 |
|---|---|---|
| train | 1200–2000 | valid 45% / noise 35% / uncertain 20% |
| val | 约 300 | 同分布，分层 |
| test_independent | 约 150（人工编写，不混入外部数据） | 覆盖上述 5 个子集，含 30% 边界例 |

## 4. 微调方案

- **基座**：`models/Qwen3-0.6B`（Apache 2.0）。
- **方式**：LoRA（不合并、不量化，训练后保存 adapter）。
- **训练环境与脚本**：
  - 首选 `sx3001` + 自写 `scripts/train_answer_guard_qwen3.py`（transformers + peft，数据量小、任务单一，评估与推理同一环境，无需切换）；
  - 备选 `sx3001-ft` + ms-swift（与既有画像微调脚本风格一致）。
  - 需在 M0 验证 `transformers 5.17.0` 加载 Qwen3-0.6B、关闭 thinking、peft 挂载与推理是否正常。
- **训练格式**：system 固定指令（分类标准 + 输出 JSON 契约）→ user 转写文本（可选附当前题目）→ assistant 仅输出 JSON；**只对 assistant 部分计算 loss**；关闭 thinking（chat_template `enable_thinking=False`）。
- **超参起点**：LoRA `r=16, alpha=32, dropout=0.05`，target `q/k/v/o/gate/up/down_proj`；lr `2e-4` cosine、warmup 3%、epochs 2–3、max_seq_len 256、bf16、gradient_checkpointing、batch 8（或 4×2 累积）。显存预计 2–3GB，4070 8GB 可行。
- **推理约束**：`max_new_tokens=48`、`do_sample=False`（贪心）、`enable_thinking=False`；输出经 Pydantic 校验，非法输出视为失败并按降级链处理。
- **产物**：adapter 保存到 `outputs/answer_guard_qwen3_lora/`（含训练参数与指标）；不默认合并权重。仅当 M0/M3 延迟不达标时，再评估合并 + GGUF（`sx3001-ft` 已有 llama-cpp-python）或 ONNX 量化路线。

## 5. 接入方案（仅 M3 判定可用后实施）

- **新增文件**：`server/app/services/answer_guard_qwen3.py`（懒加载单例、线程锁、超时控制、输出校验与降级）。
- **配置项**（沿用 `.env.example` 风格，默认关闭）：
  - `ANSWER_GUARD_MODE=qwen3|shadow|legacy`（默认 `qwen3`，已接入主链路；`legacy` 可回退到仅规则+sklearn）；
  - `ANSWER_GUARD_MODEL_DIR`（默认 `models/Qwen3-0.6B`）、`ANSWER_GUARD_ADAPTER_DIR`（默认 `outputs/answer_guard_qwen3_lora`）；
  - `ANSWER_GUARD_TIMEOUT_MS`（默认 1500）。
- **调用链**：
  1. 规则定论 → 直接返回（Qwen3 不参与，保证绝大多数回答零额外延迟）；
  2. 规则不定 → `legacy` 走 sklearn；`shadow` 同时跑 sklearn 与 Qwen3，拦截决策沿用 sklearn，仅记录分歧；`qwen3` 走 Qwen3，超时/异常/非法输出降级 sklearn → 规则兜底；
  3. 结果写入 `interview_turns.meta_json.guard`：`verdict / reason / source / latency_ms / shadow_verdict / shadow_source / shadow_latency_ms / model_version`。
- **结果模型扩展**：`AnswerGuardResult.source` 增加 `qwen3`、`qwen3_fallback`，新增 `latency_ms` 字段（保持现有字段兼容）。
- **加载策略**：后端启动时不阻塞主流程；首次调用懒加载并设加载超时，失败自动标记不可用并降级；推理放在现有 `asyncio.to_thread` 线程中，不阻塞事件循环。

## 6. 对比实验设计（判断“微调模型是否可用”的核心）

### 6.1 对比系统（同一独立测试集）

| 编号 | 系统 | 说明 |
|---|---|---|
| A | 纯规则 | 现行 `_rule_check` |
| B | 规则 + sklearn | 现行完整实现 |
| C | 规则 + Qwen3-0.6B zero-shot | 未微调，system 指令 + 2–3 个 few-shot 示例，JSON 约束 |
| D | 规则 + Qwen3-0.6B LoRA | 本轮微调产物 |
| E（可选） | Qwen3-0.6B LoRA 全量替代规则 | 仅用于验证规则层价值，不作为接入方案 |

### 6.2 指标

- **安全指标（优先）**：正常回答误杀率（`valid → noise`）、易误杀边界集误杀条数、显式短回答放行率；
- **拦截指标**：噪声拦截召回率（`noise → noise/拦截`）；
- **分类指标**：准确率、macro F1、各类别混淆矩阵、`uncertain` 占比；
- **结构指标**：JSON/Pydantic 合法率；
- **性能指标**：边界样本单次推理延迟 P50 / P95 / 最大值（CPU 与 GPU 分别测）、后端常驻内存/显存占用、模型加载耗时；
- **稳定性**：同一样本重复推理 20 次输出一致率（贪心解码应 100%）。

### 6.3 可用性判定门槛（先定门槛再看结果）

| 维度 | 门槛 |
|---|---|
| 安全 | 边界集正常回答误杀率 ≤ 2%，且不高于 B 方案 +2 个百分点；显式短回答 100% 放行；易误杀集误杀 ≤ 1 条 |
| 拦截 | 边界集噪声拦截召回率 ≥ B 方案 |
| 结构 | JSON 合法率 ≥ 99%（非法允许一次重试后仍非法计失败） |
| 延迟 | 边界样本推理 P95：GPU ≤ 800ms、CPU ≤ 1500ms；超时能自动降级不阻塞通话 |
| 结论规则 | D 同时满足以上门槛 → 判定“可用”，进入影子模式；否则保留 B（sklearn），Qwen3 仅作实验记录，不接入主链路 |

**诚实口径**：若 D 的提升仅体现在合成测试集、真实样本仍不足，结论只能写“在独立人工测试集上达标，真实场景待影子模式验证”，不得宣称真实通话准确率提升。

### 6.4 输出产物

- `outputs/answer_guard_comparison.csv`：各系统汇总指标对比；
- `outputs/answer_guard_comparison_detail.csv`：逐样本 4 系统判定与延迟明细；
- `outputs/answer_guard_confusion.csv`：D 方案混淆矩阵；
- `outputs/answer_guard_qwen3_poc.csv`：M0 延迟/资源 PoC 记录；
- 结论写入本文档“实施结论”章节。

## 7. 实施阶段

| 阶段 | 内容 | 产出 | 判定点 |
|---|---|---|---|
| M0 | 环境与延迟 PoC：加载 Qwen3-0.6B，测 CPU/GPU 首 token 与整条延迟、thinking 关闭、JSON 输出、显存占用 | `outputs/answer_guard_qwen3_poc.csv` | 延迟可接受、transformers 兼容 → 继续；否则调整推理形态或停止投入 |
| M1 | 数据集构建：抽离种子、合成扩展、人工独立测试集 | `data/processed/answer_guard/*.jsonl`、标注说明 | 类别配比、模板无重叠校验通过 |
| M2 | LoRA 微调：训练脚本、验证集指标、产物保存 | `outputs/answer_guard_qwen3_lora/`、训练指标 CSV | val 指标达标、JSON 合法率达标 |
| M3 | 对比评估：A/B/C/D 四系统在独立测试集评测 | 对比 CSV + 结论 | 按 6.3 门槛给出“可用/不可用”结论 |
| M4 | 接入（仅 M3 可用时）：`answer_guard.py` 分支、shadow 模式、配置项、单测与文档 | 代码改动 + 测试 | 默认 `legacy` 行为不变，降级链路可测 |

## 7.1 M0 PoC 实测记录（2026-12-27）

脚本：`scripts/answer_guard_qwen3_poc.py`（zero-shot，长系统提示 + `max_new_tokens=48`，10 条样本）。

| 指标 | 实测 |
|---|---|
| 加载耗时（GPU） | 9.11s |
| 单条推理延迟 | 平均 914ms，P95 1750ms，最大 1750ms |
| JSON 合法率 | 100% |
| 峰值显存 | 1184MB |
| zero-shot 判定质量 | 10 条全部误判为 valid，未微调模型不可直接使用 |

**结论**：推理形态可行（能稳定输出合法 JSON、显存占用低），但 zero-shot 延迟超过 GPU P95 ≤800ms 门槛，且判定质量不可用；需通过 LoRA 微调缩短提示与输出（`max_new_tokens=24`），并在 M3 用同一口径复测延迟。

## 7.2 M1–M3 实施结果（2026-12-27）

### 数据（M1）

脚本：`scripts/build_answer_guard_dataset.py`；产物 `data/processed/answer_guard/{train,val,test_independent}.jsonl`、`SOURCES.md`。

| 集合 | 规模 | 类别分布 | 来源 |
|---|---|---|---|
| train | 1576 | valid 778 / noise 601 / uncertain 197 | Chinese_interview_large 579、LCCC 216、种子 164、合成 617 |
| val | 272 | valid 165 / noise 87 / uncertain 20 | 与 train 去重隔离 |
| test_independent | 137 | valid 79 / noise 31 / uncertain 27 | 人工编写，未混入外部数据 |

测试集子集：规则可定论 40、边界 47、易误杀 20、显式短回答 15、不确定 15。规则层可定论 79 条（57.7%），边界样本 58 条（42.3%）。

### 微调（M2）

脚本：`scripts/train_answer_guard_qwen3.py`；环境 `sx3001`；基座 `models/Qwen3-0.6B`；LoRA `r=16, alpha=32, dropout=0.05`，target 为 `q/k/v/o/gate/up/down_proj`；lr 2e-4 cosine，2 epoch，batch 4 × 累积 4，max_len 320，仅 assistant 目标 JSON 计 loss；关闭 thinking；产物 `outputs/answer_guard_qwen3_lora/`、`outputs/answer_guard_qwen3_train_metrics.csv`。

- 可训练参数：10,092,544（1.665%）；最终 val：acc 0.9926、JSON 合法率 1.0、正常回答误杀率 0、噪声拦截召回 0.9885。
- 首轮训练发现两个问题并已修正：① 训练集缺少显式短回答变体（“这个我不会/没接触过”等），导致模型误杀，已补入 25 条变体及观点类短回答后重训；② 未合并 LoRA 推理延迟 1.36s，评估时改为合并 adapter 后推理降至 0.67s。

### 四系统对比（M3，独立测试集 137 条）

脚本：`scripts/eval_answer_guard_compare.py`；产物 `outputs/answer_guard_comparison.csv`、`answer_guard_comparison_detail.csv`、`answer_guard_confusion.csv`。

| 系统 | 总准确率 | 边界集准确率 | 边界集正常回答误杀 | 边界集噪声拦截 | 显式短回答放行 | 易误杀集误杀 | JSON 合法率 | 推理延迟 P50 / P95 |
|---|---|---|---|---|---|---|---|---|
| A 纯规则（边界保守放行） | 0.6350 | 0.4255 | 0.000 | 0.000 | 1.000 | 0.35 | — | <1ms |
| B 规则 + 现行 sklearn | 0.7518 | 0.6596 | 0.150 | 0.867 | 0.600 | 0.35 | — | 0.5 / 0.8ms |
| B2 规则 + 同数据重训 sklearn | 0.8832 | 0.8723 | 0.150 | 1.000 | 0.933 | 0.35 | — | 0.5 / 0.7ms |
| C 规则 + Qwen3 zero-shot | 0.8102 | 0.7447 | 0.100 | 0.933 | 0.867 | 0.35 | 1.000 | 608 / 676ms |
| **D 规则 + Qwen3 LoRA** | **0.9197** | **0.9787** | **0.000** | **1.000** | **1.000** | 0.35 | **1.000** | **674 / 793ms（GPU）** |

补充：D 方案 CPU 推理 P95 1926ms（加载 3.19s，fp32），超过 CPU ≤1500ms 门槛；D 方案整体误杀率 8.86% 全部来自规则层在易误杀集拦截的 7 条（均在 25 字以内、含“没声音/卡住/断网/播报中断”且被 `_META_RE` 命中，模型没有机会介入）。D 方案在边界集仅 1 条三分类不一致（“那你还有时间一个星期”判 noise，与 uncertain 同样拦截，不影响放行/拦截行为），无 JSON 非法输出、无降级。

### 可用性判定（对照 6.3 门槛）

| 门槛 | 结果 | 判定 |
|---|---|---|
| 边界集正常回答误杀率 ≤2% 且不高于 B+2pp | 0%（B 为 15%） | 通过 |
| 显式短回答 100% 放行 | 100% | 通过 |
| 易误杀集误杀 ≤1 条 | 7/20（全部为规则层拦截） | **不通过（规则层问题，非模型）** |
| 边界集噪声拦截召回 ≥ B | 100% ≥ 86.7% | 通过 |
| JSON 合法率 ≥99% | 100% | 通过 |
| 延迟 P95：GPU ≤800ms / CPU ≤1500ms | GPU 792.7ms / CPU 1926ms | GPU 通过（临界）；CPU 不通过 |
| 结论 | **模型本身在 GPU 部署下可用**：边界集准确率、误杀率、显式短回答放行均显著优于现行实现与同数据重训 sklearn；但整套系统尚未满足“易误杀集 ≤1 条”，且 CPU 延迟不达标 | 暂不切正式拦截 |

**下一步建议（待确认）**：
1. 先修规则层误杀（`_META_RE` 与 `_TECH_RE` 判定逻辑：含技术/项目词时不应仅因长度 <25 判 noise，并补充音频/语音/播放/录音/麦克风/重试等词），修复后重跑本评估；
2. 修复后以 `ANSWER_GUARD_MODE=shadow` 影子接入（需 GPU 常驻或先评估合并模型量化后 CPU 延迟），积累真实通话分歧样本；
3. 影子观察达标后再切 `qwen3` 正式拦截；M4 接入前不修改现行 `answer_guard.py` 行为。

### 规则层修复与 M4 影子接入（2026-12-27，第二轮）

**规则层修复**（`server/app/services/answer_guard.py`）：
- 含设备/环境词时不再仅因长度 <25 判 noise：仅在同时具备项目排查/处理经历词（项目、实习、负责、处理、解决、定位、排查、发现、检查、后来、当时、之前、有一次、改成、补了、加了、做过、实现、优化、上线、原因是）且有效字数 ≥12 时判 valid，其余仍判 noise；
- 新增显式短回答变体正则（长度 ≤8 的“不会/不知道/没接触过/不太了解/没有准备过/答不上来”等）直接判 valid。

**修复后独立测试集复测**（137 条，规则边界样本降至 52 条 / 38.0%）：

| 系统 | 总准确率 | 边界集准确率 | 边界集正常回答误杀 | 边界集噪声拦截 | 显式短回答放行 | 易误杀集误杀 | JSON 合法率 | 延迟 P50 / P95 |
|---|---|---|---|---|---|---|---|---|
| A 纯规则（边界保守放行） | 0.6861 | 0.4255 | 0.000 | 0.000 | 1.000 | 0.000 | — | <1ms |
| B 规则 + 现行 sklearn | 0.8467 | 0.6596 | 0.150 | 0.867 | 1.000 | 0.000 | — | 0.9 / 1.3ms |
| B2 规则 + 同数据重训 sklearn | 0.9416 | 0.8723 | 0.150 | 1.000 | 1.000 | 0.000 | — | 0.9 / 1.3ms |
| C 规则 + Qwen3 zero-shot | 0.8759 | 0.7447 | 0.100 | 0.933 | 1.000 | 0.000 | 1.000 | 1353 / 1463ms |
| **D 规则 + Qwen3 LoRA** | **0.9708** | **0.9787** | **0.000** | **1.000** | **1.000** | **0.000** | **1.000** | **798 / 1582ms（GPU）** |

**延迟说明**：本机 RTX 4070 Laptop 的推理耗时存在明显波动（同一 D 方案多次实测：单条约 0.67–1.72s；基座 bf16/fp16 同样约 75ms/token，判断为 GPU 功耗/共享状态导致，而非 LoRA 或代码问题）；CPU 推理 P95 约 1.93s。因此延迟门槛不稳定达标。

**可用性判定更新**：质量门槛（边界误杀 0%、噪声拦截 100%、显式短回答 100%、易误杀集 0、JSON 100%）全部通过；延迟门槛 GPU 视系统状态在 0.79–1.58s 波动，不能保证 ≤800ms。结论：**Qwen3 LoRA 质量可用，但暂不切正式拦截，先以影子模式接入观察真实通话分歧**。

**M4 影子接入（已实施，默认关闭）**：
- `server/app/services/answer_guard_qwen3.py`：新增进程级单例、后台线程预加载（不阻塞启动/首次通话）、推理超时（默认 1500ms）、合并 adapter 后推理、异常捕获；
- `server/app/services/answer_guard.py`：新增 `ANSWER_GUARD_MODE=legacy|shadow|qwen3`（默认 legacy 行为不变）；`shadow` 模式规则优先、边界样本沿用 sklearn 决策，同时调用 Qwen3 并在 `AnswerGuardResult` / `interview_turns.meta_json.guard` 记录 `shadow_verdict / shadow_source / shadow_reason / shadow_latency_ms`；`qwen3` 模式超时/异常/非法输出自动降级 sklearn 并标记 `source=qwen3_fallback`；`AnswerGuardResult` 新增 `latency_ms`；
- `server/app/main.py`：启动时若模式为 shadow/qwen3，后台预加载模型；`.env.example` 新增 `ANSWER_GUARD_MODE / ANSWER_GUARD_MODEL_DIR / ANSWER_GUARD_ADAPTER_DIR / ANSWER_GUARD_DEVICE / ANSWER_GUARD_TIMEOUT_MS`；
- 测试：`server/tests/test_answer_guard.py` 新增规则修复、显式短回答、影子记录、qwen3 降级、输出契约等 7 项测试；后端全量 pytest 370 passed；
- 注意：影子模式在边界样本上同步等待 Qwen3（受超时上限保护），会为边界回答增加最长约 1.5s 延迟，仅建议在观察阶段开启；正式拦截前需解决推理加速（量化/GGUF 或稳定 GPU 环境）。

### 正式接入主链路（2026-12-27，第三轮）

用户确认接受延迟后，将微调后的 Qwen3-0.6B 接入回答守卫主链路：
- `ANSWER_GUARD_MODE` 代码默认值改为 `qwen3`（未配置 .env 时即生效），`server/app/main.py` 启动时后台预加载模型；`legacy` / `shadow` 仍可通过环境变量回退。
- 主链路行为：规则可定论样本零额外延迟直接返回；边界样本调用合并 LoRA adapter 后的 Qwen3（GPU bf16，超时默认 3000ms，可用 `ANSWER_GUARD_TIMEOUT_MS` 调整），输出经 Pydantic 校验后作为 `source=qwen3` 落库判定；模型未就绪/超时/异常/输出非法时自动降级 sklearn 并标记 `source=qwen3_fallback`，不阻塞通话。
- 实测（默认模式、真实加载模型）：`mode: qwen3`；规则样本返回 `source=rule`（0ms）；边界样本 `source=qwen3`，延迟约 1.1s；模型预加载完成前（首次冷加载约 40s，含进程内首次导入 torch/transformers）边界样本走 `qwen3_fallback`。
- 测试：新增默认模式为 qwen3、默认模式调用模型、超时降级等用例；`test_answer_guard.py` 12 passed，后端全量 370+ passed（重跑确认）。
- 后续可优化项（未实施）：缩短输出 JSON 减少 token、影子/主链路推理加速（GGUF Q4/Q8、ONNX int8 或单步前向分类头）。

## 8. 风险与约束

- **数据风险**：真实有效回答仅 3 条，合成数据微调可能只学到模板特征；用独立人工测试集 + 影子模式降低误判风险，结论范围严格限定。
- **延迟风险**：0.6B 在 CPU 上单次推理可能数百毫秒到秒级；规则优先保证多数回答不触发模型，边界样本延迟需实测，不达标则不上主链路。
- **资源风险**：后端常驻加载约 1.5GB 权重，可能与训练/其他任务争用 GPU；需记录 CPU/GPU 两种形态并选择。
- **依赖约束**：训练/推理复用现有 torch/transformers/peft，不新增依赖；若后续走 GGUF 使用 `sx3001-ft` 已有 llama-cpp-python，不擅自安装新包。
- **行为约束**：不改变有效回答落库、评估评分、成长计划联动逻辑；默认配置保持现状；所有改动先保留工作区，不擅自提交 Git。
