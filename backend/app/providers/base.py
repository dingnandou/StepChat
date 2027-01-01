from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, AsyncIterator


@dataclass
class ProviderConfig:
    id: str
    name: str
    protocol: str
    base_url: str
    api_key: str
    is_step_plan: bool = False
    allow_fallback: bool = False
    timeout_sec: int = 180


@dataclass
class ModelConfig:
    id: str
    provider_id: str
    model_id: str
    display_name: str
    context_window: int
    max_output_tokens: int
    supports_vision: bool
    supports_reasoning: bool
    reasoning_efforts: list[str] = field(default_factory=list)
    supports_stream: bool = True


@dataclass
class StreamEvent:
    """统一的后端流式事件协议。"""
    type: str  # thinking_delta | text_delta | tool_calls | usage | done | error
    text: str = ""
    usage: dict[str, Any] | None = None
    stop_reason: str | None = None
    error: dict[str, Any] | None = None
    tool_calls: list[dict[str, Any]] | None = None


class ProviderError(Exception):
    def __init__(
        self,
        kind: str,
        message: str,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.status_code = status_code
        self.retryable = retryable

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "message": self.message,
            "status": self.status_code,
            "retryable": self.retryable,
        }


class BaseAdapter:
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
        raise NotImplementedError

    async def test_connection(
        self,
        provider: ProviderConfig,
        model: ModelConfig | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError
