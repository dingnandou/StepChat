from __future__ import annotations

import base64
import hashlib
import io
import json
import mimetypes
import re
import shutil
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from .config import get_data_paths, safe_resolve_under
from .db import incremental_vacuum_db, now_ms
from .logging_setup import get_logger
from .pdf_parser import parse_document_file

_ZOTERO_STORAGE_KEY_RE = re.compile(r"[/\\]storage[/\\]([A-Z0-9]{8})[/\\]", re.IGNORECASE)

IMAGE_EXTS = {"png", "jpg", "jpeg", "webp"}
DOC_EXTS = {
    "pdf",
    "txt",
    "md",
    "markdown",
    "docx",
    "csv",
    "py",
    "m",
    "c",
    "cc",
    "cpp",
    "h",
    "hpp",
    "js",
    "ts",
    "tsx",
    "jsx",
    "html",
    "css",
    "sh",
    "bash",
    "ps1",
    "tex",
    "bib",
    "v",
    "sv",
    "json",
    "yaml",
    "yml",
    "toml",
    "ini",
    "xml",
    "sql",
    "r",
    "jl",
    "f90",
}
ALLOWED_EXTS = IMAGE_EXTS | DOC_EXTS
MAX_UPLOAD_BYTES = 100 * 1024 * 1024  # 100 MB

MIME_MAP = {
    "pdf": "application/pdf",
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "txt": "text/plain; charset=utf-8",
    "md": "text/markdown; charset=utf-8",
    "markdown": "text/markdown; charset=utf-8",
    "csv": "text/csv; charset=utf-8",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "json": "application/json; charset=utf-8",
}


def guess_mime_safe(filename: str, fallback: str | None = None) -> str:
    if fallback:
        return fallback
    ext = get_ext(filename)
    if ext in MIME_MAP:
        return MIME_MAP[ext]
    try:
        guessed = mimetypes.guess_type(filename)[0]
        if guessed:
            return guessed
    except Exception:
        pass
    return "text/plain; charset=utf-8" if ext in DOC_EXTS else "application/octet-stream"


def get_ext(filename: str) -> str:
    return Path(filename).suffix.lower().lstrip(".")


def is_allowed_filename(filename: str) -> bool:
    return get_ext(filename) in ALLOWED_EXTS


def compute_sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compute_sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def resolve_attachment_path(row: sqlite3.Row | dict[str, Any]) -> Path | None:
    mode = row["mode"]
    if mode == "linked":
        ext_path = row["external_path"]
        return Path(ext_path) if ext_path else None
    stored_path = row["stored_path"]
    if not stored_path:
        return None
    paths = get_data_paths()
    return safe_resolve_under(paths.root, stored_path)


def serialize_attachment(row: sqlite3.Row) -> dict[str, Any]:
    path = resolve_attachment_path(row)
    missing = path is None or not path.exists()
    zotero_meta: dict[str, Any] | None = None
    if "metadata_json" in row.keys() and row["metadata_json"]:
        try:
            parsed_meta = json.loads(row["metadata_json"])
            if isinstance(parsed_meta, dict):
                zotero_meta = dict(parsed_meta)
        except Exception:
            zotero_meta = None

    # 自动识别 Zotero 附件 Key（支持从历史外部路径反推，实现「在 Zotero 打开当前页」）
    ext_path = row["external_path"] if row["mode"] == "linked" else None
    if ext_path:
        m = _ZOTERO_STORAGE_KEY_RE.search(str(ext_path))
        if m:
            inferred_key = m.group(1).upper()
            if zotero_meta is None:
                zotero_meta = {"source": "zotero", "attachmentKey": inferred_key}
            elif not zotero_meta.get("attachmentKey"):
                zotero_meta["attachmentKey"] = inferred_key

    return {
        "id": row["id"],
        "sha256": row["sha256"],
        "mode": row["mode"],
        "name": row["original_name"],
        "size": row["size_bytes"],
        "mimeType": row["mime_type"],
        "isImage": bool(row["is_image"]),
        "pageCount": row["page_count"],
        "parseStatus": row["parse_status"],
        "parseError": row["parse_error"],
        "externalPath": ext_path,
        "missing": missing,
        "zoteroMeta": zotero_meta,
        "createdAt": row["created_at"],
    }


def _store_parsed_pages(
    conn: sqlite3.Connection,
    attachment_id: str,
    sha256: str,
    pages: list[dict[str, Any]],
) -> None:
    """仅在 SQLite 存储解析结果（不再写入多余的 data/parsed/*.json 第三份磁盘副本）。"""
    conn.execute("DELETE FROM document_pages WHERE attachment_id = ?", (attachment_id,))
    conn.execute("DELETE FROM document_pages_fts WHERE attachment_id = ?", (attachment_id,))
    for p in pages:
        conn.execute(
            """
            INSERT INTO document_pages(attachment_id, page_num, section_title, text_content)
            VALUES (?, ?, ?, ?)
            """,
            (attachment_id, p["page_num"], p.get("section_title", ""), p.get("text_content", "")),
        )
        conn.execute(
            """
            INSERT INTO document_pages_fts(attachment_id, page_num, section_title, text_content)
            VALUES (?, ?, ?, ?)
            """,
            (attachment_id, p["page_num"], p.get("section_title", ""), p.get("text_content", "")),
        )


def _ensure_parsed(
    conn: sqlite3.Connection,
    attachment_id: str,
    sha256: str,
    file_path: Path,
    ext: str,
    is_image: bool,
) -> tuple[str, int, str | None, str | None]:
    if is_image:
        return "ready", 0, None, None

    # 若数据库中已有同 SHA-256 且已解析完成的记录，直接复用解析页（免重复调 PyMuPDF）
    peer = conn.execute(
        """
        SELECT id FROM attachments
        WHERE sha256 = ? AND id != ? AND parse_status = 'ready' AND is_image = 0
        LIMIT 1
        """,
        (sha256, attachment_id),
    ).fetchone()
    if peer:
        peer_pages = conn.execute(
            "SELECT page_num, section_title, text_content FROM document_pages WHERE attachment_id = ? ORDER BY page_num ASC",
            (peer["id"],),
        ).fetchall()
        if peer_pages:
            reused = [
                {
                    "page_num": int(r["page_num"]),
                    "section_title": r["section_title"],
                    "text_content": r["text_content"],
                }
                for r in peer_pages
            ]
            _store_parsed_pages(conn, attachment_id, sha256, reused)
            return "ready", len(reused), None, None

    try:
        pages = parse_document_file(file_path, ext)
        _store_parsed_pages(conn, attachment_id, sha256, pages)
        return "ready", len(pages), None, None
    except Exception as exc:
        get_logger().warning("文档解析失败 (%s): %s", file_path.name, exc)
        return "error", 0, None, str(exc)


def _find_reusable_attachment_by_sha256(conn: sqlite3.Connection, sha256: str) -> sqlite3.Row | None:
    """跨模式 SHA-256 去重：优先复用已存在的本地/Zotero 只读引用，其次复用已导入副本。"""
    candidates = conn.execute(
        """
        SELECT * FROM attachments
        WHERE sha256 = ?
        ORDER BY CASE WHEN mode = 'linked' THEN 0 ELSE 1 END, created_at ASC
        """,
        (sha256,),
    ).fetchall()
    for row in candidates:
        existing_path = resolve_attachment_path(row)
        if existing_path and existing_path.exists():
            return row
    return None


def import_uploaded_file_from_temp(
    conn: sqlite3.Connection,
    filename: str,
    temp_path: Path,
    sha256: str,
    size_bytes: int,
    mime_type: str | None = None,
) -> dict[str, Any]:
    """流式分块上传后的落库入口：跨模式 SHA-256 去重（优先复用 Zotero 只读引用），避免整文件驻留内存。"""
    clean_name = Path(filename).name.strip() or "unnamed"
    ext = get_ext(clean_name)
    if ext not in ALLOWED_EXTS:
        raise ValueError(f"不支持的文件类型：.{ext or '未知'}")
    if size_bytes > MAX_UPLOAD_BYTES:
        raise ValueError(f"文件体积超过限制（最大 {MAX_UPLOAD_BYTES // (1024 * 1024)} MB）")

    is_img = ext in IMAGE_EXTS
    resolved_mime = guess_mime_safe(clean_name, mime_type)
    ts = now_ms()

    existing = _find_reusable_attachment_by_sha256(conn, sha256)
    if existing:
        existing_path = resolve_attachment_path(existing)
        if existing_path and existing_path.exists():
            if not is_img and existing["parse_status"] != "ready":
                status, page_count, rel_parsed, err = _ensure_parsed(
                    conn, existing["id"], sha256, existing_path, ext, False
                )
                conn.execute(
                    """
                    UPDATE attachments
                    SET parse_status = ?, page_count = ?, parsed_path = ?, parse_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (status, page_count, rel_parsed, err, ts, existing["id"]),
                )
                existing = conn.execute(
                    "SELECT * FROM attachments WHERE id = ?", (existing["id"],)
                ).fetchone()
            result = serialize_attachment(existing)
            result["deduplicated"] = True
            return result

    paths = get_data_paths()
    if ext == "pdf":
        target_dir = paths.papers_dir
    elif is_img:
        target_dir = paths.images_dir
    else:
        target_dir = paths.others_dir

    physical = target_dir / f"{sha256}.{ext}"
    if not physical.exists():
        tmp_dst = physical.with_suffix(f".{ext}.tmp")
        shutil.copy2(temp_path, tmp_dst)
        tmp_dst.replace(physical)

    rel_stored = physical.relative_to(paths.root).as_posix()
    att_id = str(uuid.uuid4())
    conn.execute(
        """
        INSERT INTO attachments
        (id, sha256, mode, original_name, stored_path, external_path, mime_type,
         size_bytes, is_image, page_count, parse_status, parse_error, parsed_path, created_at, updated_at)
        VALUES (?, ?, 'imported', ?, ?, NULL, ?, ?, ?, 0, 'parsing', NULL, NULL, ?, ?)
        """,
        (att_id, sha256, clean_name, rel_stored, resolved_mime, size_bytes, int(is_img), ts, ts),
    )

    status, page_count, rel_parsed, err = _ensure_parsed(conn, att_id, sha256, physical, ext, is_img)
    conn.execute(
        """
        UPDATE attachments
        SET parse_status = ?, page_count = ?, parsed_path = ?, parse_error = ?, updated_at = ?
        WHERE id = ?
        """,
        (status, page_count, rel_parsed, err, now_ms(), att_id),
    )
    row = conn.execute("SELECT * FROM attachments WHERE id = ?", (att_id,)).fetchone()
    result = serialize_attachment(row)
    result["deduplicated"] = False
    return result


def import_uploaded_file(
    conn: sqlite3.Connection,
    filename: str,
    content: bytes,
    mime_type: str | None = None,
) -> dict[str, Any]:
    """模式 A：导入附件，支持跨模式 SHA-256 去重（兼容直接传入 bytes）。"""
    clean_name = Path(filename).name.strip() or "unnamed"
    ext = get_ext(clean_name)
    if ext not in ALLOWED_EXTS:
        raise ValueError(f"不支持的文件类型：.{ext or '未知'}")
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError(f"文件体积超过限制（最大 {MAX_UPLOAD_BYTES // (1024 * 1024)} MB）")

    sha256 = compute_sha256_bytes(content)
    is_img = ext in IMAGE_EXTS
    resolved_mime = guess_mime_safe(clean_name, mime_type)
    ts = now_ms()

    existing = _find_reusable_attachment_by_sha256(conn, sha256)
    if existing:
        existing_path = resolve_attachment_path(existing)
        if existing_path and existing_path.exists():
            if not is_img and existing["parse_status"] != "ready":
                status, page_count, rel_parsed, err = _ensure_parsed(
                    conn, existing["id"], sha256, existing_path, ext, False
                )
                conn.execute(
                    """
                    UPDATE attachments
                    SET parse_status = ?, page_count = ?, parsed_path = ?, parse_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (status, page_count, rel_parsed, err, ts, existing["id"]),
                )
                existing = conn.execute(
                    "SELECT * FROM attachments WHERE id = ?", (existing["id"],)
                ).fetchone()
            result = serialize_attachment(existing)
            result["deduplicated"] = True
            return result

    paths = get_data_paths()
    if ext == "pdf":
        target_dir = paths.papers_dir
    elif is_img:
        target_dir = paths.images_dir
    else:
        target_dir = paths.others_dir

    physical = target_dir / f"{sha256}.{ext}"
    if not physical.exists():
        tmp = physical.with_suffix(f".{ext}.tmp")
        tmp.write_bytes(content)
        tmp.replace(physical)

    rel_stored = physical.relative_to(paths.root).as_posix()
    att_id = str(uuid.uuid4())
    conn.execute(
        """
        INSERT INTO attachments
        (id, sha256, mode, original_name, stored_path, external_path, mime_type,
         size_bytes, is_image, page_count, parse_status, parse_error, parsed_path, created_at, updated_at)
        VALUES (?, ?, 'imported', ?, ?, NULL, ?, ?, ?, 0, 'parsing', NULL, NULL, ?, ?)
        """,
        (att_id, sha256, clean_name, rel_stored, resolved_mime, len(content), int(is_img), ts, ts),
    )

    status, page_count, rel_parsed, err = _ensure_parsed(conn, att_id, sha256, physical, ext, is_img)
    conn.execute(
        """
        UPDATE attachments
        SET parse_status = ?, page_count = ?, parsed_path = ?, parse_error = ?, updated_at = ?
        WHERE id = ?
        """,
        (status, page_count, rel_parsed, err, now_ms(), att_id),
    )
    row = conn.execute("SELECT * FROM attachments WHERE id = ?", (att_id,)).fetchone()
    result = serialize_attachment(row)
    result["deduplicated"] = False
    return result


def link_local_file(conn: sqlite3.Connection, file_path: Path) -> dict[str, Any]:
    """模式 B：只读引用本地已有论文/文件（如 Zotero 论文），不复制原文件。"""
    resolved = file_path.expanduser().resolve()
    if not resolved.exists() or not resolved.is_file():
        raise ValueError("所选本地文件不存在或无法访问")
    ext = get_ext(resolved.name)
    if ext not in ALLOWED_EXTS:
        raise ValueError(f"不支持的文件类型：.{ext or '未知'}")
    size = resolved.stat().st_size
    if size > MAX_UPLOAD_BYTES:
        raise ValueError(f"文件体积超过限制（最大 {MAX_UPLOAD_BYTES // (1024 * 1024)} MB）")

    sha256 = compute_sha256_file(resolved)
    is_img = ext in IMAGE_EXTS
    resolved_mime = guess_mime_safe(resolved.name)
    ts = now_ms()

    existing = conn.execute(
        "SELECT * FROM attachments WHERE mode = 'linked' AND external_path = ? LIMIT 1",
        (str(resolved),),
    ).fetchone()
    if existing:
        if existing["sha256"] != sha256 or (not is_img and existing["parse_status"] != "ready"):
            status, page_count, rel_parsed, err = _ensure_parsed(
                conn, existing["id"], sha256, resolved, ext, is_img
            )
            conn.execute(
                """
                UPDATE attachments
                SET sha256 = ?, size_bytes = ?, parse_status = ?, page_count = ?,
                    parsed_path = ?, parse_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (sha256, size, status, page_count, rel_parsed, err, ts, existing["id"]),
            )
            existing = conn.execute(
                "SELECT * FROM attachments WHERE id = ?", (existing["id"],)
            ).fetchone()
        res = serialize_attachment(existing)
        res["deduplicated"] = True
        return res

    att_id = str(uuid.uuid4())
    conn.execute(
        """
        INSERT INTO attachments
        (id, sha256, mode, original_name, stored_path, external_path, mime_type,
         size_bytes, is_image, page_count, parse_status, parse_error, parsed_path, created_at, updated_at)
        VALUES (?, ?, 'linked', ?, NULL, ?, ?, ?, ?, 0, 'parsing', NULL, NULL, ?, ?)
        """,
        (att_id, sha256, resolved.name, str(resolved), resolved_mime, size, int(is_img), ts, ts),
    )

    status, page_count, rel_parsed, err = _ensure_parsed(conn, att_id, sha256, resolved, ext, is_img)
    conn.execute(
        """
        UPDATE attachments
        SET parse_status = ?, page_count = ?, parsed_path = ?, parse_error = ?, updated_at = ?
        WHERE id = ?
        """,
        (status, page_count, rel_parsed, err, now_ms(), att_id),
    )
    row = conn.execute("SELECT * FROM attachments WHERE id = ?", (att_id,)).fetchone()
    res = serialize_attachment(row)
    res["deduplicated"] = False
    return res


def relink_local_file(conn: sqlite3.Connection, attachment_id: str, new_path: Path) -> dict[str, Any]:
    """当 Zotero 等本地引用文件被移动后，重新关联到新路径（仅只读访问）。"""
    row = conn.execute("SELECT * FROM attachments WHERE id = ?", (attachment_id,)).fetchone()
    if not row:
        raise ValueError("附件不存在")
    if row["mode"] != "linked":
        raise ValueError("仅支持对本地引用模式的附件重新关联路径")
    resolved = new_path.expanduser().resolve()
    if not resolved.exists() or not resolved.is_file():
        raise ValueError("新路径文件不存在")
    ext = get_ext(resolved.name)
    if ext not in ALLOWED_EXTS:
        raise ValueError(f"不支持的文件类型：.{ext}")

    sha256 = compute_sha256_file(resolved)
    size = resolved.stat().st_size
    is_img = ext in IMAGE_EXTS
    status, page_count, rel_parsed, err = _ensure_parsed(
        conn, attachment_id, sha256, resolved, ext, is_img
    )
    conn.execute(
        """
        UPDATE attachments
        SET sha256 = ?, original_name = ?, external_path = ?, size_bytes = ?,
            parse_status = ?, page_count = ?, parsed_path = ?, parse_error = ?, updated_at = ?
        WHERE id = ?
        """,
        (sha256, resolved.name, str(resolved), size, status, page_count, rel_parsed, err, now_ms(), attachment_id),
    )
    updated = conn.execute("SELECT * FROM attachments WHERE id = ?", (attachment_id,)).fetchone()
    return serialize_attachment(updated)


def cleanup_unreferenced_attachments(conn: sqlite3.Connection) -> dict[str, int]:
    """清理没有任何消息引用的孤立附件（仅删除 imported 物理文件，绝不触碰 linked 原文件）。"""
    orphans = conn.execute(
        """
        SELECT * FROM attachments a
        WHERE NOT EXISTS (
            SELECT 1 FROM message_attachments ma WHERE ma.attachment_id = a.id
        )
        """
    ).fetchall()

    removed_count = 0
    freed_bytes = 0
    paths = get_data_paths()

    for row in orphans:
        att_id = row["id"]
        sha256 = row["sha256"]
        mode = row["mode"]
        stored_path = row["stored_path"]

        conn.execute("DELETE FROM attachments WHERE id = ?", (att_id,))
        removed_count += 1

        # 检查是否还有其他记录共享同一 sha256
        still_used_sha = conn.execute(
            "SELECT 1 FROM attachments WHERE sha256 = ? LIMIT 1", (sha256,)
        ).fetchone()

        if mode == "imported" and stored_path and not still_used_sha:
            try:
                physical = safe_resolve_under(paths.root, stored_path)
                if physical.exists():
                    freed_bytes += physical.stat().st_size
                    physical.unlink()
            except Exception:
                pass

        if not still_used_sha:
            parsed_file = paths.parsed_dir / f"{sha256}.json"
            if parsed_file.exists():
                try:
                    freed_bytes += parsed_file.stat().st_size
                    parsed_file.unlink()
                except Exception:
                    pass

    if removed_count > 0:
        incremental_vacuum_db(conn, pages=64)

    return {"removed_count": removed_count, "freed_bytes": freed_bytes}


def encode_image_data_url(image_path: Path, max_side: int = 1600) -> str:
    """将图片按需缩放并编码为 Data URL，控制发送给视觉模型的体积。"""
    from PIL import Image

    with Image.open(image_path) as img:
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGB")
        w, h = img.size
        if max(w, h) > max_side:
            ratio = max_side / float(max(w, h))
            img = img.resize((max(1, int(w * ratio)), max(1, int(h * ratio))), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        if img.mode == "RGBA":
            img.save(buf, format="PNG", optimize=True)
            mime = "image/png"
        else:
            img.save(buf, format="JPEG", quality=88, optimize=True)
            mime = "image/jpeg"
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:{mime};base64,{b64}"
