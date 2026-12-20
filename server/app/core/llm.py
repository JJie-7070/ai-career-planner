# -*- coding: utf-8 -*-
"""LLM 统一封装层（SubTask 3.1，M1 升级）。

调用优先级（CLAUDE.md 约定）：DeepSeek REST 为主，DashScope OpenAI 兼容端点为备。
- 主用 deepseek-flash（V4.1-Flash，legacy 模型名 deepseek-chat 已于 2026-07 废弃）
- 思考模式开关：{"thinking": {"type": enabled/disabled}}；官方默认 enabled，
  轻任务显式 disabled（低延迟），报告生成 enabled（规划质量优先）
- JSON mode 输出 + Pydantic 校验
- 失败重试：每个服务重试 max_retries 次，仍失败切换下一服务
- 幂等请求缓存：llm_cache 表（cache=True 时启用）
- 密钥经环境变量 / .env 注入，不记录明文
- 返回 token 用量元数据，供批量任务成本统计
"""

import hashlib
import json as _json
import sqlite3
import sys
import time
from pathlib import Path

import httpx
from pydantic import BaseModel, ValidationError

from server.app.core.config import get_env, load_dotenv, load_llm_providers  # noqa: E402,F401
from server.app.core.db import db_conn, ensure_llm_cache_table, ensure_llm_calls_table  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]

# 估算单价（元 / 百万 tokens，峰值价），仅用于跑批成本统计，实际以官网刊例价为准
# deepseek-flash 峰值：$0.3/M 输入（缓存未命中）、$1.2/M 输出；非峰时段减半
PRICE_PER_M = {
    "deepseek": {"input": 2.2, "output": 8.6},
    "dashscope": {"input": 0.8, "output": 2.0},
}

# Provider 路由表由配置构建（支持环境变量覆盖模型/地址/顺序与自定义 provider）
PROVIDERS = load_llm_providers()


def reload_providers() -> list[dict]:
    """重新读取环境变量并刷新 PROVIDERS（测试/配置热更新用）。"""
    global PROVIDERS
    PROVIDERS = load_llm_providers()
    return PROVIDERS


def record_llm_call(
    kind: str,
    provider: str = "",
    model: str = "",
    *,
    fallback: bool = False,
    cached: bool = False,
    ok: bool = True,
    latency_s: float = 0.0,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    cost: float = 0.0,
    error: str = "",
) -> None:
    """LLM 调用观测埋点（P2-4）：写入 llm_calls；写入失败不影响主链路。"""
    try:
        with db_conn() as conn:
            ensure_llm_calls_table(conn)
            conn.execute(
                "INSERT INTO llm_calls (kind, provider, model, fallback, cached, ok, latency_s,"
                " prompt_tokens, completion_tokens, cost, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    kind, provider, model, int(bool(fallback)), int(bool(cached)), int(bool(ok)),
                    round(float(latency_s), 3), int(prompt_tokens), int(completion_tokens),
                    round(float(cost), 6), str(error or "")[:300],
                ),
            )
    except sqlite3.Error:
        pass

# ---------- 本地蒸馏模型（M7，Task 12） ----------
# 环境变量开关：ENABLE_LOCAL_DISTILL=1 启用；DISTILL_MODEL_DIR 覆盖模型目录；
# DISTILL_ADAPTER_DIR 指向 LoRA checkpoint（如 outputs/distill_lora/vX/checkpoint-1014）
_local_distill: tuple | None = None
_local_distill_failed = False


def _get_local_distill():
    """懒加载本地学生模型（Qwen2.5-1.5B + 可选 LoRA adapter），失败记录并跳过。"""
    global _local_distill, _local_distill_failed
    if _local_distill is not None:
        return _local_distill
    if _local_distill_failed:
        return None
    try:
        import torch
        from peft import PeftModel
        from transformers import AutoModelForCausalLM, AutoTokenizer

        model_dir = get_env("DISTILL_MODEL_DIR", str(ROOT / "models" / "Qwen2.5-1.5B-Instruct"))
        adapter_dir = get_env("DISTILL_ADAPTER_DIR", "")
        use_gpu = torch.cuda.is_available()
        tokenizer = AutoTokenizer.from_pretrained(model_dir, trust_remote_code=True)
        model = AutoModelForCausalLM.from_pretrained(
            model_dir,
            dtype=torch.bfloat16 if use_gpu else torch.float32,
            device_map="cuda" if use_gpu else "cpu",
            trust_remote_code=True,
        )
        if adapter_dir:
            model = PeftModel.from_pretrained(model, adapter_dir)
        model.eval()
        _local_distill = (tokenizer, model, use_gpu)
        return _local_distill
    except Exception as exc:  # noqa: BLE001 本地模型不可用不阻断线上链路，但保留根因日志
        _local_distill_failed = True
        print(f"[llm] 本地蒸馏模型加载失败，已回退云端 API：{type(exc).__name__}: {exc}", file=sys.stderr)
        return None


def _call_local_distill(messages: list[dict], max_new_tokens: int = 512) -> tuple[str, dict]:
    """本地学生模型贪心生成，返回 (content, usage)。依赖未启用/加载失败抛 LLMError。"""
    if get_env("ENABLE_LOCAL_DISTILL", "") != "1":
        raise LLMError("ENABLE_LOCAL_DISTILL 未启用")
    bundle = _get_local_distill()
    if bundle is None:
        raise LLMError("本地蒸馏模型加载失败")
    import torch

    tokenizer, model, use_gpu = bundle
    text = tokenizer.apply_chat_template(
        messages, tokenize=False, add_generation_prompt=True, enable_thinking=False
    )
    inputs = tokenizer(text, return_tensors="pt").to(model.device)
    with torch.inference_mode():
        output = model.generate(
            **inputs,
            max_new_tokens=max_new_tokens,
            do_sample=False,
            temperature=None,
            top_p=None,
        )
    prompt_tokens = int(inputs["input_ids"].shape[1])
    completion_tokens = int(output.shape[1] - prompt_tokens)
    content = tokenizer.decode(output[0][prompt_tokens:], skip_special_tokens=True)
    return content, {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens}


class LLMError(RuntimeError):
    """所有服务均调用失败时抛出。"""


def _strip_fence(content: str) -> str:
    """去掉模型偶发的 ```json 围栏。"""
    text = content.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text
        if text.endswith("```"):
            text = text[:-3]
    return text.strip()


def _call_provider(
    provider: dict, messages: list[dict], temperature: float, timeout: float, thinking: bool
) -> tuple[str, dict]:
    """单次调用，返回 (content, usage)。失败抛异常。"""
    api_key = get_env(provider["key_env"])
    if not api_key:
        raise LLMError(f"未配置 {provider['key_env']}")
    body: dict = {
        "model": provider["model"],
        "messages": messages,
        "response_format": {"type": "json_object"},
        "temperature": temperature,
    }
    # 思考模式开关：仅支持思考的 provider 下发；思考模式下 temperature 等采样参数会被忽略
    if provider.get("supports_thinking"):
        body["thinking"] = {"type": "enabled" if thinking else "disabled"}
    resp = httpx.post(
        provider["url"],
        headers={"Authorization": f"Bearer {api_key}"},
        json=body,
        timeout=timeout,
    )
    resp.raise_for_status()
    data = resp.json()
    content = data["choices"][0]["message"]["content"]
    usage = data.get("usage", {})
    return content, {
        "prompt_tokens": usage.get("prompt_tokens", 0),
        "completion_tokens": usage.get("completion_tokens", 0),
    }


def _cache_key(
    model: str, thinking: bool, temperature: float, system: str, prompt: str, schema_name: str, local: bool = False
) -> str:
    raw = _json.dumps([model, thinking, temperature, system, prompt, schema_name, local], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _cache_get(key: str) -> tuple[str, dict] | None:
    """命中返回 (content, usage)，未命中返回 None。表缺失/查询异常一律视为未命中。"""
    try:
        with db_conn() as conn:
            row = conn.execute(
                "SELECT content, prompt_tokens, completion_tokens, model FROM llm_cache WHERE cache_key = ?",
                (key,),
            ).fetchone()
    except sqlite3.Error:
        return None
    if not row:
        return None
    return row[0], {"prompt_tokens": row[1], "completion_tokens": row[2], "model": row[3]}


def _cache_put(key: str, content: str, usage: dict, model: str) -> None:
    """缓存写入失败不影响主流程。"""
    try:
        with db_conn() as conn:
            ensure_llm_cache_table(conn)
            conn.execute(
                "INSERT OR REPLACE INTO llm_cache (cache_key, model, content, prompt_tokens, completion_tokens)"
                " VALUES (?, ?, ?, ?, ?)",
                (key, model, content, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)),
            )
    except sqlite3.Error:
        pass


def chat_json(
    prompt: str,
    model_cls: type[BaseModel],
    *,
    system: str = "",
    temperature: float = 0.2,
    max_retries: int = 2,
    timeout: float = 120.0,
    thinking: bool = False,
    cache: bool = False,
    allow_local: bool = False,
) -> tuple[BaseModel, dict]:
    """结构化生成：JSON mode + Pydantic 校验，失败重试并切换备用服务。

    thinking：思考模式开关（报告生成等规划类任务传 True，轻任务默认 False 低延迟）。
    cache：幂等请求缓存开关（同一 模型/思考开关/温度/提示词/Schema 直接复用上次结果）。
    allow_local：允许优先走本地蒸馏模型（ENABLE_LOCAL_DISTILL=1 时生效，失败自动回退 API）。

    返回 (校验后的模型实例, 元数据 dict)：provider/model/latency_s/tokens/attempts/cached。
    """
    load_dotenv()
    messages = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": prompt}
    ]
    key = _cache_key(PROVIDERS[0]["model"], thinking, temperature, system, prompt, model_cls.__name__, allow_local)
    if cache:
        hit = _cache_get(key)
        if hit:
            content, usage = hit
            try:
                parsed = model_cls.model_validate_json(_strip_fence(content))
                record_llm_call(
                    "chat_json",
                    "cache",
                    usage.get("model", PROVIDERS[0]["model"]),
                    cached=True,
                    latency_s=0.0,
                    prompt_tokens=usage["prompt_tokens"],
                    completion_tokens=usage["completion_tokens"],
                )
                return parsed, {
                    "provider": "cache",
                    "model": usage.get("model", PROVIDERS[0]["model"]),
                    "latency_s": 0.0,
                    "prompt_tokens": usage["prompt_tokens"],
                    "completion_tokens": usage["completion_tokens"],
                    "attempts": 0,
                    "cached": True,
                }
            except (ValidationError, ValueError):
                pass  # 缓存内容与新 Schema 不兼容时回退到实时调用
    if allow_local:
        # 本地蒸馏模型优先（零 API 成本、无网络依赖）；任何异常回退到云端 API
        try:
            start = time.perf_counter()
            content, usage = _call_local_distill(messages)
            parsed = model_cls.model_validate_json(_strip_fence(content))
            latency = round(time.perf_counter() - start, 2)
            record_llm_call(
                "local_distill", "local-distill", "Qwen2.5-1.5B-Instruct-LoRA",
                latency_s=latency, prompt_tokens=usage["prompt_tokens"],
                completion_tokens=usage["completion_tokens"],
            )
            return parsed, {
                "provider": "local-distill",
                "model": "Qwen2.5-1.5B-Instruct-LoRA",
                "latency_s": latency,
                "prompt_tokens": usage["prompt_tokens"],
                "completion_tokens": usage["completion_tokens"],
                "attempts": 1,
                "cached": False,
            }
        except (LLMError, ValidationError, ValueError, KeyError, IndexError) as exc:
            record_llm_call(
                "local_distill", "local-distill", "Qwen2.5-1.5B-Instruct-LoRA",
                ok=False, latency_s=round(time.perf_counter() - start, 2), error=str(exc),
            )
            print(f"[llm] 本地蒸馏推理失败，回退云端 API：{type(exc).__name__}: {exc}", file=sys.stderr)
            # 静默回退：本地不可用时保持线上行为不变
    last_error: Exception | None = None
    attempts = 0
    for idx, provider in enumerate(PROVIDERS):
        if idx > 0:
            print(
                f"[llm] 主服务不可用，切换降级服务 {provider['name']}/{provider['model']}：{last_error}",
                file=sys.stderr,
            )
        for retry in range(max_retries + 1):
            attempts += 1
            start = time.perf_counter()
            try:
                content, usage = _call_provider(provider, messages, temperature, timeout, thinking)
                parsed = model_cls.model_validate_json(_strip_fence(content))
                if cache:
                    _cache_put(key, content, usage, provider["model"])
                latency = round(time.perf_counter() - start, 2)
                record_llm_call(
                    "chat_json", provider["name"], provider["model"],
                    fallback=idx > 0, latency_s=latency,
                    prompt_tokens=usage["prompt_tokens"],
                    completion_tokens=usage["completion_tokens"],
                    cost=estimate_cost(usage["prompt_tokens"], usage["completion_tokens"], provider["name"]),
                )
                return parsed, {
                    "provider": provider["name"],
                    "model": provider["model"],
                    "fallback": idx > 0,
                    "latency_s": latency,
                    "prompt_tokens": usage["prompt_tokens"],
                    "completion_tokens": usage["completion_tokens"],
                    "attempts": attempts,
                    "cached": False,
                }
            except (httpx.HTTPError, KeyError, IndexError, ValidationError, ValueError, LLMError) as exc:
                last_error = exc
                if retry < max_retries:
                    time.sleep(1.5 * (retry + 1))
    record_llm_call("chat_json", ok=False, error=f"{type(last_error).__name__}: {last_error}")
    raise LLMError(f"全部服务重试后仍失败：{last_error}") from last_error


def _build_tool_body(
    provider: dict,
    messages: list[dict],
    tools: list[dict],
    temperature: float,
    max_tokens: int | None,
) -> dict:
    """工具调用请求体：仅对支持思考开关的 provider 下发 thinking 字段。"""
    body: dict = {
        "model": provider["model"],
        "messages": messages,
        "tools": tools,
        "tool_choice": "auto",
        "temperature": temperature,
    }
    if provider.get("supports_thinking"):
        body["thinking"] = {"type": "disabled"}
    if max_tokens:
        body["max_tokens"] = max_tokens
    return body


def chat_with_tools(
    messages: list[dict],
    tools: list[dict],
    *,
    temperature: float = 0.0,
    timeout: float = 60.0,
    max_tokens: int | None = None,
) -> tuple[dict, dict]:
    """工具调用生成（Agent 循环专用）：deepseek-flash 为主，失败后降级 DashScope qwen-plus。

    降级口径：主服务重试 3 次仍失败才切换降级服务，同一请求只由单个模型完成；
    usage 记录实际 provider/model/fallback，服务端日志留痕，不做不记录来源的静默切换。
    工具调用分支不带 response_format（与 JSON mode 互斥）；thinking 仅对支持该开关的 provider 下发。

    返回 (assistant message dict, usage dict)：message 含 content 或 tool_calls。
    """
    load_dotenv()
    last_error: Exception | None = None
    for idx, provider in enumerate(PROVIDERS):
        api_key = get_env(provider["key_env"])
        if not api_key:
            last_error = LLMError(f"未配置 {provider['key_env']}")
            continue
        if idx > 0:
            print(
                f"[llm] 主服务不可用，切换降级服务 {provider['name']}/{provider['model']}：{last_error}",
                file=sys.stderr,
            )
        body = _build_tool_body(provider, messages, tools, temperature, max_tokens)
        for retry in range(3):
            start = time.perf_counter()
            try:
                resp = httpx.post(
                    provider["url"],
                    headers={"Authorization": f"Bearer {api_key}"},
                    json=body,
                    timeout=timeout,
                )
                resp.raise_for_status()
                data = resp.json()
                message = data["choices"][0]["message"]
                usage = data.get("usage", {})
                latency = round(time.perf_counter() - start, 2)
                record_llm_call(
                    "chat_with_tools", provider["name"], provider["model"],
                    fallback=idx > 0, latency_s=latency,
                    prompt_tokens=usage.get("prompt_tokens", 0),
                    completion_tokens=usage.get("completion_tokens", 0),
                    cost=estimate_cost(
                        usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0), provider["name"]
                    ),
                )
                return message, {
                    "prompt_tokens": usage.get("prompt_tokens", 0),
                    "completion_tokens": usage.get("completion_tokens", 0),
                    "provider": provider["name"],
                    "model": provider["model"],
                    "fallback": idx > 0,
                }
            except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
                last_error = exc
                if retry < 2:
                    time.sleep(1.5 * (retry + 1))
    record_llm_call("chat_with_tools", ok=False, error=f"{type(last_error).__name__}: {last_error}")
    raise LLMError(f"chat_with_tools 重试后仍失败：{last_error}") from last_error


def _assemble_tool_call_fragments(store: dict, fragments: list) -> None:
    """按 index 组装 OpenAI 流式 tool_calls 增量片段（id/name 只出现一次，arguments 逐段拼接）。"""
    for frag in fragments:
        idx = frag.get("index", 0)
        slot = store.setdefault(idx, {"id": "", "name": "", "arguments": ""})
        if frag.get("id"):
            slot["id"] = frag["id"]
        fn = frag.get("function") or {}
        if fn.get("name"):
            slot["name"] = fn["name"]
        if fn.get("arguments"):
            slot["arguments"] += fn["arguments"]


def chat_with_tools_stream(
    messages: list[dict],
    tools: list[dict],
    *,
    temperature: float = 0.0,
    timeout: float = 120.0,
    max_tokens: int | None = None,
):
    """流式版工具调用生成（Agent 循环专用）：deepseek-flash 为主，失败后降级 DashScope qwen-plus。

    生成器协议：
    - {"type": "text_delta", "content": str} —— content 增量（转发前端逐字渲染）
    - {"type": "completed", "message": dict, "usage": dict} —— 末尾唯一终事件，message
      与 chat_with_tools 的返回结构一致（content + 可选 tool_calls），供循环继续使用

    重试与降级策略：仅覆盖连接建立失败（首个 delta 之前）；主服务重试 3 次仍失败才切换
    降级服务；流已产生增量后中断直接抛错（重试/降级都会造成前端重复渲染）。
    """
    load_dotenv()
    last_error: Exception | None = None
    for p_idx, provider in enumerate(PROVIDERS):
        api_key = get_env(provider["key_env"])
        if not api_key:
            last_error = LLMError(f"未配置 {provider['key_env']}")
            continue
        if p_idx > 0:
            print(
                f"[llm] 主服务不可用，切换降级服务 {provider['name']}/{provider['model']}：{last_error}",
                file=sys.stderr,
            )
        body = _build_tool_body(provider, messages, tools, temperature, max_tokens)
        body["stream"] = True
        body["stream_options"] = {"include_usage": True}
        for retry in range(3):
            content_parts: list[str] = []
            calls: dict = {}
            usage: dict = {}
            emitted = False
            start = time.perf_counter()
            try:
                with httpx.stream(
                    "POST",
                    provider["url"],
                    headers={"Authorization": f"Bearer {api_key}"},
                    json=body,
                    timeout=timeout,
                ) as resp:
                    resp.raise_for_status()
                    for line in resp.iter_lines():
                        if not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if not payload or payload == "[DONE]":
                            continue
                        chunk = _json.loads(payload)
                        choices = chunk.get("choices") or []
                        if choices:
                            delta = choices[0].get("delta") or {}
                            text = delta.get("content")
                            if text:
                                emitted = True
                                content_parts.append(text)
                                yield {"type": "text_delta", "content": text}
                            fragments = delta.get("tool_calls")
                            if fragments:
                                emitted = True
                                _assemble_tool_call_fragments(calls, fragments)
                        if chunk.get("usage"):
                            usage = chunk["usage"]
                message: dict = {"role": "assistant", "content": "".join(content_parts) or None}
                if calls:
                    message["tool_calls"] = [
                        {
                            "id": slot["id"] or f"call_{idx}",
                            "type": "function",
                            "function": {"name": slot["name"], "arguments": slot["arguments"] or "{}"},
                        }
                        for idx, slot in sorted(calls.items())
                    ]
                record_llm_call(
                    "chat_with_tools_stream", provider["name"], provider["model"],
                    fallback=p_idx > 0, latency_s=round(time.perf_counter() - start, 2),
                    prompt_tokens=usage.get("prompt_tokens", 0),
                    completion_tokens=usage.get("completion_tokens", 0),
                    cost=estimate_cost(
                        usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0), provider["name"]
                    ),
                )
                yield {
                    "type": "completed",
                    "message": message,
                    "usage": {
                        "prompt_tokens": usage.get("prompt_tokens", 0),
                        "completion_tokens": usage.get("completion_tokens", 0),
                        "provider": provider["name"],
                        "model": provider["model"],
                        "fallback": p_idx > 0,
                    },
                }
                return
            except (httpx.HTTPError, KeyError, IndexError, _json.JSONDecodeError) as exc:
                last_error = exc
                if emitted:
                    record_llm_call(
                        "chat_with_tools_stream", provider["name"], provider["model"],
                        fallback=p_idx > 0, ok=False,
                        latency_s=round(time.perf_counter() - start, 2), error=str(exc),
                    )
                    # 流已产生增量：重试/降级会造成前端重复渲染，直接失败
                    raise LLMError(f"流式响应中断：{exc}") from exc
                if retry < 2:
                    time.sleep(1.5 * (retry + 1))
    record_llm_call("chat_with_tools_stream", ok=False, error=f"{type(last_error).__name__}: {last_error}")
    raise LLMError(f"chat_with_tools_stream 重试后仍失败：{last_error}")


def estimate_cost(prompt_tokens: int, completion_tokens: int, provider: str) -> float:
    """按估算单价折算单次成本（元）。"""
    price = PRICE_PER_M.get(provider, {"input": 0.0, "output": 0.0})
    return prompt_tokens / 1e6 * price["input"] + completion_tokens / 1e6 * price["output"]
