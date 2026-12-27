# -*- coding: utf-8 -*-
"""训练实时通话回答守卫的轻量文本分类模型（字符 n-gram TF-IDF + 逻辑回归）。

产物：server/app/resources/answer_guard_model.joblib
评估：outputs/answer_guard_metrics.csv
说明：模型仅用于规则边界样本的“是否有效作答”判断，不评价回答质量、不改写原文。
"""

from __future__ import annotations

import csv
import random
import sqlite3
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "app.db"
OUT_MODEL = ROOT / "server" / "app" / "resources" / "answer_guard_model.joblib"
OUT_METRICS = ROOT / "outputs" / "answer_guard_metrics.csv"

VALID_SAMPLES = [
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

NOISE_SAMPLES = [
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

NOISE_AUGMENTS = [
    "{x}呀", "{x}啊", "{x}呢", "{x}吧", "嗯{x}", "啊{x}", "{x}{x}",
]


def load_db_valid_samples() -> list[str]:
    if not DB.exists():
        return []
    try:
        conn = sqlite3.connect(str(DB))
        rows = conn.execute(
            "SELECT answer_text FROM interview_turns WHERE COALESCE(skipped,0)=0"
            " AND length(trim(COALESCE(answer_text,''))) >= 12 ORDER BY id DESC LIMIT 120"
        ).fetchall()
        conn.close()
    except sqlite3.Error:
        return []
    out = []
    for (text,) in rows:
        t = (text or "").strip()
        if not t or t.startswith("（") or "怎么不播" in t or "没声音" in t:
            continue
        out.append(t[:300])
    return out


def build_dataset() -> tuple[list[str], list[str]]:
    rng = random.Random(42)
    valid = list(VALID_SAMPLES) + load_db_valid_samples()
    # 有效样本增强：保留前 20 字左右的短回答形态，覆盖“4-11 字边界”
    extra_valid = []
    for s in valid[:40]:
        if len(s) > 10:
            extra_valid.append(s[: rng.randint(8, min(20, len(s)))])
    valid += extra_valid
    noise = list(NOISE_SAMPLES)
    for s in NOISE_SAMPLES[:25]:
        for tpl in NOISE_AUGMENTS[:3]:
            noise.append(tpl.format(x=s))
    # 噪声重复增强
    noise += [n * 2 for n in NOISE_SAMPLES[:15]]
    rng.shuffle(valid)
    rng.shuffle(noise)
    return valid, noise


def main() -> int:
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.metrics import accuracy_score, classification_report, confusion_matrix
    from sklearn.model_selection import train_test_split
    from sklearn.pipeline import Pipeline
    import joblib

    valid, noise = build_dataset()
    X = valid + noise
    y = ["valid"] * len(valid) + ["noise"] * len(noise)
    X_train, X_test, y_train, y_test = train_test_split(
        X, y, test_size=0.2, random_state=42, stratify=y
    )
    model = Pipeline([
        ("tfidf", TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 4), max_features=30000, sublinear_tf=True)),
        ("clf", LogisticRegression(max_iter=1000, C=2.0, class_weight="balanced")),
    ])
    model.fit(X_train, y_train)
    pred = model.predict(X_test)
    acc = accuracy_score(y_test, pred)
    report = classification_report(y_test, pred, digits=3, output_dict=True)
    print(f"train={len(X_train)} test={len(X_test)} accuracy={acc:.3f}")
    print(classification_report(y_test, pred, digits=3))
    print("confusion matrix:", confusion_matrix(y_test, pred, labels=["valid", "noise"]).tolist())
    OUT_MODEL.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(model, OUT_MODEL)
    print("saved model:", OUT_MODEL, OUT_MODEL.stat().st_size, "bytes")
    OUT_METRICS.parent.mkdir(parents=True, exist_ok=True)
    with OUT_METRICS.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["label", "precision", "recall", "f1-score", "support"])
        for label in ("valid", "noise"):
            r = report[label]
            w.writerow([label, round(r["precision"], 4), round(r["recall"], 4), round(r["f1-score"], 4), int(r["support"])])
        w.writerow(["accuracy", "", "", round(acc, 4), len(y_test)])
    print("saved metrics:", OUT_METRICS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
