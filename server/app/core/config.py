# -*- coding: utf-8 -*-
"""集中配置读取：.env 加载、环境变量解析与启动自检。

约定：
- 所有配置通过环境变量 / 根目录 .env 注入，不写明文进仓库；
- load_dotenv() 不覆盖已存在的环境变量（外部注入优先）；
- 启动自检只给明确提示，不阻断本地演示（无密钥时确定性功能仍可用）。
"""

import json
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[3]


def load_dotenv() -> None:
    """读取项目根 .env 的 KEY=VALUE；不覆盖已存在的环境变量。"""
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


def get_env(name: str, default: str = "") -> str:
    """读取字符串配置（自动加载 .env，去除首尾空白）。"""
    load_dotenv()
    return os.environ.get(name, default).strip()


def get_bool(name: str, default: bool = False) -> bool:
    """读取布尔开关：1/true/yes/on 为真，0/false/off/no 为假，缺省用 default。"""
    raw = get_env(name, "").lower()
    if not raw:
        return default
    if raw in ("0", "false", "off", "no"):
        return False
    if raw in ("1", "true", "yes", "on"):
        return True
    return default


def get_int(name: str, default: int) -> int:
    """读取整数配置；解析失败回退默认值。"""
    raw = get_env(name, "")
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


# ---------- LLM Provider 路由配置（P1-1 可配置化） ----------

DEFAULT_PROVIDERS: tuple[dict, ...] = (
    {
        "name": "deepseek",
        "url": "https://api.deepseek.com/chat/completions",
        "model": "deepseek-flash",
        "key_env": "DEEPSEEK_API_KEY",
        "supports_thinking": True,
    },
    {
        "name": "dashscope",
        "url": "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
        "model": "qwen-plus",
        "key_env": "DASHSCOPE_API_KEY",
        "supports_thinking": False,
    },
)


def load_llm_providers() -> list[dict]:
    """构建 LLM Provider 路由表（按降级顺序）。

    - 默认：deepseek（主） → dashscope（备），与既有口径一致；
    - 模型与地址覆盖：DEEPSEEK_MODEL / DASHSCOPE_MODEL / DEEPSEEK_BASE_URL / DASHSCOPE_BASE_URL；
    - 调整顺序/裁剪降级链：LLM_PROVIDER_ORDER=deepseek,dashscope（必须为已知名称）；
    - 追加自定义 provider：LLM_PROVIDERS_JSON=[{"name","url","model","key_env","supports_thinking"}]
      （与内置同名时覆盖内置项）。
    """
    load_dotenv()
    providers = {p["name"]: dict(p) for p in DEFAULT_PROVIDERS}

    model_override = {
        "deepseek": get_env("DEEPSEEK_MODEL"),
        "dashscope": get_env("DASHSCOPE_MODEL"),
    }
    base_override = {
        "deepseek": get_env("DEEPSEEK_BASE_URL"),
        "dashscope": get_env("DASHSCOPE_BASE_URL"),
    }
    for name, value in model_override.items():
        if value and name in providers:
            providers[name]["model"] = value
    for name, value in base_override.items():
        if value and name in providers:
            providers[name]["url"] = value.rstrip("/")
            if not providers[name]["url"].endswith("/chat/completions"):
                providers[name]["url"] += "/chat/completions"

    raw_json = get_env("LLM_PROVIDERS_JSON")
    if raw_json:
        try:
            extra = json.loads(raw_json)
        except ValueError:
            extra = []
        if isinstance(extra, list):
            for item in extra:
                if not isinstance(item, dict):
                    continue
                if not all(item.get(k) for k in ("name", "url", "model", "key_env")):
                    continue
                providers[str(item["name"])] = {
                    "name": str(item["name"]),
                    "url": str(item["url"]),
                    "model": str(item["model"]),
                    "key_env": str(item["key_env"]),
                    "supports_thinking": bool(item.get("supports_thinking", False)),
                }

    order_raw = get_env("LLM_PROVIDER_ORDER")
    if order_raw:
        ordered = []
        unknown: list[str] = []
        for name in (part.strip() for part in order_raw.split(",")):
            if not name:
                continue
            if name not in providers:
                if name not in unknown:
                    unknown.append(name)
                continue
            if providers[name] not in ordered:
                ordered.append(providers[name])
        if unknown:
            logger.warning("LLM_PROVIDER_ORDER 含未知 Provider，已忽略：%s", "、".join(unknown))
        if ordered:
            # 严格按 LLM_PROVIDER_ORDER 裁剪降级链，不再自动追加未列出的 Provider
            return ordered
        logger.warning("LLM_PROVIDER_ORDER 未包含任何已知 Provider，回退默认顺序")
    return list(providers.values())


def validate_config() -> list[str]:
    """启动自检：返回需要明确提示的配置风险（不抛异常、不阻断启动）。"""
    warnings: list[str] = []
    if not get_env("DEEPSEEK_API_KEY"):
        warnings.append("未配置 DEEPSEEK_API_KEY：主模型不可用，将尝试降级服务")
    if not get_env("DASHSCOPE_API_KEY"):
        warnings.append("未配置 DASHSCOPE_API_KEY：降级模型与语音/嵌入能力不可用")
    if not get_env("APP_SECRET"):
        warnings.append("未配置 APP_SECRET：登录令牌与实时语音票据共用 data/.app_secret 持久化密钥（建议显式配置以便多端共享）")
    if not [p for p in load_llm_providers() if get_env(p["key_env"])]:
        warnings.append("当前没有任何可用的 LLM Provider 密钥：依赖大模型的接口会报错")
    return warnings
