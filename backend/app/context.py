from __future__ import annotations

from datetime import datetime
import json
import re
import sqlite3
from typing import Any

from .files import encode_image_data_url, resolve_attachment_path
from .pdf_parser import render_pdf_page_png

RESEARCH_SYSTEM_PROMPT = (
    "你是 StepChat 科研 AI 助手，擅长学术论文精读、英文文献翻译、数学物理推导、实验分析以及 Python/MATLAB/C++ 科研编程。\n"
    "回答规范：\n"
    "1. 数学公式严格使用 LaTeX：行内公式用 $...$，独立公式用 $$...$$。\n"
    "2. 当对话附带了本地解析的论文或文档片段（带有 [附件名 p.X] 标注）时，请在回答中清晰引用对应的真实附件名与页码（例如 [paper.pdf p.3]）；严禁编造文档中不存在的页码、数据或结论。\n"
    "3. 解读或翻译英文科研文献时，首次出现的专业学术术语请保留英文原词（例如“压缩感知（compressed sensing）”、“互相关度（mutual coherence）”），物理量、变量名与公式符号严格与原文保持一致；翻译时严格遵循原文的自然段划分（一段对应一段），不要擅自将同一个自然段拆分成多个单句碎段。\n"
    "4. 回答逻辑严谨、层次清晰，避免空话。"
)


def estimate_tokens(text: str) -> int:
    """轻量级本地 Token 估算：中文约 1.5 字/token，英文/代码约 3.8 字符/token。"""
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return max(1, int(cjk * 0.72 + other * 0.28))


def get_visible_path(messages: list[dict[str, Any]], root_message_id: str | None) -> list[dict[str, Any]]:
    """根据分支树结构还原当前可见消息路径（兼容线性与分支消息）。"""
    if not messages:
        return []
    by_id = {m["id"]: m for m in messages}
    children: dict[str | None, list[dict[str, Any]]] = {}
    for m in messages:
        children.setdefault(m.get("parentId"), []).append(m)

    root = by_id.get(root_message_id) if root_message_id else None
    if root is None:
        roots = children.get(None, [])
        root = roots[-1] if roots else messages[0]

    path: list[dict[str, Any]] = []
    visited: set[str] = set()
    cur: dict[str, Any] | None = root
    while cur and cur["id"] not in visited:
        visited.add(cur["id"])
        path.append(cur)
        sel = cur.get("selectedChildId")
        nxt = by_id.get(sel) if sel else None
        if nxt is None:
            kids = children.get(cur["id"], [])
            nxt = kids[-1] if kids else None
        cur = nxt
    return path


def _sanitize_fts_query(query: str) -> str:
    tokens = re.findall(r"[\w\u4e00-\u9fff]{2,}", query)
    if not tokens:
        return ""
    unique = list(dict.fromkeys(tokens))[:8]
    return " OR ".join(f'"{t}"' for t in unique)


def retrieve_document_context(
    conn: sqlite3.Connection,
    attachment_row: sqlite3.Row,
    user_query: str,
    selected_pages: list[int] | None,
    max_chars: int,
) -> str:
    """提取附件文本上下文：短文档全量带页码，长文档按勾选页码 + FTS5 关键词检索相关页。"""
    att_id = attachment_row["id"]
    name = attachment_row["original_name"]
    pages = conn.execute(
        "SELECT page_num, section_title, text_content FROM document_pages WHERE attachment_id = ? ORDER BY page_num ASC",
        (att_id,),
    ).fetchall()
    if not pages:
        return ""

    total_chars = sum(len(p["text_content"]) for p in pages)
    chosen_nums: list[int] = []

    if selected_pages:
        valid = {p["page_num"] for p in pages}
        for pn in selected_pages:
            if pn in valid and pn not in chosen_nums:
                chosen_nums.append(pn)

    if total_chars <= max_chars and not chosen_nums:
        chosen_nums = [p["page_num"] for p in pages]
    else:
        # 始终优先纳入第 1 页（摘要/标题）与 FTS5 命中的相关页
        if 1 not in chosen_nums:
            chosen_nums.append(1)
        fts_q = _sanitize_fts_query(user_query)
        if fts_q:
            try:
                hits = conn.execute(
                    """
                    SELECT page_num FROM document_pages_fts
                    WHERE attachment_id = ? AND document_pages_fts MATCH ?
                    ORDER BY bm25(document_pages_fts) ASC
                    LIMIT 12
                    """,
                    (att_id, fts_q),
                ).fetchall()
                for hit in hits:
                    pn = int(hit["page_num"])
                    if pn not in chosen_nums:
                        chosen_nums.append(pn)
            except sqlite3.OperationalError:
                pass
        # 若预算还有富余，按顺序补足前若干页
        for p in pages:
            if p["page_num"] not in chosen_nums:
                chosen_nums.append(p["page_num"])

    by_num = {p["page_num"]: p for p in pages}
    blocks: list[str] = []
    used = 0
    included_pages: list[int] = []
    for pn in chosen_nums:
        row = by_num.get(pn)
        if not row:
            continue
        sec = f" | 章节: {row['section_title']}" if row["section_title"] else ""
        snippet = (row["text_content"] or "").strip()
        if not snippet:
            continue
        piece = f"--- [{name} p.{pn}{sec}] ---\n{snippet}"
        if used + len(piece) > max_chars:
            remain = max_chars - used
            if remain > 300:
                blocks.append(piece[:remain] + "\n...(本页已按上下文预算截断)")
                included_pages.append(pn)
            break
        blocks.append(piece)
        included_pages.append(pn)
        used += len(piece)

    if not blocks:
        return ""
    meta_line = ""
    if "metadata_json" in attachment_row.keys() and attachment_row["metadata_json"]:
        try:
            meta = json.loads(attachment_row["metadata_json"])
            parts = []
            if meta.get("title"):
                parts.append(f"标题: {meta['title']}")
            if meta.get("authors"):
                parts.append(f"作者: {meta['authors']}")
            if meta.get("year"):
                parts.append(f"年份: {meta['year']}")
            if meta.get("publication"):
                parts.append(f"期刊/会议: {meta['publication']}")
            if meta.get("doi"):
                parts.append(f"DOI: {meta['doi']}")
            if parts:
                meta_line = "【Zotero 题录：" + " | ".join(parts) + "】\n"
        except Exception:
            pass
    header = (
        f"【本地解析附件：{name}（共 {len(pages)} 页；当前提供页码：{sorted(included_pages)}）】\n"
        f"{meta_line}"
    )
    return header + "\n\n".join(blocks)


def build_openai_messages(
    conn: sqlite3.Connection,
    visible_history: list[dict[str, Any]],
    current_user_msg: dict[str, Any],
    *,
    context_window: int,
    budget_ratio: float,
    supports_vision: bool,
    cache_limit_mb: int,
    context_summary: str | None = None,
    max_history_rounds: int | None = None,
    web_search: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    构造发往模型 API 的上下文 messages，严格与本地完整历史分离：
    - 绝不修改或删除数据库中的原始历史消息；
    - 返回估算 Token 用量与是否发生历史裁剪的元信息。
    """
    budget_tokens = max(4096, int(context_window * max(0.3, min(budget_ratio, 0.92))))
    system_text = RESEARCH_SYSTEM_PROMPT
    if web_search:
        today = datetime.now().strftime("%Y-%m-%d")
        system_text += (
            f"\n\n【联网能力说明（当前本地日期：{today}）】\n"
            "你已配备 `web_search`（全网检索）与 `fetch_webpage`（抓取指定公网网页）工具。\n"
            "- 仅当问题涉及近期最新进展/论文/新闻、需要核实外部未知事实、或用户提供了待读取的网页链接时，再主动调用工具；\n"
            "- 若问题仅靠已有基础知识或当前附带的本地文献即可准确回答，请直接作答，不要多余联网；\n"
            "- 使用联网检索结果作答时，请在正文中自然附上可点击的 Markdown 来源链接 [标题](URL)。"
        )
    if context_summary:
        system_text += f"\n\n【此前较早对话的本地摘要】\n{context_summary}"

    # 收集历史成对轮次（user + 可用 assistant）
    rounds: list[tuple[dict[str, Any], dict[str, Any]]] = []
    i = 0
    while i + 1 < len(visible_history):
        u = visible_history[i]
        a = visible_history[i + 1]
        if u["role"] == "user" and a["role"] == "assistant" and a.get("status") in ("done", "stopped"):
            text_answer = _extract_assistant_text(a)
            if text_answer.strip():
                rounds.append((u, a))
                i += 2
                continue
        i += 1

    if max_history_rounds is not None and max_history_rounds >= 0:
        rounds = rounds[-max_history_rounds:] if max_history_rounds > 0 else []

    # 先构建当前用户消息（确保当前问题与附件优先享有预算）
    doc_char_budget = min(300_000, max(16_000, int(budget_tokens * 0.55 * 2.5)))
    current_api_msg, current_tokens = _build_user_api_message(
        conn,
        current_user_msg,
        query_for_retrieval=current_user_msg.get("content", ""),
        doc_char_budget=doc_char_budget,
        supports_vision=supports_vision,
        cache_limit_mb=cache_limit_mb,
        include_images=True,
    )

    used_tokens = estimate_tokens(system_text) + current_tokens
    kept_rounds: list[tuple[dict[str, Any], dict[str, Any]]] = []
    trimmed_rounds = 0

    # 从最近轮次往前装入，保证最近上下文完整（大上下文模型放宽历史附件字符预算，避免追问整篇论文丢尾页）
    hist_doc_budget = min(160_000, max(12_000, doc_char_budget // 2))
    for u, a in reversed(rounds):
        u_msg, u_tok = _build_user_api_message(
            conn,
            u,
            query_for_retrieval=current_user_msg.get("content", "") or u.get("content", ""),
            doc_char_budget=hist_doc_budget,
            supports_vision=supports_vision,
            cache_limit_mb=cache_limit_mb,
            include_images=False,  # 历史轮次图片默认不重复重传，省 Token 与带宽
        )
        a_text = _extract_assistant_text(a)
        a_tok = estimate_tokens(a_text)
        if used_tokens + u_tok + a_tok > budget_tokens:
            trimmed_rounds += 1
            continue
        kept_rounds.append((u_msg, {"role": "assistant", "content": a_text}))
        used_tokens += u_tok + a_tok

    kept_rounds.reverse()
    api_messages: list[dict[str, Any]] = [{"role": "system", "content": system_text}]
    for u_msg, a_msg in kept_rounds:
        api_messages.append(u_msg)
        api_messages.append(a_msg)
    api_messages.append(current_api_msg)

    meta = {
        "estimated_prompt_tokens": used_tokens,
        "context_window": context_window,
        "budget_tokens": budget_tokens,
        "trimmed_rounds": trimmed_rounds,
        "included_rounds": len(kept_rounds),
        "total_rounds": len(rounds),
        "warning": used_tokens > int(context_window * 0.8),
    }
    return api_messages, meta


def _extract_assistant_text(message: dict[str, Any]) -> str:
    blocks = message.get("blocks") or []
    parts = [b.get("text", "") for b in blocks if b.get("type") == "text"]
    joined = "".join(parts)
    return joined if joined else str(message.get("content") or "")


def _build_user_api_message(
    conn: sqlite3.Connection,
    user_msg: dict[str, Any],
    *,
    query_for_retrieval: str,
    doc_char_budget: int,
    supports_vision: bool,
    cache_limit_mb: int,
    include_images: bool,
) -> tuple[dict[str, Any], int]:
    text_parts: list[str] = []
    image_urls: list[str] = []
    attachments = user_msg.get("files") or []
    per_doc_budget = doc_char_budget // max(1, len(attachments))

    for f in attachments:
        att_row = conn.execute("SELECT * FROM attachments WHERE id = ?", (f["id"],)).fetchone()
        if not att_row:
            continue
        selected_pages = f.get("selectedPages") or []
        att_path = resolve_attachment_path(att_row)

        if att_row["is_image"]:
            if include_images and supports_vision and att_path and att_path.exists():
                image_urls.append(encode_image_data_url(att_path))
            else:
                text_parts.append(f"[已附图片：{att_row['original_name']}]")
        else:
            doc_ctx = retrieve_document_context(
                conn, att_row, query_for_retrieval, selected_pages, per_doc_budget
            )
            if doc_ctx:
                text_parts.append(doc_ctx)
            # 若用户显式勾选了 PDF 页面且模型支持视觉，按需渲染该页图像并一并送入多模态分析
            if (
                include_images
                and supports_vision
                and selected_pages
                and att_row["original_name"].lower().endswith(".pdf")
                and att_path
                and att_path.exists()
            ):
                for pn in selected_pages[:4]:  # 单轮最多附带 4 页高清图，控制开销
                    try:
                        png_path = render_pdf_page_png(
                            att_path, att_row["sha256"], int(pn), dpi=144, cache_limit_mb=cache_limit_mb
                        )
                        image_urls.append(encode_image_data_url(png_path, max_side=1600))
                        text_parts.append(
                            f"[已附原文页面图像：{att_row['original_name']} 第 {pn} 页]"
                        )
                    except Exception:
                        pass

    user_text = (user_msg.get("content") or "").strip()
    if user_text:
        text_parts.append(user_text)
    combined_text = "\n\n".join(text_parts) if text_parts else "请分析以上附件内容。"
    tok = estimate_tokens(combined_text) + len(image_urls) * 1200

    if image_urls:
        content_blocks: list[dict[str, Any]] = [{"type": "text", "text": combined_text}]
        for url in image_urls:
            content_blocks.append({"type": "image_url", "image_url": {"url": url}})
        return {"role": "user", "content": content_blocks}, tok
    return {"role": "user", "content": combined_text}, tok


def generate_local_title(first_question: str, attachment_names: list[str] | None = None) -> str:
    """本地规则生成对话标题，零额外模型调用。"""
    cleaned = re.sub(r"\s+", " ", (first_question or "").strip())
    cleaned = re.sub(r"^[#>*`\-]+\s*", "", cleaned)
    if not cleaned and attachment_names:
        cleaned = f"论文阅读：{attachment_names[0]}"
    if not cleaned:
        return "新对话"
    # 截取第一句或前 26 个字符
    first_sentence = re.split(r"[。！？\n?!]", cleaned, maxsplit=1)[0].strip()
    candidate = first_sentence if len(first_sentence) >= 4 else cleaned
    return candidate[:26] + ("…" if len(candidate) > 26 else "")
