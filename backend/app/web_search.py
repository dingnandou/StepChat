"""StepChat 联网搜索与网页抓取工具（对接阶跃星辰 Step Plan 官方 StepSearch MCP）。"""
from __future__ import annotations

import ipaddress
import json
import re
import socket
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlparse

import httpx

from .logging_setup import redact_sensitive
from .providers.base import ProviderConfig
from .providers.openai_compat import normalize_base_url, validate_step_plan_endpoint

MAX_SEARCH_RESULTS = 8
MAX_SNIPPET_CHARS = 420
MAX_FETCH_BYTES = 1_500_000
MAX_FETCH_TEXT_CHARS = 10_000


WEB_SEARCH_TOOL_DEF: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": (
            "Search the web via StepSearch when the user's question requires current/recent "
            "information, latest research papers, live facts, unfamiliar concepts, or external "
            "verification beyond built-in knowledge and local attachments. Do not call this when "
            "local attachments or general knowledge already suffice."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Concise, targeted search query (Chinese or English keywords).",
                },
                "n": {
                    "type": "integer",
                    "description": "Number of search results to return (1-10, default 8).",
                    "minimum": 1,
                    "maximum": 10,
                },
            },
            "required": ["query"],
        },
    },
}

FETCH_WEBPAGE_TOOL_DEF: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "fetch_webpage",
        "description": (
            "Fetch and extract the main text content of a specific public http/https webpage URL "
            "(such as an arXiv abstract page, documentation page, GitHub repo, or article link "
            "mentioned by the user or returned by web_search)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "Full public http:// or https:// URL to fetch.",
                },
            },
            "required": ["url"],
        },
    },
}


def resolve_step_search_url(provider: ProviderConfig) -> str | None:
    """根据当前供应商配置解析 StepSearch MCP 地址，严格遵守 Step Plan 不回退普通按量通道的约束。"""
    validate_step_plan_endpoint(provider)
    base = normalize_base_url(provider.base_url)
    if not base:
        return None
    parsed = urlparse(base)
    host = (parsed.hostname or "").lower()
    if provider.is_step_plan or host in ("api.stepfun.com", "api.stepfun.ai"):
        return f"{base}/mcp/web_search/mcp"
    return None


def get_enabled_web_tools(provider: ProviderConfig) -> list[dict[str, Any]]:
    """返回当前供应商可用的联网工具定义列表。"""
    tools: list[dict[str, Any]] = []
    if resolve_step_search_url(provider):
        tools.append(WEB_SEARCH_TOOL_DEF)
    tools.append(FETCH_WEBPAGE_TOOL_DEF)
    return tools


def _clean_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _shorten(text: str, limit: int) -> str:
    cleaned = _clean_ws(text)
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 1)].rstrip() + "…"


def _site_name_from_url(url: str) -> str:
    try:
        host = (urlparse(url).hostname or "").lower()
        return host.removeprefix("www.") or url
    except Exception:
        return url


def _parse_mcp_jsonrpc_response(resp: httpx.Response) -> dict[str, Any]:
    """兼容 MCP Streamable HTTP 返回的 application/json 与 text/event-stream。"""
    ctype = (resp.headers.get("content-type") or "").lower()
    text = resp.text or ""
    if "text/event-stream" in ctype or text.lstrip().startswith("data:") or text.lstrip().startswith("event:"):
        last_msg: dict[str, Any] | None = None
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped.startswith("data:"):
                continue
            payload = stripped[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                parsed = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                last_msg = parsed
                if "result" in parsed or "error" in parsed:
                    return parsed
        if last_msg is not None:
            return last_msg
        raise ValueError("MCP 流式响应未包含有效 JSON-RPC 数据")

    parsed = resp.json()
    if not isinstance(parsed, dict):
        raise ValueError("MCP 响应格式异常")
    return parsed


def _normalize_search_hits(result_obj: dict[str, Any], limit: int) -> tuple[list[dict[str, Any]], str]:
    """提取 StepSearch MCP 返回的结构化搜索条目（兼容 structuredContent 与 content[].text）。"""
    structured = result_obj.get("structuredContent")
    raw_items: list[Any] | None = None
    fallback_text = ""

    if isinstance(structured, dict) and isinstance(structured.get("results"), list):
        raw_items = structured["results"]

    content_list = result_obj.get("content")
    text_parts: list[str] = []
    if isinstance(content_list, list):
        for item in content_list:
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str):
                t = item["text"].strip()
                if t:
                    text_parts.append(t)
    fallback_text = "\n\n".join(text_parts).strip()

    if raw_items is None and fallback_text:
        try:
            maybe_json = json.loads(fallback_text)
            if isinstance(maybe_json, dict) and isinstance(maybe_json.get("results"), list):
                raw_items = maybe_json["results"]
            elif isinstance(maybe_json, list):
                raw_items = maybe_json
        except Exception:
            pass

    hits: list[dict[str, Any]] = []
    if isinstance(raw_items, list):
        for idx, entry in enumerate(raw_items):
            if len(hits) >= limit:
                break
            if not isinstance(entry, dict):
                continue
            url = str(entry.get("url") or entry.get("link") or "").strip()
            title = _clean_ws(str(entry.get("title") or "")) or url or "(未命名网页)"
            snippet = _shorten(
                str(entry.get("snippet") or entry.get("content") or entry.get("description") or ""),
                MAX_SNIPPET_CHARS,
            )
            published = entry.get("publishedAt") or entry.get("published_at") or entry.get("date")
            pos = entry.get("position")
            hits.append(
                {
                    "title": title,
                    "url": url,
                    "siteName": _site_name_from_url(url) if url else "",
                    "snippet": snippet,
                    "publishedAt": str(published).strip() if published else None,
                    "position": int(pos) if isinstance(pos, int) else (idx + 1),
                }
            )
    return hits, fallback_text


def _format_hits_for_model(query: str, hits: list[dict[str, Any]], fallback_text: str) -> str:
    if not hits:
        if fallback_text:
            return fallback_text[:8000]
        return f'未找到与 "{query}" 相关的网页搜索结果。'
    lines: list[str] = [f'搜索关键词："{query}"（共 {len(hits)} 条结果）']
    for idx, hit in enumerate(hits, start=1):
        title = hit.get("title") or hit.get("url") or "(未命名)"
        url = hit.get("url") or ""
        head = f"{idx}. [{title}]({url})" if url else f"{idx}. {title}"
        if hit.get("publishedAt"):
            head += f" ({hit['publishedAt']})"
        snippet = hit.get("snippet") or ""
        lines.append(f"{head}\n   {snippet}" if snippet else head)
    return "\n\n".join(lines)


async def run_step_web_search(
    provider: ProviderConfig,
    query: str,
    n: int = MAX_SEARCH_RESULTS,
    timeout_sec: float = 25.0,
) -> dict[str, Any]:
    """通过阶跃星辰官方 StepSearch MCP 执行联网搜索。"""
    cleaned_query = _clean_ws(query)
    if not cleaned_query:
        return {
            "ok": False,
            "query": "",
            "results": [],
            "text_for_model": "搜索关键词不能为空。",
            "error": "搜索关键词不能为空",
        }

    mcp_url = resolve_step_search_url(provider)
    if not mcp_url:
        msg = "当前模型供应商未提供内置 StepSearch 联网服务（仅阶跃星辰 Step Plan / 开放平台支持内置搜索）。"
        return {
            "ok": False,
            "query": cleaned_query,
            "results": [],
            "text_for_model": msg,
            "error": msg,
        }
    if not provider.api_key:
        msg = "尚未配置 API Key，无法调用 StepSearch 联网搜索。"
        return {
            "ok": False,
            "query": cleaned_query,
            "results": [],
            "text_for_model": msg,
            "error": msg,
        }

    count = max(1, min(int(n or MAX_SEARCH_RESULTS), 10))
    headers = {
        "Authorization": f"Bearer {provider.api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "User-Agent": "StepChat/1.0",
    }
    timeout = httpx.Timeout(connect=10.0, read=timeout_sec, write=10.0, pool=10.0)
    session_id: str | None = None

    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            # 1) MCP initialize 握手
            init_resp = await client.post(
                mcp_url,
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "StepChat", "version": "1.0.0"},
                    },
                },
            )
            if init_resp.status_code >= 400:
                detail = redact_sensitive((init_resp.text or "")[:240])
                raise RuntimeError(f"StepSearch 握手失败 (HTTP {init_resp.status_code}): {detail}")

            session_id = init_resp.headers.get("mcp-session-id") or init_resp.headers.get("Mcp-Session-Id")
            call_headers = dict(headers)
            if session_id:
                call_headers["Mcp-Session-Id"] = session_id

            # 2) 按 MCP Streamable HTTP 规范发送 notifications/initialized
            try:
                await client.post(
                    mcp_url,
                    headers=call_headers,
                    json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                )
            except Exception:
                pass

            # 3) 调用 web_search 工具
            call_resp = await client.post(
                mcp_url,
                headers=call_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "web_search",
                        "arguments": {"query": cleaned_query, "n": count},
                    },
                },
            )
            if call_resp.status_code >= 400:
                detail = redact_sensitive((call_resp.text or "")[:240])
                raise RuntimeError(f"StepSearch 检索失败 (HTTP {call_resp.status_code}): {detail}")

            rpc = _parse_mcp_jsonrpc_response(call_resp)
            if isinstance(rpc.get("error"), dict):
                err_msg = redact_sensitive(str(rpc["error"].get("message") or "StepSearch 返回错误"))
                raise RuntimeError(err_msg)

            result_obj = rpc.get("result")
            if not isinstance(result_obj, dict):
                raise RuntimeError("StepSearch 未返回有效结果")

            if result_obj.get("isError") is True:
                _, err_text = _normalize_search_hits(result_obj, count)
                raise RuntimeError(redact_sensitive(err_text or "StepSearch 工具调用返回错误"))

            hits, fallback_text = _normalize_search_hits(result_obj, count)
            text_for_model = _format_hits_for_model(cleaned_query, hits, fallback_text)

            if session_id:
                try:
                    await client.delete(mcp_url, headers=call_headers)
                except Exception:
                    pass

            return {
                "ok": True,
                "query": cleaned_query,
                "results": hits,
                "text_for_model": text_for_model,
                "error": None,
            }
    except Exception as exc:
        err_msg = redact_sensitive(str(exc) or "联网搜索异常")
        return {
            "ok": False,
            "query": cleaned_query,
            "results": [],
            "text_for_model": f"联网搜索失败（{err_msg}）。请根据已有知识作答，并向用户说明本次联网检索未能成功。",
            "error": err_msg,
        }


class _HtmlTextExtractor(HTMLParser):
    """零依赖 HTML 正文提取器，跳过脚本、样式与导航噪音。"""

    _SKIP_TAGS = {"script", "style", "noscript", "svg", "iframe", "template"}
    _BLOCK_TAGS = {"p", "div", "section", "article", "h1", "h2", "h3", "h4", "h5", "h6", "li", "br", "tr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
        elif t == "title":
            self._in_title = True
        elif self._skip_depth == 0 and t in self._BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
        elif t == "title":
            self._in_title = False
        elif self._skip_depth == 0 and t in self._BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
        self.text_parts.append(data)


def _validate_public_http_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise ValueError("仅支持访问公网 http:// 或 https:// 链接")
    host = parsed.hostname.lower().strip("[]")
    if host in ("localhost", "127.0.0.1", "::1", "0.0.0.0") or host.endswith(".local"):
        raise ValueError("出于安全限制，不允许抓取本机或局域网地址")
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(f"无法解析域名 {host}: {exc}") from exc
    for info in infos:
        ip_str = info[4][0]
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise ValueError("出于安全限制，不允许抓取内网 IP 地址")
    return url


async def run_fetch_webpage(raw_url: str, timeout_sec: float = 20.0) -> dict[str, Any]:
    """抓取指定公网网页正文并提取纯文本。"""
    try:
        url = _validate_public_http_url(raw_url)
    except ValueError as exc:
        msg = str(exc)
        return {
            "ok": False,
            "url": raw_url,
            "results": [],
            "text_for_model": f"无法抓取网页：{msg}",
            "error": msg,
        }

    timeout = httpx.Timeout(connect=10.0, read=timeout_sec, write=10.0, pool=10.0)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,text/plain,application/json;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, max_redirects=5) as client:
            async with client.stream("GET", url, headers=headers) as resp:
                if resp.status_code >= 400:
                    raise RuntimeError(f"网页返回 HTTP {resp.status_code}")
                final_url = str(resp.url)
                _validate_public_http_url(final_url)

                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.aiter_bytes():
                    chunks.append(chunk)
                    total += len(chunk)
                    if total >= MAX_FETCH_BYTES:
                        break
                raw_bytes = b"".join(chunks)
                ctype = (resp.headers.get("content-type") or "").lower()
                encoding = resp.encoding or "utf-8"
                decoded = raw_bytes.decode(encoding, errors="replace")

        title = ""
        body_text = ""
        if "html" in ctype or "<html" in decoded[:512].lower():
            parser = _HtmlTextExtractor()
            parser.feed(decoded)
            title = _clean_ws("".join(parser.title_parts))
            raw_text = "".join(parser.text_parts)
            lines = [_clean_ws(ln) for ln in raw_text.splitlines()]
            body_text = "\n".join(ln for ln in lines if ln)
        else:
            body_text = decoded.strip()

        if len(body_text) > MAX_FETCH_TEXT_CHARS:
            body_text = body_text[:MAX_FETCH_TEXT_CHARS] + "\n...(网页正文较长，已截断)"

        page_title = title or _site_name_from_url(final_url)
        snippet = _shorten(body_text, 240)
        source_item = {
            "title": page_title,
            "url": final_url,
            "siteName": _site_name_from_url(final_url),
            "snippet": snippet,
            "publishedAt": None,
            "position": 1,
        }
        text_for_model = (
            f"网页标题：{page_title}\n"
            f"网页链接：{final_url}\n\n"
            f"{body_text or '(网页未提取到可见文本内容)'}"
        )
        return {
            "ok": True,
            "url": final_url,
            "results": [source_item],
            "text_for_model": text_for_model,
            "error": None,
        }
    except Exception as exc:
        err_msg = redact_sensitive(str(exc) or "网页抓取失败")
        return {
            "ok": False,
            "url": url,
            "results": [],
            "text_for_model": f"抓取网页 {url} 失败：{err_msg}",
            "error": err_msg,
        }
