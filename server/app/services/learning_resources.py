# -*- coding: utf-8 -*-
"""成长计划任务的学习资源映射（人工维护的真实渠道清单）。

- 只放公开、稳定的官方文档 / 公开课程 / 练习平台 / 精选视频课程 / 开源项目链接，禁止 LLM 自行生成 URL；
- B 站视频固定 BV 链接，GitHub 仓库记录许可证与最近更新时间，统一由 scripts/check_learning_resources.py 巡检；
- 按任务标题、事项、验收项与技能标签做确定性关键词匹配，每个任务最多 2 条：
  优先 1 条官方文档/公开课 + 1 条视频课程或开源项目（项目实战类任务优先开源项目）；
- 匹配不到时返回空列表，前端如实显示“暂无匹配渠道”。
"""

import re

RESOURCE_REGISTRY: list[dict] = [
    {
        "keywords": ("python",),
        "名称": "Python 官方教程（中文）",
        "类型": "官方文档",
        "链接": "https://docs.python.org/zh-cn/3/tutorial/",
        "说明": "从语言基础到标准库，适合作为 Python 语法与工程习惯的查漏补缺入口。",
    },
    {
        "keywords": ("fastapi",),
        "名称": "FastAPI 官方文档",
        "类型": "官方文档",
        "链接": "https://fastapi.tiangolo.com/zh/",
        "说明": "接口定义、依赖注入、Pydantic 集成与部署示例都在文档中。",
    },
    {
        "keywords": ("pydantic",),
        "名称": "Pydantic 官方文档",
        "类型": "官方文档",
        "链接": "https://docs.pydantic.dev/latest/",
        "说明": "模型校验、嵌套结构与 JSON Schema，可用于结构化输出校验练习。",
    },
    {
        "keywords": ("sql", "mysql", "数据库"),
        "名称": "LeetCode SQL 入门计划",
        "类型": "练习平台",
        "链接": "https://leetcode.cn/studyplan/sql-free-50/",
        "说明": "用 50 道 SQL 题覆盖多表关联、聚合与窗口函数等高频考点。",
    },
    {
        "keywords": ("redis",),
        "名称": "Redis 官方文档",
        "类型": "官方文档",
        "链接": "https://redis.io/docs/latest/",
        "说明": "数据结构、缓存淘汰、持久化与命令参考，适合做缓存与消息队列练习。",
    },
    {
        "keywords": ("java", "jvm"),
        "名称": "Java 官方教程",
        "类型": "官方文档",
        "链接": "https://docs.oracle.com/javase/tutorial/",
        "说明": "Java 语言、集合、并发与基础 API 的官方系统教程。",
    },
    {
        "keywords": ("spring", "spring boot", "springboot"),
        "名称": "Spring 官方指南",
        "类型": "官方文档",
        "链接": "https://spring.io/guides",
        "说明": "按场景拆分的入门指南，可跟着完成 REST 服务与数据访问示例。",
    },
    {
        "keywords": ("go", "golang"),
        "名称": "Go 语言之旅（Go Tour）",
        "类型": "官方教程",
        "链接": "https://golang.google.cn/tour/welcome/1",
        "说明": "交互式学习 Go 基础语法、并发与接口，适合快速上手。",
    },
    {
        "keywords": ("rust",),
        "名称": "The Rust Book（中文版）",
        "类型": "官方文档",
        "链接": "https://kaisery.github.io/trpl-zh-cn/",
        "说明": "系统讲解所有权、借用、并发与工程组织，适合作为 Rust 入门主线。",
    },
    {
        "keywords": ("javascript", "js", "typescript"),
        "名称": "MDN JavaScript 指南",
        "类型": "官方文档",
        "链接": "https://developer.mozilla.org/zh-CN/docs/Web/JavaScript/Guide",
        "说明": "覆盖语法、对象、异步与模块，前端基础查漏补缺。",
    },
    {
        "keywords": ("vue", "vue3", "vue.js"),
        "名称": "Vue 3 官方文档（中文）",
        "类型": "官方文档",
        "链接": "https://cn.vuejs.org/guide/introduction.html",
        "说明": "组合式 API、组件通信、路由与状态管理，适合边做项目边查。",
    },
    {
        "keywords": ("react", "react.js", "reactjs"),
        "exclude": r"(react\s*(循环|agent|mcp)|agent|mcp|工具调用|plan-and-execute)",
        "名称": "React 官方文档",
        "类型": "官方文档",
        "链接": "https://zh-hans.react.dev/learn",
        "说明": "组件、状态、副作用与 Hooks 的官方交互式教程。",
    },
    {
        "keywords": ("html", "css", "前端"),
        "名称": "MDN Web 开发学习路径",
        "类型": "官方教程",
        "链接": "https://developer.mozilla.org/zh-CN/docs/Learn",
        "说明": "HTML、CSS 与页面布局基础，适合补齐前端页面能力。",
    },
    {
        "keywords": ("git", "github"),
        "名称": "Pro Git（中文版）",
        "类型": "官方文档",
        "链接": "https://git-scm.com/book/zh/v2",
        "说明": "分支、合并、远程协作与版本管理，项目开源必备。",
    },
    {
        "keywords": ("docker", "容器"),
        "名称": "Docker — 从入门到实践（中文开源书）",
        "类型": "公开课程",
        "链接": "https://docker-practice.github.io/zh-cn/",
        "说明": "镜像、容器、Compose 与部署流程的中文入门书，境内可直接访问。",
    },
    {
        "keywords": ("linux", "shell", "运维"),
        "名称": "Linux Journey",
        "类型": "公开课程",
        "链接": "https://linuxjourney.com/",
        "说明": "从命令行到权限、进程与网络的交互式 Linux 入门课程。",
    },
    {
        "keywords": ("hive", "数仓", "数据仓库"),
        "名称": "Apache Hive 语言手册",
        "类型": "官方文档",
        "链接": "https://cwiki.apache.org/confluence/display/Hive/LanguageManual",
        "说明": "Hive SQL、分区表与存储格式的官方语言参考。",
    },
    {
        "keywords": ("spark", "pyspark"),
        "名称": "Apache Spark 官方文档",
        "类型": "官方文档",
        "链接": "https://spark.apache.org/docs/latest/",
        "说明": "Spark SQL、DataFrame 与作业提交方式的官方文档。",
    },
    {
        "keywords": ("hadoop", "hdfs"),
        "名称": "Apache Hadoop 官方文档",
        "类型": "官方文档",
        "链接": "https://hadoop.apache.org/docs/stable/",
        "说明": "HDFS、MapReduce 与集群配置的官方参考。",
    },
    {
        "keywords": ("机器学习", "sklearn", "scikit-learn", "算法"),
        "名称": "scikit-learn 用户指南",
        "类型": "官方文档",
        "链接": "https://scikit-learn.org/stable/user_guide.html",
        "说明": "常见机器学习模型、特征工程与评估指标的官方指南。",
    },
    {
        "keywords": ("pytorch", "深度学习", "神经网络"),
        "名称": "PyTorch 官方教程",
        "类型": "官方文档",
        "链接": "https://pytorch.org/tutorials/",
        "说明": "张量、训练循环、数据集与模型保存的官方教程。",
    },
    {
        "keywords": ("tensorflow", "tf"),
        "名称": "TensorFlow 官方教程（中文）",
        "类型": "官方文档",
        "链接": "https://tensorflow.google.cn/tutorials?hl=zh-cn",
        "说明": "从基础分类到模型部署的官方教程集合（tensorflow.google.cn 境内可访问）。",
    },
    {
        "keywords": ("大模型", "llm", "推理", "transformers"),
        "名称": "Hugging Face LLM Course（镜像）",
        "类型": "公开课程",
        "链接": "https://hf-mirror.com/learn/llm-course/chapter1/1",
        "说明": "覆盖 Transformer、微调、量化与部署的大模型应用公开课（hf-mirror 镜像，境内可访问）。",
    },
    {
        "keywords": ("rag", "检索增强", "向量", "embedding"),
        "名称": "LangChain RAG 教程",
        "类型": "官方文档",
        "链接": "https://python.langchain.com/docs/tutorials/rag/",
        "说明": "从文档切分、向量检索到生成回答的完整 RAG 示例。",
    },
    {
        "keywords": ("prompt", "提示词"),
        "名称": "Prompt Engineering Guide（GitHub）",
        "类型": "官方文档",
        "链接": "https://github.com/dair-ai/Prompt-Engineering-Guide",
        "说明": "提示词工程指南开源仓库（约 8.1 万 Star，MIT 许可，含中文内容），覆盖少样本、思维链与结构化输出。",
    },
    {
        "keywords": ("lora", "微调", "peft", "fine-tuning"),
        "名称": "Hugging Face PEFT 文档（镜像）",
        "类型": "官方文档",
        "链接": "https://hf-mirror.com/docs/peft/index",
        "说明": "LoRA、QLoRA 等参数高效微调方法的官方用法与示例（hf-mirror 镜像，境内可访问）。",
    },
    {
        "keywords": ("agent", "mcp", "tool calling", "工具调用", "react agent", "reactagent", "react 模式", "react模式"),
        "名称": "Model Context Protocol 官方仓库（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/modelcontextprotocol/servers",
        "说明": "MCP 官方服务端与客户端示例仓库（含文件、Git、数据库等工具接入示例）。",
    },
    {
        "keywords": ("agent", "多 agent", "langgraph", "工作流编排"),
        "名称": "LangGraph 官方文档",
        "类型": "官方文档",
        "链接": "https://langchain-ai.github.io/langgraph/",
        "说明": "用图结构编排 Agent 状态、工具调用与多步任务。",
    },
    {
        "keywords": ("pytest", "测试", "自动化测试"),
        "名称": "pytest 官方文档",
        "类型": "官方文档",
        "链接": "https://docs.pytest.org/en/stable/",
        "说明": "用例组织、fixture、参数化与覆盖率实践。",
    },
    {
        "keywords": ("kubernetes", "k8s", "云原生"),
        "名称": "Kubernetes 官方教程（中文）",
        "类型": "官方文档",
        "链接": "https://kubernetes.io/zh-cn/docs/tutorials/",
        "说明": "Pod、Deployment、Service 与集群部署的官方入门教程。",
    },
    {
        "keywords": ("刷题", "leetcode", "算法题", "笔试"),
        "名称": "LeetCode 题库",
        "类型": "练习平台",
        "链接": "https://leetcode.cn/",
        "说明": "按专题刷算法与数据结构题，适合面试前保持手感。",
    },
    {
        "keywords": ("面试", "八股", "求职"),
        "名称": "牛客网",
        "类型": "练习平台",
        "链接": "https://www.nowcoder.com/",
        "说明": "笔试真题、面经与校招岗位信息，可用于模拟面试与查漏补缺。",
    },
    # ---------- 精选视频课程（B 站固定 BV 链接，人工核对） ----------
    {
        "keywords": ("python",),
        "名称": "黑马程序员 Python 零基础全套教程（B 站）",
        "类型": "视频课程",
        "链接": "https://www.bilibili.com/video/BV1qW4y1a7fU/",
        "说明": "UP 主：黑马程序员｜约 31.7 小时｜从安装到面向对象、文件与模块的系统入门课。",
    },
    {
        "keywords": ("java", "jvm"),
        "名称": "韩顺平 零基础 30 天学会 Java（B 站）",
        "类型": "视频课程",
        "链接": "https://www.bilibili.com/video/BV1fh411y7R8/",
        "说明": "UP 主：韩顺平｜约 199 小时｜覆盖 Java 基础、面向对象、集合、IO 与网络编程。",
    },
    {
        "keywords": ("spring", "spring boot", "springboot"),
        "名称": "黑马程序员 SpringBoot3 + Vue3 全栈教程（B 站）",
        "类型": "视频课程",
        "链接": "https://www.bilibili.com/video/BV14z4y1N7pg/",
        "说明": "UP 主：黑马程序员｜约 24.2 小时｜SpringBoot3 接口开发与 Vue3 页面实战。",
    },
    {
        "keywords": ("sql", "mysql", "数据库"),
        "名称": "黑马程序员 MySQL 入门到精通（B 站）",
        "类型": "视频课程",
        "链接": "https://www.bilibili.com/video/BV1Kr4y1i7ru/",
        "说明": "UP 主：黑马程序员｜约 30 小时｜安装、SQL、索引、事务与优化全覆盖。",
    },
    {
        "keywords": ("redis",),
        "名称": "黑马程序员 Redis 入门到实战（B 站）",
        "类型": "视频课程",
        "链接": "https://www.bilibili.com/video/BV1cr4y1671t/",
        "说明": "UP 主：黑马程序员｜约 42.8 小时｜底层原理、分布式锁与点评实战项目。",
    },
    {
        "keywords": ("vue", "vue3", "vue.js"),
        "名称": "尚硅谷 Vue2 + Vue3 全套教程（B 站）",
        "类型": "视频课程",
        "链接": "https://www.bilibili.com/video/BV1Zy4y1K7SH/",
        "说明": "UP 主：尚硅谷｜约 46.4 小时｜组件、路由、状态管理与工程化系统讲解。",
    },
    {
        "keywords": ("react", "react.js", "reactjs"),
        "exclude": r"(react\s*(循环|agent|mcp)|agent|mcp|工具调用|plan-and-execute)",
        "名称": "尚硅谷 React 教程（B 站）",
        "类型": "视频课程",
        "链接": "https://www.bilibili.com/video/BV1wy4y1D7JT/",
        "说明": "UP 主：尚硅谷｜约 40.5 小时｜JSX、组件、Hooks、路由与状态管理。",
    },
    {
        "keywords": ("git", "github"),
        "名称": "黑马程序员 Git 零基础入门到实战（B 站）",
        "类型": "视频课程",
        "链接": "https://www.bilibili.com/video/BV1sJ411D7xN/",
        "说明": "UP 主：黑马程序员｜约 2.7 小时｜仓库、分支、远程协作与冲突解决。",
    },
    {
        "keywords": ("docker", "容器"),
        "名称": "黑马程序员 Docker 快速入门到项目部署（B 站）",
        "类型": "视频课程",
        "链接": "https://www.bilibili.com/video/BV1HP4118797/",
        "说明": "UP 主：黑马程序员｜约 3.2 小时｜镜像、容器、Compose 与 MySQL/Nginx 部署实战。",
    },
    {
        "keywords": ("linux", "shell", "运维"),
        "名称": "韩顺平 一周学会 Linux（B 站）",
        "类型": "视频课程",
        "链接": "https://www.bilibili.com/video/BV1Sv411r7vd/",
        "说明": "UP 主：韩顺平｜约 27 小时｜常用命令、权限、进程、网络与服务管理。",
    },
    {
        "keywords": ("hive", "数仓", "数据仓库"),
        "名称": "尚硅谷 Hive 教程（B 站）",
        "类型": "视频课程",
        "链接": "https://www.bilibili.com/video/BV1W4411B7cN/",
        "说明": "UP 主：尚硅谷｜约 19.3 小时｜Hive 架构、建表、查询、窗口函数与调优。",
    },
    {
        "keywords": ("spark", "pyspark"),
        "名称": "尚硅谷 Spark 教程从入门到精通（B 站）",
        "类型": "视频课程",
        "链接": "https://www.bilibili.com/video/BV11A411L7CK/",
        "说明": "UP 主：尚硅谷｜约 31.2 小时｜Spark Core、SparkSQL、内核与调优。",
    },
    {
        "keywords": ("大模型", "llm", "agent", "rag", "智能体", "dify", "prompt"),
        "名称": "黑马程序员 Dify + RAG + Agent 实战（B 站）",
        "类型": "视频课程",
        "链接": "https://www.bilibili.com/video/BV116w5zuEbo/",
        "说明": "UP 主：黑马程序员｜约 4.4 小时｜Prompt、RAG、Text2SQL 与企业级 Agent 项目。",
    },
    {
        "keywords": ("软件测试", "功能测试", "测试用例", "自动化测试"),
        "名称": "黑马程序员 软件测试基础入门到项目实战（B 站）",
        "类型": "视频课程",
        "链接": "https://www.bilibili.com/video/BV1TP4y1J7BD/",
        "说明": "UP 主：黑马程序员｜约 16.4 小时｜测试基础、用例设计、缺陷管理与项目实战。",
    },
    # ---------- 精选开源项目（GitHub 高星仓库，记录许可证与更新时间） ----------
    {
        "keywords": ("python",),
        "名称": "Python-100-Days（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/jackfrued/Python-100-Days",
        "说明": "中文 Python 学习路线与练习项目（约 18.8 万 Star，2026-07 更新，许可证未标注）。",
    },
    {
        "keywords": ("fastapi",),
        "名称": "FastAPI 全栈模板（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/fastapi/full-stack-fastapi-template",
        "说明": "FastAPI 官方全栈项目模板（约 4.6 万 Star，MIT 许可，2026-12 更新），含前端、数据库与部署配置。",
    },
    {
        "keywords": ("java", "jvm", "spring"),
        "名称": "JavaGuide（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/Snailclimb/JavaGuide",
        "说明": "Java 面试与后端知识体系中文指南（约 16 万 Star，Apache-2.0 许可，2026-12 更新）。",
    },
    {
        "keywords": ("spring", "spring boot", "springboot"),
        "名称": "Spring PetClinic 官方示例（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/spring-projects/spring-petclinic",
        "说明": "Spring 官方示例项目（Apache-2.0 许可，2026-12 更新），适合对照练习 REST 与数据访问。",
    },
    {
        "keywords": ("go", "golang"),
        "名称": "《Go 入门指南》中文版（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/unknwon/the-way-to-go_ZH_CN",
        "说明": "中文 Go 入门书与示例（约 3.5 万 Star，2024-08 更新，许可证未标注），适合系统学习语法与工程实践。",
    },
    {
        "keywords": ("rust",),
        "名称": "Rustlings 交互练习（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/rust-lang/rustlings",
        "说明": "Rust 官方互动练习集（约 6.5 万 Star，MIT 许可，2026-12 更新），通过修编译错误掌握所有权与并发。",
    },
    {
        "keywords": ("javascript", "js", "typescript"),
        "名称": "现代 JavaScript 教程中文版（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/javascript-tutorial/zh.javascript.info",
        "说明": "中文现代 JavaScript 教程源码（约 1 万 Star，2026-03 更新，许可证见仓库），覆盖语法、异步与浏览器 API。",
    },
    {
        "keywords": ("react", "react.js", "reactjs"),
        "exclude": r"(react\s*(循环|agent|mcp)|agent|mcp|工具调用|plan-and-execute)",
        "名称": "Bulletproof React 工程架构（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/alan2207/bulletproof-react",
        "说明": "React 生产级项目架构实践（约 3.6 万 Star，MIT 许可，2026-05 更新），适合进阶项目组织与测试。",
    },
    {
        "keywords": ("docker", "容器"),
        "名称": "Awesome Compose 示例集（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/docker/awesome-compose",
        "说明": "Docker 官方 Compose 示例集合（约 4.7 万 Star，CC0 许可，2026-12 更新），覆盖常见服务编排。",
    },
    {
        "keywords": ("linux", "shell", "运维"),
        "名称": "The Art of Command Line（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/jlevy/the-art-of-command-line",
        "说明": "命令行实用技巧清单（约 16.3 万 Star，2024-06 更新，许可证未标注），适合提升 Linux 实操效率。",
    },
    {
        "keywords": ("机器学习", "sklearn", "scikit-learn", "算法"),
        "名称": "ML-For-Beginners（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/microsoft/ML-For-Beginners",
        "说明": "微软机器学习入门课程（约 9.3 万 Star，MIT 许可，2026-12 更新），含 12 周课程与练习。",
    },
    {
        "keywords": ("pytorch", "深度学习", "神经网络"),
        "名称": "PyTorch 官方教程源码（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/pytorch/tutorials",
        "说明": "PyTorch 官方教程与示例代码（BSD-3-Clause 许可，2026-12 更新），覆盖训练循环与模型部署。",
    },
    {
        "keywords": ("大模型", "llm", "生成式", "agent", "rag", "prompt"),
        "名称": "Generative AI for Beginners（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/microsoft/generative-ai-for-beginners",
        "说明": "微软生成式 AI 入门课程（约 12.6 万 Star，MIT 许可，2026-12 更新，含中文翻译），覆盖 Prompt、RAG 与 Agent。",
    },
    {
        "keywords": ("大模型", "llm", "微调", "lora", "peft", "量化", "部署"),
        "名称": "Self-LLM 开源大模型食用指南（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/datawhalechina/self-llm",
        "说明": "Datawhale 中文大模型部署与微调教程（约 3.3 万 Star，Apache-2.0 许可，2026-11 更新），覆盖 LoRA、量化与推理部署。",
    },
    {
        "keywords": ("rag", "检索增强", "向量", "embedding", "大模型应用"),
        "名称": "LLM Universe 动手学大模型应用开发（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/datawhalechina/llm-universe",
        "说明": "Datawhale 中文大模型应用开发教程（约 1.4 万 Star，2026-11 更新，许可证未标注），含 RAG、评测与应用搭建。",
    },
    {
        "keywords": ("lora", "peft", "微调", "fine-tuning"),
        "名称": "Hugging Face PEFT（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/huggingface/peft",
        "说明": "参数高效微调官方仓库（约 2.2 万 Star，Apache-2.0 许可，2026-12 更新），含 LoRA/QLoRA 示例。",
    },
    {
        "keywords": ("agent", "智能体", "mcp", "tool calling", "工具调用"),
        "名称": "AI Agents for Beginners（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/microsoft/ai-agents-for-beginners",
        "说明": "微软 AI Agent 入门课程（约 8.4 万 Star，MIT 许可，2026-12 更新），覆盖工具调用、RAG 与多 Agent。",
    },
    {
        "keywords": ("agent", "langgraph", "多 agent", "工作流编排"),
        "名称": "LangGraph（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/langchain-ai/langgraph",
        "说明": "LangChain 官方图编排框架仓库（约 4.7 万 Star，MIT 许可，2026-12 更新），含状态机与多 Agent 示例。",
    },
    {
        "keywords": ("kubernetes", "k8s", "云原生"),
        "名称": "Kubernetes The Hard Way（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/kelseyhightower/kubernetes-the-hard-way",
        "说明": "从零手工搭建 Kubernetes 集群教程（约 5.1 万 Star，Apache-2.0 许可，2025-04 更新）。",
    },
    {
        "keywords": ("刷题", "leetcode", "算法题", "笔试"),
        "名称": "doocs/leetcode 题解（GitHub）",
        "类型": "开源项目",
        "链接": "https://github.com/doocs/leetcode",
        "说明": "多语言 LeetCode 题解仓库（约 3.7 万 Star，CC-BY-SA-4.0 许可，2026-12 更新），按专题整理。",
    },
]


def _hit(text: str, keyword: str) -> bool:
    kw = (keyword or "").lower()
    if not kw:
        return False
    if kw.isascii():
        # ASCII 技能名统一词边界，避免 Java 命中 JavaScript、React 命中 reactive
        return re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", text) is not None
    return kw in text


SECONDARY_TYPES = {"视频课程", "开源项目"}
_PRACTICE_HINT = re.compile(r"项目|实战|工程|部署|源码|练习|动手|改造|实现")


def _public(item: dict) -> dict:
    return {
        "名称": item["名称"],
        "类型": item["类型"],
        "链接": item["链接"],
        "说明": item["说明"],
    }


def find_resources(
    text: str,
    skill_tags: list[str] | None = None,
    limit: int = 2,
) -> list[dict]:
    """按任务文本与技能标签匹配真实学习资源（最多 limit 条，确定性）。

    组合策略：优先 1 条官方文档/公开课/练习平台 + 1 条视频课程或开源项目；
    项目实战类任务（含 项目/实战/工程/部署 等）优先开源项目，其余优先视频课程。
    """
    haystack = " ".join(
        [str(text or "")] + [str(s or "") for s in (skill_tags or [])]
    ).lower()
    if not haystack.strip():
        return []
    matches: list[dict] = []
    seen: set[str] = set()
    for item in RESOURCE_REGISTRY:
        url = item["链接"]
        if url in seen:
            continue
        exclude = item.get("exclude")
        if exclude and re.search(exclude, haystack):
            continue
        if any(_hit(haystack, kw) for kw in item["keywords"]):
            seen.add(url)
            matches.append(item)
    primary = [m for m in matches if m["类型"] not in SECONDARY_TYPES]
    secondary = [m for m in matches if m["类型"] in SECONDARY_TYPES]
    if secondary:
        prefer = "开源项目" if _PRACTICE_HINT.search(haystack) else "视频课程"
        secondary = sorted(secondary, key=lambda m: 0 if m["类型"] == prefer else 1)
    ordered: list[dict] = []
    if primary:
        ordered.append(primary[0])
    if secondary and len(ordered) < limit:
        ordered.append(secondary[0])
    for item in primary[1:] + secondary[1:] + matches:
        if len(ordered) >= limit:
            break
        if item not in ordered:
            ordered.append(item)
    return [_public(item) for item in ordered[:limit]]
