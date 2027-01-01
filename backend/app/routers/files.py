from __future__ import annotations

import asyncio
import hashlib
import tempfile
from collections import OrderedDict
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..config import get_data_paths, safe_resolve_under
from ..db import db_session, get_all_settings
from ..files import (
    ALLOWED_EXTS,
    MAX_UPLOAD_BYTES,
    import_uploaded_file_from_temp,
    link_local_file,
    relink_local_file,
    resolve_attachment_path,
    serialize_attachment,
)
from ..pdf_parser import (
    extract_pdf_markdown_pages,
    extract_pdf_page_images,
    plain_pages_to_markdown_blocks,
    render_pdf_page_png,
)

router = APIRouter(prefix="/api/files", tags=["files"])

# 轻量进程内 LRU 缓存：保存最近 12 篇文档的结构化 Markdown 提取结果，切标签秒开不重解析
_MARKDOWN_CACHE: OrderedDict[tuple[str, float], list[dict[str, Any]]] = OrderedDict()
_MARKDOWN_CACHE_MAX = 12


class LinkLocalPathBody(BaseModel):
    path: str


def _open_native_file_dialog(multiple: bool = True, title: str = "选择本地论文或文件（只读引用）") -> list[str]:
    """在本地桌面弹出受限的 Windows 原生文件选择器，仅返回用户亲选的路径。"""
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass

    ext_patterns = " ".join(f"*.{ext}" for ext in sorted(ALLOWED_EXTS))
    filetypes = [
        ("PDF 论文", "*.pdf"),
        ("支持的全部科研文件", ext_patterns),
        ("图片文件", "*.png *.jpg *.jpeg *.webp"),
        ("文档与代码", "*.txt *.md *.docx *.csv *.py *.m *.tex *.cpp *.c *.json *.yaml *.yml"),
    ]
    try:
        if multiple:
            selected = filedialog.askopenfilenames(title=title, filetypes=filetypes)
            return list(selected) if selected else []
        else:
            single = filedialog.askopenfilename(title=title, filetypes=filetypes)
            return [single] if single else []
    finally:
        root.destroy()


def _import_temp_in_thread(
    filename: str, temp_path: Path, sha256: str, size_bytes: int, mime_type: str | None
) -> dict[str, Any]:
    with db_session() as conn:
        return import_uploaded_file_from_temp(conn, filename, temp_path, sha256, size_bytes, mime_type)


def _link_paths_in_thread(paths: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
    results: list[dict[str, Any]] = []
    errors: list[str] = []
    with db_session() as conn:
        for p in paths:
            try:
                results.append(link_local_file(conn, Path(p)))
            except ValueError as exc:
                errors.append(f"{Path(p).name}: {exc}")
    return results, errors


def _relink_path_in_thread(attachment_id: str, new_path: str) -> dict[str, Any]:
    with db_session() as conn:
        return relink_local_file(conn, attachment_id, Path(new_path))


@router.post("/upload")
async def upload_files(files: list[UploadFile] = File(...)) -> dict[str, Any]:
    """流式分块接收上传文件并增量算 SHA-256，随后在后台线程池解析入库，防大文件内存峰值与主线程阻塞。"""
    if not files:
        raise HTTPException(status_code=400, detail="未接收到上传文件")

    results: list[dict[str, Any]] = []
    for up in files:
        tmp_path: Path | None = None
        try:
            hasher = hashlib.sha256()
            size_bytes = 0
            with tempfile.NamedTemporaryFile(delete=False) as tf:
                tmp_path = Path(tf.name)
                while True:
                    chunk = await up.read(1024 * 1024)
                    if not chunk:
                        break
                    size_bytes += len(chunk)
                    if size_bytes > MAX_UPLOAD_BYTES:
                        raise ValueError(
                            f"文件体积超过限制（最大 {MAX_UPLOAD_BYTES // (1024 * 1024)} MB）"
                        )
                    hasher.update(chunk)
                    tf.write(chunk)
            sha256 = hasher.hexdigest()
            info = await asyncio.to_thread(
                _import_temp_in_thread,
                up.filename or "unnamed",
                tmp_path,
                sha256,
                size_bytes,
                up.content_type,
            )
            results.append(info)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        finally:
            await up.close()
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
    return {"files": results}


@router.post("/pick-local")
async def pick_local_files() -> dict[str, Any]:
    """模式 B（Zotero 本地只读引用）：弹出本机文件选择框，不复制文件、不修改原文件。"""
    try:
        chosen = await asyncio.to_thread(_open_native_file_dialog, True)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"无法打开系统文件选择对话框：{exc}") from exc

    if not chosen:
        return {"files": [], "cancelled": True}

    results, errors = await asyncio.to_thread(_link_paths_in_thread, chosen)
    return {"files": results, "errors": errors, "cancelled": False}


@router.post("/{attachment_id}/relink-pick")
async def relink_via_picker(attachment_id: str) -> dict[str, Any]:
    """原 Zotero 本地论文移动或更名后，通过系统文件选择框重新关联。"""
    try:
        chosen = await asyncio.to_thread(
            _open_native_file_dialog, False, "重新定位本地文件（只读引用）"
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"无法打开系统文件选择对话框：{exc}") from exc
    if not chosen:
        return {"cancelled": True}
    try:
        info = await asyncio.to_thread(_relink_path_in_thread, attachment_id, chosen[0])
        return {"cancelled": False, "file": info}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{attachment_id}")
def get_attachment_meta(attachment_id: str) -> dict[str, Any]:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM attachments WHERE id = ?", (attachment_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="附件不存在")
        return serialize_attachment(row)


@router.get("/{attachment_id}/content")
def get_attachment_content(attachment_id: str, inline: bool = Query(default=False)):
    with db_session() as conn:
        row = conn.execute("SELECT * FROM attachments WHERE id = ?", (attachment_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="附件不存在")
        path = resolve_attachment_path(row)
        if not path or not path.exists():
            raise HTTPException(
                status_code=404,
                detail="本地原文件已移动或删除，请使用“重新关联路径”恢复访问。"
                if row["mode"] == "linked"
                else "附件文件丢失",
            )
        if inline:
            return FileResponse(
                path=str(path),
                media_type=row["mime_type"] or "application/octet-stream",
                content_disposition_type="inline",
            )
        return FileResponse(
            path=str(path),
            media_type=row["mime_type"] or "application/octet-stream",
            filename=row["original_name"],
        )


@router.get("/{attachment_id}/pages")
def get_attachment_pages(attachment_id: str) -> dict[str, Any]:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM attachments WHERE id = ?", (attachment_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="附件不存在")
        pages = conn.execute(
            "SELECT page_num, section_title, text_content FROM document_pages WHERE attachment_id = ? ORDER BY page_num ASC",
            (attachment_id,),
        ).fetchall()
        return {
            "attachment": serialize_attachment(row),
            "pages": [
                {
                    "pageNum": p["page_num"],
                    "sectionTitle": p["section_title"],
                    "text": p["text_content"],
                }
                for p in pages
            ],
        }


@router.get("/{attachment_id}/markdown")
async def get_attachment_markdown(attachment_id: str) -> dict[str, Any]:
    """返回面向精排阅读的结构化 Markdown 分页块（支持历史 PDF 直接实时重构，无需重传）。"""
    with db_session() as conn:
        row = conn.execute("SELECT * FROM attachments WHERE id = ?", (attachment_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="附件不存在")
        att_info = serialize_attachment(row)
        path = resolve_attachment_path(row)
        is_pdf = row["original_name"].lower().endswith(".pdf")
        sha256 = str(row["sha256"])

        if is_pdf and path and path.exists():
            mtime = path.stat().st_mtime
            cache_key = (sha256, mtime)
            cached = _MARKDOWN_CACHE.get(cache_key)
            if cached is not None:
                _MARKDOWN_CACHE.move_to_end(cache_key)
                return {"attachment": att_info, "pages": cached, "structured": True}
            pages_md = await asyncio.to_thread(extract_pdf_markdown_pages, path)
            _MARKDOWN_CACHE[cache_key] = pages_md
            _MARKDOWN_CACHE.move_to_end(cache_key)
            while len(_MARKDOWN_CACHE) > _MARKDOWN_CACHE_MAX:
                _MARKDOWN_CACHE.popitem(last=False)
            return {"attachment": att_info, "pages": pages_md, "structured": True}

        # 非 PDF 或原文件暂缺时，优雅降级用已存文本构造同等结构块
        rows = conn.execute(
            "SELECT page_num, section_title, text_content FROM document_pages WHERE attachment_id = ? ORDER BY page_num ASC",
            (attachment_id,),
        ).fetchall()
        fallback_pages = plain_pages_to_markdown_blocks(
            [{"pageNum": r["page_num"], "text": r["text_content"]} for r in rows]
        )
        return {"attachment": att_info, "pages": fallback_pages, "structured": False}


@router.get("/{attachment_id}/page/{page_num}/image")
def get_pdf_page_image(
    attachment_id: str,
    page_num: int,
    dpi: int = Query(default=144, ge=72, le=240),
):
    with db_session() as conn:
        row = conn.execute("SELECT * FROM attachments WHERE id = ?", (attachment_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="附件不存在")
        if not row["original_name"].lower().endswith(".pdf"):
            raise HTTPException(status_code=400, detail="仅支持 PDF 文件按页渲染")
        path = resolve_attachment_path(row)
        if not path or not path.exists():
            raise HTTPException(status_code=404, detail="PDF 原文件不存在，请先重新关联路径")
        settings = get_all_settings(conn)
        cache_limit = int(settings.get("cacheLimitMb", 128))

    try:
        png = render_pdf_page_png(path, row["sha256"], page_num, dpi=dpi, cache_limit_mb=cache_limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return FileResponse(path=str(png), media_type="image/png")


@router.get("/{attachment_id}/page/{page_num}/images")
def list_pdf_page_embedded_images(attachment_id: str, page_num: int) -> dict[str, Any]:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM attachments WHERE id = ?", (attachment_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="附件不存在")
        if not row["original_name"].lower().endswith(".pdf"):
            raise HTTPException(status_code=400, detail="仅支持 PDF 文件提取图片")
        path = resolve_attachment_path(row)
        if not path or not path.exists():
            raise HTTPException(status_code=404, detail="PDF 原文件不存在")
        settings = get_all_settings(conn)
        cache_limit = int(settings.get("cacheLimitMb", 128))

    try:
        imgs = extract_pdf_page_images(path, row["sha256"], page_num, cache_limit_mb=cache_limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"images": imgs}


@router.get("/cache-image/{filename}")
def get_cached_extracted_image(filename: str):
    if "/" in filename or "\\" in filename or ".." in filename:
        raise HTTPException(status_code=400, detail="非法文件名")
    paths = get_data_paths()
    try:
        target = safe_resolve_under(paths.cache_dir / "pdf_images", filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not target.exists():
        raise HTTPException(status_code=404, detail="缓存图片不存在或已被淘汰")
    return FileResponse(path=str(target))
