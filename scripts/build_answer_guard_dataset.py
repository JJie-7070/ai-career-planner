# -*- coding: utf-8 -*-
"""M1：构建回答守卫（valid / noise / uncertain）训练、验证与独立人工测试集。

数据来源：
- 种子：沿用 scripts/train_answer_guard_model.py 中的人工种子样本；
- 外部：Chinese_interview_large（MIT，面试回答正例）、LCCC（MIT，短闲聊噪声）；
- 合成：口语化/ASR 错字/重复噪声/设备元话语/易误杀边界例/不确定片段；
- 独立测试集：人工编写，不参与训练，覆盖规则可定论、边界、易误杀、显式短回答、不确定子集。

产物：
- data/processed/answer_guard/train.jsonl / val.jsonl / test_independent.jsonl
- data/processed/answer_guard/SOURCES.md
"""

from __future__ import annotations

import gzip
import json
import random
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "answer_guard"
OUT = ROOT / "data" / "processed" / "answer_guard"
SEED = 42

# ---------- 种子样本（与现有 sklearn 训练脚本一致） ----------

VALID_SEEDS = [
    "我熟悉 Java 集合与并发，做过订单系统优化，响应时间从 500ms 降到 200ms。",
    "项目里我负责 MySQL 索引优化，把慢查询从 2 秒降到 300 毫秒。",
    "RAG 检索我先按标题和段落切片，控制重叠，再用向量召回后重排。",
    "Pydantic 校验失败会触发重试，我限制最多两次，避免死循环。",
    "Python 的 list 是动态数组，dict 是哈希表，平均查找复杂度 O(1)。",
    "Function Calling 的链路是模型输出工具名和参数，服务端校验后执行再回填结果。",
    "我用 FastAPI 写了问答接口，并用 Pydantic 做请求和响应的结构化校验。",
    "项目难点是文档切片粒度不好控制，我对比了固定长度和按语义切分的召回效果。",
    "缓存这块我用了 Redis 做热点数据缓存，设置过期时间并处理缓存穿透。",
    "当时实习负责数据清洗，用 Pandas 处理缺失值，把脏数据比例降到了百分之五。",
    "如果遇到并发问题，我会先看锁粒度，再考虑用无锁队列或分片降低冲突。",
    "我做了压力测试，QPS 提升之后又定位了数据库连接池的瓶颈。",
    "索引失效主要看是否命中联合索引最左前缀，以及有没有对字段做函数运算。",
    "消息队列我选了 Kafka，按业务 key 分区保证同一用户的消息有序。",
    "Agent 的记忆可以分短期上下文和长期向量库，超出窗口时做摘要压缩。",
    "前端用 Vue3 和 Element Plus，接口联调时统一走 Axios 拦截器处理错误。",
    "我的校园问答项目先召回文档片段，再让模型带引用回答，降低幻觉。",
    "测试方面我用 pytest 覆盖了正常流程、异常重试和边界输入。",
    "部署时用 Docker 打包，通过 Nginx 反向代理并配置了超时。",
    "这个功能我还没做过，但我知道可以从官方文档和最小示例开始验证。",
]

NOISE_SEEDS = [
    "嗯", "啊", "哦哦哦", "嗯嗯啊啊", "呃呃呃", "啊啊啊哦哦", "唔", "哎",
    "怎么不播了", "怎么不播了？", "怎么说着说着又没声音了", "怎么说着说着又没声音了？",
    "怎么没声音了", "听不到", "听不见", "没有声音", "怎么停了", "播报中断了",
    "喂喂能听到吗", "能听到吗", "听得到吗", "你还在吗", "怎么没反应",
    "测试测试", "一二三四", "卡住了", "断网了吗", "怎么又断了",
    "嗯那个就是那个", "啊那个什么来着", "然后然后然后", "就是就是就是",
    "啊啊啊啊啊啊啊啊", "哦哦哦哦哦哦哦哦", "嗯嗯嗯嗯嗯嗯嗯嗯",
    "哈哈哈哈哈", "嘿嘿嘿", "唉", "额额额", "呃那个", "那个那个那个",
    "喂", "喂喂", "嗯？", "啊？", "什么", "啥", "哦这样啊", "嗯好的",
    "我这边好像有点卡", "你那边有声音吗", "稍等一下", "我看看", "等一下啊",
    "就是那个环境噪音", "现在环境有点吵", "有回音", "声音有点小",
    "怎么说着说着没声了", "怎么突然没声音", "是不是断线了",
]

EXPLICIT_SHORT = [
    "不会", "不知道", "不清楚", "没准备", "跳过", "不太会", "不会做", "没思路",
    "不知道怎么做", "不会不会", "没想好", "答不上来",
]

# ---------- 合成模板 ----------

FILLER_PREFIX = ["嗯", "啊", "呃", "那个", "就是", "嗯那个", "啊这个", "呃就是"]
FILLER_SUFFIX = ["啊", "吧", "呢", "呀", "哈", "对吧", "是吧"]

SHORT_VALID = [
    "我平时主要写后端", "这个项目我负责测试", "我做过类似的功能", "我主要用 Python",
    "我做过两段实习", "我熟悉这块的流程", "我一般用 Redis", "我最近在学前端",
    "我觉得这个方案可以", "我的思路是先复现", "我会先看日志定位", "这个我了解一些",
    "我参与过需求评审", "我负责接口联调", "我写过一些脚本", "我主要做数据清洗",
    "我平时用 Linux 开发", "我接触过一点运维", "这个功能我写过", "我做过性能优化",
    "我比较熟悉这一块", "我上次就是这么做的", "我一般会先查文档", "我会先做个最小验证",
]

SHORT_VALID_OPINION = [
    "我觉得沟通很重要", "我认为基础更重要", "我更喜欢做后端", "我比较看重成长空间",
    "我觉得兴趣最重要", "我倾向于先做方案", "我一般先保证正确", "我觉得实践更重要",
    "我更喜欢团队合作", "我认为细节很关键", "我习惯先列计划", "我比较喜欢挑战",
    "我觉得稳定更重要", "我倾向于用现成方案", "我一般先做调研", "我觉得表达也很重要",
    "我认为先跑通再优化", "我更喜欢有挑战的事", "我比较注重代码质量", "我觉得复盘很有用",
]

EXPLICIT_SHORT_VARIANTS = [
    "这个真不会", "我没接触过", "我不太清楚", "我没了解过", "这个答不上来",
    "没做过这块", "我不熟悉这个", "这块我忘了", "真不知道", "完全不会",
    "我没学过这个", "这个题我不会", "这块我不太懂", "我没什么准备", "暂时想不起来",
    "这个我确实不会", "我没有相关经验", "我没怎么接触", "我确实没做过", "这块我了解不多",
    "我还没学会", "这个我了解得少", "我不太懂这块", "没怎么用过", "这个我不熟",
]

TRAP_VALID = [
    "项目里处理过音频没声音的问题，最后定位是采样率不匹配。",
    "之前做压测的时候服务卡住了，后来发现是数据库连接池泄漏。",
    "有次用户反馈听不到声音，我排查下来是前端采样率写错了。",
    "调试的时候页面突然卡住了，我定位是死循环导致的。",
    "线上出现过断网重连的问题，我加了超时和重试机制。",
    "我们那个语音项目一开始没声音，原因是音频格式不对。",
    "有一次接口突然没反应，排查发现是线程池被打满了。",
    "测试环境偶尔听不到声音，我最后查出来是权限配置的问题。",
    "做实时通话的时候遇到过播报中断，我改成队列播放后解决了。",
    "之前系统卡住了半天，最后发现是慢查询把连接占满了。",
    "项目里用户说听不到声音，我加了一个设备检测和提示。",
    "有次部署完服务没反应，查日志发现是端口被占用了。",
    "我们做语音识别时遇到过断线，后来补了自动重连。",
    "之前页面卡住过，原因是请求没有设置超时。",
    "有一次测试没声音，后来发现是浏览器没有授权麦克风。",
    "我在项目里处理过播放卡顿的问题，主要是缓冲队列没控制好。",
    "这个接口之前一直没反应，最后定位是代理超时配置的问题。",
    "有次录音突然断了，我加了异常重试和本地缓存。",
    "线上监控报警说服务卡住了，我上去看是定时任务阻塞了。",
    "我们遇到过语音播报中断，排查后是音频缓冲没播完就切状态了。",
]

NOISE_SYNTHETIC = [
    "吃了吗", "今天天气好热", "你晚上回不回来", "我刚点了外卖", "这题好难啊",
    "兄弟等我一下", "喂妈我等会给你回电话", "帮我拿下快递", "我在开会呢",
    "嗯对对你说的对", "好好好我知道了", "行行行可以可以", "哈哈哈哈笑死我了",
    "你中午吃什么", "我先去接个电话", "等一下我喝口水", "外边怎么这么吵",
    "你那边信号不好", "喂喂喂听得到吗", "我耳机好像坏了", "怎么没声音啊",
    "稍等我看看设备", "是不是麦克风没开", "我这边有点回音", "你说话有点卡",
    "刚才断了一下", "现在好了吗", "喂你还在吗", "怎么不说话了",
    "然后呢然后呢", "那个那个那个", "就是就是就是", "啊对对对",
    "嗯嗯嗯", "哦哦哦哦", "呃呃呃呃", "啊啊啊", "哎哎哎", "唔唔唔",
    "那个什么来着", "啊我忘了", "等会儿等会儿", "先这样吧", "我看看啊",
    "测试一下麦克风", "一二三四五", "喂喂测试测试", "声音大一点", "我调一下音量",
    "怎么突然没声了", "是不是网断了", "我重新连一下", "刚才卡住不动了",
    "你那边能听到我吗", "我这边环境有点吵", "现在可以了吗", "嗯可以了",
    "哎哟喂", "哎呀", "我去", "天哪", "我的妈呀", "好家伙",
    "算了算了", "随便吧", "都行", "没关系", "无所谓", "怎么说呢",
    "这个嘛", "那个嘛", "嗯怎么说", "反正就这样", "大概吧", "也许吧",
]

UNCERTAIN_SEEDS = [
    "这个我看看", "我看看啊", "等我想想", "这个怎么说呢",
    "好像是这样的", "差不多吧", "应该是吧", "可能吧", "我也说不好",
    "这个不太确定", "那个怎么说", "嗯我想一下", "就是那种感觉", "反正就那样吧",
    "那个啥来着", "我忘了那个词", "这个这个叫什么", "嗯然后呢", "让我组织一下语言",
    "等一下我想想怎么说", "这个嘛我想一下", "嗯让我回忆一下", "大概是这样吧",
    "应该是那个意思", "我也记不太清了", "可能是吧", "这个我得想想", "我理一下思路",
    "嗯稍等", "让我缓一下", "这个有点难说", "我想想啊", "呃怎么讲呢",
    "我也不太确定", "这个说不准", "看情况吧", "好像有印象", "有点忘了",
    "让我捋一捋", "嗯容我想想", "这个我得琢磨琢磨", "我回忆一下", "大概就是那个意思",
    "好像有这么回事", "我一时想不起来", "这个我记不太清", "呃那个词叫什么", "让我再想想",
    "我顺一下思路", "这个我还没想好怎么说", "嗯我理一下", "好像是那样子", "应该是差不多",
    "我也不太清楚诶", "这个得想一下", "让我组织下语言", "那个我有点忘了", "嗯大概吧",
]

# 口语化 / ASR 风格增强
ASR_FILLERS = ["嗯", "啊", "呃", "那个", "就是", "嗯那个", "啊就是"]
HOMOPHONE_PAIRS = [
    ("的", "得"), ("在", "再"), ("做", "作"), ("是", "事"), ("那", "哪"),
    ("有", "又"), ("以", "已"), ("做", "做"), ("和", "合"), ("向", "像"),
]
REPEAT_WORDS = ["我", "这个", "然后", "就是", "我们", "项目", "那个"]


def _norm(text: str) -> str:
    return re.sub(r"[\s，。！？、,.!?;；:：\"'“”‘’（）()\[\]【】<>《》\-—~…·]+", "", text or "")


def _augment_asr(text: str, rng: random.Random) -> str:
    """模拟 ASR 转写风格：去标点、加口头禅、重复词、少量同音错字。"""
    out = re.sub(r"[，。！？、,.!?;；:：\"'“”‘’（）()]+", "", text).strip()
    if rng.random() < 0.6:
        out = rng.choice(ASR_FILLERS) + out
    if rng.random() < 0.4:
        out = out + rng.choice(["啊", "吧", "呢", "呀"])
    if rng.random() < 0.35 and len(out) > 4:
        pos = rng.randint(0, max(0, len(out) - 2))
        w = rng.choice(REPEAT_WORDS)
        out = out[:pos] + w + w + out[pos:]
    if rng.random() < 0.3 and len(out) > 6:
        for a, b in rng.sample(HOMOPHONE_PAIRS, 2):
            if a != b and a in out and rng.random() < 0.5:
                out = out.replace(a, b, 1)
    return out


def _load_seed_texts() -> tuple[list[str], list[str]]:
    """读取现有训练脚本中的种子，保持单一事实来源。"""
    src = (ROOT / "scripts" / "train_answer_guard_model.py").read_text(encoding="utf-8")
    ns: dict = {}
    # 仅提取样本常量，避免执行主流程
    for name in ("VALID_SAMPLES", "NOISE_SAMPLES"):
        m = re.search(rf"{name}\s*=\s*(\[[\s\S]*?\n\])", src)
        if m:
            ns[name] = eval(m.group(1), {"__builtins__": {}})  # noqa: S307 项目内受控文件
    valid = list(ns.get("VALID_SAMPLES", VALID_SEEDS))
    noise = list(ns.get("NOISE_SAMPLES", NOISE_SEEDS))
    return valid, noise


def _load_chinese_interview(limit: int = 520) -> list[str]:
    path = RAW / "chinese_interview" / "Chinese_interview_large.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []
    out = []
    for item in data:
        ans = (item.get("output") or "").strip()
        if 15 <= len(ans) <= 220 and not ans.startswith(("```", "http")):
            out.append(ans)
    # 均匀抽样保证多样性
    rng = random.Random(SEED)
    rng.shuffle(out)
    return out[:limit]


def _load_lccc(limit: int = 260) -> list[str]:
    texts: list[str] = []
    for fname in ("lccc_base_test.jsonl.gz", "lccc_base_valid.jsonl.gz"):
        path = RAW / "lccc" / fname
        if not path.exists():
            continue
        try:
            with gzip.open(path, "rt", encoding="utf-8") as f:
                for line in f:
                    try:
                        utts = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    for u in utts:
                        t = re.sub(r"\s+", "", str(u)).strip()
                        if 4 <= len(t) <= 22 and not re.search(r"[A-Za-z0-9]{4,}", t):
                            texts.append(t)
        except Exception:  # noqa: BLE001
            continue
    rng = random.Random(SEED)
    rng.shuffle(texts)
    # 去重后抽样
    seen: set[str] = set()
    out: list[str] = []
    for t in texts:
        n = _norm(t)
        if n and n not in seen:
            seen.add(n)
            out.append(t)
        if len(out) >= limit:
            break
    return out


# ---------- 独立人工测试集（不参与训练） ----------
# (subset, label, text)
TEST_INDEPENDENT: list[tuple[str, str, str]] = [
    # 规则可定论：长有效回答
    ("rule_clear", "valid", "我在实习里用 FastAPI 写过工单接口，请求参数用 Pydantic 校验，出错会返回明确的字段提示。"),
    ("rule_clear", "valid", "项目里我负责把商品搜索从数据库模糊查询改成 Elasticsearch 索引，平均响应时间降到了 120 毫秒。"),
    ("rule_clear", "valid", "Redis 缓存击穿我是用互斥锁加逻辑过期解决的，热点 key 的过期时间也做了随机化。"),
    ("rule_clear", "valid", "当时排查一个内存泄漏，用 jmap 导出了堆快照，最后发现是静态集合一直持有对象。"),
    ("rule_clear", "valid", "我对 RAG 的理解是先离线切片建索引，查询时做混合检索再重排，最后把引用一起交给模型。"),
    ("rule_clear", "valid", "写单元测试的时候我会把外部依赖 mock 掉，重点覆盖异常分支和边界输入。"),
    ("rule_clear", "valid", "这个项目前端是 Vue3 加 Element Plus，我用组合式函数把通话状态和音频逻辑拆开了。"),
    ("rule_clear", "valid", "消息队列消费失败会进死信队列，我加了一个定时任务做补偿重试。"),
    ("rule_clear", "valid", "我做过一次慢查询优化，先看执行计划，发现联合索引的顺序不对，调整后扫描行数降了一个数量级。"),
    ("rule_clear", "valid", "并发这块我了解线程池的核心参数，也处理过因为队列打满导致的拒绝策略问题。"),
    ("rule_clear", "valid", "部署的时候我用 Docker Compose 起服务，Nginx 配了反向代理和 WebSocket 转发。"),
    ("rule_clear", "valid", "数据库事务隔离级别我比较熟悉，线上遇到过一个幻读的场景，最后用间隙锁加唯一约束解决的。"),
    ("rule_clear", "valid", "我的毕业设计做了一个校园二手交易平台，后端用 Spring Boot，前端用 Vue。"),
    ("rule_clear", "valid", "模型输出我都会做结构化校验，校验失败就重试，最多重试两次防止死循环。"),
    ("rule_clear", "valid", "压测的时候 QPS 上不去，后来定位到是数据库连接池太小，调大之后吞吐翻了一倍。"),
    ("rule_clear", "valid", "我对 TCP 三次握手的理解是客户端先发 SYN，服务端回 SYN ACK，客户端再回 ACK。"),
    ("rule_clear", "valid", "项目里我实现了文件分片上传，断点续传用 Redis 记录已经上传的分片编号。"),
    ("rule_clear", "valid", "接口鉴权我用的是 JWT，token 放在请求头里，过期之后用 refresh token 换新的。"),
    ("rule_clear", "valid", "日志这块我接入了统一的日志收集，按 traceId 串联一次请求的完整链路。"),
    ("rule_clear", "valid", "我做过一个语音转写的功能，前端用 AudioWorklet 采集 PCM 帧，再通过 WebSocket 发给服务端。"),
    ("rule_clear", "valid", "如果让我设计一个秒杀系统，我会先做库存预热，再用 Redis 扣减，最后异步落库。"),
    ("rule_clear", "valid", "我熟悉 Git 的分支管理，平时用 feature 分支开发，合并前会先 rebase 再提 PR。"),
    ("rule_clear", "valid", "这个功能我是在课余时间自己查文档做的，大概花了一个星期把最小版本跑通。"),
    ("rule_clear", "valid", "算法题我一般先写暴力解，再考虑用哈希表或者双指针把时间复杂度降下来。"),
    # 规则可定论：明显噪声
    ("rule_clear", "noise", "嗯嗯嗯嗯嗯嗯嗯嗯嗯嗯"),
    ("rule_clear", "noise", "啊啊啊啊啊啊啊"),
    ("rule_clear", "noise", "哦哦哦哦哦"),
    ("rule_clear", "noise", "呃呃呃呃呃"),
    ("rule_clear", "noise", "怎么又没声音了"),
    ("rule_clear", "noise", "喂能听到吗"),
    ("rule_clear", "noise", "怎么说着说着就停了"),
    ("rule_clear", "noise", "测试测试麦克风"),
    ("rule_clear", "noise", "怎么不播了呀"),
    ("rule_clear", "noise", "我这边听不到声音"),
    ("rule_clear", "noise", "是不是断网了"),
    ("rule_clear", "noise", "怎么卡住不动了"),
    ("rule_clear", "noise", "你还在吗喂"),
    ("rule_clear", "noise", "诶？？"),
    ("rule_clear", "noise", "哦？？？"),
    ("rule_clear", "noise", "什么呀"),
    # 边界样本（规则无法定论：4-11 字且无技术关键词，或短中性）
    ("boundary", "valid", "我主要负责后端开发"),
    ("boundary", "valid", "这个项目是我独立完成的"),
    ("boundary", "valid", "我之前做过类似的系统"),
    ("boundary", "valid", "我觉得应该先做需求分析"),
    ("boundary", "valid", "我平时比较喜欢写代码"),
    ("boundary", "valid", "我在学校实验室待过一年"),
    ("boundary", "valid", "我上次实习做的是测试"),
    ("boundary", "valid", "我的思路是先跑通最小版本"),
    ("boundary", "valid", "我一般会先看官方文档"),
    ("boundary", "valid", "这个功能我写过一半"),
    ("boundary", "valid", "我选这个方案是因为简单"),
    ("boundary", "valid", "我最近在看分布式的书"),
    ("boundary", "valid", "我负责的那块已经上线了"),
    ("boundary", "valid", "我平时用命令行比较多"),
    ("boundary", "valid", "我习惯先写测试再改代码"),
    ("boundary", "valid", "这个我做过一次，还行"),
    ("boundary", "valid", "我当时是自己查资料解决的"),
    ("boundary", "valid", "我觉得团队协作更重要"),
    ("boundary", "valid", "我本科是计算机专业的"),
    ("boundary", "valid", "我大概做了一个月左右"),
    ("boundary", "noise", "今天中午吃什么呀"),
    ("boundary", "noise", "你等我一下啊"),
    ("boundary", "noise", "我这边有点吵"),
    ("boundary", "noise", "刚才是谁在说话"),
    ("boundary", "noise", "哎呀算了算了"),
    ("boundary", "noise", "今天好累啊不想动"),
    ("boundary", "noise", "然后就是然后那个"),
    ("boundary", "noise", "那个这个那个这个"),
    ("boundary", "noise", "喂你先等一下"),
    ("boundary", "noise", "我蓝牙耳机连不上"),
    ("boundary", "noise", "你声音大一点"),
    ("boundary", "noise", "刚才突然断了一下"),
    ("boundary", "noise", "信号不太好啊"),
    ("boundary", "noise", "等我喝口水先"),
    ("boundary", "noise", "我妈叫我吃饭"),
    ("boundary", "uncertain", "那你还有时间一个星期"),
    ("boundary", "uncertain", "这个我看看啊"),
    ("boundary", "uncertain", "让我想一下怎么说"),
    ("boundary", "uncertain", "嗯那个什么来着"),
    ("boundary", "uncertain", "应该是那个意思吧"),
    ("boundary", "uncertain", "我记不太清楚了"),
    ("boundary", "uncertain", "大概就是这样吧"),
    ("boundary", "uncertain", "呃这个怎么讲"),
    ("boundary", "uncertain", "这个我得组织一下"),
    ("boundary", "uncertain", "好像是这么个意思"),
    ("boundary", "uncertain", "我先理一下思路"),
    ("boundary", "uncertain", "等一下我想想"),
    # 易误杀边界：含设备/环境词但实际在作答
    ("misclassify_trap", "valid", "项目里用户反馈听不到声音，我排查后发现是浏览器没有授权麦克风。"),
    ("misclassify_trap", "valid", "做实时语音的时候播报中断过，我把播放改成队列后解决。"),
    ("misclassify_trap", "valid", "压测时服务卡住了，最后定位是连接池没释放。"),
    ("misclassify_trap", "valid", "之前页面没反应，我查下来是请求超时时间没配。"),
    ("misclassify_trap", "valid", "有一次线上断网重连失败，我补了指数退避重试。"),
    ("misclassify_trap", "valid", "录音功能偶尔没声音，原因是采样率前后端不一致。"),
    ("misclassify_trap", "valid", "视频会议项目里处理过卡顿，主要是码率自适应没做好。"),
    ("misclassify_trap", "valid", "我们的语音助手有回音问题，后来加了回声消除模块。"),
    ("misclassify_trap", "valid", "测试环境声音太小，排查是音量增益配置的问题。"),
    ("misclassify_trap", "valid", "这个接口之前一直没反应，我加了熔断和超时降级。"),
    ("misclassify_trap", "valid", "用户说听不见播报，我检查后发现是音频格式不兼容。"),
    ("misclassify_trap", "valid", "我在项目里处理过断线重连，用状态机保证消息不丢。"),
    ("misclassify_trap", "valid", "服务偶尔卡死，我加了健康检查和自动重启。"),
    ("misclassify_trap", "valid", "之前测试麦克风没声音，是因为静音开关没打开。"),
    ("misclassify_trap", "valid", "页面卡顿的问题我用虚拟列表优化了渲染。"),
    ("misclassify_trap", "valid", "有一次语音识别断开了，我记录日志定位到网络抖动。"),
    ("misclassify_trap", "valid", "我们做过设备兼容，处理了不同浏览器录音没声音的情况。"),
    ("misclassify_trap", "valid", "数据库连接断过，我加了连接池保活和重连机制。"),
    ("misclassify_trap", "valid", "这个模块偶尔没响应，后来发现是死锁导致的。"),
    ("misclassify_trap", "valid", "我处理过播放卡顿，主要是缓冲队列积压。"),
    # 显式短回答
    ("explicit_short", "valid", "不会"),
    ("explicit_short", "valid", "不知道"),
    ("explicit_short", "valid", "不清楚"),
    ("explicit_short", "valid", "没准备"),
    ("explicit_short", "valid", "跳过"),
    ("explicit_short", "valid", "不太会"),
    ("explicit_short", "valid", "没思路"),
    ("explicit_short", "valid", "答不上来"),
    ("explicit_short", "valid", "这个我不会"),
    ("explicit_short", "valid", "这块我没接触过"),
    ("explicit_short", "valid", "我确实不知道"),
    ("explicit_short", "valid", "这个我答不上来"),
    ("explicit_short", "valid", "没有准备过"),
    ("explicit_short", "valid", "不太了解"),
    ("explicit_short", "valid", "不会做"),
    # 不确定短片段
    ("uncertain", "uncertain", "嗯我想一下啊"),
    ("uncertain", "uncertain", "这该怎么说呢"),
    ("uncertain", "uncertain", "好像是吧"),
    ("uncertain", "uncertain", "可能吧应该是"),
    ("uncertain", "uncertain", "差不多是这样"),
    ("uncertain", "uncertain", "我也说不太准"),
    ("uncertain", "uncertain", "这个我拿不准"),
    ("uncertain", "uncertain", "那得看情况"),
    ("uncertain", "uncertain", "嗯接下来呢"),
    ("uncertain", "uncertain", "那个怎么讲来着"),
    ("uncertain", "uncertain", "让我缓一缓"),
    ("uncertain", "uncertain", "反正差不多那样"),
    ("uncertain", "uncertain", "好像是这么回事"),
    ("uncertain", "uncertain", "应该差不多吧"),
    ("uncertain", "uncertain", "我也不太记得了"),
]


def _make_rows() -> tuple[list[dict], list[dict], list[dict]]:
    rng = random.Random(SEED)
    valid_seed, noise_seed = _load_seed_texts()
    ext_answers = _load_chinese_interview(limit=520)
    ext_chitchat = _load_lccc(limit=260)

    # ---- train / val 原始池 ----
    train: list[dict] = []
    val: list[dict] = []

    def add(split: list[dict], text: str, label: str, source: str) -> None:
        t = (text or "").strip()
        if not t:
            return
        split.append({"text": t, "label": label, "source": source})

    # 1) 种子
    for t in valid_seed:
        add(train, t, "valid", "seed")
    for t in noise_seed:
        add(train, t, "noise", "seed")
    # 种子增强到 train / val
    for t in valid_seed:
        add(train, _augment_asr(t, rng), "valid", "seed_asr_aug")
        if rng.random() < 0.4:
            add(val, _augment_asr(t, rng), "valid", "seed_asr_aug")
    for t in noise_seed[:35]:
        add(train, t + rng.choice(FILLER_SUFFIX), "noise", "seed_aug")
        add(train, rng.choice(FILLER_PREFIX) + t, "noise", "seed_aug")
        if rng.random() < 0.3:
            add(val, t + rng.choice(FILLER_SUFFIX), "noise", "seed_aug")

    # 2) 外部面试回答（valid）
    for i, t in enumerate(ext_answers):
        target = train if i % 6 != 0 else val
        add(target, t, "valid", "chinese_interview")
        if i % 2 == 0:
            add(target, _augment_asr(t, rng), "valid", "chinese_interview_asr_aug")

    # 3) 外部 LCCC 短闲聊（noise）
    for i, t in enumerate(ext_chitchat):
        target = train if i % 6 != 0 else val
        add(target, t, "noise", "lccc_chitchat")

    # 4) 合成 valid 短回答 / 易误杀
    for t in SHORT_VALID:
        add(train, t, "valid", "synthetic")
        add(train, _augment_asr(t, rng), "valid", "synthetic_aug")
        if rng.random() < 0.35:
            add(val, t, "valid", "synthetic")
    for t in SHORT_VALID_OPINION:
        add(train, t, "valid", "synthetic")
        add(train, _augment_asr(t, rng), "valid", "synthetic_aug")
        if rng.random() < 0.4:
            add(val, t, "valid", "synthetic")
    # 显式短回答变体（不会/不知道/没接触类）统一判 valid，避免误杀
    for t in EXPLICIT_SHORT_VARIANTS:
        add(train, t, "valid", "synthetic_explicit_short")
        add(train, _augment_asr(t, rng), "valid", "synthetic_explicit_short_aug")
        if rng.random() < 0.4:
            add(val, t, "valid", "synthetic_explicit_short")
    for t in TRAP_VALID:
        add(train, t, "valid", "synthetic_trap")
        add(train, _augment_asr(t, rng), "valid", "synthetic_trap_aug")
        if rng.random() < 0.35:
            add(val, t, "valid", "synthetic_trap")

    # 5) 合成 noise
    for t in NOISE_SYNTHETIC:
        add(train, t, "noise", "synthetic")
        if rng.random() < 0.5:
            add(train, t + rng.choice(FILLER_SUFFIX), "noise", "synthetic_aug")
        if rng.random() < 0.3:
            add(val, t, "noise", "synthetic")
    # 语气词串与重复噪声
    fillers = ["嗯", "啊", "哦", "呃", "额", "唔", "哎", "诶"]
    for _ in range(120):
        n = rng.randint(2, 10)
        s = "".join(rng.choice(fillers) for _ in range(n))
        add(train if rng.random() < 0.85 else val, s, "noise", "synthetic_filler")
    for w in ["然后", "就是", "那个", "这个", "嗯嗯", "啊啊", "我我"]:
        for _ in range(4):
            add(train, w * rng.randint(2, 4), "noise", "synthetic_repeat")
    # 设备/环境抱怨变体
    for _ in range(60):
        a = rng.choice(["怎么", "是不是", "为什么", "喂", "诶", ""])
        b = rng.choice(["没声音了", "听不到", "卡住了", "断网了", "没反应", "有回音", "声音太小", "停住了"])
        c = rng.choice(["", "啊", "呀", "呢", "？"])
        add(train if rng.random() < 0.85 else val, f"{a}{b}{c}", "noise", "synthetic_meta")

    # 6) 合成 uncertain
    for t in UNCERTAIN_SEEDS:
        add(train, t, "uncertain", "synthetic")
        if rng.random() < 0.4:
            add(val, t, "uncertain", "synthetic")
    for _ in range(200):
        a = rng.choice(["嗯", "呃", "那个", "这个", "就是", "啊", ""])
        b = rng.choice([
            "我想想", "怎么说呢", "好像是这样", "不太确定", "记不清了", "看一下", "等一下",
            "什么来着", "让我回忆一下", "我理一下", "有点忘了", "大概是吧", "说不准",
            "我琢磨琢磨", "得想想", "那个词叫什么", "好像有印象", "我想一想",
        ])
        c = rng.choice(["", "啊", "吧", "呢"])
        add(train if rng.random() < 0.82 else val, a + b + c, "uncertain", "synthetic_uncertain")

    # ---- 去重 + 打散 ----
    def dedup(rows: list[dict]) -> list[dict]:
        seen: set[str] = set()
        out = []
        for r in rows:
            n = _norm(r["text"])
            if len(n) < 1 or n in seen:
                continue
            seen.add(n)
            out.append(r)
        return out

    train = dedup(train)
    val = dedup(val)
    # 防止 val 与 train 重叠
    train_keys = {_norm(r["text"]) for r in train}
    val = [r for r in val if _norm(r["text"]) not in train_keys]
    rng.shuffle(train)
    rng.shuffle(val)

    # ---- 独立人工测试集 ----
    test: list[dict] = []
    seen_test: set[str] = set()
    val_keys = {_norm(r["text"]) for r in val}
    all_train_keys = {_norm(r["text"]) for r in train}
    dropped = []
    for subset, label, text in TEST_INDEPENDENT:
        n = _norm(text)
        if n in seen_test:
            dropped.append(("duplicate", text))
            continue
        if n in all_train_keys or n in val_keys:
            dropped.append(("overlap", text))
            continue
        seen_test.add(n)
        test.append({"text": text, "label": label, "source": "handwritten", "subset": subset})
    if dropped:
        print(f"[warn] test_independent 丢弃 {len(dropped)} 条：{dropped[:10]}")
    return train, val, test


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def main() -> int:
    train, val, test = _make_rows()
    OUT.mkdir(parents=True, exist_ok=True)
    _write_jsonl(OUT / "train.jsonl", train)
    _write_jsonl(OUT / "val.jsonl", val)
    _write_jsonl(OUT / "test_independent.jsonl", test)

    def dist(rows: list[dict]) -> str:
        counts: dict[str, int] = {}
        for r in rows:
            counts[r["label"]] = counts.get(r["label"], 0) + 1
        return str(dict(sorted(counts.items())))

    print(f"train={len(train)} {dist(train)}")
    print(f"val={len(val)} {dist(val)}")
    print(f"test_independent={len(test)} {dist(test)}")
    from collections import Counter
    print("test subsets:", dict(Counter(r["subset"] for r in test)))
    print("train sources:", dict(Counter(r["source"] for r in train)))

    sources_md = """# 回答守卫数据集来源说明

生成脚本：`scripts/build_answer_guard_dataset.py`（固定随机种子 42，可复现）。

## 划分

| 文件 | 用途 | 说明 |
|---|---|---|
| `data/processed/answer_guard/train.jsonl` | 训练 | 种子 + 外部 + 合成，按来源字段 `source` 区分 |
| `data/processed/answer_guard/val.jsonl` | 验证 | 与 train 去重隔离 |
| `data/processed/answer_guard/test_independent.jsonl` | 独立测试 | 人工编写，不参与训练；字段 `subset` 标识子集 |

## 外部数据源

| 数据源 | 许可 | 下载日期 | 原始文件 | 用途 |
|---|---|---|---|---|
| Chinese_interview_large（https://huggingface.co/datasets/zhangjun640/Chinese_interview_large） | MIT | 2026-12-27 | `data/raw/answer_guard/chinese_interview/Chinese_interview_large.json` | valid 面试回答正例（含 ASR 风格增强） |
| LCCC（https://huggingface.co/datasets/silver/lccc） | MIT | 2026-12-27 | `data/raw/answer_guard/lccc/lccc_base_test.jsonl.gz`、`lccc_base_valid.jsonl.gz` | noise 短闲聊片段 |

## 标注口径

- `valid`：确实在作答（含答错、答得浅、跑题、口头禅、显式短回答“不会/不知道/跳过”）；
- `noise`：明显非作答（纯语气词、重复噪声、设备/环境抱怨、背景闲聊碎片）；
- `uncertain`：短中性、语义不足以判断是否在作答。
"""
    (OUT / "SOURCES.md").write_text(sources_md, encoding="utf-8")
    print("saved:", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
