# 部署指南

> 适用范围：基于 AI 的大学生职业规划智能体（FastAPI + Vue3 + SQLite）。
> 交付形态：本地开发（uvicorn + Vite）与 Docker Compose（Nginx 托管前端并反代后端）。
> 安全约定：`.env`、`data/app.db`、简历文件、模型权重均不进版本库、不进镜像，接收方使用自己的密钥。

## 1. 前置条件

| 项 | 说明 |
|---|---|
| Python | 3.11（推荐 Conda 环境 `sx3001`） |
| Node.js | 20+（本机实测 24.x） |
| Docker | Docker Engine 24+ / Docker Desktop，含 Compose v2（`env_file required:false` 需 Compose ≥ v2.24，本机实测 v5.1.3） |
| 运行数据 | `data/app.db`（数据库，约 92MB），`outputs/skill_lexicon.csv`（技能词表），`docs/knowledge/`（知识库） |
| PDF 导出 | 简历优化 PDF 依赖 LibreOffice headless 与中文字体；后端镜像已内置，本地开发环境需自行安装 LibreOffice（Windows 可执行 `winget install --id TheDocumentFoundation.LibreOffice -e`，或设置 `SOFFICE_BIN`；默认安装路径会自动探测） |
| 密钥 | 复制 `.env.example` 为 `.env`，填入自己的 `DEEPSEEK_API_KEY` / `DASHSCOPE_API_KEY`；使用登录账号、实时语音通话或多 worker 部署时必须配置固定的 `APP_SECRET`（用于签发登录访问令牌与短期通话票据，未配置时进程内临时生成，重启或跨进程会失效，旧登录状态需重新登录） |

> 没有任何密钥时：确定性接口（岗位画像、历史匹配、群体洞察、成长计划查询等）可正常使用；依赖 LLM 的接口（Agent 对话、生涯报告生成、简历优化、模拟面试评估等）会报错提示。

> 模型路由：`LLM_PROVIDER_ORDER` 严格按配置保留 Provider 并裁剪降级链，未列出的 Provider 不会自动追加（如仅配置 `deepseek` 时主服务失败不会降级到备用服务）。

## 2. 本地开发运行

### 2.1 后端

```bash
# 安装依赖（在已激活的 Python 3.11 环境中执行，下同）
python -m pip install -r requirements-dev.txt

# 启动（仓库根目录）
python -m uvicorn server.app.main:app --reload --port 8000
```

### 2.2 前端

```bash
cd web
npm install
npm run dev        # http://localhost:5173，/api 已代理到 127.0.0.1:8000
```

### 2.3 首次建库（仅当 `data/app.db` 不存在时）

```bash
# 依赖 data/raw 下的原始 JD 数据与词表种子（不随仓库分发，向课程数据源获取）
python scripts/clean_jd_data.py
python scripts/extend_skill_lexicon.py
```

## 3. Docker Compose 部署（推荐交付形态）

### 3.1 目录与配置

```
deploy/
├── Dockerfile.backend   # python:3.11-slim + LibreOffice（简历 PDF 导出）+ requirements.txt（不含密钥）
├── Dockerfile.web       # node:20-alpine 构建 + nginx:1.27-alpine 托管
├── nginx.conf           # 静态托管 + /api 反代（关闭缓冲支持 SSE，支持 WebSocket 升级）
└── docker-compose.yml   # backend + web 编排，端口 8080→80
.dockerignore            # 排除 .env / data / models / node_modules / 文档交付物
requirements.txt         # 运行时依赖
```

镜像与数据的边界：

- **镜像内不含**：`.env`、`data/`、`models/`、`outputs/` 大产物、`docs/deliverables/`、`web/node_modules/`。
- **运行时挂载**（宿主机 → 容器）：
  - `./data → /app/data`（SQLite 数据库、上传简历等持久化数据）
  - `./outputs → /app/outputs:ro`（`skill_lexicon.csv` 等只读资源）
  - `./docs/knowledge → /app/docs/knowledge:ro`（知识库文档）
- **密钥注入**：`docker-compose.yml` 通过 `env_file: ../.env (required: false)` 读取宿主机根目录 `.env`；文件不存在时以空变量启动。`.env` 永远不会被 COPY 进镜像。

### 3.2 构建与启动（仓库根目录执行）

```powershell
# 1) 可选：配置密钥（无密钥也可启动，仅 LLM 功能受限）
Copy-Item .env.example .env
# 编辑 .env 填入自己的 DEEPSEEK_API_KEY / DASHSCOPE_API_KEY

# 2) 构建并启动
docker compose -f deploy/docker-compose.yml build
docker compose -f deploy/docker-compose.yml up -d

# 3) 查看状态与日志
docker compose -f deploy/docker-compose.yml ps
docker compose -f deploy/docker-compose.yml logs -f backend
```

访问 `http://localhost:8080`（前端 + `/api` 反代），后端不直接暴露端口。

### 3.3 本机实测通过项（2026-12-19）

- 镜像构建：`deploy-backend`、`deploy-web` 均构建成功（依赖版本与 sx3001 环境对齐）
- 容器启动：`deploy-backend-1`（8000/tcp 内部）、`deploy-web-1`（8080→80）
- `GET http://127.0.0.1:8080/api/health` → `200 {"status":"ok"}`
- `GET http://127.0.0.1:8080/workbench` → 返回前端 `index.html`（SPA 回退生效）
- `GET http://127.0.0.1:8080/api/agent/sessions?student_id=5` → `200`（宿主机数据库挂载生效）
- `GET http://127.0.0.1:8080/api/insights/demand` → `200`（确定性聚合接口可用）
- `.env` 临时写入测试变量后 `compose config` 可见注入、删除后容器内无任何密钥（`DEEPSEEK_API_KEY`/`DASHSCOPE_API_KEY` 均为 False）
- 镜像内 `/app` 仅含 `server/`、`outputs/skill_lexicon.csv`、`docs/knowledge/`、`requirements.txt`，无 `data/` 与 `.env`

### 3.4 停止与清理

```powershell
docker compose -f deploy/docker-compose.yml down        # 停止并删除容器（数据卷为 bind mount，不受影响）
docker compose -f deploy/docker-compose.yml down -v     # 不加 -v 不会动宿主机 data/
```

### 3.5 更新发布

```powershell
# 拉取/覆盖新代码后
docker compose -f deploy/docker-compose.yml build
docker compose -f deploy/docker-compose.yml up -d
```

注意：技能词表或知识库在宿主机更新后需重启 backend 容器（词表有进程内缓存）：

```powershell
docker compose -f deploy/docker-compose.yml restart backend
```

## 4. 云服务器部署（条件任务）

服务器就绪后按以下步骤执行（Ubuntu 22.04/24.04 示例）：

1. 安装 Docker Engine 与 Compose 插件：

   ```bash
   curl -fsSL https://get.docker.com | sh
   sudo usermod -aG docker $USER   # 重新登录生效
   docker compose version
   ```

2. 上传交付目录到 `/opt/career-agent`（至少包含 `server/`、`web/`、`deploy/`、`scripts/`、`outputs/skill_lexicon.csv`、`docs/knowledge/`、`requirements*.txt`、`data/app.db`）。**不要上传 `.env` 之外的密钥文件**，在服务器上单独创建 `.env`：

   ```bash
   cd /opt/career-agent
   cp .env.example .env
   chmod 600 .env
   vim .env    # 填入服务器专用密钥
   ```

3. 启动：

   ```bash
   docker compose -f deploy/docker-compose.yml up -d --build
   ```

4. 安全组/防火墙放行 8080（或改 compose 端口映射为 `80:80`）。建议前置 HTTPS（云厂商证书或 Caddy/宿主机 Nginx 终止 TLS 后反代到 8080）。

5. 数据备份：定期备份 `data/app.db`（以及 `data/processed/resumes/`）。SQLite 建议停服或使用 `sqlite3 data/app.db ".backup 'backup.db'"`。

6. 安全边界提示：本应用**无登录鉴权**，定位为课程演示/内网使用；若要公网开放，请在前置网关增加访问控制（Basic Auth / IP 白名单 / SSO）与限流。

## 5. 常见问题排查

| 现象 | 原因与处理 |
|---|---|
| 页面打开但接口 502 | backend 容器未就绪或崩溃：`docker compose -f deploy/docker-compose.yml logs backend` |
| Agent 对话不是逐字流式/一次性吐出 | Nginx 未关闭缓冲：确认使用 `deploy/nginx.conf`（`proxy_buffering off; gzip off;`），并检查是否有其他代理层叠加缓冲 |
| 实时语音通话连接失败 | 反代需透传 WebSocket 升级头（`Upgrade`/`Connection`），并确认 `/api/` location 覆盖到 `/api/interview/sessions/{id}/stream` |
| 页面刷新 404 | Nginx 缺少 SPA 回退：`location / { try_files $uri $uri/ /index.html; }` |
| `outputs/skill_lexicon.csv` 不存在 | 镜像已内置词表；若宿主机挂载了空目录会覆盖，确认宿主机 `outputs/skill_lexicon.csv` 存在 |
| `data/` 无权限写入 | 容器内以 root 运行；若宿主机 `data/` 为只读或权限异常，修正目录权限后重启 |
| Windows 下 `docker compose build` 报 `x-docker-expose-session-sharedkey ... non-printable` | Docker Desktop Buildx 临时异常：改用传统构建器 `$env:DOCKER_BUILDKIT='0'; docker compose -f deploy/docker-compose.yml build`，或重启 Docker Desktop 后重试 |
| 修改词表/知识库后不生效 | 词表有进程内缓存：重启 backend 容器；知识库需重跑 `scripts/rebuild_rag_index.py` 重建索引 |
| 无密钥时 Agent/报告等功能报错 | 预期行为：复制 `.env.example` 为 `.env` 填入自己的密钥后重启容器 |
| 简历优化后只有 Word、PDF 生成失败 | 确认运行环境存在 LibreOffice 与中文字体（Docker 镜像已内置；本地开发需安装 LibreOffice 或设置 `SOFFICE_BIN`）；页面可点击“生成并下载 PDF”重试，失败不影响 Word 下载 |
| PDF 中文乱码或空白 | 确认已安装 `fonts-noto-cjk`（Docker 镜像已内置）；本地开发环境需安装中文字体后重启后端 |
