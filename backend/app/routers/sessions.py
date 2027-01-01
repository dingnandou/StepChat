from __future__ import annotations

import json
import re
import sqlite3
import uuid
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel

from ..context import estimate_tokens, get_visible_path
from ..db import (
    db_session,
    delete_session_fts,
    get_all_settings,
    now_ms,
    update_session_title_fts,
)
from ..files import cleanup_unreferenced_attachments, serialize_attachment

router = APIRouter(prefix="/api", tags=["sessions"])


class CategoryCreate(BaseModel):
    name: str


class CategoryUpdate(BaseModel):
    name: str | None = None
    sortOrder: int | None = None


class SessionCreate(BaseModel):
    title: str = ""
    categoryId: str | None = None
    providerId: str | None = None
    modelId: str | None = None


class SessionUpdate(BaseModel):
    title: str | None = None
    categoryId: str | None = None
    clearCategory: bool = False
    pinned: bool | None = None
    archived: bool | None = None
    providerId: str | None = None
    modelId: str | None = None
    contextSummary: str | None = None


class SelectVersionBody(BaseModel):
    messageId: str


def _serialize_session_summary(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "title": row["title"],
        "categoryId": row["category_id"],
        "pinned": bool(row["pinned"]),
        "archived": bool(row["archived"]),
        "providerId": row["provider_id"],
        "modelId": row["model_id"],
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def load_session_full(conn: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    srow = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    if not srow:
        return None
    mrows = conn.execute(
        "SELECT * FROM messages WHERE session_id = ? ORDER BY created_at ASC",
        (session_id,),
    ).fetchall()

    msg_ids = [r["id"] for r in mrows]
    files_by_msg: dict[str, list[dict[str, Any]]] = {}
    if msg_ids:
        placeholders = ",".join("?" for _ in msg_ids)
        arows = conn.execute(
            f"""
            SELECT ma.message_id, ma.selected_pages_json, a.*
            FROM message_attachments ma
            JOIN attachments a ON a.id = ma.attachment_id
            WHERE ma.message_id IN ({placeholders})
            ORDER BY ma.sort_order ASC
            """,
            msg_ids,
        ).fetchall()
        for ar in arows:
            item = serialize_attachment(ar)
            try:
                item["selectedPages"] = json.loads(ar["selected_pages_json"] or "[]")
            except Exception:
                item["selectedPages"] = []
            files_by_msg.setdefault(ar["message_id"], []).append(item)

    messages: list[dict[str, Any]] = []
    total_prompt = 0
    total_completion = 0
    total_cached = 0
    for mr in mrows:
        try:
            blocks = json.loads(mr["blocks_json"] or "[]")
        except Exception:
            blocks = []
        try:
            error_obj = json.loads(mr["error_json"]) if mr["error_json"] else None
        except Exception:
            error_obj = None

        usage = None
        if mr["prompt_tokens"] is not None or mr["completion_tokens"] is not None:
            pt = int(mr["prompt_tokens"] or 0)
            ct = int(mr["completion_tokens"] or 0)
            cat = int(mr["cached_tokens"] or 0)
            total_prompt += pt
            total_completion += ct
            total_cached += cat
            usage = {
                "promptTokens": pt,
                "completionTokens": ct,
                "cachedTokens": cat,
                "estimated": bool(mr["token_estimated"]),
            }

        messages.append(
            {
                "id": mr["id"],
                "parentId": mr["parent_id"],
                "selectedChildId": mr["selected_child_id"],
                "role": mr["role"],
                "content": mr["content"],
                "files": files_by_msg.get(mr["id"], []),
                "blocks": blocks,
                "providerId": mr["provider_id"],
                "modelId": mr["model_id"],
                "thinking": bool(mr["thinking_enabled"]),
                "reasoningEffort": mr["reasoning_effort"],
                "status": mr["status"],
                "stopReason": mr["stop_reason"],
                "error": error_obj,
                "usage": usage,
                "createdAt": mr["created_at"],
            }
        )

    summary = _serialize_session_summary(srow)
    summary["rootMessageId"] = srow["root_message_id"]
    summary["contextSummary"] = srow["context_summary"]
    summary["messages"] = messages
    summary["usageSummary"] = {
        "promptTokens": total_prompt,
        "completionTokens": total_completion,
        "cachedTokens": total_cached,
        "totalTokens": total_prompt + total_completion,
    }
    return summary


# ---------- Categories ----------


@router.get("/categories")
def list_categories() -> list[dict[str, Any]]:
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT c.*, COUNT(s.id) AS session_count
            FROM categories c
            LEFT JOIN sessions s ON s.category_id = c.id AND s.archived = 0
            GROUP BY c.id
            ORDER BY c.sort_order ASC, c.created_at ASC
            """
        ).fetchall()
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "sortOrder": r["sort_order"],
                "sessionCount": r["session_count"],
                "createdAt": r["created_at"],
            }
            for r in rows
        ]


@router.post("/categories")
def create_category(body: CategoryCreate) -> dict[str, Any]:
    name = body.name.strip()
    if not name or len(name) > 40:
        raise HTTPException(status_code=400, detail="分类名称需在 1 到 40 字之间")
    with db_session() as conn:
        exists = conn.execute("SELECT 1 FROM categories WHERE name = ?", (name,)).fetchone()
        if exists:
            raise HTTPException(status_code=409, detail="该分类名称已存在")
        max_order = conn.execute("SELECT COALESCE(MAX(sort_order), 0) FROM categories").fetchone()[0]
        cat_id = f"cat-{uuid.uuid4().hex[:8]}"
        ts = now_ms()
        conn.execute(
            "INSERT INTO categories(id, name, sort_order, created_at) VALUES (?, ?, ?, ?)",
            (cat_id, name, int(max_order) + 1, ts),
        )
        return {"id": cat_id, "name": name, "sortOrder": int(max_order) + 1, "sessionCount": 0, "createdAt": ts}


@router.patch("/categories/{category_id}")
def update_category(category_id: str, body: CategoryUpdate) -> dict[str, Any]:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM categories WHERE id = ?", (category_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="分类不存在")
        new_name = body.name.strip() if body.name is not None else row["name"]
        if not new_name or len(new_name) > 40:
            raise HTTPException(status_code=400, detail="分类名称需在 1 到 40 字之间")
        new_order = body.sortOrder if body.sortOrder is not None else row["sort_order"]
        try:
            conn.execute(
                "UPDATE categories SET name = ?, sort_order = ? WHERE id = ?",
                (new_name, new_order, category_id),
            )
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="分类名称重复") from exc
        return {"id": category_id, "name": new_name, "sortOrder": new_order, "createdAt": row["created_at"]}


@router.delete("/categories/{category_id}")
def delete_category(category_id: str) -> dict[str, Any]:
    with db_session() as conn:
        cur = conn.execute("DELETE FROM categories WHERE id = ?", (category_id,))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="分类不存在")
        return {"ok": True}


# ---------- Sessions ----------


@router.get("/sessions")
def list_sessions(
    q: str | None = Query(default=None),
    categoryId: str | None = Query(default=None),
    archived: bool = Query(default=False),
) -> list[dict[str, Any]]:
    with db_session() as conn:
        query = (q or "").strip()
        if not query:
            params: list[Any] = [int(archived)]
            sql = "SELECT * FROM sessions WHERE archived = ?"
            if categoryId:
                sql += " AND category_id = ?"
                params.append(categoryId)
            sql += " ORDER BY pinned DESC, updated_at DESC"
            rows = conn.execute(sql, params).fetchall()
            return [_serialize_session_summary(r) for r in rows]

        # 使用 SQLite FTS5 搜索对话标题、消息正文、附件名称与论文解析文本，并兼容 LIKE 中文子串搜索
        matched_ids: set[str] = set()
        like_pat = f"%{query}%"

        # 1) 标题直接子串匹配
        for r in conn.execute(
            "SELECT id FROM sessions WHERE archived = ? AND title LIKE ?",
            (int(archived), like_pat),
        ).fetchall():
            matched_ids.add(r["id"])

        # 2) FTS5 搜索消息与附件名
        tokens = re.findall(r"[\w\u4e00-\u9fff]+", query)
        if tokens:
            fts_expr = " AND ".join(f'"{t}"*' for t in tokens[:6])
            try:
                for r in conn.execute(
                    "SELECT DISTINCT session_id FROM messages_fts WHERE messages_fts MATCH ? LIMIT 200",
                    (fts_expr,),
                ).fetchall():
                    matched_ids.add(r["session_id"])
            except sqlite3.OperationalError:
                pass
            # 3) FTS5 搜索论文解析页面，反查关联的会话
            try:
                att_rows = conn.execute(
                    "SELECT DISTINCT attachment_id FROM document_pages_fts WHERE document_pages_fts MATCH ? LIMIT 100",
                    (fts_expr,),
                ).fetchall()
                if att_rows:
                    att_ids = [r["attachment_id"] for r in att_rows]
                    ph = ",".join("?" for _ in att_ids)
                    for sr in conn.execute(
                        f"""
                        SELECT DISTINCT m.session_id
                        FROM message_attachments ma
                        JOIN messages m ON m.id = ma.message_id
                        WHERE ma.attachment_id IN ({ph})
                        """,
                        att_ids,
                    ).fetchall():
                        matched_ids.add(sr["session_id"])
            except sqlite3.OperationalError:
                pass

        # 4) 补充中文短语子串兜底匹配（FTS5 unicode61 对未分词连续中文可能漏召回）
        for r in conn.execute(
            "SELECT DISTINCT session_id FROM messages WHERE content LIKE ? LIMIT 100",
            (like_pat,),
        ).fetchall():
            matched_ids.add(r["session_id"])
        for r in conn.execute(
            """
            SELECT DISTINCT m.session_id
            FROM document_pages dp
            JOIN message_attachments ma ON ma.attachment_id = dp.attachment_id
            JOIN messages m ON m.id = ma.message_id
            WHERE dp.text_content LIKE ?
            LIMIT 100
            """,
            (like_pat,),
        ).fetchall():
            matched_ids.add(r["session_id"])
        for r in conn.execute(
            """
            SELECT DISTINCT m.session_id
            FROM attachments a
            JOIN message_attachments ma ON ma.attachment_id = a.id
            JOIN messages m ON m.id = ma.message_id
            WHERE a.original_name LIKE ?
            LIMIT 100
            """,
            (like_pat,),
        ).fetchall():
            matched_ids.add(r["session_id"])

        if not matched_ids:
            return []
        ph = ",".join("?" for _ in matched_ids)
        params = [int(archived), *matched_ids]
        sql = f"SELECT * FROM sessions WHERE archived = ? AND id IN ({ph})"
        if categoryId:
            sql += " AND category_id = ?"
            params.append(categoryId)
        sql += " ORDER BY pinned DESC, updated_at DESC"
        rows = conn.execute(sql, params).fetchall()
        return [_serialize_session_summary(r) for r in rows]


@router.post("/sessions")
def create_session(body: SessionCreate) -> dict[str, Any]:
    with db_session() as conn:
        settings = get_all_settings(conn)
        sid = str(uuid.uuid4())
        ts = now_ms()
        provider_id = body.providerId or settings.get("activeProviderId")
        model_id = body.modelId or settings.get("activeModelId")
        conn.execute(
            """
            INSERT INTO sessions
            (id, title, category_id, pinned, archived, provider_id, model_id, root_message_id, created_at, updated_at)
            VALUES (?, ?, ?, 0, 0, ?, ?, NULL, ?, ?)
            """,
            (sid, body.title.strip(), body.categoryId, provider_id, model_id, ts, ts),
        )
        return load_session_full(conn, sid)  # type: ignore[return-value]


@router.get("/sessions/{session_id}")
def get_session(session_id: str) -> dict[str, Any]:
    with db_session() as conn:
        session = load_session_full(conn, session_id)
        if not session:
            raise HTTPException(status_code=404, detail="对话不存在")
        return session


@router.patch("/sessions/{session_id}")
def update_session(session_id: str, body: SessionUpdate) -> dict[str, Any]:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="对话不存在")

        title = body.title.strip() if body.title is not None else row["title"]
        category_id = None if body.clearCategory else (body.categoryId if body.categoryId is not None else row["category_id"])
        pinned = int(body.pinned) if body.pinned is not None else row["pinned"]
        archived = int(body.archived) if body.archived is not None else row["archived"]
        provider_id = body.providerId if body.providerId is not None else row["provider_id"]
        model_id = body.modelId if body.modelId is not None else row["model_id"]
        context_summary = body.contextSummary if body.contextSummary is not None else row["context_summary"]

        conn.execute(
            """
            UPDATE sessions
            SET title = ?, category_id = ?, pinned = ?, archived = ?,
                provider_id = ?, model_id = ?, context_summary = ?
            WHERE id = ?
            """,
            (title, category_id, pinned, archived, provider_id, model_id, context_summary, session_id),
        )
        if body.title is not None:
            update_session_title_fts(conn, session_id, title)
        updated = conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
        return _serialize_session_summary(updated)


@router.delete("/sessions/{session_id}")
def delete_session(session_id: str) -> dict[str, Any]:
    with db_session() as conn:
        row = conn.execute("SELECT id FROM sessions WHERE id = ?", (session_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="对话不存在")
        delete_session_fts(conn, session_id)
        conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        # 安全清理不再被任何其他对话引用的孤立附件（绝不误删共享附件或 Zotero 原文件）
        cleaned = cleanup_unreferenced_attachments(conn)
        return {"ok": True, "cleanedAttachments": cleaned}


@router.post("/sessions/{session_id}/select-version")
def select_version(session_id: str, body: SelectVersionBody) -> dict[str, Any]:
    with db_session() as conn:
        session = load_session_full(conn, session_id)
        if not session:
            raise HTTPException(status_code=404, detail="对话不存在")
        target = conn.execute(
            "SELECT * FROM messages WHERE id = ? AND session_id = ?",
            (body.messageId, session_id),
        ).fetchone()
        if not target:
            raise HTTPException(status_code=404, detail="目标消息不存在")

        if target["parent_id"] is None:
            conn.execute(
                "UPDATE sessions SET root_message_id = ? WHERE id = ?",
                (target["id"], session_id),
            )
        else:
            conn.execute(
                "UPDATE messages SET selected_child_id = ? WHERE id = ?",
                (target["id"], target["parent_id"]),
            )
        return load_session_full(conn, session_id)  # type: ignore[return-value]


@router.get("/sessions/{session_id}/context-info")
def get_context_info(session_id: str) -> dict[str, Any]:
    with db_session() as conn:
        session = load_session_full(conn, session_id)
        if not session:
            raise HTTPException(status_code=404, detail="对话不存在")
        settings = get_all_settings(conn)
        provider_id = session["providerId"] or settings["activeProviderId"]
        model_id = session["modelId"] or settings["activeModelId"]
        mrow = conn.execute(
            "SELECT context_window FROM models WHERE provider_id = ? AND model_id = ? LIMIT 1",
            (provider_id, model_id),
        ).fetchone()
        context_window = int(mrow["context_window"]) if mrow else 128000

        visible = get_visible_path(session["messages"], session.get("rootMessageId"))
        est = 0
        for msg in visible:
            if msg["role"] == "user":
                est += estimate_tokens(msg.get("content", ""))
                for f in msg.get("files") or []:
                    if f.get("isImage"):
                        est += 1200
                    else:
                        prow = conn.execute(
                            "SELECT COALESCE(SUM(LENGTH(text_content)), 0) AS total_len FROM document_pages WHERE attachment_id = ?",
                            (f["id"],),
                        ).fetchone()
                        est += int((prow["total_len"] or 0) * 0.4)
            else:
                blocks = msg.get("blocks") or []
                txt = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
                est += estimate_tokens(txt or msg.get("content", ""))

        ratio = min(1.0, est / max(1, context_window))
        return {
            "estimatedTokens": est,
            "contextWindow": context_window,
            "usageRatio": round(ratio, 4),
            "warning": ratio >= 0.75,
            "hasSummary": bool(session.get("contextSummary")),
            "visibleMessageCount": len(visible),
            "estimated": True,
        }


@router.get("/sessions/{session_id}/export")
def export_single_session(session_id: str, format: str = Query(default="md")):
    with db_session() as conn:
        session = load_session_full(conn, session_id)
        if not session:
            raise HTTPException(status_code=404, detail="对话不存在")
        safe_title = re.sub(r'[\\/:*?"<>|]+', "_", session["title"] or "StepChat对话")[:60]

        if format.lower() == "json":
            payload = json.dumps(session, ensure_ascii=False, indent=2)
            return Response(
                content=payload.encode("utf-8"),
                media_type="application/json; charset=utf-8",
                headers={
                    "Content-Disposition": f"attachment; filename*=UTF-8''{safe_title}.json"
                },
            )

        # Markdown 导出（包含当前主分支的完整问答与思考过程）
        visible = get_visible_path(session["messages"], session.get("rootMessageId"))
        lines = [f"# {session['title'] or '未命名对话'}", ""]
        for m in visible:
            if m["role"] == "user":
                lines.append("## 用户")
                if m.get("files"):
                    fnames = ", ".join(f["name"] for f in m["files"])
                    lines.append(f"> 附件：{fnames}")
                    lines.append("")
                lines.append(m.get("content", ""))
                lines.append("")
            else:
                model_label = m.get("modelId") or ""
                lines.append(f"## StepChat 助手{f' ({model_label})' if model_label else ''}")
                blocks = m.get("blocks") or []
                thinking = "".join(b.get("thinking", "") for b in blocks if b.get("type") == "thinking").strip()
                answer = "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
                if thinking:
                    lines.append("<details><summary>深度思考过程</summary>\n")
                    lines.append(thinking)
                    lines.append("\n</details>\n")
                lines.append(answer or m.get("content", ""))
                lines.append("")

        md_text = "\n".join(lines)
        return PlainTextResponse(
            content=md_text,
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f"attachment; filename*=UTF-8''{safe_title}.md"
            },
        )
