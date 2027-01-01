from __future__ import annotations

import asyncio
import io
import json
import shutil
import sqlite3
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from ..config import get_data_dir, get_data_paths, safe_resolve_under, set_data_dir
from ..db import (
    db_session,
    get_all_settings,
    init_db,
    safe_sqlite_backup,
    update_settings,
    vacuum_db,
)
from ..files import cleanup_unreferenced_attachments
from ..logging_setup import get_logger, setup_logging
from ..pdf_parser import evict_lru_cache
from .sessions import load_session_full

router = APIRouter(prefix="/api", tags=["settings-storage-backup"])


class SettingsPatch(BaseModel):
    updates: dict[str, Any]


class MigrateDataDirBody(BaseModel):
    targetDir: str


def _dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                continue
    return total


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size if path.exists() else 0
    except OSError:
        return 0


def _open_native_dir_dialog(title: str = "选择 StepChat 数据存储目录") -> str:
    import tkinter as tk
    from tkinter import filedialog

    root = tk.Tk()
    root.withdraw()
    try:
        root.attributes("-topmost", True)
    except Exception:
        pass
    try:
        chosen = filedialog.askdirectory(title=title)
        return str(chosen) if chosen else ""
    finally:
        root.destroy()


# ---------- Settings ----------


@router.get("/settings")
def read_settings() -> dict[str, Any]:
    with db_session() as conn:
        settings = get_all_settings(conn)
    return {
        "settings": settings,
        "dataDir": str(get_data_dir()),
        "stepPlanConsoleUrl": "https://platform.stepfun.com/step-plan",
        "privacyNotice": (
            "所有历史对话、论文与附件均保存在本机；但发起对话时，当前请求所需的消息、文档相关片段与所选图片"
            "会发送至对应的模型服务商服务器。涉及未公开论文、科研代码或实验数据时请注意保密。"
        ),
    }


@router.patch("/settings")
def patch_settings(body: SettingsPatch) -> dict[str, Any]:
    with db_session() as conn:
        updated = update_settings(conn, body.updates)
        if "cacheLimitMb" in body.updates:
            limit_mb = max(32, int(updated.get("cacheLimitMb", 128)))
            evict_lru_cache(get_data_paths().cache_dir, limit_mb * 1024 * 1024)
    return {"settings": updated}


# ---------- Usage ----------


@router.get("/usage")
def get_usage_stats() -> dict[str, Any]:
    now = datetime.now()
    today_start = int(datetime(now.year, now.month, now.day).timestamp() * 1000)
    month_start = int(datetime(now.year, now.month, 1).timestamp() * 1000)

    def _agg(conn: sqlite3.Connection, since_ms: int) -> dict[str, Any]:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS requests,
                COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
                COALESCE(SUM(CASE WHEN is_estimated = 0 THEN prompt_tokens + completion_tokens ELSE 0 END), 0) AS exact_tokens,
                COALESCE(SUM(CASE WHEN is_estimated = 1 THEN prompt_tokens + completion_tokens ELSE 0 END), 0) AS estimated_tokens
            FROM usage_logs
            WHERE created_at >= ?
            """,
            (since_ms,),
        ).fetchone()
        return {
            "requests": int(row["requests"]),
            "promptTokens": int(row["prompt_tokens"]),
            "completionTokens": int(row["completion_tokens"]),
            "cachedTokens": int(row["cached_tokens"]),
            "totalTokens": int(row["prompt_tokens"] + row["completion_tokens"]),
            "exactTokens": int(row["exact_tokens"]),
            "estimatedTokens": int(row["estimated_tokens"]),
        }

    with db_session() as conn:
        today = _agg(conn, today_start)
        month = _agg(conn, month_start)
        all_time = _agg(conn, 0)
        by_model_rows = conn.execute(
            """
            SELECT
                provider_id,
                model_id,
                COUNT(*) AS requests,
                COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                COALESCE(SUM(cached_tokens), 0) AS cached_tokens,
                COALESCE(SUM(CASE WHEN is_estimated = 1 THEN 1 ELSE 0 END), 0) AS estimated_count
            FROM usage_logs
            WHERE created_at >= ?
            GROUP BY provider_id, model_id
            ORDER BY (prompt_tokens + completion_tokens) DESC
            """,
            (month_start,),
        ).fetchall()

    return {
        "today": today,
        "month": month,
        "allTime": all_time,
        "byModelThisMonth": [
            {
                "providerId": r["provider_id"],
                "modelId": r["model_id"],
                "requests": int(r["requests"]),
                "promptTokens": int(r["prompt_tokens"]),
                "completionTokens": int(r["completion_tokens"]),
                "cachedTokens": int(r["cached_tokens"]),
                "totalTokens": int(r["prompt_tokens"] + r["completion_tokens"]),
                "hasEstimated": bool(r["estimated_count"] > 0),
            }
            for r in by_model_rows
        ],
        "stepPlanQuota": {
            "officialApiAvailable": False,
            "consoleUrl": "https://platform.stepfun.com/step-plan",
            "note": (
                "阶跃星辰开放平台暂未提供公开的 Step Plan 剩余 Credits 查询 API。"
                "此处仅展示本地记录的 Token 用量（已区分接口真实返回与本地估算值），"
                "Token 数量不等同于套餐 Credits，请点击上方按钮前往官方控制台查看剩余额度与刷新时间。"
            ),
        },
    }


# ---------- Storage Management ----------


@router.get("/storage/stats")
def get_storage_stats() -> dict[str, Any]:
    paths = get_data_paths()
    db_bytes = (
        _file_size(paths.db_file)
        + _file_size(paths.db_file.with_name(paths.db_file.name + "-wal"))
        + _file_size(paths.db_file.with_name(paths.db_file.name + "-shm"))
    )
    papers_bytes = _dir_size(paths.papers_dir)
    images_bytes = _dir_size(paths.images_dir)
    others_bytes = _dir_size(paths.others_dir)
    parsed_bytes = _dir_size(paths.parsed_dir)
    cache_bytes = _dir_size(paths.cache_dir)
    logs_bytes = _dir_size(paths.logs_dir)
    backups_bytes = _dir_size(paths.backups_dir)
    total_bytes = (
        db_bytes
        + papers_bytes
        + images_bytes
        + others_bytes
        + parsed_bytes
        + cache_bytes
        + logs_bytes
        + backups_bytes
    )

    disk_free = 0
    disk_total = 0
    try:
        usage = shutil.disk_usage(paths.root)
        disk_free = usage.free
        disk_total = usage.total
    except OSError:
        pass

    with db_session() as conn:
        settings = get_all_settings(conn)
        session_count = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
        att_count = conn.execute("SELECT COUNT(*) FROM attachments").fetchone()[0]
        linked_count = conn.execute("SELECT COUNT(*) FROM attachments WHERE mode = 'linked'").fetchone()[0]

    return {
        "dataDir": str(paths.root),
        "dbBytes": db_bytes,
        "papersBytes": papers_bytes,
        "imagesBytes": images_bytes,
        "othersBytes": others_bytes,
        "parsedBytes": parsed_bytes,
        "cacheBytes": cache_bytes,
        "logsBytes": logs_bytes,
        "backupsBytes": backups_bytes,
        "totalBytes": total_bytes,
        "diskFreeBytes": disk_free,
        "diskTotalBytes": disk_total,
        "cacheLimitMb": int(settings.get("cacheLimitMb", 128)),
        "sessionCount": int(session_count),
        "attachmentCount": int(att_count),
        "linkedAttachmentCount": int(linked_count),
    }


@router.post("/storage/clear-cache")
def clear_temp_cache() -> dict[str, Any]:
    """仅清理临时缓存目录（按需 PDF 页面图片等），绝不触碰历史对话、原论文或正式用户资料。"""
    paths = get_data_paths()
    freed = 0
    removed = 0
    if paths.cache_dir.exists():
        for item in list(paths.cache_dir.rglob("*")):
            if item.is_file():
                try:
                    freed += item.stat().st_size
                    item.unlink()
                    removed += 1
                except OSError:
                    pass
    return {"ok": True, "removedFiles": removed, "freedBytes": freed}


@router.post("/storage/clean-orphans")
def clean_orphan_attachments() -> dict[str, Any]:
    with db_session() as conn:
        result = cleanup_unreferenced_attachments(conn)
    return {"ok": True, **result}


@router.post("/storage/clear-logs")
def clear_old_logs() -> dict[str, Any]:
    paths = get_data_paths()
    freed = 0
    removed = 0
    for item in paths.logs_dir.glob("*.log*"):
        if item.name == "stepchat.log":
            try:
                size_before = item.stat().st_size
                with item.open("w", encoding="utf-8"):
                    pass
                freed += size_before
            except OSError:
                pass
        else:
            try:
                freed += item.stat().st_size
                item.unlink()
                removed += 1
            except OSError:
                pass
    return {"ok": True, "removedFiles": removed, "freedBytes": freed}


@router.post("/storage/vacuum")
def run_vacuum() -> dict[str, Any]:
    paths = get_data_paths()
    before = _file_size(paths.db_file)
    vacuum_db(paths.db_file)
    after = _file_size(paths.db_file)
    return {"ok": True, "beforeBytes": before, "afterBytes": after, "freedBytes": max(0, before - after)}


@router.post("/storage/pick-data-dir")
async def pick_data_dir() -> dict[str, Any]:
    try:
        chosen = await asyncio.to_thread(_open_native_dir_dialog)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"无法打开文件夹选择框：{exc}") from exc
    return {"cancelled": not bool(chosen), "path": chosen}


@router.post("/storage/migrate-data-dir")
def migrate_data_dir(body: MigrateDataDirBody) -> dict[str, Any]:
    """安全迁移数据目录：使用 SQLite 在线备份 + 完整复制附件与解析结果，校验无误后再切换配置。"""
    target_raw = (body.targetDir or "").strip()
    if not target_raw:
        raise HTTPException(status_code=400, detail="目标目录不能为空")
    target = Path(target_raw).expanduser().resolve()
    current = get_data_dir().resolve()
    if target == current:
        raise HTTPException(status_code=400, detail="目标目录与当前数据目录相同")

    # 禁止迁移到当前目录的子目录（防止递归复制）
    try:
        target.relative_to(current)
        raise HTTPException(status_code=400, detail="目标目录不能是当前数据目录的子目录")
    except ValueError:
        pass

    src_paths = get_data_paths(current)
    dst_paths = get_data_paths(target)

    # 1) 使用 SQLite 官方备份 API 复制数据库
    safe_sqlite_backup(src_paths.db_file, dst_paths.db_file)

    # 2) 复制 attachments / parsed / backups
    for sub in ("attachments", "parsed", "backups"):
        s = current / sub
        d = target / sub
        if s.exists():
            shutil.copytree(s, d, dirs_exist_ok=True)

    # 3) 完整性校验
    check_conn = sqlite3.connect(str(dst_paths.db_file))
    try:
        res = check_conn.execute("PRAGMA integrity_check;").fetchone()
        if not res or res[0] != "ok":
            raise HTTPException(status_code=500, detail="迁移后数据库完整性校验失败，已中止切换")
    finally:
        check_conn.close()

    # 4) 原子切换配置并重建日志路径
    set_data_dir(target)
    setup_logging(dst_paths.logs_dir)
    get_logger().info("数据目录已安全迁移至：%s", str(target))
    return {
        "ok": True,
        "oldDataDir": str(current),
        "newDataDir": str(target),
        "message": "数据目录已安全迁移并生效（原目录保留作为只读备份，确认无误后可自行清理）。",
    }


# ---------- Backup & Restore ----------


def _prune_old_backups(backups_dir: Path, max_keep: int) -> None:
    files = sorted(backups_dir.glob("stepchat-backup-*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[max(1, max_keep) :]:
        try:
            old.unlink()
        except OSError:
            pass


def _create_backup_zip_file(prefix: str = "stepchat-backup") -> Path:
    paths = get_data_paths()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    zip_path = paths.backups_dir / f"{prefix}-{stamp}.zip"

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_db = Path(tmpdir) / "chat.db"
        safe_sqlite_backup(paths.db_file, tmp_db)

        manifest = {
            "app": "StepChat",
            "formatVersion": 1,
            "createdAt": int(time.time() * 1000),
            "includesApiKeys": False,
        }

        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
            zf.write(tmp_db, "chat.db")
            for sub in ("attachments", "parsed"):
                sub_dir = paths.root / sub
                if sub_dir.exists():
                    for item in sub_dir.rglob("*"):
                        if item.is_file():
                            arcname = item.relative_to(paths.root).as_posix()
                            zf.write(item, arcname)

    with db_session() as conn:
        max_keep = int(get_all_settings(conn).get("maxAutoBackups", 5))
    _prune_old_backups(paths.backups_dir, max_keep)
    return zip_path


@router.get("/backup/list")
def list_backups() -> dict[str, Any]:
    paths = get_data_paths()
    items = []
    for f in sorted(paths.backups_dir.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
        st = f.stat()
        items.append(
            {
                "filename": f.name,
                "sizeBytes": st.st_size,
                "createdAt": int(st.st_mtime * 1000),
            }
        )
    return {"backups": items}


@router.post("/backup/create")
def create_backup() -> dict[str, Any]:
    zip_path = _create_backup_zip_file()
    st = zip_path.stat()
    return {
        "ok": True,
        "filename": zip_path.name,
        "sizeBytes": st.st_size,
        "createdAt": int(st.st_mtime * 1000),
        "includesApiKeys": False,
    }


@router.get("/backup/download/{filename}")
def download_backup(filename: str):
    if "/" in filename or "\\" in filename or ".." in filename or not filename.endswith(".zip"):
        raise HTTPException(status_code=400, detail="非法备份文件名")
    paths = get_data_paths()
    target = safe_resolve_under(paths.backups_dir, filename)
    if not target.exists():
        raise HTTPException(status_code=404, detail="备份文件不存在")
    return FileResponse(path=str(target), media_type="application/zip", filename=filename)


@router.post("/backup/restore")
async def restore_backup(file: UploadFile = File(...)) -> dict[str, Any]:
    """从 ZIP 备份安全恢复数据库与附件（恢复前自动生成当前状态保护备份，API Key 不受影响）。"""
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="上传的备份文件为空")

    paths = get_data_paths()
    with tempfile.TemporaryDirectory() as tmpdir:
        extract_root = Path(tmpdir)
        try:
            with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
                names = zf.namelist()
                if "chat.db" not in names:
                    raise HTTPException(status_code=400, detail="备份包缺少 chat.db，无法恢复")
                for member in zf.infolist():
                    if member.is_dir():
                        continue
                    rel = Path(member.filename)
                    if rel.is_absolute() or ".." in rel.parts:
                        raise HTTPException(status_code=400, detail="备份包包含非法路径")
                    dest = (extract_root / rel).resolve()
                    dest.relative_to(extract_root.resolve())
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member, "r") as src, dest.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
        except zipfile.BadZipFile as exc:
            raise HTTPException(status_code=400, detail="无效的 ZIP 压缩包") from exc

        # 校验备份中的 SQLite 完整性
        candidate_db = extract_root / "chat.db"
        conn = sqlite3.connect(str(candidate_db))
        try:
            chk = conn.execute("PRAGMA integrity_check;").fetchone()
            if not chk or chk[0] != "ok":
                raise HTTPException(status_code=400, detail="备份包中的数据库文件已损坏")
        finally:
            conn.close()

        # 恢复前先自动留一份安全回滚备份
        safety = _create_backup_zip_file(prefix="stepchat-pre-restore")

        # 用 SQLite backup API 安全覆写目标库，避免 WAL 文件冲突
        safe_sqlite_backup(candidate_db, paths.db_file)
        for sub in ("attachments", "parsed"):
            src_sub = extract_root / sub
            if src_sub.exists():
                shutil.copytree(src_sub, paths.root / sub, dirs_exist_ok=True)

        init_db(paths.db_file)

    return {
        "ok": True,
        "safetyBackup": safety.name,
        "message": "数据已成功恢复，API Key 保持原有安全存储不变。",
    }


@router.get("/backup/export-conversations")
def export_all_conversations(format: str = Query(default="md")):
    """批量导出全部对话为 Markdown 或 JSON 打包 ZIP。"""
    buf = io.BytesIO()
    with db_session() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM sessions ORDER BY updated_at DESC").fetchall()]
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for idx, sid in enumerate(ids, start=1):
                sess = load_session_full(conn, sid)
                if not sess:
                    continue
                safe_name = "".join(
                    ch if ch.isalnum() or ch in ("-", "_", " ") else "_"
                    for ch in (sess["title"] or f"chat-{idx}")
                ).strip()[:40] or f"chat-{idx}"
                if format.lower() == "json":
                    zf.writestr(
                        f"{idx:03d}_{safe_name}.json",
                        json.dumps(sess, ensure_ascii=False, indent=2),
                    )
                else:
                    lines = [f"# {sess['title'] or '未命名对话'}\n"]
                    for m in sess["messages"]:
                        role = "用户" if m["role"] == "user" else "StepChat 助手"
                        lines.append(f"## {role}\n")
                        if m["role"] == "assistant":
                            blocks = m.get("blocks") or []
                            ans = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
                            lines.append(ans or m.get("content", ""))
                        else:
                            lines.append(m.get("content", ""))
                        lines.append("")
                    zf.writestr(f"{idx:03d}_{safe_name}.md", "\n".join(lines))

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f"attachment; filename=stepchat-conversations-{format}-{stamp}.zip"
        },
    )
