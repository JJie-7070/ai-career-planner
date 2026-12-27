# 模拟面试真实时语音升级与密钥管理方案

> 状态：M0–M3 已实施（级联流式实时语音 + 本期安全加固），M4 压测/真实麦克风/豆包 e2e 未实施
> 范围：文档合并两份方案——
> - **第一部分（第 1–13 章）**：模拟面试真实时语音对话（通话式）升级方案，不含视频多模态评分；
> - **第二部分（第 14–22 章）**：当前项目密钥与账号配置安全管理方案，覆盖本地开发、Git 提交、后端运行时、外部语音服务、部署与应急。
> 现有评估规则、证据链、Word 导出与成长计划联动保持不变。

## 实施结论与 M0 实测（2026-12-19）

### M0 PoC 实测（本机 + 现有 DashScope / DeepSeek 账号）

| 验证项 | 实测结果 |
|---|---|
| DashScope 流式 TTS（`cosyvoice-v2` / `longxiaochun_v2`，24k PCM） | 可用；首帧约 817ms，4.7 秒音频总合成约 3.0 秒（RTF < 1） |
| DashScope 流式 ASR（`paraformer-realtime-v2`，16k PCM） | 可用；推流约 0.7s 出增量文本，TTS 合成音频回灌可逐字识别，`stop→final` 约 310–544ms，中文技术词识别正确 |
| DeepSeek 出题（`deepseek-flash`，JSON mode） | 非流式整包 0.8–1.3s；流式首 token 286ms、总 0.8s（本版未启用 LLM 流式） |
| 环境依赖 | 现有环境已具备 `fastapi / uvicorn / websockets / dashscope 2.1.6`，未新增第三方依赖 |

### 真实链路端到端实测（`scripts/realtime_voice_e2e.py`，会话建连→TTS 回灌→识别→下一题→评估）

| 指标 | 实测 |
|---|---|
| 首题首帧音频（含 TTS 建连） | 约 2.7–2.8s；题目播报总耗时约 9–12s（按题目长度） |
| 说完（speech_end）→ 最终转写 | 约 300–310ms |
| 最终转写 → 回答落库 | 约 16–20ms |
| 落库 → 下一题首帧音频 | 约 1.9–2.9s（无预热）；启用 TTS 预热后约 1.0–1.5s |
| 端到端（含前端 1.5s 停顿判定） | 约 2.5–3.5s |
| 评估生成（四维 + 引用校验 + 逐题参考） | 约 6.6–8.5s |

### 实施口径与草案差异（以本节为准）

1. **LLM 出题保持非流式**：保留 `chat_json` + Pydantic 校验通过后才播报，避免读出未校验题目；`assistant_delta` 事件本版不下发，题目文本由 `question` 事件一次性给出，流式体验来自 TTS 音频分片与实时字幕。
2. **端点判定在前端本地 VAD**：能量阈值 + 停顿约 1.5 秒自动发送 `speech_end`（界面显示剩余秒数倒计时，继续说话可取消），也支持手动「说完了」；服务端仅保留单题 60 秒硬上限兜底。
3. **音频编码**：采集 16k 单声道 PCM S16LE（100ms/帧，二进制帧）；TTS 输出 24k PCM S16LE 二进制帧，由前端 Web Audio 队列顺序播放；未使用 base64 JSON。
4. **打断语义**：仅作用于播报阶段（`speaking` 或本地播放中）；`thinking` 阶段忽略打断；打断后回到倾听、不重新出题。另提供「播报时免打断」开关作为抗噪兜底。
5. **反馈与降级**：单题反馈异步补推（仅文字卡片）；实时 TTS 不可用/失败时回退浏览器语音播报；实时 ASR 不可用或识别为空时可改用文字提交；下一题/评估失败可原地重试；断线自动重连 2 次并按已落库轮次恢复当前题。
6. **未实施项**：豆包端到端引擎（`capabilities.e2e=false`，仅保留 Provider 抽象与接口）、`deploy/nginx*` WSS 配置（项目尚无 `deploy/`，开发环境 Vite 已开启 `ws: true`）、真实麦克风与教室网络下的延迟/音质人工验收、并发压测。
7. **安全本期已实施**：APP_SECRET 短期票据（60s、绑定会话/学生/一次性）、日志脱敏过滤器、面试接口错误脱敏、`.env.example`、`scripts/scan_secrets.py` 提交前扫描、清理 `main.py` 本机路径。CORS 白名单/登录认证/限流/云服务器加固仍为部署前清单，暂未实施。
8. **数据与兼容**：`interview_sessions.voice_engine`、`interview_turns.answer_source / meta_json` 轻迁移已落地；旧经典接口与测试全部保持通过（pytest 219 passed）。

### 第三批修复：播放状态机、TTS 一致性、Silero VAD 与回答守卫（2026-12-26，已实施）

针对许知夏账号实时通话走查暴露的“播报自动中断/音色随机切换/噪音被当成回答”问题，实施以下修复：

1. **播放完成协议对齐**：新增客户端事件 `playback_done`（`RealtimeClientEvent.seq` 可选）。服务端发送 `audio_end` 后保持 `speaking`，等待前端本地播放队列真正播完（或按音频估算时长超时兜底）后再切 `listening` 并打开 ASR，避免 `audio_end` 后仍有 6–12 秒缓冲尾段时被本地误切断。
2. **默认半双工 + 手动打断**：前端默认 `halfDuplex=true`（播报时开口不打断），仅通过「打断播报」按钮发送 `interrupt`；界面复选框改为「允许播报时开口打断」供主动开启。打断时服务端先切状态并打开 ASR，TTS SDK 取消放到后台任务并调用 `begin_cancel()` 阻止后续回调；前端保留 3 秒打断预缓冲并在进入倾听后补发。打断不重新出题，同一题继续作答。
3. **打断与播放修复**：仅在服务端 `speaking` 阶段允许打断；本地打断阈值改为自适应噪声底（`max(0.055, noiseFloor*3.5)`）且保持 450ms；`enqueuePcm` 固定按 24000 采样率创建音频缓冲，避免 48k AudioContext 下倍速变声。
4. **TTS 音色一致性与观测**：`interview_sessions` 新增 `tts_meta_json`（轻量迁移）记录每道题 `provider/voice/fallback/reason/engine`；结构化日志输出回退原因。预热连接增加 40 秒空闲过期检查，预热超时放宽至 6 秒；首帧前连接失败先用新连接重试一次再回退浏览器 TTS。浏览器回退音色改为按固定优先级排序并缓存 `preferredZhVoiceName`，避免 Chromium 语音列表随机顺序导致音色切换。
5. **前端 Silero VAD 上传门控**：新增依赖 `onnxruntime-web@1.31.1`（前端 WASM 推理）与模型文件 `web/public/vad/silero_vad.onnx`（2.2MB，64 样本上下文 + 512 样本窗口）、`ort-wasm-simd-threaded.wasm/.mjs`（15MB 静态运行时，wasmPaths 使用同源绝对地址避免 Vite 拦截 public 模块导入）。VAD 默认阈值 0.5、预缓冲 3 帧（300ms）、拖尾 400ms、静音端点 1.5s、最短语音 400ms；仅上传人声段，模型不可用时自动回退能量 VAD。
6. **转文本回答守卫**：新增 `server/app/services/answer_guard.py`，先规则（有效字数、重复噪声、设备/环境元话语、显式短回答“不会/不知道”放行、技术关键词放行），边界样本交由本地轻量文本分类模型（字符 n-gram TF-IDF + 逻辑回归，产物 `server/app/resources/answer_guard_model.joblib`，训练脚本 `scripts/train_answer_guard_model.py`，指标 `outputs/answer_guard_metrics.csv`）。`valid` 才落库并在 `interview_turns.meta_json.guard` 记录；`noise/uncertain` 不落库，发送 `asr_unusable` 提示“没有识别到有效回答，请重新作答或改用文字”并重新进入倾听；模型缺失/异常自动降级为规则结果。
7. **验证**：后端 pytest 新增 `playback_done` 等待、尾段手动打断、回答守卫、预热过期、TTS 元数据测试；前端 Vitest 新增 VAD 门控状态机测试；Chrome 假麦克风回归覆盖 quiet/noisy/echonoise/tailnoise/speech/manual 场景（安静与噪声场景上传 0 字节、无自动打断；真实中文语音可完成 VAD 门控→ASR→守卫→落库→下一题）。
8. **未变项**：评估 rubric、证据链校验、音频不落盘、Word 导出与成长计划联动保持不变；本轮未做 RNNoise、未做豆包端到端引擎、未做并发压测。

### 第四批升级：拟人化面试官（2026-12-26，已实施）

- **口语回应 `reaction`**：`InterviewQuestion` 增加 `reaction` 字段；首题为简短 AI 模拟面试官开场白，非首题要求 20–60 字口语回应并引用上一题回答真实内容，不得空泛表扬、编造或透露评分。服务端对空 `reaction` 重试一次，仍为空时使用确定性过渡语兜底；跳过/不会场景使用安抚过渡语。
- **持久化与协议**：`interview_turns` 轻量增加 `reaction` 列；`question` 事件携带 `reaction`；`audio_end` 携带 `fallback_text` 供浏览器 TTS 回退使用；`session_state` 增加 `closing` 标志。
- **播报与展示**：服务端将 `reaction + question` 用 `compose_spoken_text` 拼接后交给 TTS；前端通话室面试官气泡先显示回应再显示题目，经典模式问题卡片同步显示回应并在「播放提问」时一并播报；浏览器 TTS 回退使用同一播报文本。
- **结束收尾**：答满全部题目后发送 `closing` 事件并播报固定收尾语，播放完成后进入 `awaiting_finish`；收尾期间禁用跳过/文字提交/打断，避免状态冲突。
- **测试**：新增 `reaction` 持久化/事件/播报、空回应兜底与跳过过渡、答满收尾流程测试；前端新增 `realtimeSpeech` 拼接测试；全量 pytest 与 Vitest 通过。

### 体验加固第二批（2026-12-19，已实施）

- **P0 评估证据与语音转写联动**：评估提示词要求从给定作答原文逐字复制连续片段（10–30 字）并说明语音转写可能缺标点/数字写法不同；服务端证据匹配归一化忽略空白与中英文标点差异，但仍要求连续原文命中，改写或编造引用仍判 0 分。实测真实链路四维证据命中 4/4、无告警（加固前真实链路曾出现综合分 0/36 的引用未命中情况）。
- **P1 停顿提交预期管理**：本地 VAD 停顿阈值由 1.2s 调整为 1.5s；说话后停顿期间界面实时显示「停顿 X.X 秒后自动提交，继续说话可取消」，继续说话即清零倒计时。
- **P1 恢复提示**：中途进入已有作答的会话时，消息流显示「已恢复当前面试（已完成 N 题），继续当前题目。」；断线自动重连成功后显示「连接已恢复，继续当前题目。」。
- **P2 TTS 预建连**：进入倾听阶段即创建下一题的 CosyVoice 合成连接（空文本启动、无音频输出与计费音频），下一题播报复用同一连接；实测「落库→下一题首帧音频」由 1.9–2.9s 降至 1.0–1.5s（首题仍为冷启动，约 0.8–4.1s 受建连波动影响）。预热失败静默回退为使用时新建连接，不影响主链路。
- **P2 文字输入降噪**：通话室底部文字框默认收起，通过「改用文字回答」展开/收起；麦克风异常或语音识别不可用时自动展开。
- **仍未完成（需人工/后续）**：真实麦克风与教室网络下的延迟/音质/回声人工验收、并发压测、豆包端到端引擎与部署阶段 WSS 配置。

## 第一部分 实时语音对话升级方案

## 1. 背景与目标

### 1.1 现状（已实测）

当前模拟面试是“半双工 + 分步提交”：

1. 面试官文字出题，可点击 TTS 播报；
2. 学生录音（上限 60 秒）→ 停止录音 → 服务端 Paraformer 转写（实测约 3–6 秒）→ 回填输入框 → 编辑后手动提交；
3. 提交后生成下一题（带单题即时反馈），6 题后或手动结束后生成四维评估。

主要体验差距：无法像豆包通话/线上视频面那样“边听边答”，不能打断面试官，声音与文字之间有明显等待，缺少通话感。

### 1.2 目标

- **真实时语音对话**：浏览器麦克风持续采集 → 流式识别 → 面试官流式思考与语音播报，形成接近通话的连续对话。
- **可打断（barge-in）**：用户开口或点击打断时，面试官停止播报并继续倾听。
- **保持可控**：题目总数 6、追问上限、单题反馈、四维评估与原文引用校验、薄弱技能归一、成长计划联动全部沿用现有确定性规则。
- **不保存音频**：音频仅用于实时传输与识别，不落盘、不入库；仅保存最终转写文本、作答用时与评估。
- **可降级**：网络、第三方服务或实时链路异常时，自动或手动退回现有“录音上传转写/文字作答”模式，不丢已答题。
- **可恢复**：任意时刻刷新/断线重连后，能按已落库轮次恢复对话与当前题。

### 1.3 非目标（本期不做）

- 不做视频画面分析、表情/视线/肢体语言评分；
- 不做自动视频录像与回放（隐私风险高）；
- 不改变四维 rubric、评分口径与证据校验规则；
- 不引入监督打卡、真人面试官连线撮合。

## 2. 方案选型

### 2.1 路线对比

| 路线 | 延迟与自然度 | 打断能力 | 状态机可控性 | 现有资产复用 | 工程复杂度 | 评估证据可得性 | 结论 |
|---|---|---|---|---|---|---|---|
| A. 端到端实时语音大模型（参考豆包实时语音/火山引擎实时音视频方案） | 最优，语气自然 | 原生支持 | 较弱，需靠系统提示词与外部事件约束 | 低（需新增供应商通道） | 中高 | 需确认供应商是否返回逐轮转写文本；若无文本则无法做证据链评估 | 作为可选高阶引擎，PoC 验证后接入 |
| B. 流式三段式：流式 ASR + 流式 LLM + 流式 TTS | 良好，首音可控制在秒级 | 可自行实现打断 | 最强，完全沿用现有状态机 | 高（现有 DeepSeek/DashScope 与提问/评估逻辑可复用） | 中 | 直接得到最终转写文本，与现有证据链无缝衔接 | **推荐作为默认主路线** |
| C. 继续增强现有半双工上传转写 | 无本质提升 | 不支持 | 最强 | 最高 | 低 | 完整 | 保留为降级兜底，不作为主方案 |

### 2.2 推荐方案：双轨 Provider + 默认流式三段式

- 抽象统一的实时语音 Provider 接口，业务层只关心事件流，不直接依赖某家 SDK；
- **默认主引擎（cascaded）**：流式 ASR（优先 DashScope Paraformer 实时流式，复用现有密钥）+ 现有 LLM（deepseek-flash 为主、qwen-plus 降级）+ 流式 TTS（DashScope CosyVoice 或其他流式 TTS，失败回退浏览器 TTS）；
- **可选高阶引擎（e2e）**：火山引擎豆包实时语音/实时音视频方案，通过独立 Provider 接入，需满足：支持系统提示词、返回逐轮用户转写文本、支持打断、提供临时凭证机制；不满足“可拿到文本转写”的引擎不纳入评估链路；
- 引擎在准备页可配置（或由服务端开关控制），默认 `cascaded`，部署环境未配置外部密钥时自动仅显示降级模式。

> 说明：豆包实时语音/火山引擎的具体接口名称、鉴权方式、计费与额度以开通后的官方文档为准，在 M0 阶段用最小 PoC 验证，不在本文档中假设未确认的参数。

## 3. 总体架构

```mermaid
flowchart LR
  subgraph Browser[浏览器 Vue3]
    UI[通话式面试页 CallRoom]
    Cap[AudioWorklet 采集 / VAD]
    Play[Web Audio 播放队列 / 字幕]
    WS[WebSocket 客户端]
    UI --> Cap --> WS
    WS --> Play --> UI
  end

  subgraph Server[FastAPI 后端]
    Ticket[临时凭证接口]
    WSEnd[WebSocket 实时会话端点]
    Orch[RealtimeInterviewOrchestrator\n状态机/轮次/打断/降级]
    Prov[VoiceProvider 适配层\nASR / LLM / TTS / E2E]
    Core[interview.py 现有\n出题/反馈/评估/证据校验]
    DB[(SQLite\ninterview_sessions / turns)]
    WSEnd --> Orch --> Prov
    Orch --> Core --> DB
    Ticket --> WSEnd
  end

  subgraph External[外部服务]
    ASR[流式 ASR]
    LLM[DeepSeek / DashScope LLM]
    TTS[流式 TTS]
    E2E[可选：豆包实时语音]
  end

  WS <-->|WSS| WSEnd
  Prov --> ASR
  Prov --> LLM
  Prov --> TTS
  Prov -.可选.-> E2E
```

职责划分：

- **前端**：只负责音频采集、VAD、播放、字幕展示、打断/静音/挂断控制与通话 UI；不持有任何服务端密钥。
- **后端**：负责鉴权与临时凭证、实时会话编排、与现有面试状态机和落库逻辑的衔接、外部 Provider 调用、异常降级。
- **外部服务**：语音识别、LLM、语音合成；不直接决定面试题量、追问上限与评分。

## 4. 实时会话协议

### 4.1 连接与鉴权

1. 前端先调用 `POST /api/interview/sessions/{session_id}/realtime-ticket?student_id=`（沿用现有归属校验），返回：
   - `ticket`：短期签名凭证（建议 60 秒有效，HMAC 签发，含 `session_id/student_id/exp/engine`）；
   - `ws_path`：如 `/api/interview/sessions/{session_id}/stream?ticket=...&engine=cascaded`；
   - `audio`：约定的采样率与编码参数；
   - `capabilities`：`barge_in / partial_asr / streaming_tts / e2e` 等能力位。
2. 建立 WebSocket 连接时校验 ticket 签名、有效期、会话归属与会话状态（`in_progress`）。
3. 密钥只存在后端环境变量；前端不接触任何第三方 API Key。
4. 生产环境需经 Nginx/WSS 转发；`deploy/` 与 Vite 开发代理需开启 WebSocket upgrade。

### 4.2 客户端 → 服务端事件

控制事件使用 JSON 文本帧，音频使用二进制帧（PoC 阶段也可先用 JSON + base64，接口保持可切换）。

| 事件 | 方向 | 说明 |
|---|---|---|
| `start` | C→S | 可选：会话参数确认（实际参数以服务端会话为准） |
| `audio_frame` | C→S | 二进制：16k 单声道 PCM S16LE，建议 20–40ms/帧 |
| `speech_start` | C→S | 本地 VAD 检测到开口（用于打断与状态展示） |
| `speech_end` | C→S | 本地/手动“说完了”（服务端仍可结合 ASR 静音判定） |
| `interrupt` | C→S | 主动打断面试官播报 |
| `mute` | C→S | 静音开关状态（静音期间不上传音频） |
| `text_submit` | C→S | 降级：文字提交（复用现有回答逻辑） |
| `finish` | C→S | 主动结束并生成评估（等价“挂断并评估”） |
| `ping` | C→S | 心跳 |

### 4.3 服务端 → 客户端事件

| 事件 | 方向 | 载荷要点 |
|---|---|---|
| `session_state` | S→C | `status / seq / total / phase(listening/thinking/speaking/idle/finished) / engine` |
| `asr_partial` | S→C | 实时中间转写文本（仅展示，不入库） |
| `asr_final` | S→C | 本轮最终转写文本 + `duration_ms`（用于确认与落库） |
| `question` | S→C | 新题：`seq/question/question_type/focus/is_followup/question_text` |
| `assistant_delta` | S→C | 面试官文本增量（用于字幕；若为题目则与题目文本一致） |
| `audio_chunk` | S→C | 二进制 TTS 音频帧；语音结束发送 `audio_end` |
| `audio_end` | S→C | 本轮播报结束，前端切回倾听态 |
| `feedback` | S→C | 单题即时反馈（可异步到达，不阻塞下一题） |
| `turn_saved` | S→C | 已回答轮次摘要（seq、skipped、duration_s、feedback 是否就绪） |
| `evaluation_ready` | S→C | 评估完成，前端展示结果入口并跳转/内嵌结果卡片 |
| `error` | S→C | `code / message / recoverable / fallback_available` |
| `pong` | S→C | 心跳响应 |

### 4.4 音频与传输约定

- 采集：`AudioWorklet`（已实现）输出 PCM，前端下采样为 16k 单声道；开启 `echoCancellation/noiseSuppression`；
- 播放：前端维护 Web Audio 播放队列，收到 `audio_chunk` 入队连续播放；收到 `interrupt` 或本地 VAD 打断时立即清空队列并停止；
- 采样率/编码：以 Provider 要求为准，由 `capabilities` 协商；若 Provider 要求 Opus/24k 再由适配层转换；
- 帧大小：20–40ms；控制帧与音频帧分离，便于后续切换传输方式（如端到端引擎需要 WebRTC 时新增连接器而不改业务层）。

## 5. 会话状态机与打断策略

### 5.1 单轮状态

`listening → endpointing(ASR final) → thinking(LLM) → speaking(TTS) → listening`

- **端点判定**：本地语音能量 VAD + 服务端 ASR 静音时长（建议 0.8–1.2 秒可配置）+ 用户手动“说完了”；避免环境噪声导致过早截断；
- **题量与追问上限**：完全由服务端控制，沿用 `MAX_QUESTIONS=6`、`MAX_FOLLOWUPS=2`、`question_seq` 防串题；
- **跳过不会**：通话中可点击“不会/跳过”，后端写入 `skipped=1` 并给出确定性提示；
- **单题反馈**：本轮回答落库后先触发下一题生成与播报，反馈生成不进入主路径；反馈完成后通过 `feedback` 事件补推送（失败静默降级，不影响对话）；
- **结束评估**：满 6 题或点击挂断 → 确认 → 复用现有 `finish_session`，生成本场评估、逐题参考答法与报告。

### 5.2 打断（barge-in）规则

- 面试官播报期间检测到用户开口或点击打断：
  1. 前端立即停止播放并清空音频队列；
  2. 服务端中断当前 TTS 流（可中断的 Provider 取消请求；不可中断的停止下发剩余帧）；
  3. 当前题目文本已经完整展示，仍视为“已提问”，不重新出题；
  4. 若用户打断时下一题尚未生成，则取消本次未完成生成并按当前题号重新生成；
  5. 若用户打断的是单题反馈播报（如实现），直接停止，不改变题目状态。
- 半双工兜底：若浏览器回声消除不稳定，可在设置中切换“按住说话/播报时静音采集”，默认优先全双工。

### 5.3 与现有确定性规则的对齐

- 题目、追问、评估仍由 LLM 生成并经 Pydantic 校验；
- 每道题的最终转写文本写入 `interview_turns.answer_text`，`duration_s` 写入作答用时，`skipped/feedback_json` 沿用；
- 评估仍由 `finish_session` 统一完成，四维引用校验、薄弱技能归一、Word 导出、成长计划联动零改动复用。

## 6. 与现有模块的集成及改造清单

### 6.1 后端

| 文件 | 变更 |
|---|---|
| `server/app/services/voice_provider.py`（新增） | 定义 `StreamingASR / StreamingTTS / RealtimeE2EProvider` 抽象与事件模型；实现 `DashScope` 流式适配与可选豆包适配；未配置密钥时返回不可用 |
| `server/app/services/interview_realtime.py`（新增） | 实时会话编排器：状态机、打断、端点判定、转写落库、与 `interview.py` 现有出题/反馈/评估衔接；负责反馈异步推送 |
| `server/app/services/interview.py`（小改） | 暴露可复用内部函数（如保存回答、生成下一题、生成单题反馈）；读取上下文/题目/评估逻辑不复制；数据库轻迁移补列 |
| `server/app/services/speech.py`（扩展） | 保留现有 Paraformer 本地文件识别；新增流式识别/流式 TTS 适配入口（或由 `voice_provider.py` 承载） |
| `server/app/api/interview.py`（扩展） | 新增临时凭证接口、WebSocket 端点（或独立 `api/interview_ws.py`）；导出文档不涉及 |
| `server/app/models/interview.py`（扩展） | 新增实时协议事件模型（Pydantic），保证协议可测试 |
| 数据库迁移（`ensure_interview_tables`） | `interview_sessions` 增 `voice_engine TEXT DEFAULT 'classic'`；`interview_turns` 增 `answer_source TEXT DEFAULT 'text'`、`meta_json TEXT DEFAULT ''`（存延迟/引擎等审计信息，不存音频） |
| `web/vite.config.js`、`deploy/nginx*` | 开发与生产代理开启 WebSocket upgrade；超时配置 |

### 6.2 前端

| 文件 | 变更 |
|---|---|
| `web/src/composables/useRealtimeCall.js`（新增） | WebSocket 连接/重连、AudioWorklet 采集推流、本地 VAD、播放队列、打断、事件分发、状态机同步 |
| `web/src/views/Interview.vue` 或新 `CallRoom.vue`（新增/改造） | 通话式全屏界面：面试官头像/声波/连接状态、通话计时、实时字幕（用户与面试官）、静音/打断/挂断、录音状态与“改用文字”降级入口；消息流与现有轮次重放 |
| `web/src/api/index.js`（扩展） | 获取临时凭证接口；WebSocket URL 构造 |
| 现有 `useSpeech.js` | 保留 TTS 兜底、AudioWorklet 采集与转写取消/重试逻辑；实时模式复用采集与播放基础能力 |

### 6.3 保持不变

- 四维 rubric、证据引用校验、综合分算法；
- 薄弱技能词表归一、待归类标记；
- 结果页、历史趋势、评分标准展示、Word 报告导出；
- 成长计划播种与确认式生成；
- 音频不落库、临时文件用后即删。

## 7. Provider 适配层接口设计

建议以 Python 抽象基类 + Pydantic 事件模型实现，便于单元测试与 Mock：

```python
class StreamingASR(Protocol):
    async def open(self, session_config: dict) -> None: ...
    async def push_audio(self, pcm16: bytes) -> None: ...
    async def finish_turn(self) -> None: ...
    def events(self) -> AsyncIterator[AsrEvent]: ...  # partial / final / error

class StreamingTTS(Protocol):
    async def synthesize(self, text: str, voice: str = "") -> AsyncIterator[bytes]: ...  # 音频帧
    async def cancel(self) -> None: ...

class RealtimeE2EProvider(Protocol):
    async def connect(self, session_config: dict) -> None: ...
    async def push_audio(self, pcm16: bytes) -> None: ...
    async def interrupt(self) -> None: ...
    def events(self) -> AsyncIterator[E2EEvent]: ...  # transcript/user speech/final/audio/chunk
```

**能力协商**：`capabilities = {partial_asr, streaming_tts, barge_in, e2e, requires_text_event}`。业务层根据能力位决定是否启用实时字幕、是否允许打断、以及是否允许该引擎参与评估（必须能提供最终用户转写文本）。

**豆包/火山引擎接入检查清单（M0 确认）**：

- 鉴权方式与临时凭证机制（前端绝不持有长期密钥）；
- 是否支持系统提示词与角色约束（面试官人设、题目控制）；
- 是否返回逐轮用户转写文本与最终结果事件（评估必需）；
- 打断语义（服务端/客户端事件）、并发限制、音频编码/采样率要求；
- 计费方式、免费额度、SLA 与限流；是否需要额外开通实时音视频 RTC 产品；
- 数据合规与地域（音频是否被第三方留存、是否可用于训练）。

## 8. 降级与异常处理

| 异常场景 | 处理策略 |
|---|---|
| WebSocket 连接失败/断线 | 自动重连 1–2 次（带退避）；重连后按服务端已落库轮次恢复当前题；失败则提示“改用文字/录音作答” |
| ASR 流异常/长时间无结果 | 当前音频缓存重试；持续失败回退现有上传转写接口（`/transcribe`）或文字输入 |
| LLM 超时/失败 | 沿用现有模型降级链（deepseek-flash → qwen-plus，记录实际 provider/model/fallback）；回答已保存，前端提供“重试生成下一题” |
| TTS 流失败 | 保留题目文字与字幕；回退浏览器 `speechSynthesis`（已有）；仍失败则纯文字对话继续 |
| 浏览器不支持/无麦克风 | 准备页可选“文字/录音面试”，或在通话页一键切换现有模式 |
| 回声/环境嘈杂 | 提供“按住说话/播报时静音采集”开关；VAD 阈值可调；不因误触发频繁结束作答 |
| 挂断/离开页面 | 复用现有离开确认；已答轮次已落库，可从历史继续 |
| 第三方额度耗尽/未配置密钥 | 引擎下拉不可选并提示；自动回退默认可用引擎 |

## 9. 安全、隐私与合规边界

> 完整的密钥与账号配置治理见**第二部分（第 14–22 章）**；本节只列实时语音方案必须遵守的边界。

- **密钥**：第三方 Key 仅在后端环境变量或密钥管理服务中；前端不持有任何长期密钥，只拿短期 ticket（见 4.1）；
- **鉴权**：ticket 绑定 `session_id + student_id + exp`，WebSocket 每次连接校验会话归属；
- **隐私**：实时音频帧只在内存中流转，不写文件、不入库、不写日志；仅保存最终转写文本、用时与评估；界面明确“不保存录音”；
- **第三方披露**：语音识别/合成使用外部服务时，在界面说明“语音将发送至第三方语音服务商进行实时识别/合成”；不将学生画像等非必要个人信息发给语音供应商（只发音频）；
- **提示词注入**：用户语音转写仅作为回答内容进入现有出题/评估提示词，不授予工具权限；不执行转写文本中的指令；
- **防滥用**：限制单场时长/音频码率/帧率，异常连接主动断开；日志不记录原始音频；
- **数字人/视频**：本期不做；如后续引入，需另行授权与隐私评估。

## 10. 性能目标（待 PoC 验证，非已达成结果）

| 指标 | 目标值（建议） | 验证方式 |
|---|---|---|
| 用户停顿→最终转写（ASR final） | ≤ 500ms | 计时埋点 p50/p95 |
| 最终转写→面试官首段音频 | ≤ 1.5s（级联） | 服务端+前端时间戳 |
| 端到端语音往返（停止说话→听到回复） | ≤ 2.0s p50，≤ 3.0s p95 | PoC 实测 |
| 打断→音频停止 | ≤ 300ms | 浏览器实测 |
| ASR 技术术语准确率 | 主要技术名词（Java/MySQL/Spring Boot 等）可人工核对；错误可在提交前修正 | 10 段真实语音样本 |
| 评估证据引用有效率 | 100%（引用未命中按 0 分并告警，沿用现有逻辑） | 回归测试 |
| 并发会话 | 满足课程演示与小班使用（具体并发以供应商限额为准） | 压测 PoC |

> 实测修正（2026-12-19）：本机真实链路下「说完→识别完成」约 0.23–0.31s 可达；前端停顿判定 1.5s、LLM 出题为非流式，启用 TTS 预热后「端到端语音往返」现实值约 2.5–3.5s p50，仍高于草案建议的 ≤2.0s；若需进一步压缩，应优先引入 LLM 流式出题并把停顿判定降到 0.6–0.8s（需配合抗噪策略），而不是继续调 TTS。

## 11. 测试与验收方案

### 11.1 自动化测试（pytest）

- 临时凭证：签发、过期、会话归属、跨学生拒绝、重放限制；
- WebSocket 协议：使用 Mock Provider 模拟 ASR partial/final、LLM、TTS 音频帧、打断、断线重连；
- 状态机：轮次上限、追问上限、跳过、`question_seq` 防串题、挂断评估幂等；
- 数据落库：最终转写文本、`answer_source`、用时、反馈与元数据；确认无音频文件写入；
- 降级：Provider 不可用/超时/异常时回退路径与错误事件；
- 现有 202 项测试全部保持通过。

### 11.2 前端与浏览器验证

- `npm run build` 通过；
- 使用 Chromium + 假麦克风注入真实中文 WAV（沿用现有验证方法）跑通：
  1. 建立通话 → 实时识别字幕增量 → 最终转写落库；
  2. 面试官流式播报/音频播放 → 可打断；
  3. 提交/跳过 → 下一题 → 单题反馈异步出现；
  4. 挂断 → 评估结果、Word 导出、成长计划联动正常；
  5. 断线重连恢复当前题；降级到文字/录音模式；
- 真实麦克风与真实外部 Provider 的延迟/音质需人工在目标教室网络下验证。

## 12. 分阶段实施计划

| 阶段 | 内容 | 退出条件 |
|---|---|---|
| M0 选型与 PoC | 确认供应商（默认级联；可选豆包）、申请凭证与额度；验证流式 ASR/TTS/LLM 延迟、打断、转写文本可得性；冻结协议字段 | PoC 达到延迟目标且可拿到逐轮转写文本；供应商限制明确 |
| M1 后端骨架 | 临时凭证、WebSocket 端点、Provider 抽象 + Mock/真实适配、编排器与现有 `interview.py` 衔接、轻迁移列 | pytest 覆盖协议/鉴权/落库/降级；Mock 全链路可跑 |
| M2 前端通话页 | `useRealtimeCall`、AudioWorklet 采集与 VAD、播放队列、字幕、打断/静音/挂断、降级按钮 | 浏览器 E2E 用假麦克风跑通完整通话与打断 |
| M3 业务闭环 | 单题反馈异步推送、跳过、挂断评估、历史恢复、Word 导出不回归、成长计划联动 | 满 6 题/提前结束/重连恢复均验证 |
| M4 加固与验收 | 性能指标实测、异常降级压测、隐私检查、文档与部署配置更新、竞品对比截图 | 第 10、11 节指标验收通过 |

> 说明：以上阶段仅描述依赖顺序与退出条件，不绑定具体工期。
>
> 实施状态（2026-12-19）：M0 已由 `scripts/realtime_voice_poc.py` 验证并产出上表实测数据；M1 后端（票据、WebSocket 端点、Provider 抽象、编排器、轻迁移）、M2 前端通话页（`useRealtimeCall.js` + `InterviewCallRoom.vue`）、M3 业务闭环（异步反馈、跳过、挂断评估、重连恢复、Word 导出/成长计划回归）已完成并通过 pytest 217 项、`npm run build`、真实链路脚本 `scripts/realtime_voice_e2e.py` 与浏览器端到端走查；M4 中的并发压测与真实麦克风人工验收尚未执行。

## 13. 风险与开放决策（需确认）

| 事项 | 说明 | 建议 |
|---|---|---|
| 首选供应商 | 豆包实时语音（自然度佳，但需账号/额度/合规确认，且需验证文本转写事件）vs DashScope 流式 ASR/TTS（现有密钥可复用、可控性强） | 默认级联流式；豆包作为可选引擎，M0 PoC 通过后启用 |
| 是否要求默认入口为通话式 | 通话式作为默认面试方式，还是准备页可切换“通话式 / 文字录音” | 建议两种并存，默认通话式，失败自动降级 |
| 交互形态 | 全双工（自动 VAD + 可打断） vs 按住说话（更稳、抗噪） | 默认全双工，保留按住说话开关 |
| 预算与额度 | 实时语音通常按分钟计费，需明确单场/月额度上限 | 配置单会话时长上限与额度告警；课程演示优先 |
| 单题反馈时机 | 反馈语音播报 vs 仅文字卡片 | 建议仅文字卡片异步展示，避免打断对话节奏 |
| 视频/数字人 | 是否后续做“面对面”视频画面 | 本期不做，仅保留通话页头像/声波；后续单独立项 |

## 第二部分 密钥与账号配置安全管理方案

## 14. 现状核查（已核对，不打印密钥值）

本次核查基于工作区文件、Git 索引/历史与环境变量**仅检查是否存在与名称**，未读取、未输出任何密钥明文。

| 核查项 | 现状 | 结论 |
|---|---|---|
| 项目根 `.env` | **当前不存在**；模型密钥通过 Windows **当前用户级环境变量**注入（`DEEPSEEK_API_KEY`、`DASHSCOPE_API_KEY`、`ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_BASE_URL`、`ANTHROPIC_MODEL` 均存在且非空） | 密钥未落项目目录，但同 Windows 用户下任意进程可读取，需注意共享电脑场景 |
| 代码读取方式 | `server/app/core/llm.py` 的 `load_dotenv()` 使用 `os.environ.setdefault`，不覆盖系统环境变量；`speech.py`、`rag/embedder.py` 等均从环境变量读取 | 方式正确，无硬编码 |
| `.gitignore` | 已忽略 `.env`、`*.env`、`data/raw/`、`data/processed/`、`data/*.db`、`web/node_modules/`、`web/dist/` 等；`git check-ignore` 确认 `.env` 被忽略 | 基本防泄露到位 |
| Git 追踪与历史 | `git ls-files` 无 `.env`/密钥/证书文件；`git log --all -- .env` 为空；工作区源码、文档、`outputs/data/docs` 未发现原始 `sk-` 格式密钥；测试使用 `test-key` 占位值 | 当前仓库无泄露迹象（扫描范围限于工作区） |
| Git 远程与账号 | 未配置任何 `git remote`；提交身份由本地单独配置（本文档不记录个人账号信息）；凭据由系统 `credential.helper` 管理；公开推送前使用无个人邮箱的提交身份 | 尚无推送泄露面；首次公开推送前需复核历史与 `.gitignore` |
| 前端 | `web/src` 无模型密钥，所有模型调用走后端 `/api`；Vite 仅代理本地接口 | 无前端密钥暴露 |
| 服务监听面 | 实测后端 `127.0.0.1:8000`、前端 `127.0.0.1:5173`，仅本机回环可访问 | 当前局域网/外网访问不到，大幅降低暴露风险 |
| 应用层账号认证 | **无登录/无账号体系**，`student_id` 由前端传入；现有服务级归属校验只保证记录关系一致，不构成身份认证 | 仅适合本机演示；对外部署前必须补访问控制 |
| 跨源与滥用防护 | `server/app/main.py` CORS 为 `allow_origins=["*"]`、方法/头全放开；无接口限流、无 LLM 消费配额；`deploy/` 目录尚未建立 | 部署前必须收紧并加限流/额度 |
| 密钥共用情况 | 同一个 `DASHSCOPE_API_KEY` 同时用于 LLM 降级、Embedding、Paraformer ASR（以及未来流式 TTS）；`DEEPSEEK_API_KEY` 用于主 LLM；`ANTHROPIC_*` 为兼容代理备选 | 单 Key 爆炸半径较大，建议按服务拆分并设额度 |
| 敏感数据（非密钥） | `data/app.db`（学生画像/面试/报告）、`data/processed/resumes/`、原始简历、`docs/deliverables/evidence/` 下的报告文档等；已被 `.gitignore` 排除或处于未跟踪状态 | 含个人信息，交付/提交前需清理或确认授权 |

## 15. 安全资产清单

| 资产 | 用途 | 当前存放 | 泄露影响 | 管理要求 |
|---|---|---|---|---|
| `DEEPSEEK_API_KEY` | 主 LLM（deepseek-flash） | Windows 用户环境变量 | 费用盗刷、提示词/业务内容被调用 | 后端专用；控制台设额度告警；定期轮换 |
| `DASHSCOPE_API_KEY` | LLM 备用（qwen-plus）、Embedding、Paraformer ASR、未来 TTS | Windows 用户环境变量 | 同上，且影响 ASR/Embedding 全链路 | 建议在控制台按业务拆分为多个子 Key（若支持），分别限权限额 |
| `ANTHROPIC_AUTH_TOKEN`、`ANTHROPIC_BASE_URL`、`ANTHROPIC_MODEL` | Anthropic 兼容代理备选链路 | Windows 用户环境变量 | 代理额度盗用 | 不使用时移除；不写入仓库/前端 |
| `DASHSCOPE_ASR_VOCABULARY_ID` | ASR 热词表 ID（配置项，非密钥） | 环境变量（当前未设置） | 低 | 仅键名可写入 `.env.example` |
| 实时语音外部凭据（规划） | 豆包/火山引擎或 DashScope 流式 TTS 的 AppID/SecretKey/AccessKey；后端 `APP_SECRET`（ticket 签名） | **仅后端**环境变量/密钥管理服务；前端仅短期 ticket | 实时语音服务费用盗用 | 遵循第一部分 4.1/7 与本文 18.5；独立子账号、最小权限、消费上限 |
| Git/GitHub 凭据 | SSH 私钥或 PAT | 本机凭据管理器/`~/.ssh`（当前未生成） | 仓库被推送/篡改 | 不写入 URL、不写入 `.git/config`；开启 2FA |
| 云服务器/部署账号（规划） | SSH 登录、服务运行账号 | 尚未配置 | 服务器被接管 | 密钥登录、禁密码、非 root、最小权限 |
| 敏感业务数据 | 学生画像、简历、问答、报告、`llm_cache` | 本地 `data/`、`outputs/` | 个人隐私泄露 | 目录权限控制、不入库、交付前清理、备份加密 |

## 16. 威胁模型与主要风险

| 编号 | 风险场景 | 当前控制 | 残余风险 | 优先级 |
|---|---|---|---|---|
| R1 | 密钥被提交到 Git、复制进文档/截图/聊天记录 | `.gitignore`、无 `.env`、已扫描无 `sk-`、测试用占位值 | 没有提交前自动扫描；人工操作可能复制密钥到脚本/文档 | P0（提交前） |
| R2 | 前端或浏览器暴露长期密钥（含未来实时语音） | 当前全部模型调用走服务端 | 未来接入豆包/实时语音时若图省事下发长期 Key 会直接泄露 | P0（实时语音实施时） |
| R3 | 服务被改为 `0.0.0.0` 或部署公网后被任意调用、刷 LLM 费用、枚举/删除学生数据 | 当前仅监听 `127.0.0.1` | CORS `*`、无登录、无限流/配额；一旦对外风险立即放大 | P0（部署前） |
| R4 | 同一 Windows 用户下的其他程序/共享电脑读取环境变量 | 仅当前用户变量（非 Machine 级） | 同用户进程可读；本机其他应用可能采集环境 | P1 |
| R5 | 单一 `DASHSCOPE_API_KEY` 多服务共用，泄露或额度耗尽影响全链路 | 有一定降级链 | 无法单独吊销某类服务、影响面大 | P0（配置层面） |
| R6 | 异常信息/日志泄露密钥或内部信息 | 当前日志仅打印异常摘要，未见 Authorization/Key 输出 | 上游异常字符串可能透传到接口；缺少统一脱敏规则 | P1 |
| R7 | 外部实时语音供应商侧留存音频/不合规使用 | 方案约定不落盘、只传音频 | 需在 M0 审核供应商数据协议、地域与留存开关 | P1（接入前） |
| R8 | 敏感数据随交付物/证据文档提交或外发 | 数据目录已忽略、证据文件未跟踪 | 文档中可能含真实学生姓名/画像；交付前需清理 | P1 |
| R9 | 依赖供应链或构建产物泄露 | 依赖版本较新、无密钥 | `web/dist` 与日志未做发布前扫描；依赖审计不足 | P2 |
| R10 | 账号（GitHub/云平台/供应商控制台）被接管 | 未配置远程/云服务器 | 缺少 2FA/最小权限子账号/操作审计 | P1（配置账号时） |

## 17. 安全设计原则

1. **密钥永不进入前端、仓库、日志、数据库**：只存在于后端进程环境或密钥管理服务；浏览器只接受短期、受限、可过期的 ticket；
2. **最小权限与拆分**：按服务（聊天/ASR/Embedding/TTS/实时语音）拆分 Key 与供应商子账号，只开必需权限，独立额度与告警；
3. **默认最小暴露**：服务默认绑定 `127.0.0.1`；对外部署必须显式开启鉴权、CORS 白名单、HTTPS/WSS、限流；
4. **可轮换、可吊销、可审计**：任何密钥都有归属人、轮换记录与吊销路径；调用元数据记录 provider/model/fallback，不记录密钥；
5. **环境隔离**：本地开发、课程演示、未来生产使用不同密钥与额度；演示结束后可立即吊销；
6. **隐私最小化**：音频不落盘、视频不上传；只向语音服务商发送音频，不发送画像/简历等非必要信息；
7. **失效安全**：未配置密钥时明确禁用相关能力并给出可读提示（当前已如此），不静默降级到未知来源。

## 18. 分场景管理方案

### 18.1 本地开发（当前阶段）

- **存放**：继续使用当前用户级环境变量；若改用项目根 `.env`，必须设置 NTFS ACL（仅当前用户读写），且依赖 `.gitignore` 已忽略 `.env`/`*.env`；
- **禁止**：把 Key 写进代码、命令行参数、`README`、截图、聊天记录、测试用例；测试固定使用 `test-key` 占位；
- **终端卫生**：不要用 `setx`/命令直接粘贴密钥；检查 PowerShell/终端历史是否曾包含密钥，必要时清理；
- **额度**：在 DeepSeek / DashScope 控制台设置消费上限/告警；课程设计只保留必要额度；
- **拆分**：DASHSCOPE 控制在支持多 Key 时按 LLM/ASR/Embedding/TTS 拆分；不用的 `ANTHROPIC_*` 变量从环境中移除；
- **模板**：新增 `.env.example`，仅列变量名与说明（不含值），并确认其未被 `.gitignore` 误忽略。

### 18.2 Git 与 GitHub 提交

- 保持 `.gitignore` 对 `.env`、`*.env`、`data/`、数据库、模型与构建产物的忽略；
- 提交前检查：`git status --short`、`git diff --cached`，确认没有 `.env`、密钥、带个人信息的证据文档；
- 增加提交前密钥扫描（可使用轻量脚本扫描 `sk-`、`Bearer `、`API_KEY=`、`SECRET=` 等模式；若引入 `gitleaks`/`detect-secrets` 第三方工具，先说明用途并获确认）；
- 首次关联远端前再次确认：`git ls-files`、`git log --all -p -- .env`、`git log -S 'sk-' --all --oneline`；
- 远端账号：使用 SSH 密钥（建议设口令）或 PAT 存入 Git Credential Manager，**禁止**把 Token 写进 remote URL 或 `.git/config`；开启 GitHub 2FA；仓库保持私有；
- 不把 `.env` 或密钥写入 CI 日志/PR 描述；提交材料（`docs/deliverables/`）中的个人信息提交前脱敏或移出仓库。

### 18.3 后端运行时

- 统一从环境变量读取，不在代码/数据库/提示词缓存中存储密钥；缺失密钥时返回明确错误（现有行为保持一致）；
- **日志脱敏**：全局日志过滤器屏蔽 `sk-`、`Bearer`、`api_key`、`Authorization`、`token` 等模式；禁止打印请求头/环境变量；
- **错误返回脱敏**：返回前端的错误只给业务可读消息，上游异常原文仅写服务端脱敏日志（涉及 `server/app/core/llm.py`、`services/interview.py` 等把 `str(exc)` 拼进 detail 的位置）；
- 模型调用元数据仅记录 `provider/model/fallback/latency/tokens`，不记录 Key；
- 增加基础防护：请求体大小限制、接口超时、单 IP/会话频率限制（部署前必须开启）。

### 18.4 前端与构建

- 前端不引入、不拼接任何模型密钥；所有 AI 能力经后端代理；
- Vite 以 `VITE_` 开头的变量会被打进前端包，**禁止**用 `VITE_` 存放 Secret；`.env.local` 也不可存放后端密钥；
- 实时语音通话仅通过后端签发短期 ticket（见第一部分 4.1），不在前端保存供应商 AK/SK；
- 发布构建时检查 `dist` 不含密钥；按需关闭 source map 或限制其访问。

### 18.5 实时语音外部服务（与第一部分配套）

- **凭据归属**：豆包/火山引擎或 DashScope 流式 TTS 的 AppID/SecretKey/AccessKey 只保存在后端环境或密钥管理服务；建议为课程设计创建独立的供应商子账号/子项目，限制权限与消费上限；
- **前端授权**：前端仅从后端 `POST /api/interview/sessions/{id}/realtime-ticket` 获取短期 ticket（建议 ≤ 60 秒，绑定 `session_id + student_id + exp`，HMAC 使用独立 `APP_SECRET` 签名）；WebSocket 每次连接校验签名、有效期与会话归属；
- **最小传递**：只向语音供应商发送实时音频与必要的会话标识，不发送学生画像、简历、报告或数据库信息；
- **供应商合规**：M0 阶段确认是否留存音频、是否用于训练、数据存储地域与数据处理协议；能在控制台关闭留存的必须关闭，并在界面披露“语音将由第三方实时处理”；
- **可切换与吊销**：通过 Provider 抽象解耦供应商；Key 泄露或额度异常时可只下线对应 Provider 并回退级联/浏览器 TTS/文字模式；
- **防滥用**：单场时长上限、音频码率/帧率上限、并发会话上限、异常连接断开、后台用量监控。

### 18.6 部署与云服务器（未来配置时）

- 当前尚未配置云服务器：后续按部署指南补充 SSH 方式、部署目录、服务启动方式与操作限制；
- 服务器：SSH 密钥登录并禁用密码、非 root 部署用户、最小 sudo 权限、防火墙仅开放必要端口、HTTPS/WSS 终止；
- 密钥注入：systemd `EnvironmentFile`（权限 600）或云 Secrets Manager/KMS；**禁止**把 `.env` 打进 Docker 镜像或前端构建包；`.dockerignore` 排除 `.env`、`data/`、`models/`、`outputs/`；
- 网络：后端保持 `127.0.0.1` 仅由反向代理访问；Nginx 配置请求体大小、限流、超时与 WebSocket upgrade；
- 收紧 CORS：把 `allow_origins=["*"]` 改为明确的白名单域名，限制方法与请求头；
- 账号认证：对外部署前上线登录或访问网关校验，补全身份与权限，学生数据按登录用户隔离；
- 监控：审计日志脱敏集中存储、异常调用与费用告警、定期备份并保护备份文件权限。

### 18.7 应用账号与访问控制（当前缺口）

- **现状说明**：项目当前是本地单机演示形态，没有应用账号/登录；`student_id` 是业务标识而非认证凭据。现有各服务（面试、报告、计划等）的归属校验能防止接口误串数据，但无法阻止知道 `student_id` 的访问者。
- **对外前的最小方案**：
  1. 轻量访问口令/演示 Token（环境变量配置，登录后签发会话 Cookie 或 Bearer Token）；
  2. 或接入简单账号体系（学生/演示管理员两类角色），学生只能访问自己的数据；
  3. Cookie 设置 `HttpOnly / Secure / SameSite`，涉及写操作加 CSRF 防护；
  4. 高成本接口（报告生成、计划生成、面试评估、实时通话 token）单独限流；
  5. 账号密码/Token 在数据库中仅存哈希，不存明文。
- **第三方平台账号**：GitHub、供应商控制台、未来云服务器账号均开启 MFA，使用独立强密码与最小权限，不共用个人主账号。

## 19. 密钥生命周期与泄露应急

### 19.1 生命周期

| 阶段 | 要求 |
|---|---|
| 生成 | 在供应商控制台生成；按服务拆分；最小权限；记录归属人/用途/创建时间 |
| 存储 | 仅后端环境变量（当前用户级）或密钥管理服务；文件方式需 NTFS ACL 600；不写入数据库与代码 |
| 分发 | 通过安全渠道配置到本机/服务器；不在聊天、邮件、文档中传明文 |
| 使用 | 仅后端调用；前端用短期 ticket；监控用量与异常 |
| 轮换 | 定期轮换；人员变动/演示结束/疑似泄露时立即轮换；支持新旧 Key 短暂并存平滑切换 |
| 吊销 | 控制台立即禁用/删除；清理本机环境变量与相关文件；检查账单与调用日志 |
| 归档 | 清除旧凭据与终端历史；记录轮换/吊销日志 |

### 19.2 泄露应急流程（检查清单）

1. **立即吊销/轮换**：在 DeepSeek/DashScope/火山引擎等控制台禁用疑似泄露 Key，生成新 Key 并通过安全方式更新环境变量；
2. **评估影响**：检查供应商用量/账单、异常调用时间与来源；检查服务端日志（脱敏后）有无异常会话；
3. **定位泄露源**：扫描工作区、Git 历史、提交缓存、截图/文档/终端历史/CI 日志，确认是否已推送到远程；
4. **清理**：删除本地泄露文件/历史记录；若已进入 Git 历史，需与用户确认后按流程改写历史并强推、通知协作者并再次轮换；
5. **复盘记录**：记录事件时间线、根因、修复措施与后续防复发改动（如补充扫描规则）。

## 20. 安全加固改造清单（与现有代码对应）

| 优先级 | 改造项 | 现状 | 目标 | 涉及位置 |
|---|---|---|---|---|
| P0（实时语音实施时） | 实时语音短期 ticket + `APP_SECRET` | 规划中 | 后端签发 ≤60s ticket；前端不拿长期 Key；WebSocket 校验归属 | `server/app/api/interview.py`、新增实时编排模块 |
| P0（部署前） | CORS 白名单 | `allow_origins=["*"]`、方法与头全开 | 由环境变量配置明确域名，默认仅本地 | `server/app/main.py` |
| P0（部署前） | 访问认证 | 无登录，`student_id` 可任意指定 | 增加访问口令/Token 或登录，写操作与高成本接口校验身份 | 后端中间件/依赖、前端登录态 |
| P0（部署前） | 限流与消费额度 | 无限流/无配额 | 接口限流、请求大小限制、单场面试/日调用上限，供应商控制台额度告警 | 后端中间件、配置文档 |
| P0（配置层面） | 密钥拆分与轮换 | 单 `DASHSCOPE_API_KEY` 多服务共用 | 按 LLM/ASR/Embedding/TTS 拆分（如供应商支持），定期轮换 | 环境变量与控制台配置 |
| P1 | 错误与日志脱敏 | 异常字符串可能直接进入接口错误 | 统一错误处理脱敏、日志过滤 `sk-`/`Bearer`/`api_key` | `server/app/core/llm.py`、各 API/服务的异常返回 |
| P1 | `.env.example` 模板 | 无 | 只列键名与说明，不含值；确认可被 Git 跟踪 | 项目根目录 |
| P1 | 提交前密钥扫描 | 无 | 轻量脚本或 gitleaks（引入前需确认）；固定检查命令 | `scripts/` 或本地工具 |
| P1 | 部署安全基线 | 无 `deploy/` 与云服务器 | 非 root、SSH 密钥、防火墙、HTTPS/WSS、Secrets 注入、`.dockerignore` | `deploy/`、文档 |
| P1 | 敏感数据与交付物清理 | 证据文档/本地数据含个人信息 | 交付前清理测试数据与个人信息；目录权限控制 | `data/`、`docs/deliverables/evidence/` |
| P2 | 依赖与构建产物检查 | 未审计 | 锁文件、依赖审查、`dist` 扫描 | `web/`、根目录脚本 |
| P2 | 清理本机路径泄漏 | `main.py` 文档字符串含本机绝对路径 | 改为相对路径说明 | `server/app/main.py` |

## 21. 上线/提交前检查清单

### 21.1 每次 Git 提交前

- [ ] `git status --short` 与 `git diff --cached` 无 `.env`、密钥、个人隐私文件；
- [ ] 本地扫描无 `sk-`、`Bearer `、`API_KEY=` 等原始凭据；
- [ ] 未在代码/注释/文档/测试中写入真实密钥（测试只用占位值）；
- [ ] 新增环境变量已同步 `.env.example`（只写键名）与相关文档；
- [ ] 提交信息不含敏感信息。

### 21.2 对外部署前

- [ ] 服务绑定 `127.0.0.1` 或位于反向代理后，防火墙/安全组仅开放必要端口；
- [ ] CORS 已改为明确白名单，不再使用 `*`；
- [ ] 已启用访问认证/登录，学生数据按身份隔离；
- [ ] 接口限流、请求大小限制、模型消费上限与告警已配置；
- [ ] 密钥由 systemd `EnvironmentFile(600)` 或密钥管理服务注入，不在镜像/前端包/CI 日志中；
- [ ] HTTPS/WSS 已启用，日志与错误返回已脱敏；
- [ ] 数据目录与备份权限受控，无私密测试数据残留；
- [ ] 轮换与泄露应急流程明确，负责人知晓。

### 21.3 实时语音上线前额外检查

- [ ] 前端无任何第三方长期 Key，只持后端签发的短期 ticket；
- [ ] ticket 绑定会话/学生/过期时间，并校验会话归属；
- [ ] 音频不落盘、不入库、不写日志；界面明确“不保存录音”与第三方语音处理说明；
- [ ] 供应商侧留存/训练选项与数据协议已确认；
- [ ] 单个 Provider 不可用时能降级到现有录音转写/文字模式；
- [ ] 单场时长、并发与供应商额度告警已配置。

## 22. 开放决策（需确认）

| 事项 | 选项 | 建议 |
|---|---|---|
| 本地密钥存放 | 继续用 Windows 用户环境变量 / 项目根 ACL `.env` / 系统凭据管理器 | 课程设计期沿用用户环境变量；换机或共享电脑时改 ACL `.env` 或凭据管理器 |
| 是否引入密钥扫描依赖 | 自写轻量扫描脚本 / gitleaks / detect-secrets | 先用无依赖脚本；如引入第三方工具按约定先确认 |
| 密钥是否拆分 | 保持单 `DASHSCOPE_API_KEY` / 拆分为多服务子 Key | 优先拆分，便于限额与单独吊销 |
| 对外部署形态 | 仅本机演示 / 内网隧道 / 云服务器 + 域名 | 先明确场景；若上公网必须完成第 21.2 全部项 |
| 访问认证方式 | 演示口令 Token / 简单账号登录 / 不做（仅本机） | 仅本机可暂不做；公网必须至少 Token 或登录 |
| 实时语音凭据归属 | 使用项目/教师账号 / 个人账号 / 供应商试用额度 | 使用独立子账号并设消费上限；密钥仅后端保存 |

## 附录 A 参考与关联文档

- 项目目录与启动说明：`README.md`
- 现有模拟面试实现：`server/app/services/interview.py`、`server/app/api/interview.py`、`web/src/views/Interview.vue`、`web/src/composables/useSpeech.js`
- 语音适配现状：`server/app/services/speech.py`（Paraformer 本地文件识别）
- 模型与密钥读取：`server/app/core/llm.py`、`server/app/rag/embedder.py`
- 应用入口与 CORS：`server/app/main.py`
- 模型策略：DeepSeek 为主、DashScope 备用，调用需记录实际 provider/model/fallback
- 模拟面试升级计划与实测结论：见本项目近期分析记录
