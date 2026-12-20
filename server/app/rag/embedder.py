# -*- coding: utf-8 -*-
"""Embedding 服务（SubTask 11.1；P1-4 可插拔 Provider）。

- 默认 DashScope text-embedding-v3（OpenAI 兼容端点），批量 10 条/次，失败重试；
- Provider 抽象：EmbeddingProvider + 注册表，环境变量 EMBED_PROVIDER 切换实现，
  EMBED_MODEL / EMBED_URL 覆盖模型与地址；新增实现只需 register_embedding_provider；
- 密钥经环境变量 / .env 注入（DASHSCOPE_API_KEY），不记录明文；
- 元数据返回 provider/model/dim/calls/total_tokens/cost，供索引版本与成本统计。
"""

import time
from abc import ABC, abstractmethod
from pathlib import Path

import httpx

from server.app.core.config import get_env, load_dotenv

ROOT = Path(__file__).resolve().parents[3]

EMBED_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings"
EMBED_MODEL = "text-embedding-v3"
BATCH_SIZE = 10
PRICE_PER_M_INPUT = 0.7  # 元/百万 tokens 估算，实际以官网刊例价为准
# 索引元数据版本：embedding 模型/分块策略发生不兼容变更时递增
RAG_INDEX_VERSION = 2


class EmbedError(RuntimeError):
    """嵌入调用失败。"""


class EmbeddingProvider(ABC):
    """Embedding Provider 抽象：屏蔽具体供应商，便于替换模型或本地化。"""

    name = "base"

    def __init__(self, model: str | None = None):
        self.model = model or self.default_model

    @property
    def default_model(self) -> str:
        return EMBED_MODEL

    @abstractmethod
    def embed_batch(self, texts: list[str], *, max_retries: int, timeout: float) -> tuple[list[list[float]], int]:
        """单批嵌入，返回 (向量列表, 计费 tokens)。失败抛 EmbedError。"""

    def close(self) -> None:
        """释放 Provider 持有的网络资源（默认无操作，供复用连接等实现覆盖）。"""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class DashScopeEmbeddingProvider(EmbeddingProvider):
    """DashScope OpenAI 兼容 embeddings 端点实现。"""

    name = "dashscope"

    def __init__(
        self,
        model: str | None = None,
        *,
        url: str | None = None,
        api_key: str | None = None,
    ):
        super().__init__(model)
        self.url = url or get_env("EMBED_URL", EMBED_URL)
        self._explicit_key = api_key
        self._client: httpx.Client | None = None

    @property
    def default_model(self) -> str:
        return get_env("EMBED_MODEL", EMBED_MODEL)

    def _api_key(self) -> str:
        key = self._explicit_key if self._explicit_key is not None else get_env("DASHSCOPE_API_KEY")
        if not key:
            raise EmbedError("未配置 DASHSCOPE_API_KEY")
        return key

    def _http_client(self) -> httpx.Client:
        """延迟创建可复用客户端，同一嵌入任务的多批请求共用连接。"""
        if self._client is None:
            self._client = httpx.Client()
        return self._client

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def embed_batch(self, texts: list[str], *, max_retries: int, timeout: float) -> tuple[list[list[float]], int]:
        api_key = self._api_key()
        headers = {"Authorization": f"Bearer {api_key}"}
        client = self._http_client()
        for attempt in range(max_retries + 1):
            try:
                resp = client.post(
                    self.url,
                    headers=headers,
                    json={"model": self.model, "input": texts},
                    timeout=timeout,
                )
                resp.raise_for_status()
                data = resp.json()
                usage = data.get("usage", {})
                items = sorted(data["data"], key=lambda d: d["index"])
                if len(items) != len(texts):
                    raise EmbedError(f"返回条数不符：{len(items)}/{len(texts)}")
                return [item["embedding"] for item in items], int(usage.get("total_tokens", 0))
            except (httpx.HTTPError, KeyError, ValueError, EmbedError) as exc:
                if attempt == max_retries:
                    raise EmbedError(f"嵌入失败：{exc}") from exc
                time.sleep(1.5 * (attempt + 1))
        raise EmbedError("嵌入失败：重试耗尽")


# 嵌入 Provider 注册表：默认 DashScope；测试或本地模型可注册/切换
_PROVIDERS: dict[str, type[EmbeddingProvider]] = {"dashscope": DashScopeEmbeddingProvider}


def register_embedding_provider(name: str, cls: type[EmbeddingProvider]) -> None:
    if not name or not (isinstance(cls, type) and issubclass(cls, EmbeddingProvider)):
        raise TypeError("注册嵌入 Provider 需要名称与 EmbeddingProvider 子类")
    _PROVIDERS[name] = cls


def available_embedding_providers() -> list[str]:
    return sorted(_PROVIDERS)


def active_provider_name() -> str:
    return get_env("EMBED_PROVIDER", "dashscope") or "dashscope"


def get_embedding_provider(name: str | None = None) -> EmbeddingProvider:
    provider_name = (name or active_provider_name()).strip()
    cls = _PROVIDERS.get(provider_name)
    if cls is None:
        raise EmbedError(f"未注册的嵌入 Provider：{provider_name}（可用：{'、'.join(available_embedding_providers())}）")
    model = get_env("EMBED_MODEL") or None
    return cls(model=model)


def embed_texts(texts: list[str], *, max_retries: int = 2, timeout: float = 60.0) -> tuple[list[list[float]], dict]:
    """批量嵌入，返回 (向量列表, 元数据 dict)。向量顺序与输入一致。

    元数据：provider/model/dim/calls/total_tokens/cost。
    """
    load_dotenv()
    provider = get_embedding_provider()
    try:
        if not texts:
            return [], {
                "provider": provider.name,
                "model": provider.model,
                "dim": 0,
                "calls": 0,
                "total_tokens": 0,
                "cost": 0.0,
            }

        vectors: list[list[float]] = []
        total_tokens = 0
        calls = 0
        for start in range(0, len(texts), BATCH_SIZE):
            batch = texts[start : start + BATCH_SIZE]
            calls += 1
            batch_vectors, tokens = provider.embed_batch(batch, max_retries=max_retries, timeout=timeout)
            vectors.extend(batch_vectors)
            total_tokens += tokens

        meta = {
            "provider": provider.name,
            "model": provider.model,
            "dim": len(vectors[0]) if vectors else 0,
            "calls": calls,
            "total_tokens": total_tokens,
            "cost": estimate_cost(total_tokens, provider.name),
        }
        return vectors, meta
    finally:
        provider.close()


def estimate_cost(total_tokens: int, provider_name: str = "dashscope") -> float:
    """按估算单价折算成本（元）。非 DashScope Provider 默认 0（本地/自建）。"""
    price = PRICE_PER_M_INPUT if provider_name == "dashscope" else 0.0
    return round(total_tokens / 1e6 * price, 4)
