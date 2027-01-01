from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel

from ..db import db_session, get_all_settings, update_settings
from ..files import link_local_file
from ..zotero import (
    detect_zotero_dirs,
    get_zotero_status,
    list_zotero_collections,
    query_zotero_pdf_items,
)

router = APIRouter(prefix="/api/zotero", tags=["zotero"])


class ZoteroLinkBody(BaseModel):
    attachmentItemIds: list[int]


def _get_zotero_dirs(auto_detect: bool = True) -> tuple[str, str]:
    with db_session() as conn:
        settings = get_all_settings(conn)
        zdir = str(settings.get("zoteroDataDir") or "").strip()
        base_dir = str(settings.get("zoteroAttachmentBaseDir") or "").strip()
        if auto_detect and not zdir:
            found_dir, found_base = detect_zotero_dirs()
            if found_dir:
                updates = {"zoteroDataDir": found_dir}
                zdir = found_dir
                if found_base and not base_dir:
                    updates["zoteroAttachmentBaseDir"] = found_base
                    base_dir = found_base
                update_settings(conn, updates)
        return zdir, base_dir


@router.get("/status")
async def zotero_status() -> dict[str, Any]:
    zdir, base_dir = await asyncio.to_thread(_get_zotero_dirs, True)
    return await asyncio.to_thread(get_zotero_status, zdir, base_dir)


@router.post("/auto-detect")
async def zotero_auto_detect() -> dict[str, Any]:
    """主动重新探测本机 Zotero 6/7 数据目录并自动保存连接。"""
    found_dir, found_base = await asyncio.to_thread(detect_zotero_dirs)
    if not found_dir:
        return {
            "found": False,
            "dataDir": "",
            "attachmentBaseDir": "",
            "message": "未在本机检测到 Zotero 数据目录，请手动选择包含 zotero.sqlite 的文件夹。",
        }

    def _save() -> None:
        with db_session() as conn:
            updates = {"zoteroDataDir": found_dir}
            if found_base:
                updates["zoteroAttachmentBaseDir"] = found_base
            update_settings(conn, updates)

    await asyncio.to_thread(_save)
    status = await asyncio.to_thread(get_zotero_status, found_dir, found_base)
    return {"found": True, "status": status, "dataDir": found_dir, "attachmentBaseDir": found_base}


@router.get("/collections")
async def zotero_collections(refresh: bool = Query(default=False)) -> dict[str, Any]:
    zdir, _ = await asyncio.to_thread(_get_zotero_dirs)
    if not zdir:
        raise HTTPException(status_code=400, detail="尚未配置 Zotero 数据目录")
    try:
        cols = await asyncio.to_thread(list_zotero_collections, zdir, refresh)
        return {"collections": cols}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"读取 Zotero 合集失败：{exc}") from exc


@router.get("/items")
async def zotero_items(
    q: str = Query(default=""),
    collectionId: int | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=300),
    refresh: bool = Query(default=False),
) -> dict[str, Any]:
    zdir, base_dir = await asyncio.to_thread(_get_zotero_dirs)
    if not zdir:
        raise HTTPException(status_code=400, detail="尚未配置 Zotero 数据目录")
    try:
        items = await asyncio.to_thread(
            query_zotero_pdf_items,
            zdir,
            base_dir,
            query=q,
            collection_id=collectionId,
            limit=limit,
            force_refresh=refresh,
        )
        return {
            "items": [
                {k: v for k, v in item.items() if k != "pdfPath"}
                for item in items
            ]
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"读取 Zotero 文献列表失败：{exc}") from exc


def _link_zotero_items_sync(attachment_item_ids: list[int]) -> dict[str, Any]:
    with db_session() as conn:
        settings = get_all_settings(conn)
        zdir = str(settings.get("zoteroDataDir") or "").strip()
        base_dir = str(settings.get("zoteroAttachmentBaseDir") or "").strip()
        matched = query_zotero_pdf_items(
            zdir,
            base_dir,
            attachment_item_ids=attachment_item_ids[:20],
            force_refresh=False,
        )
        if not matched:
            raise LookupError("未在 Zotero 文库中找到所选论文")

        linked_files: list[dict[str, Any]] = []
        errors: list[str] = []
        for item in matched:
            pdf_path = item.get("pdfPath")
            if not pdf_path or not item.get("exists"):
                errors.append(f"《{item['title']}》的本地 PDF 文件不存在（可能尚未同步到本机）")
                continue
            try:
                att = link_local_file(conn, Path(pdf_path))
                meta = {
                    "source": "zotero",
                    "attachmentKey": item["attachmentKey"],
                    "title": item["title"],
                    "authors": item["authors"],
                    "year": item["year"],
                    "publication": item["publication"],
                    "doi": item["doi"],
                }
                clean_title = re.sub(r'[\\/:*?"<>|\r\n]+', " ", (item["title"] or "")).strip()[:96]
                display_name = f"{clean_title}.pdf" if clean_title else att["name"]
                conn.execute(
                    "UPDATE attachments SET original_name = ?, metadata_json = ? WHERE id = ?",
                    (display_name, json.dumps(meta, ensure_ascii=False), att["id"]),
                )
                att["name"] = display_name
                att["zoteroMeta"] = meta
                linked_files.append(att)
            except Exception as exc:
                errors.append(f"《{item['title']}》引用失败：{exc}")

    return {"files": linked_files, "errors": errors}


@router.post("/link")
async def link_from_zotero(body: ZoteroLinkBody) -> dict[str, Any]:
    """
    从 Zotero 7 文库一键只读引用所选 PDF（线程池异步执行，不阻塞主事件循环）：
    - 后端自行从 Zotero 快照反查真实 PDF 路径（不信任网页端任意路径）；
    - 使用模式 B 只读引用，不复制 PDF、不修改 Zotero 原文件；
    - 同步写入 Zotero 真实题录元数据及 attachmentKey（支持一键「在 Zotero 打开当前页」）。
    """
    if not body.attachmentItemIds:
        raise HTTPException(status_code=400, detail="请至少选择一篇论文")
    try:
        return await asyncio.to_thread(_link_zotero_items_sync, body.attachmentItemIds)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"引用 Zotero 论文失败：{exc}") from exc
