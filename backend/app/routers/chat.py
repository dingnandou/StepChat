from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, AsyncIterator

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from ..context import (
    build_openai_messages,
    estimate_tokens,
    generate_local_title,
    get_visible_path,
)
from ..db import (
    db_session,
    get_all_settings,
    now_ms,
    update_session_title_fts,
    upsert_message_fts,
)
from ..logging_setup import get_logger
from ..providers.base import ModelConfig, ProviderConfig, ProviderError
from ..providers.registry import get_adapter
from ..secrets import get_api_key
from ..web_search import (
    get_enabled_web_tools,
    run_fetch_webpage,
    run_step_web_search,
)
from .sessions import load_session_full

router = APIRouter(prefix="/api/chat", tags=["chat"])

# 追踪正在流式生成的会话取消信号
_cancel_events: dict[str, asyncio.Event] = {}

MAX_WEB_TOOL_ROUNDS = 3
MAX_CALLS_PER_ROUND = 4


class AttachmentRef(BaseModel):
    id: str
    selectedPages: list[int] = []


class SendChatBody(BaseModel):
    sessionId: str | None = None
    content: str = ""
    attachments: list[AttachmentRef] = []
    categoryId: str | None = None
    providerId: str | None = None
    modelId: str | None = None
    thinking: bool | None = None
    reasoningEffort: str | None = None
    webSearch: bool | None = None
    maxHistoryRounds: int | None = None


class RegenerateBody(BaseModel):
    sessionId: str
    messageId: str | None = None
    providerId: str | None = None
    modelId: str | None = None
    thinking: bool | None = None
    reasoningEffort: str | None = None
    webSearch: bool | None = None
    maxHistoryRounds: int | None = None


class EditMessageBody(BaseModel):
    sessionId: str
    messageId: str
    content: str
    providerId: str | None = None
    modelId: str | None = None
    thinking: bool | None = None
    reasoningEffort: str | None = None
    webSearch: bool | None = None
    maxHistoryRounds: int | None = None


class QuickTranslateBody(BaseModel):
    text: str
    context: str = ""
    docName: str = ""
    pageNum: int | None = None
    providerId: str | None = None
    modelId: str | None = None


def _sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _resolve_provider_and_model(
    conn,
    provider_id: str | None,
    model_id: str | None,
    settings: dict[str, Any],
) -> tuple[ProviderConfig, ModelConfig]:
    pid = provider_id or settings.get("activeProviderId") or "stepfun-step-plan"
    mid = model_id or settings.get("activeModelId") or "step-5"

    prow = conn.execute("SELECT * FROM providers WHERE id = ?", (pid,)).fetchone()
    if not prow:
        prow = conn.execute("SELECT * FROM providers WHERE enabled = 1 ORDER BY is_step_plan DESC LIMIT 1").fetchone()
    if not prow:
        raise HTTPException(status_code=400, detail="没有可用的模型供应商配置")

    mrow = conn.execute(
        "SELECT * FROM models WHERE provider_id = ? AND model_id = ? LIMIT 1",
        (prow["id"], mid),
    ).fetchone()
    if not mrow:
        mrow = conn.execute(
            "SELECT * FROM models WHERE provider_id = ? ORDER BY is_default DESC LIMIT 1",
            (prow["id"],),
        ).fetchone()
    if not mrow:
        raise HTTPException(status_code=400, detail=f"供应商 {prow['name']} 下未配置可用模型")

    api_key = get_api_key(prow["id"]) or ""
    timeout_sec = int(settings.get("requestTimeoutSec", 180))

    p_cfg = ProviderConfig(
        id=prow["id"],
        name=prow["name"],
        protocol=prow["protocol"],
        base_url=prow["base_url"],
        api_key=api_key,
        is_step_plan=bool(prow["is_step_plan"]),
        allow_fallback=bool(prow["allow_fallback"]),
        timeout_sec=timeout_sec,
    )
    m_cfg = ModelConfig(
        id=mrow["id"],
        provider_id=mrow["provider_id"],
        model_id=mrow["model_id"],
        display_name=mrow["display_name"],
        context_window=int(mrow["context_window"]),
        max_output_tokens=int(mrow["max_output_tokens"]),
        supports_vision=bool(mrow["supports_vision"]),
        supports_reasoning=bool(mrow["supports_reasoning"]),
        reasoning_efforts=json.loads(mrow["reasoning_efforts_json"] or "[]"),
        supports_stream=bool(mrow["supports_stream"]),
    )
    return p_cfg, m_cfg


def _insert_message(
    conn,
    *,
    msg_id: str,
    session_id: str,
    parent_id: str | None,
    role: str,
    content: str,
    blocks: list[dict[str, Any]],
    provider_id: str | None,
    model_id: str | None,
    thinking: bool,
    reasoning_effort: str | None,
    status: str,
    created_at: int,
) -> None:
    conn.execute(
        """
        INSERT INTO messages
        (id, session_id, parent_id, selected_child_id, role, content, blocks_json,
         provider_id, model_id, thinking_enabled, reasoning_effort, status, created_at)
        VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            msg_id,
            session_id,
            parent_id,
            role,
            content,
            json.dumps(blocks, ensure_ascii=False),
            provider_id,
            model_id,
            int(thinking),
            reasoning_effort,
            status,
            created_at,
        ),
    )
    if parent_id is None:
        conn.execute(
            "UPDATE sessions SET root_message_id = ?, updated_at = ? WHERE id = ?",
            (msg_id, created_at, session_id),
        )
    else:
        conn.execute(
            "UPDATE messages SET selected_child_id = ? WHERE id = ?",
            (msg_id, parent_id),
        )
        conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (created_at, session_id))


def _merge_usage(acc: dict[str, Any] | None, inc: dict[str, Any]) -> dict[str, Any]:
    if acc is None:
        return dict(inc)
    return {
        "prompt_tokens": int(acc.get("prompt_tokens", 0)) + int(inc.get("prompt_tokens", 0)),
        "completion_tokens": int(acc.get("completion_tokens", 0)) + int(inc.get("completion_tokens", 0)),
        "cached_tokens": int(acc.get("cached_tokens", 0)) + int(inc.get("cached_tokens", 0)),
        "is_estimated": bool(acc.get("is_estimated")) and bool(inc.get("is_estimated")),
    }


def _parse_tool_arguments(raw_args: str) -> dict[str, Any]:
    text = (raw_args or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except Exception:
        pass
    return {}


async def _execute_web_tool_call(
    provider_cfg: ProviderConfig,
    tool_name: str,
    args: dict[str, Any],
) -> dict[str, Any]:
    if tool_name == "web_search":
        query = str(args.get("query") or args.get("q") or "").strip()
        n = args.get("n")
        try:
            count = int(n) if n is not None else 8
        except (TypeError, ValueError):
            count = 8
        return await run_step_web_search(provider_cfg, query, n=count)
    if tool_name == "fetch_webpage":
        url = str(args.get("url") or "").strip()
        return await run_fetch_webpage(url)
    return {
        "ok": False,
        "query": "",
        "results": [],
        "text_for_model": f"不支持的工具名称：{tool_name}",
        "error": f"不支持的工具：{tool_name}",
    }


def _stream_assistant_reply(
    request: Request,
    *,
    session_id: str,
    user_msg_id: str,
    assistant_msg_id: str,
    history_before_user: list[dict[str, Any]],
    user_msg_full: dict[str, Any],
    provider_cfg: ProviderConfig,
    model_cfg: ModelConfig,
    thinking: bool,
    reasoning_effort: str | None,
    web_search: bool,
    context_summary: str | None,
    max_history_rounds: int | None,
    settings: dict[str, Any],
    session_title: str,
) -> StreamingResponse:
    async def event_gen() -> AsyncIterator[str]:
        cancel_ev = asyncio.Event()
        _cancel_events[session_id] = cancel_ev
        logger = get_logger()

        blocks: list[dict[str, Any]] = []
        active_thinking_idx: int | None = None
        active_text_idx: int | None = None
        usage_data: dict[str, Any] | None = None
        stop_reason: str | None = None
        final_status = "done"
        error_obj: dict[str, Any] | None = None
        estimated_prompt_tokens = 0

        try:
            with db_session() as conn:
                api_messages, ctx_meta = build_openai_messages(
                    conn,
                    history_before_user,
                    user_msg_full,
                    context_window=model_cfg.context_window,
                    budget_ratio=float(settings.get("contextBudgetRatio", 0.75)),
                    supports_vision=model_cfg.supports_vision,
                    cache_limit_mb=int(settings.get("cacheLimitMb", 1024)),
                    context_summary=context_summary,
                    max_history_rounds=max_history_rounds,
                    web_search=web_search,
                )
                estimated_prompt_tokens = int(ctx_meta["estimated_prompt_tokens"])

            yield _sse(
                "meta",
                {
                    "sessionId": session_id,
                    "title": session_title,
                    "userMessageId": user_msg_id,
                    "assistantMessageId": assistant_msg_id,
                    "providerId": provider_cfg.id,
                    "modelId": model_cfg.model_id,
                    "contextMeta": ctx_meta,
                },
            )

            adapter = get_adapter(provider_cfg.protocol)
            web_tools = get_enabled_web_tools(provider_cfg) if web_search else []
            working_messages: list[dict[str, Any]] = list(api_messages)
            last_flush = now_ms()
            tools_disabled_by_fallback = False

            round_idx = 0
            while round_idx <= MAX_WEB_TOOL_ROUNDS:
                use_tools = bool(web_tools) and not tools_disabled_by_fallback and round_idx < MAX_WEB_TOOL_ROUNDS
                round_reasoning_parts: list[str] = []
                round_text_parts: list[str] = []
                round_tool_calls: list[dict[str, Any]] = []
                round_usage: dict[str, Any] | None = None

                try:
                    async for ev in adapter.stream_chat(
                        provider_cfg,
                        model_cfg,
                        working_messages,
                        thinking=thinking,
                        reasoning_effort=reasoning_effort,
                        max_tokens=model_cfg.max_output_tokens,
                        tools=web_tools if use_tools else None,
                        tool_choice="auto" if use_tools else None,
                    ):
                        if cancel_ev.is_set() or await request.is_disconnected():
                            final_status = "stopped"
                            stop_reason = "user_stopped"
                            break

                        ts = now_ms()
                        if ev.type == "thinking_delta" and ev.text:
                            round_reasoning_parts.append(ev.text)
                            if active_thinking_idx is None:
                                active_text_idx = None
                                blocks.append(
                                    {
                                        "type": "thinking",
                                        "thinking": ev.text,
                                        "startedAt": ts,
                                    }
                                )
                                active_thinking_idx = len(blocks) - 1
                            else:
                                blocks[active_thinking_idx]["thinking"] += ev.text
                            yield _sse("thinking_delta", {"text": ev.text, "ts": ts})

                        elif ev.type == "text_delta" and ev.text:
                            round_text_parts.append(ev.text)
                            if active_thinking_idx is not None and "endedAt" not in blocks[active_thinking_idx]:
                                blocks[active_thinking_idx]["endedAt"] = ts
                                active_thinking_idx = None
                            if active_text_idx is None:
                                blocks.append({"type": "text", "text": ev.text})
                                active_text_idx = len(blocks) - 1
                            else:
                                blocks[active_text_idx]["text"] += ev.text
                            yield _sse("text_delta", {"text": ev.text, "ts": ts})

                        elif ev.type == "tool_calls" and ev.tool_calls:
                            round_tool_calls = ev.tool_calls

                        elif ev.type == "usage" and ev.usage:
                            # 同一轮流式响应可能多次推送累计 usage 快照，应覆盖取最新值，仅在跨轮次间累加
                            round_usage = ev.usage
                            yield _sse("usage", {"usage": _merge_usage(usage_data, round_usage)})

                        elif ev.type == "done":
                            stop_reason = ev.stop_reason or "stop"

                        # 流式期间每 1.5 秒增量落盘一次，防止异常断电丢进度
                        if ts - last_flush >= 1500:
                            last_flush = ts
                            _persist_assistant_state(
                                session_id,
                                assistant_msg_id,
                                session_title,
                                blocks,
                                "streaming",
                                None,
                                None,
                                None,
                                provider_cfg.id,
                                model_cfg.model_id,
                                log_usage=False,
                            )
                except ProviderError as exc:
                    # 兼容不支持 tools 参数的第三方自定义模型：首轮遇 400 工具报错时自动降级纯对话
                    msg_lower = (exc.message or "").lower()
                    if (
                        use_tools
                        and round_idx == 0
                        and exc.status_code == 400
                        and not round_text_parts
                        and any(k in msg_lower for k in ("tool", "function"))
                    ):
                        logger.warning("模型 %s 不支持 tools 参数，自动降级为纯对话模式", model_cfg.model_id)
                        tools_disabled_by_fallback = True
                        continue
                    raise
                finally:
                    if round_usage is not None:
                        usage_data = _merge_usage(usage_data, round_usage)

                if final_status == "stopped" or not round_tool_calls or not use_tools:
                    break

                # 关闭本轮思考段落并重置活跃索引
                tc_ts = now_ms()
                if active_thinking_idx is not None and "endedAt" not in blocks[active_thinking_idx]:
                    blocks[active_thinking_idx]["endedAt"] = tc_ts
                active_thinking_idx = None
                active_text_idx = None

                selected_calls = round_tool_calls[:MAX_CALLS_PER_ROUND]
                assistant_tc_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": "".join(round_text_parts) or "",
                    "tool_calls": selected_calls,
                }
                if round_reasoning_parts:
                    assistant_tc_msg["reasoning_content"] = "".join(round_reasoning_parts)
                working_messages.append(assistant_tc_msg)

                pending_exec: list[tuple[dict[str, Any], dict[str, Any], str, dict[str, Any]]] = []
                for tc in selected_calls:
                    fn = tc.get("function") or {}
                    tool_name = str(fn.get("name") or "")
                    parsed_args = _parse_tool_arguments(str(fn.get("arguments") or ""))
                    query_label = (
                        str(parsed_args.get("query") or parsed_args.get("q") or "").strip()
                        if tool_name == "web_search"
                        else str(parsed_args.get("url") or "").strip()
                    )
                    search_block: dict[str, Any] = {
                        "type": "search",
                        "id": str(uuid.uuid4()),
                        "tool": tool_name or "web_search",
                        "query": query_label,
                        "url": str(parsed_args.get("url") or "").strip() if tool_name == "fetch_webpage" else None,
                        "status": "searching",
                        "results": [],
                        "error": None,
                        "startedAt": tc_ts,
                    }
                    blocks.append(search_block)
                    pending_exec.append((tc, search_block, tool_name, parsed_args))
                    yield _sse("search_start", {"block": search_block})

                # 并发执行本轮联网检索/网页抓取
                exec_results = await asyncio.gather(
                    *(
                        _execute_web_tool_call(provider_cfg, tool_name, parsed_args)
                        for (_, _, tool_name, parsed_args) in pending_exec
                    ),
                    return_exceptions=True,
                )

                done_ts = now_ms()
                for (tc, search_block, _, _), outcome in zip(pending_exec, exec_results):
                    if isinstance(outcome, Exception):
                        err_msg = str(outcome) or "联网执行异常"
                        outcome_dict = {
                            "ok": False,
                            "results": [],
                            "text_for_model": f"联网工具执行异常：{err_msg}",
                            "error": err_msg,
                        }
                    else:
                        outcome_dict = outcome

                    search_block["status"] = "done" if outcome_dict.get("ok") else "error"
                    search_block["results"] = outcome_dict.get("results") or []
                    search_block["error"] = outcome_dict.get("error")
                    search_block["endedAt"] = done_ts
                    yield _sse("search_result", {"block": search_block})

                    working_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": str(tc.get("id") or search_block["id"]),
                            "content": str(outcome_dict.get("text_for_model") or ""),
                        }
                    )

                _persist_assistant_state(
                    session_id,
                    assistant_msg_id,
                    session_title,
                    blocks,
                    "streaming",
                    None,
                    None,
                    None,
                    provider_cfg.id,
                    model_cfg.model_id,
                    log_usage=False,
                )

                if cancel_ev.is_set() or await request.is_disconnected():
                    final_status = "stopped"
                    stop_reason = "user_stopped"
                    break

                round_idx += 1

        except asyncio.CancelledError:
            final_status = "stopped"
            stop_reason = "user_stopped"
        except ProviderError as exc:
            final_status = "error"
            error_obj = exc.to_dict()
            logger.warning("模型请求失败 (%s/%s): %s", provider_cfg.id, model_cfg.model_id, exc.message)
            yield _sse("error", {"error": error_obj})
        except Exception as exc:
            final_status = "error"
            error_obj = {
                "kind": "internal",
                "message": f"本地服务处理异常：{exc}",
                "retryable": True,
            }
            logger.exception("流式生成异常")
            yield _sse("error", {"error": error_obj})
        finally:
            if _cancel_events.get(session_id) is cancel_ev:
                _cancel_events.pop(session_id, None)

            end_ts = now_ms()
            for blk in blocks:
                if blk.get("type") == "thinking" and "startedAt" in blk and "endedAt" not in blk:
                    blk["endedAt"] = end_ts

            # 若上游未返回真实 usage 且已有生成文本，则回退到本地估算并明确标注 is_estimated=True
            answer_text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
            think_text = "".join(b.get("thinking", "") for b in blocks if b.get("type") == "thinking")
            if usage_data is None and (answer_text or think_text):
                usage_data = {
                    "prompt_tokens": estimated_prompt_tokens,
                    "completion_tokens": estimate_tokens(answer_text + think_text),
                    "cached_tokens": 0,
                    "is_estimated": True,
                }

            _persist_assistant_state(
                session_id,
                assistant_msg_id,
                session_title,
                blocks,
                final_status,
                stop_reason,
                error_obj,
                usage_data,
                provider_cfg.id,
                model_cfg.model_id,
                log_usage=(usage_data is not None and final_status in ("done", "stopped")),
            )
            yield _sse(
                "done",
                {
                    "sessionId": session_id,
                    "assistantMessageId": assistant_msg_id,
                    "status": final_status,
                    "stopReason": stop_reason,
                    "usage": usage_data,
                    "error": error_obj,
                },
            )

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _persist_assistant_state(
    session_id: str,
    assistant_msg_id: str,
    session_title: str,
    blocks: list[dict[str, Any]],
    status: str,
    stop_reason: str | None,
    error_obj: dict[str, Any] | None,
    usage_data: dict[str, Any] | None,
    provider_id: str,
    model_id: str,
    *,
    log_usage: bool,
) -> None:
    answer_text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
    ts = now_ms()
    with db_session() as conn:
        pt = usage_data["prompt_tokens"] if usage_data else None
        ct = usage_data["completion_tokens"] if usage_data else None
        cat = usage_data["cached_tokens"] if usage_data else None
        is_est = int(bool(usage_data.get("is_estimated"))) if usage_data else 0

        conn.execute(
            """
            UPDATE messages
            SET content = ?, blocks_json = ?, status = ?, stop_reason = ?, error_json = ?,
                prompt_tokens = ?, completion_tokens = ?, cached_tokens = ?, token_estimated = ?
            WHERE id = ?
            """,
            (
                answer_text,
                json.dumps(blocks, ensure_ascii=False),
                status,
                stop_reason,
                json.dumps(error_obj, ensure_ascii=False) if error_obj else None,
                pt,
                ct,
                cat,
                is_est,
                assistant_msg_id,
            ),
        )
        conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (ts, session_id))
        if status in ("done", "stopped") and answer_text.strip():
            upsert_message_fts(conn, session_id, assistant_msg_id, session_title, answer_text, "")
        if log_usage and usage_data:
            conn.execute(
                """
                INSERT INTO usage_logs
                (id, session_id, message_id, provider_id, model_id, prompt_tokens, completion_tokens, cached_tokens, is_estimated, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    session_id,
                    assistant_msg_id,
                    provider_id,
                    model_id,
                    int(pt or 0),
                    int(ct or 0),
                    int(cat or 0),
                    is_est,
                    ts,
                ),
            )


@router.post("/send")
async def send_chat(request: Request, body: SendChatBody):
    text = (body.content or "").strip()
    if not text and not body.attachments:
        raise HTTPException(status_code=400, detail="消息内容与附件不能同时为空")

    with db_session() as conn:
        settings = get_all_settings(conn)
        provider_cfg, model_cfg = _resolve_provider_and_model(
            conn, body.providerId, body.modelId, settings
        )
        thinking = body.thinking if body.thinking is not None else bool(settings.get("thinking", True))
        reasoning_effort = body.reasoningEffort or str(settings.get("reasoningEffort", "medium"))
        web_search = body.webSearch if body.webSearch is not None else bool(settings.get("webSearch", True))
        ts = now_ms()

        session_id = body.sessionId
        if session_id:
            if session_id in _cancel_events:
                raise HTTPException(status_code=409, detail="当前对话正在生成中，请先停止后再发送")
            full_session = load_session_full(conn, session_id)
            if not full_session:
                raise HTTPException(status_code=404, detail="对话不存在")
            visible_history = get_visible_path(full_session["messages"], full_session.get("rootMessageId"))
            parent_id = visible_history[-1]["id"] if visible_history else None
            session_title = full_session["title"]
            context_summary = full_session.get("contextSummary")
            # 更新会话当前选用的模型
            conn.execute(
                "UPDATE sessions SET provider_id = ?, model_id = ?, updated_at = ? WHERE id = ?",
                (provider_cfg.id, model_cfg.model_id, ts, session_id),
            )
        else:
            session_id = str(uuid.uuid4())
            att_names: list[str] = []
            for a in body.attachments:
                ar = conn.execute("SELECT original_name FROM attachments WHERE id = ?", (a.id,)).fetchone()
                if ar:
                    att_names.append(ar["original_name"])
            session_title = generate_local_title(text, att_names)
            conn.execute(
                """
                INSERT INTO sessions
                (id, title, category_id, pinned, archived, provider_id, model_id, root_message_id, created_at, updated_at)
                VALUES (?, ?, ?, 0, 0, ?, ?, NULL, ?, ?)
                """,
                (session_id, session_title, body.categoryId, provider_cfg.id, model_cfg.model_id, ts, ts),
            )
            visible_history = []
            parent_id = None
            context_summary = None

        user_msg_id = str(uuid.uuid4())
        _insert_message(
            conn,
            msg_id=user_msg_id,
            session_id=session_id,
            parent_id=parent_id,
            role="user",
            content=text,
            blocks=[],
            provider_id=None,
            model_id=None,
            thinking=False,
            reasoning_effort=None,
            status="done",
            created_at=ts,
        )

        attached_names: list[str] = []
        for idx, att in enumerate(body.attachments):
            ar = conn.execute("SELECT id, original_name FROM attachments WHERE id = ?", (att.id,)).fetchone()
            if not ar:
                continue
            attached_names.append(ar["original_name"])
            conn.execute(
                """
                INSERT OR REPLACE INTO message_attachments(message_id, attachment_id, sort_order, selected_pages_json)
                VALUES (?, ?, ?, ?)
                """,
                (user_msg_id, att.id, idx, json.dumps(att.selectedPages)),
            )

        if not session_title:
            session_title = generate_local_title(text, attached_names)
            conn.execute("UPDATE sessions SET title = ? WHERE id = ?", (session_title, session_id))
            update_session_title_fts(conn, session_id, session_title)

        upsert_message_fts(conn, session_id, user_msg_id, session_title, text, " ".join(attached_names))

        assistant_msg_id = str(uuid.uuid4())
        _insert_message(
            conn,
            msg_id=assistant_msg_id,
            session_id=session_id,
            parent_id=user_msg_id,
            role="assistant",
            content="",
            blocks=[],
            provider_id=provider_cfg.id,
            model_id=model_cfg.model_id,
            thinking=thinking,
            reasoning_effort=reasoning_effort if model_cfg.supports_reasoning else None,
            status="pending",
            created_at=ts + 1,
        )

        updated_full = load_session_full(conn, session_id)
        user_msg_full = next(m for m in updated_full["messages"] if m["id"] == user_msg_id)  # type: ignore[index]

    return _stream_assistant_reply(
        request,
        session_id=session_id,
        user_msg_id=user_msg_id,
        assistant_msg_id=assistant_msg_id,
        history_before_user=visible_history,
        user_msg_full=user_msg_full,
        provider_cfg=provider_cfg,
        model_cfg=model_cfg,
        thinking=thinking,
        reasoning_effort=reasoning_effort,
        web_search=web_search,
        context_summary=context_summary,
        max_history_rounds=body.maxHistoryRounds,
        settings=settings,
        session_title=session_title,
    )


@router.post("/regenerate")
async def regenerate_chat(request: Request, body: RegenerateBody):
    if body.sessionId in _cancel_events:
        raise HTTPException(status_code=409, detail="当前对话正在生成中，请先停止")

    with db_session() as conn:
        full = load_session_full(conn, body.sessionId)
        if not full:
            raise HTTPException(status_code=404, detail="对话不存在")
        visible = get_visible_path(full["messages"], full.get("rootMessageId"))
        if not visible:
            raise HTTPException(status_code=400, detail="当前对话没有可重新生成的消息")

        idx = len(visible) - 1 if not body.messageId else next(
            (i for i, m in enumerate(visible) if m["id"] == body.messageId), -1
        )
        if idx < 1 or visible[idx]["role"] != "assistant" or visible[idx - 1]["role"] != "user":
            raise HTTPException(status_code=400, detail="找不到对应的提问与助手回复")

        user_msg = visible[idx - 1]
        history_before_user = visible[: idx - 1]
        settings = get_all_settings(conn)
        provider_cfg, model_cfg = _resolve_provider_and_model(
            conn,
            body.providerId or full.get("providerId"),
            body.modelId or full.get("modelId"),
            settings,
        )
        thinking = body.thinking if body.thinking is not None else bool(settings.get("thinking", True))
        reasoning_effort = body.reasoningEffort or str(settings.get("reasoningEffort", "medium"))
        web_search = body.webSearch if body.webSearch is not None else bool(settings.get("webSearch", True))
        ts = now_ms()
        assistant_msg_id = str(uuid.uuid4())

        # 作为同一用户问题的新兄弟分支插入，保留原回答与后续所有分支
        _insert_message(
            conn,
            msg_id=assistant_msg_id,
            session_id=body.sessionId,
            parent_id=user_msg["id"],
            role="assistant",
            content="",
            blocks=[],
            provider_id=provider_cfg.id,
            model_id=model_cfg.model_id,
            thinking=thinking,
            reasoning_effort=reasoning_effort if model_cfg.supports_reasoning else None,
            status="pending",
            created_at=ts,
        )
        session_title = full["title"]
        context_summary = full.get("contextSummary")

    return _stream_assistant_reply(
        request,
        session_id=body.sessionId,
        user_msg_id=user_msg["id"],
        assistant_msg_id=assistant_msg_id,
        history_before_user=history_before_user,
        user_msg_full=user_msg,
        provider_cfg=provider_cfg,
        model_cfg=model_cfg,
        thinking=thinking,
        reasoning_effort=reasoning_effort,
        web_search=web_search,
        context_summary=context_summary,
        max_history_rounds=body.maxHistoryRounds,
        settings=settings,
        session_title=session_title,
    )


@router.post("/edit")
async def edit_message_branch(request: Request, body: EditMessageBody):
    if body.sessionId in _cancel_events:
        raise HTTPException(status_code=409, detail="当前对话正在生成中，请先停止")
    new_text = (body.content or "").strip()

    with db_session() as conn:
        full = load_session_full(conn, body.sessionId)
        if not full:
            raise HTTPException(status_code=404, detail="对话不存在")
        visible = get_visible_path(full["messages"], full.get("rootMessageId"))
        idx = next((i for i, m in enumerate(visible) if m["id"] == body.messageId), -1)
        if idx < 0 or visible[idx]["role"] != "user":
            raise HTTPException(status_code=400, detail="只能编辑用户消息")

        old_user = visible[idx]
        if not new_text and not old_user.get("files"):
            raise HTTPException(status_code=400, detail="编辑后的消息内容不能为空")

        parent_id = visible[idx - 1]["id"] if idx > 0 else None
        history_before_user = visible[:idx]
        settings = get_all_settings(conn)
        provider_cfg, model_cfg = _resolve_provider_and_model(
            conn,
            body.providerId or full.get("providerId"),
            body.modelId or full.get("modelId"),
            settings,
        )
        thinking = body.thinking if body.thinking is not None else bool(settings.get("thinking", True))
        reasoning_effort = body.reasoningEffort or str(settings.get("reasoningEffort", "medium"))
        web_search = body.webSearch if body.webSearch is not None else bool(settings.get("webSearch", True))
        ts = now_ms()

        new_user_id = str(uuid.uuid4())
        _insert_message(
            conn,
            msg_id=new_user_id,
            session_id=body.sessionId,
            parent_id=parent_id,
            role="user",
            content=new_text,
            blocks=[],
            provider_id=None,
            model_id=None,
            thinking=False,
            reasoning_effort=None,
            status="done",
            created_at=ts,
        )

        # 复用原用户消息的附件引用（共享同一附件 ID，不复制文件）
        att_names: list[str] = []
        for sort_idx, f in enumerate(old_user.get("files") or []):
            att_names.append(f["name"])
            conn.execute(
                """
                INSERT OR REPLACE INTO message_attachments(message_id, attachment_id, sort_order, selected_pages_json)
                VALUES (?, ?, ?, ?)
                """,
                (new_user_id, f["id"], sort_idx, json.dumps(f.get("selectedPages") or [])),
            )
        upsert_message_fts(conn, body.sessionId, new_user_id, full["title"], new_text, " ".join(att_names))

        assistant_msg_id = str(uuid.uuid4())
        _insert_message(
            conn,
            msg_id=assistant_msg_id,
            session_id=body.sessionId,
            parent_id=new_user_id,
            role="assistant",
            content="",
            blocks=[],
            provider_id=provider_cfg.id,
            model_id=model_cfg.model_id,
            thinking=thinking,
            reasoning_effort=reasoning_effort if model_cfg.supports_reasoning else None,
            status="pending",
            created_at=ts + 1,
        )

        updated_full = load_session_full(conn, body.sessionId)
        user_msg_full = next(m for m in updated_full["messages"] if m["id"] == new_user_id)  # type: ignore[index]
        session_title = full["title"]
        context_summary = full.get("contextSummary")

    return _stream_assistant_reply(
        request,
        session_id=body.sessionId,
        user_msg_id=new_user_id,
        assistant_msg_id=assistant_msg_id,
        history_before_user=history_before_user,
        user_msg_full=user_msg_full,
        provider_cfg=provider_cfg,
        model_cfg=model_cfg,
        thinking=thinking,
        reasoning_effort=reasoning_effort,
        web_search=web_search,
        context_summary=context_summary,
        max_history_rounds=body.maxHistoryRounds,
        settings=settings,
        session_title=session_title,
    )


@router.post("/stop/{session_id}")
def stop_chat(session_id: str) -> dict[str, Any]:
    ev = _cancel_events.get(session_id)
    if ev:
        ev.set()
        return {"ok": True, "stopped": True}
    return {"ok": True, "stopped": False}


@router.post("/summarize/{session_id}")
async def summarize_session_context(session_id: str) -> dict[str, Any]:
    """按需为长对话生成上下文压缩摘要（保存在 session.context_summary，绝不删改本地原始历史）。"""
    with db_session() as conn:
        full = load_session_full(conn, session_id)
        if not full:
            raise HTTPException(status_code=404, detail="对话不存在")
        visible = get_visible_path(full["messages"], full.get("rootMessageId"))
        if len(visible) < 4:
            raise HTTPException(status_code=400, detail="当前对话轮次较少，无需压缩摘要")
        settings = get_all_settings(conn)
        provider_cfg, model_cfg = _resolve_provider_and_model(
            conn, full.get("providerId"), full.get("modelId"), settings
        )

    lines: list[str] = []
    for m in visible[:-2]:
        role = "用户" if m["role"] == "user" else "助手"
        txt = m.get("content", "")
        if m["role"] == "assistant":
            blocks = m.get("blocks") or []
            txt = "".join(b.get("text", "") for b in blocks if b.get("type") == "text") or txt
        if txt.strip():
            lines.append(f"{role}：{txt.strip()[:1200]}")

    transcript = "\n\n".join(lines)[-24000:]
    adapter = get_adapter(provider_cfg.protocol)
    prompt_msgs = [
        {
            "role": "system",
            "content": "请将以下科研多轮对话压缩为简洁、信息密度高的中文背景摘要（保留核心研究问题、已推导的关键公式/结论、实验参数与未决问题，不超过 500 字）。",
        },
        {"role": "user", "content": transcript},
    ]

    chunks: list[str] = []
    try:
        async for ev in adapter.stream_chat(
            provider_cfg, model_cfg, prompt_msgs, thinking=False, max_tokens=800
        ):
            if ev.type == "text_delta" and ev.text:
                chunks.append(ev.text)
    except ProviderError as exc:
        raise HTTPException(status_code=exc.status_code or 400, detail=exc.to_dict()) from exc

    summary = "".join(chunks).strip()
    if not summary:
        raise HTTPException(status_code=500, detail="模型未返回有效摘要")

    with db_session() as conn:
        conn.execute("UPDATE sessions SET context_summary = ? WHERE id = ?", (summary, session_id))
    return {"ok": True, "summary": summary}


@router.post("/auto-title/{session_id}")
async def ai_auto_title(session_id: str) -> dict[str, Any]:
    """可选的 AI 自动命名功能（默认关闭，仅在用户主动触发或开启时调用）。"""
    with db_session() as conn:
        full = load_session_full(conn, session_id)
        if not full:
            raise HTTPException(status_code=404, detail="对话不存在")
        visible = get_visible_path(full["messages"], full.get("rootMessageId"))
        if not visible:
            raise HTTPException(status_code=400, detail="对话为空")
        settings = get_all_settings(conn)
        provider_cfg, model_cfg = _resolve_provider_and_model(
            conn, full.get("providerId"), full.get("modelId"), settings
        )

    snippet = "\n".join(
        f"{m['role']}: {(m.get('content') or '')[:400]}" for m in visible[:2]
    )
    adapter = get_adapter(provider_cfg.protocol)
    chunks: list[str] = []
    try:
        async for ev in adapter.stream_chat(
            provider_cfg,
            model_cfg,
            [
                {
                    "role": "system",
                    "content": "请根据对话内容生成一个简短精准的中文标题（不超过18字，不要加引号、书名号或标点）。",
                },
                {"role": "user", "content": snippet},
            ],
            thinking=False,
            max_tokens=40,
        ):
            if ev.type == "text_delta" and ev.text:
                chunks.append(ev.text)
    except ProviderError as exc:
        raise HTTPException(status_code=exc.status_code or 400, detail=exc.to_dict()) from exc

    title = "".join(chunks).strip().strip('"\'《》【】')[:32] or full["title"]
    with db_session() as conn:
        conn.execute("UPDATE sessions SET title = ? WHERE id = ?", (title, session_id))
        update_session_title_fts(conn, session_id, title)
    return {"ok": True, "title": title}


@router.post("/quick-translate")
async def quick_translate(body: QuickTranslateBody, request: Request):
    """PDF 划词语境速译：直接复用当前模型配置流式返回，关闭深度思考，不写入会话历史。"""
    selected = " ".join(body.text.strip().split())[:1500]
    if not selected:
        raise HTTPException(status_code=400, detail="待翻译文本不能为空")
    context_snip = " ".join(body.context.strip().split())[:800]
    doc_name = body.docName.strip()[:160]

    with db_session() as conn:
        settings = get_all_settings(conn)
        provider_cfg, model_cfg = _resolve_provider_and_model(
            conn, body.providerId, body.modelId, settings
        )

    if not provider_cfg.api_key:
        raise HTTPException(status_code=400, detail="尚未配置 API Key，请先在设置中填写后使用划词翻译。")

    # 判断是否为单词/短语（<= 4 个英文词且较短，不含句子终止标点）
    word_tokens = [w for w in selected.split(" ") if w]
    is_term = (
        len(word_tokens) <= 4
        and len(selected) <= 48
        and not any(ch in selected for ch in ".?!。？！\n")
    )

    if is_term:
        sys_prompt = (
            "你是极速科研英汉词典。直接输出极简中文，不要任何客套，总计不超过 55 字：\n"
            "1. 首行：**词性. 核心释义**（优先该学科专业义）；\n"
            "2. 次行（仅当给了原句语境时）：**语境**：15 字内说明在句中的具体含义。"
        )
    else:
        sys_prompt = (
            "你是极速科研文献翻译助手。直接将选中英文学术片段译为准确通顺的中文，"
            "保留关键专业缩写，不要开场白、解释或多余分段。"
        )

    user_parts = []
    if doc_name:
        page_hint = f"（p.{body.pageNum}）" if body.pageNum else ""
        user_parts.append(f"文献：{doc_name}{page_hint}")
    user_parts.append(f"选中：{selected}")
    if context_snip and context_snip.lower() != selected.lower():
        # 仅保留紧邻该词的精简原句窗口，减小输入开销
        user_parts.append(f"原句：{context_snip[:320]}")
    user_prompt = "\n".join(user_parts)

    adapter = get_adapter(provider_cfg.protocol)
    prompt_msgs = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_prompt},
    ]

    async def event_gen() -> AsyncIterator[str]:
        chunks: list[str] = []
        try:
            async for ev in adapter.stream_chat(
                provider_cfg,
                model_cfg,
                prompt_msgs,
                thinking=False,
                reasoning_effort_override="low",
                max_tokens=480 if not is_term else 180,
            ):
                if await request.is_disconnected():
                    break
                if ev.type == "text_delta" and ev.text:
                    chunks.append(ev.text)
                    yield _sse("delta", {"text": ev.text})
                elif ev.type == "error" and ev.error:
                    msg = str(ev.error.get("message") or "翻译失败")
                    yield _sse("error", {"message": msg})
                    return
            yield _sse("done", {"text": "".join(chunks).strip()})
        except ProviderError as exc:
            yield _sse("error", {"message": exc.message})
        except Exception as exc:
            get_logger().warning("quick_translate 失败: %s", exc)
            yield _sse("error", {"message": f"划词翻译请求失败：{exc}"})

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
