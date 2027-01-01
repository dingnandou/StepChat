from __future__ import annotations

from .base import BaseAdapter, ProviderError
from .openai_compat import OpenAICompatAdapter

_ADAPTERS: dict[str, BaseAdapter] = {
    "openai": OpenAICompatAdapter(),
}


def get_adapter(protocol: str) -> BaseAdapter:
    adapter = _ADAPTERS.get((protocol or "openai").lower())
    if not adapter:
        raise ProviderError(
            "unsupported_protocol",
            f"当前版本暂不支持协议类型：{protocol}（第一版支持 Step Plan 及 OpenAI 兼容协议）。",
            400,
            False,
        )
    return adapter
