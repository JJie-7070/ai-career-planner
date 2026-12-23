# -*- coding: utf-8 -*-
"""成长计划任务的学习资源映射（人工维护的真实渠道清单）。

- 只放公开、稳定的官方文档 / 公开课程 / 练习平台链接，禁止 LLM 自行生成 URL；
- 按任务标题、事项、验收项与技能标签做确定性关键词匹配，每个任务最多 2 条；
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
        "链接": "https://go.dev/tour/welcome/1",
        "说明": "交互式学习 Go 基础语法、并发与接口，适合快速上手。",
    },
    {
        "keywords": ("rust",),
        "名称": "The Rust Book（中文版）",
        "类型": "官方文档",
        "链接": "https://course.rs/about-book.html",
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
        "链接": "https://react.dev/learn",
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
        "名称": "Docker 官方入门指南",
        "类型": "官方文档",
        "链接": "https://docs.docker.com/get-started/",
        "说明": "镜像、容器、Compose 与部署流程的官方入门路径。",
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
        "链接": "https://www.tensorflow.org/tutorials?hl=zh-cn",
        "说明": "从基础分类到模型部署的官方教程集合。",
    },
    {
        "keywords": ("大模型", "llm", "推理", "transformers"),
        "名称": "Hugging Face LLM Course",
        "类型": "公开课程",
        "链接": "https://huggingface.co/learn/llm-course/chapter1/1",
        "说明": "覆盖 Transformer、微调、量化与部署的大模型应用公开课。",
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
        "名称": "Prompt Engineering Guide（中文）",
        "类型": "公开课程",
        "链接": "https://www.promptingguide.ai/zh",
        "说明": "提示词设计、少样本、思维链与结构化输出技巧。",
    },
    {
        "keywords": ("lora", "微调", "peft", "fine-tuning"),
        "名称": "Hugging Face PEFT 文档",
        "类型": "官方文档",
        "链接": "https://huggingface.co/docs/peft/index",
        "说明": "LoRA、QLoRA 等参数高效微调方法的官方用法与示例。",
    },
    {
        "keywords": ("agent", "mcp", "tool calling", "工具调用", "react agent", "reactagent", "react 模式", "react模式"),
        "名称": "Model Context Protocol 官方文档",
        "类型": "官方文档",
        "链接": "https://modelcontextprotocol.io/introduction",
        "说明": "MCP 协议、工具接入与客户端/服务端实现说明。",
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
]


def _hit(text: str, keyword: str) -> bool:
    kw = (keyword or "").lower()
    if not kw:
        return False
    if kw.isascii():
        # ASCII 技能名统一词边界，避免 Java 命中 JavaScript、React 命中 reactive
        return re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", text) is not None
    return kw in text


def find_resources(
    text: str,
    skill_tags: list[str] | None = None,
    limit: int = 2,
) -> list[dict]:
    """按任务文本与技能标签匹配真实学习资源（最多 limit 条，确定性）。"""
    haystack = " ".join(
        [str(text or "")] + [str(s or "") for s in (skill_tags or [])]
    ).lower()
    if not haystack.strip():
        return []
    picked: list[dict] = []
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
            picked.append({
                "名称": item["名称"],
                "类型": item["类型"],
                "链接": url,
                "说明": item["说明"],
            })
            if len(picked) >= limit:
                break
    return picked
