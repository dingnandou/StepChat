from __future__ import annotations

import json
from typing import Any, AsyncIterator

import httpx

from ..config import FORBIDDEN_PAYG_URLS
from ..logging_setup import redact_sensitive
from .base import BaseAdapter, ModelConfig, ProviderConfig, ProviderError, StreamEvent


def normalize_base_url(url: str) -> str:
    return url.strip().rstrip("/")


def validate_step_plan_endpoint(provider: ProviderConfig) -> None:
    """严格阻止 Step Plan 供应商被误配或回退到普通按量付费端点。"""
    if not provider.is_step_plan:
        return
    base = normalize_base_url(provider.base_url).lower()
    for forbidden in FORBIDDEN_PAYG_URLS:
        if base == forbidden.rstrip("/").lower():
            raise ProviderError(
                kind="payg_blocked",
                message=(
                    "已拦截请求：当前配置为 Step Plan 科研会员，不允许自动使用普通按量付费接口 "
                    f"({provider.base_url})。请确认 Base URL 为 https://api.stepfun.com/step_plan/v1 。"
                ),
                status_code=400,
                retryable=False,
            )


def classify_http_error(
    status_code: int, raw_body: str, provider: ProviderConfig
) -> ProviderError:
    detail = ""
    try:
        parsed = json.loads(raw_body)
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict) and isinstance(err.get("message"), str):
                detail = err["message"]
            elif isinstance(parsed.get("message"), str):
                detail = parsed["message"]
    except Exception:
        detail = raw_body[:300]

    detail = redact_sensitive(detail or "")
    lower = detail.lower()

    if status_code == 401:
        hint = "API Key 无效、已过期，或与当前接口不匹配。"
        if provider.is_step_plan:
            hint = (
                "Step Plan 鉴权失败（401）：请确认填写的是 Step Plan 专属 API Key，"
                "且接口地址与国内站/海外站一致。"
            )
        return ProviderError("auth", f"{hint} {detail}".strip(), status_code, False)

    if status_code == 402 or any(
        kw in lower for kw in ("insufficient", "quota", "credit", "balance", "余额", "额度")
    ):
        return ProviderError(
            "quota",
            f"会员额度不足或已达套餐上限（{status_code}）。{detail}".strip(),
            status_code,
            False,
        )

    if status_code == 403:
        return ProviderError(
            "forbidden",
            f"权限被拒绝（403）：当前套餐或接口不允许此调用。{detail}".strip(),
            status_code,
            False,
        )

    if status_code == 404:
        return ProviderError(
            "model_unavailable",
            f"模型或接口地址不可用（404）：请检查模型 ID 与 Base URL。{detail}".strip(),
            status_code,
            False,
        )

    if status_code == 429:
        return ProviderError(
            "rate_limit",
            f"触发速率或套餐周期限流（429）：请稍后重试，或在官方控制台查看 5 小时/周限额状态。{detail}".strip(),
            status_code,
            True,
        )

    if status_code in (500, 502, 503, 504):
        return ProviderError(
            "server_busy",
            f"模型服务暂时不可用（{status_code}）：请稍后重试。{detail}".strip(),
            status_code,
            True,
        )

    return ProviderError(
        "http",
        f"请求失败（HTTP {status_code}）：{detail or '未知错误'}",
        status_code,
        status_code >= 500,
    )


def _extract_usage(obj: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(obj, dict):
        return None
    prompt_tokens = obj.get("prompt_tokens")
    completion_tokens = obj.get("completion_tokens")
    if prompt_tokens is None and completion_tokens is None:
        return None
    cached = 0
    details = obj.get("prompt_tokens_details")
    if isinstance(details, dict) and isinstance(details.get("cached_tokens"), int):
        cached = details["cached_tokens"]
    elif isinstance(obj.get("cached_tokens"), int):
        cached = obj["cached_tokens"]
    elif isinstance(obj.get("prompt_cache_hit_tokens"), int):
        cached = obj["prompt_cache_hit_tokens"]
    return {
        "prompt_tokens": int(prompt_tokens or 0),
        "completion_tokens": int(completion_tokens or 0),
        "cached_tokens": int(cached or 0),
        "is_estimated": False,
    }


class OpenAICompatAdapter(BaseAdapter):
    """标准 OpenAI Chat Completions 兼容适配器（支持 Step Plan Step 5 及所有 OpenAI 兼容服务）。"""

    def _build_headers(self, provider: ProviderConfig) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {provider.api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "User-Agent": "StepChat/1.0",
        }

    def _build_payload(
        self,
        provider: ProviderConfig,
        model: ModelConfig,
        messages: list[dict[str, Any]],
        *,
        thinking: bool,
        reasoning_effort: str | None,
        reasoning_effort_override: str | None = None,
        max_tokens: int | None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model.model_id,
            "messages": messages,
            "stream": bool(model.supports_stream),
        }
        if model.supports_stream:
            payload["stream_options"] = {"include_usage": True}

        if max_tokens and max_tokens > 0:
            payload["max_tokens"] = min(max_tokens, model.max_output_tokens)

        if tools:
            payload["tools"] = tools
            if tool_choice is not None:
                payload["tool_choice"] = tool_choice

        # 仅按模型真实能力传递推理强度，绝不猜测或伪造
        if model.supports_reasoning and model.reasoning_efforts:
            if reasoning_effort_override and reasoning_effort_override in model.reasoning_efforts:
                # 内部极速场景（如 PDF 划词速译）显式指定 low 档，避免隐式深度思考拖慢首字
                payload["reasoning_effort"] = reasoning_effort_override
            elif thinking:
                effort = (
                    reasoning_effort
                    if reasoning_effort in model.reasoning_efforts
                    else ("medium" if "medium" in model.reasoning_efforts else model.reasoning_efforts[0])
                )
                payload["reasoning_effort"] = effort
            elif "high" in model.reasoning_efforts:
                # 关闭深度思考时，按用户偏好默认保持 high 推理强度
                payload["reasoning_effort"] = "high"
            elif "low" in model.reasoning_efforts:
                payload["reasoning_effort"] = "low"

        return payload

    async def stream_chat(
        self,
        provider: ProviderConfig,
        model: ModelConfig,
        messages: list[dict[str, Any]],
        *,
        thinking: bool = False,
        reasoning_effort: str | None = None,
        reasoning_effort_override: str | None = None,
        max_tokens: int | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> AsyncIterator[StreamEvent]:
        validate_step_plan_endpoint(provider)
        if not provider.api_key:
            raise ProviderError("auth", "尚未配置 API Key，请先在设置中填写。", 401, False)

        url = f"{normalize_base_url(provider.base_url)}/chat/completions"
        payload = self._build_payload(
            provider,
            model,
            messages,
            thinking=thinking,
            reasoning_effort=reasoning_effort,
            reasoning_effort_override=reasoning_effort_override,
            max_tokens=max_tokens,
            tools=tools,
            tool_choice=tool_choice,
        )
        timeout = httpx.Timeout(
            connect=20.0,
            read=float(max(30, provider.timeout_sec)),
            write=60.0,
            pool=20.0,
        )

        async with httpx.AsyncClient(timeout=timeout) as client:
            if not model.supports_stream:
                try:
                    resp = await client.post(
                        url, headers=self._build_headers(provider), json=payload
                    )
                except httpx.TimeoutException as exc:
                    raise ProviderError("timeout", "请求超时，请检查网络或适当调大超时时间。", None, True) from exc
                except httpx.RequestError as exc:
                    raise ProviderError("network", f"网络连接异常：{exc}", None, True) from exc

                if resp.status_code >= 400:
                    raise classify_http_error(resp.status_code, resp.text, provider)
                data = resp.json()
                choice = (data.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
                if reasoning:
                    yield StreamEvent(type="thinking_delta", text=str(reasoning))
                content = msg.get("content") or ""
                if content:
                    yield StreamEvent(type="text_delta", text=str(content))
                raw_tool_calls = msg.get("tool_calls")
                if isinstance(raw_tool_calls, list) and raw_tool_calls:
                    yield StreamEvent(type="tool_calls", tool_calls=raw_tool_calls)
                usage = _extract_usage(data.get("usage"))
                if usage:
                    yield StreamEvent(type="usage", usage=usage)
                yield StreamEvent(type="done", stop_reason=choice.get("finish_reason") or "stop")
                return

            try:
                async with client.stream(
                    "POST", url, headers=self._build_headers(provider), json=payload
                ) as resp:
                    if resp.status_code >= 400:
                        raw = (await resp.aread()).decode("utf-8", errors="replace")
                        raise classify_http_error(resp.status_code, raw, provider)

                    ctype = (resp.headers.get("content-type") or "").lower()
                    if "text/event-stream" not in ctype and "application/json" in ctype:
                        raw = (await resp.aread()).decode("utf-8", errors="replace")
                        data = json.loads(raw)
                        choice = (data.get("choices") or [{}])[0]
                        msg = choice.get("message") or {}
                        reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
                        if reasoning:
                            yield StreamEvent(type="thinking_delta", text=str(reasoning))
                        content = msg.get("content") or ""
                        if content:
                            yield StreamEvent(type="text_delta", text=str(content))
                        raw_tool_calls = msg.get("tool_calls")
                        if isinstance(raw_tool_calls, list) and raw_tool_calls:
                            yield StreamEvent(type="tool_calls", tool_calls=raw_tool_calls)
                        usage = _extract_usage(data.get("usage"))
                        if usage:
                            yield StreamEvent(type="usage", usage=usage)
                        yield StreamEvent(type="done", stop_reason=choice.get("finish_reason") or "stop")
                        return

                    finish_reason: str | None = None
                    tool_calls_acc: dict[int, dict[str, Any]] = {}
                    async for line in resp.aiter_lines():
                        if not line:
                            continue
                        if line.startswith(":"):
                            continue
                        if not line.startswith("data:"):
                            continue
                        data_str = line[5:].strip()
                        if not data_str:
                            continue
                        if data_str == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data_str)
                        except json.JSONDecodeError:
                            continue

                        if isinstance(chunk, dict) and isinstance(chunk.get("error"), dict):
                            err_msg = redact_sensitive(str(chunk["error"].get("message", "流式返回错误")))
                            raise ProviderError("stream", err_msg, None, True)

                        usage = _extract_usage(chunk.get("usage"))
                        if usage:
                            yield StreamEvent(type="usage", usage=usage)

                        choices = chunk.get("choices")
                        if not isinstance(choices, list) or not choices:
                            continue
                        choice = choices[0] or {}
                        if choice.get("finish_reason"):
                            finish_reason = str(choice["finish_reason"])
                        delta = choice.get("delta") or {}
                        reasoning_piece = delta.get("reasoning_content")
                        if reasoning_piece is None:
                            reasoning_piece = delta.get("reasoning")
                        if isinstance(reasoning_piece, str) and reasoning_piece:
                            yield StreamEvent(type="thinking_delta", text=reasoning_piece)

                        text_piece = delta.get("content")
                        if isinstance(text_piece, str) and text_piece:
                            yield StreamEvent(type="text_delta", text=text_piece)

                        tc_deltas = delta.get("tool_calls")
                        if isinstance(tc_deltas, list):
                            for pos, tc in enumerate(tc_deltas):
                                if not isinstance(tc, dict):
                                    continue
                                idx = tc.get("index")
                                key = int(idx) if isinstance(idx, int) else pos
                                entry = tool_calls_acc.setdefault(
                                    key,
                                    {
                                        "id": "",
                                        "type": "function",
                                        "function": {"name": "", "arguments": ""},
                                    },
                                )
                                if isinstance(tc.get("id"), str) and tc["id"]:
                                    entry["id"] = tc["id"]
                                if isinstance(tc.get("type"), str) and tc["type"]:
                                    entry["type"] = tc["type"]
                                fn = tc.get("function")
                                if isinstance(fn, dict):
                                    if isinstance(fn.get("name"), str) and fn["name"]:
                                        if not entry["function"]["name"]:
                                            entry["function"]["name"] = fn["name"]
                                        elif not entry["function"]["name"].endswith(fn["name"]):
                                            entry["function"]["name"] += fn["name"]
                                    if isinstance(fn.get("arguments"), str) and fn["arguments"]:
                                        entry["function"]["arguments"] += fn["arguments"]

                    if tool_calls_acc:
                        assembled: list[dict[str, Any]] = []
                        for key in sorted(tool_calls_acc.keys()):
                            item = tool_calls_acc[key]
                            if not item["function"]["name"]:
                                continue
                            if not item["id"]:
                                item["id"] = f"call_{key}"
                            assembled.append(item)
                        if assembled:
                            yield StreamEvent(type="tool_calls", tool_calls=assembled)

                    yield StreamEvent(type="done", stop_reason=finish_reason or "stop")
            except ProviderError:
                raise
            except httpx.TimeoutException as exc:
                raise ProviderError("timeout", "模型响应超时，请稍后重试或在设置中增加超时时间。", None, True) from exc
            except httpx.RequestError as exc:
                raise ProviderError("network", f"网络连接异常（可能断网或无法连接 API 地址）：{exc}", None, True) from exc

    async def test_connection(
        self,
        provider: ProviderConfig,
        model: ModelConfig | None = None,
    ) -> dict[str, Any]:
        validate_step_plan_endpoint(provider)
        if not provider.api_key:
            raise ProviderError("auth", "尚未填写 API Key。", 401, False)

        base = normalize_base_url(provider.base_url)
        headers = {
            "Authorization": f"Bearer {provider.api_key}",
            "User-Agent": "StepChat/1.0",
        }
        timeout = httpx.Timeout(connect=15.0, read=25.0, write=15.0, pool=15.0)
        async with httpx.AsyncClient(timeout=timeout) as client:
            # 1) 优先零成本尝试 GET /models
            try:
                resp = await client.get(f"{base}/models", headers=headers)
                if resp.status_code == 200:
                    models_list: list[str] = []
                    try:
                        body = resp.json()
                        for item in body.get("data", []):
                            if isinstance(item, dict) and item.get("id"):
                                models_list.append(str(item["id"]))
                    except Exception:
                        pass
                    return {
                        "ok": True,
                        "method": "models",
                        "message": "连接测试成功，API Key 与接口地址有效。",
                        "models": models_list[:30],
                    }
                if resp.status_code in (401, 402, 403):
                    raise classify_http_error(resp.status_code, resp.text, provider)
            except ProviderError:
                raise
            except httpx.TimeoutException as exc:
                raise ProviderError("timeout", "连接测试超时，请检查网络。", None, True) from exc
            except httpx.RequestError as exc:
                raise ProviderError("network", f"无法连接到接口地址：{exc}", None, True) from exc

            # 2) 若服务端不提供 /models（部分订阅网关返回 404/405），使用最小开销聊天探针测试
            target_model = model.model_id if model else "step-5"
            try:
                probe = await client.post(
                    f"{base}/chat/completions",
                    headers={**headers, "Content-Type": "application/json"},
                    json={
                        "model": target_model,
                        "messages": [{"role": "user", "content": "ping"}],
                        "max_tokens": 1,
                        "stream": False,
                    },
                )
            except httpx.TimeoutException as exc:
                raise ProviderError("timeout", "连接测试超时，请检查网络。", None, True) from exc
            except httpx.RequestError as exc:
                raise ProviderError("network", f"无法连接到接口地址：{exc}", None, True) from exc

            if probe.status_code >= 400:
                raise classify_http_error(probe.status_code, probe.text, provider)
            return {
                "ok": True,
                "method": "chat_probe",
                "message": f"连接测试成功（模型 {target_model} 响应正常）。",
                "models": [target_model],
            }
