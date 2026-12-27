# 基于 AI 的大学生职业规划智能体

面向计算机类大学生的职业规划与求职准备 Web 应用：基于 9112 条真实 JD 数据（企业采样 9041 条 + 公开官方招聘页人工整理 71 条）生成岗位画像与关联图谱，通过四维加权人岗匹配输出差距与逐项证据链，生成可编辑导出的生涯报告，并延伸到成长计划、简历优化与语音模拟面试，最终收敛为 **工作台 Agent 一句话驱动主链路**。

- 文档索引：需求转写 [docs/course-requirements.md](docs/course-requirements.md) ｜ 项目简报 [docs/project-brief.md](docs/project-brief.md) ｜ 部署指南 [docs/deploy.md](docs/deploy.md) ｜ 优化与微调记录 [docs/optimization-plan.md](docs/optimization-plan.md) ｜ 微调总结 [docs/deliverables/微调项目总结报告.md](docs/deliverables/微调项目总结报告.md) ｜ 画像校准与方向矩阵口径 [docs/画像校准与方向矩阵口径说明.md](docs/画像校准与方向矩阵口径说明.md)

## 功能概览

- **工作台 `/workbench`**：对话式 Agent（意图解析 → 工具调用 → 任务卡/速览卡/确认卡），写操作强制确认；SSE 流式输出；会话持久化与历史恢复。
- **我的画像 `/student`**：简历上传（docx/pdf）或表单录入，输出七维画像、完整度与竞争力评分，支持档案版本化。
- **探方向 `/explore`**：岗位画像浏览、晋升/换岗关系图谱、市场需求聚合、方向推荐与矩阵。
- **人岗匹配 `/match`**：四维（基础要求/职业技能/职业素养/发展潜力）加权打分、逐项证据链、多岗位异步对比、匹配历史落库。
- **生涯报告 `/reports`**：模板化章节 + LLM 生成、润色、完整性检查、手动编辑、成长资源包、Word 导出。
- **求职准备 `/prep`**：简历优化 Skill（docx 读取、结构化 diff、独立 docx/PDF 输出，禁止编造经历）与模拟面试（经典语音/文字 + 实时语音通话双模式，四维评估与报告导出）。
- **成长计划 `/plan`**：短期/中期分阶段计划、里程碑周历、任务点亮技能、确认式画像同步、`.ics` 导出。
- **技术实验**：RAG 检索增强（技能 F1 0.9933、画像一致率 0.9905）；蒸馏微调闭环（选择式 LoRA v3、五档消融、幻觉率 0、定位影子观测不切流）。

## 技术栈

| 层 | 技术 |
|---|---|
| 后端 | Python 3.11、FastAPI、Pydantic v2、SQLite（标准库 sqlite3）、httpx、sse-starlette、dashscope |
| 前端 | Vue 3、Vue Router、Element Plus、ECharts（按需引入）、Vite 6、marked + DOMPurify |
| 模型 | DeepSeek REST（`deepseek-flash`）为主，DashScope（`qwen-plus`）备用；嵌入用 `text-embedding-v3`；语音 ASR/TTS 用 Paraformer / CosyVoice |
| 测试 | 后端 pytest（306 项）；前端 Vitest + @vue/test-utils（29 项） |
| 部署 | Docker Compose：后端镜像 + Node 构建 + Nginx 静态托管与 `/api` 反代 |

## 仓库内容与不入库项

版本库仅包含源码、脚本、测试、配置模板、少量文档与评估集。

**不随仓库分发（需自行准备或属于运行时私有数据）：**

- `.env`（密钥）、`data/*.db*`（SQLite 数据库与 WAL 文件）、`data/raw/`（企业原始 JD）、`data/processed/`（简历与处理产物）
- 本地模型权重 `models/`、`outputs/distill_lora*`、`outputs/merged_v3/`、`outputs/gguf_v3/`
- `web/node_modules/`、`web/dist/`、`.tools/`、`.drafts/`、`.screenshots/`、`outputs/*.pdf`（个人简历文件）
- 本地生成的 `outputs/学生简历/`（含个人信息与走查产物）、`outputs/*.docx`（示例报告）、`docs/deliverables/evidence/`（本地交付证据）、`scripts/generate_sample_resumes.py`

克隆后至少需要：自己的 `.env`、可用的 `data/app.db`（或按部署指南重建数据库）、`outputs/skill_lexicon.csv`（已入库）、`docs/knowledge/`（已入库）。

## 快速开始

### 1. 配置环境变量（使用自己的密钥）

```powershell
Copy-Item .env.example .env
# 编辑 .env：填入自己的 DEEPSEEK_API_KEY / DASHSCOPE_API_KEY（可选 ANTHROPIC_*、APP_SECRET、语音开关）
```

`.env` 已在 `.gitignore` 中，不要提交。未配置密钥时确定性功能可用，依赖 LLM 的接口会明确报错。

### 2. 安装依赖

```powershell
# 后端（推荐 Python 3.11 Conda 环境，如 sx3001）
python -m pip install -r requirements-dev.txt

# 前端
cd web
npm install
```

### 3. 启动服务

```powershell
# 后端（仓库根目录）
python -m uvicorn server.app.main:app --reload --port 8000

# 前端（另开终端）
cd web
npm run dev      # http://localhost:5173，/api 代理到 127.0.0.1:8000
```

或使用 Docker Compose（Nginx 8080 端口统一入口，见 [docs/deploy.md](docs/deploy.md)）：

```powershell
docker compose -f deploy/docker-compose.yml up -d --build
# 访问 http://localhost:8080
```

### 4. 运行测试

```powershell
# 后端（conftest 隔离临时库，不污染真实数据库）
python -m pytest server/tests/ -q

# 前端
cd web
npm test
```

### 5. 提交前自检

```powershell
python scripts/scan_secrets.py   # 扫描受版本控制文本文件中的疑似密钥
```

## 目录结构

```
.
├── server/
│   ├── app/api/          # 路由：jobs / students / match / reports / tasks / insights / advice / plans / agent / resumes / interview / interview_realtime
│   ├── app/services/     # 业务：matching、report、agent、agent_tools、resume_skill、interview、interview_realtime、learning_plan 等
│   ├── app/rag/          # retriever、embedder、longtail、candidates
│   ├── app/core/         # llm（主备降级/缓存/流式工具调用）、db（DDL）、lexicon、redact
│   ├── app/models/       # Pydantic 模型
│   └── tests/            # pytest 306 项
├── web/
│   ├── src/views/        # 7 菜单页面 + Interview 工作区 + NotFound
│   ├── src/components/   # AgentPanel、FlowSteps、RadarChart、InterviewCallRoom 等
│   ├── src/composables/  # useStudent / useFlow / useAgentSession / useSpeech / useRealtimeCall 等
│   └── src/**/__tests__/ # Vitest 单测
├── scripts/              # 数据清洗、画像/图谱、RAG、评估、微调、迁移、密钥扫描、实时语音 e2e
├── docs/                 # 需求转写、简报、交接、优化方案、部署指南、知识库、交付材料
├── outputs/              # 统计 CSV、词表、评估结果（大模型产物不入库）
├── data/                 # SQLite 数据库、原始 JD、评估集、处理后数据（DB 与 raw 不入库）
├── deploy/               # Dockerfile、docker-compose.yml、nginx.conf
├── requirements.txt      # 运行时依赖
├── requirements-dev.txt  # 测试与数据脚本依赖
└── .env.example          # 环境变量模板（仅键名与说明）
```

## 隐私与密钥隔离

- 密钥只通过 `.env` / 环境变量注入，`.gitignore` 排除 `.env*`（保留 `.env.example`），`.dockerignore` 排除 `.env` 与 `data/`，镜像中不含密钥与数据库。
- 数据库、原始 JD、上传简历、个人 PDF 简历均不入库；日志安装脱敏过滤器（`server/app/core/redact.py`）。
- 实时语音仅在内存中处理 PCM 帧，不保存音频；上传的简历优化输出写入 `data/processed/resumes/`（不入库）。
- 提交前请执行 `scripts/scan_secrets.py`；Git 提交须经人工确认，证据类 docx/ics 保持本地未跟踪。
- 应用无登录鉴权，定位为本地/内网演示系统；公网部署请在前置网关增加访问控制。

## 常用脚本

| 脚本 | 用途 |
|---|---|
| `clean_jd_data.py` | JD 清洗入库（建表 + 词表种子） |
| `extend_skill_lexicon.py` | 词表增量维护（改种子后补 CSV） |
| `gen_job_portraits.py` / `calibrate_portraits.py` / `build_job_graph.py` | 岗位画像生成/校准/图谱 |
| `embed_jd_chunks.py` / `rebuild_rag_index.py` | RAG 嵌入与索引重建 |
| `run_evaluation.py` / `eval_longtail_testset.py` | 评估回归 / 长尾归一评估（当前正例 100%、负例拒绝 100%） |
| `build_job_stats.py` | 需求侧预计算（JD 或词表更新后重跑） |
| `realtime_voice_e2e.py` | 实时语音链路端到端冒烟 |
| `scan_secrets.py` | 提交前密钥扫描 |
| `migrate_visible_copy.py` / `migrate_skill_labels.py` | 历史数据文案与技能标签迁移（幂等） |

## 评估指标摘要

| 指标 | 结果 | 位置 |
|---|---|---|
| 技能匹配 F1（baseline / rag） | 0.9933 / 0.9933（≥0.80 达标） | `outputs/evaluation/ablation_summary.csv` |
| 画像字段一致率 | 0.9905（>0.90 达标） | 同上 |
| 长尾正例归一率 / 负例拒绝率 | 1.0 / 1.0（≥0.80 / ≥0.90 达标） | `outputs/evaluation/longtail_testset_summary.csv` |
| 微调五档消融（v3 选择式） | schema 有效率 1.0，幻觉率 0，条件覆盖率 0.5285 | `outputs/evaluation/distill_ablation_fivearm.csv` |
| 微调下游影响 | 1650 对匹配，等级翻转率 2.12%（决定影子观测不切流） | `outputs/evaluation/downstream_impact_summary.csv` |
| 后端测试 / 前端单测 | 306 passed / 29 passed | `server/tests/`、`web/src/**/__tests__/` |

## 当前已知边界

- 容器化部署已完成配置与本机 Compose 实测；云服务器部署为条件任务，待服务器就绪。
- 实时语音通话依赖浏览器麦克风与 DashScope 实时 ASR/TTS；真实麦克风人工验收与弱网体验待现场确认。
- 超大文件（`Interview.vue`、`AgentPanel.vue`、`interview.py`）拆分暂缓，已记录为后续维护项。
- 面试会话恢复仅重放文本消息，不还原工具卡片/后续意图按钮。
- 主链路由 Agent SSE 与语音 WebSocket 支持依赖 Nginx 配置已就绪（关闭缓冲、透传升级头）。
