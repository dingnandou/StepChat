from __future__ import annotations

import configparser
import json
import os
import re
import shutil
import sqlite3
import sys
import threading
from pathlib import Path
from typing import Any

from .config import get_data_paths

YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")
_PREF_LINE_RE = re.compile(
    r'user_pref\(\s*"(extensions\.zotero\.(?:useDataDir|dataDir|baseAttachmentPath))"\s*,\s*(true|false|"(?:\\.|[^"\\])*")\s*\)\s*;'
)
_SNAPSHOT_LOCK = threading.Lock()


def _parse_zotero_prefs(prefs_file: Path) -> dict[str, Any]:
    """纯只读解析 Zotero Profile 目录下的 prefs.js，提取自定义数据目录与附件根目录。"""
    out: dict[str, Any] = {}
    if not prefs_file.is_file():
        return out
    try:
        content = prefs_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for m in _PREF_LINE_RE.finditer(content):
        key, raw_val = m.group(1), m.group(2)
        if raw_val == "true":
            out[key] = True
        elif raw_val == "false":
            out[key] = False
        else:
            try:
                out[key] = json.loads(raw_val)
            except Exception:
                out[key] = raw_val.strip('"')
    return out


def _candidate_profile_roots() -> list[Path]:
    home = Path.home()
    roots: list[Path] = []
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            roots.append(Path(appdata) / "Zotero" / "Zotero")
        roots.append(home / "AppData" / "Roaming" / "Zotero" / "Zotero")
    elif sys.platform == "darwin":
        roots.append(home / "Library" / "Application Support" / "Zotero")
    else:
        roots.append(home / ".zotero" / "zotero")
    # 去重保序
    uniq: list[Path] = []
    seen: set[str] = set()
    for r in roots:
        k = str(r).lower()
        if k not in seen:
            seen.add(k)
            uniq.append(r)
    return uniq


def detect_zotero_dirs(
    profile_roots: list[Path] | None = None,
    home_dir: Path | None = None,
) -> tuple[str, str]:
    """
    自动只读探测本机 Zotero 6/7 数据目录与链接附件根目录：
    1. 优先读取 profiles.ini -> prefs.js 中的 extensions.zotero.dataDir（支持迁移到任意盘符的自定义目录）；
    2. 兜底检查官方默认路径 ~/Zotero/zotero.sqlite；
    未检测到时安全返回 ("", "")。
    """
    roots = profile_roots if profile_roots is not None else _candidate_profile_roots()
    home = home_dir if home_dir is not None else Path.home()
    detected_base_att = ""

    for root in roots:
        ini_path = root / "profiles.ini"
        if not ini_path.is_file():
            continue
        parser = configparser.ConfigParser(interpolation=None)
        try:
            parser.read(str(ini_path), encoding="utf-8")
        except Exception:
            continue

        profile_dirs: list[tuple[int, Path]] = []
        for section in parser.sections():
            if not section.lower().startswith("profile"):
                continue
            rel_path = parser.get(section, "Path", fallback="").strip()
            if not rel_path:
                continue
            is_rel = parser.get(section, "IsRelative", fallback="1").strip() != "0"
            is_def = 0 if parser.get(section, "Default", fallback="0").strip() == "1" else 1
            pdir = (root / rel_path) if is_rel else Path(rel_path)
            profile_dirs.append((is_def, pdir))

        profile_dirs.sort(key=lambda item: item[0])
        for _prio, pdir in profile_dirs:
            prefs = _parse_zotero_prefs(pdir / "prefs.js")
            base_att = str(prefs.get("extensions.zotero.baseAttachmentPath") or "").strip()
            if base_att and not detected_base_att:
                detected_base_att = base_att

            use_custom = prefs.get("extensions.zotero.useDataDir") is True
            custom_dir = str(prefs.get("extensions.zotero.dataDir") or "").strip()
            if use_custom and custom_dir:
                cand = Path(custom_dir).expanduser()
                if (cand / "zotero.sqlite").is_file():
                    return str(cand), base_att
            # 某些旧配置未显式写 useDataDir=true 但指定了有效 dataDir
            if custom_dir and not use_custom:
                cand = Path(custom_dir).expanduser()
                if (cand / "zotero.sqlite").is_file():
                    return str(cand), base_att
            # 兜底检查 Profile 内置 zotero 目录
            embedded = pdir / "zotero"
            if (embedded / "zotero.sqlite").is_file():
                return str(embedded), base_att

    default_dir = home / "Zotero"
    if (default_dir / "zotero.sqlite").is_file():
        return str(default_dir), detected_base_att

    return "", detected_base_att


def _snapshot_dir() -> Path:
    d = get_data_paths().cache_dir / "zotero_snapshot"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _source_signature(zotero_dir: Path) -> dict[str, Any]:
    sig: dict[str, Any] = {"dir": str(zotero_dir.resolve())}
    for name in ("zotero.sqlite", "zotero.sqlite-wal"):
        p = zotero_dir / name
        if p.exists():
            st = p.stat()
            sig[name] = [st.st_mtime_ns, st.st_size]
        else:
            sig[name] = None
    return sig


def prepare_zotero_snapshot(zotero_dir: Path, force_refresh: bool = False) -> Path:
    """
    安全拷贝 Zotero 7 的 zotero.sqlite（连同 -wal/-shm）到临时缓存目录再读取：
    - 绝不写入或锁定运行中的 Zotero 数据库；
    - 包含 WAL 中刚刚添加的最新文献；
    - 文件未变化时直接复用缓存快照，避免重复 IO。
    """
    resolved = zotero_dir.expanduser().resolve()
    src_db = resolved / "zotero.sqlite"
    if not src_db.is_file():
        raise ValueError(f"在目录中未找到 zotero.sqlite：{resolved}")

    with _SNAPSHOT_LOCK:
        snap_dir = _snapshot_dir()
        meta_file = snap_dir / "meta.json"
        dst_db = snap_dir / "zotero.sqlite"
        cur_sig = _source_signature(resolved)

        if not force_refresh and dst_db.exists() and meta_file.exists():
            try:
                old_sig = json.loads(meta_file.read_text(encoding="utf-8"))
                if old_sig == cur_sig:
                    return dst_db
            except Exception:
                pass

        for name in ("zotero.sqlite", "zotero.sqlite-wal", "zotero.sqlite-shm"):
            dst = snap_dir / name
            src = resolved / name
            if src.exists():
                shutil.copy2(src, dst)
            elif dst.exists():
                try:
                    dst.unlink()
                except OSError:
                    pass

        meta_file.write_text(json.dumps(cur_sig, ensure_ascii=False), encoding="utf-8")
        return dst_db


def _resolve_attachment_file(
    raw_path: str | None,
    attachment_key: str,
    zotero_dir: Path,
    attachment_base_dir: str = "",
) -> Path | None:
    if not raw_path:
        # 某些 Zotero 内部附件 path 为空时，尝试直接扫描 storage/<key>/*.pdf
        folder = zotero_dir / "storage" / attachment_key
        if folder.is_dir():
            pdfs = sorted(folder.glob("*.pdf"))
            if pdfs:
                return pdfs[0]
        return None

    path_str = raw_path.strip()
    if path_str.startswith("storage:"):
        fname = path_str[len("storage:") :].lstrip("/\\")
        candidate = zotero_dir / "storage" / attachment_key / fname
        if candidate.is_file():
            return candidate
        # 若文件名大小写或特殊字符略有偏差，兜底查找该 key 目录下的唯一 PDF
        folder = zotero_dir / "storage" / attachment_key
        if folder.is_dir():
            pdfs = sorted(folder.glob("*.pdf"))
            if pdfs:
                return pdfs[0]
        return candidate

    if path_str.startswith("attachments:"):
        rel = path_str[len("attachments:") :].lstrip("/\\")
        if attachment_base_dir.strip():
            return Path(attachment_base_dir.strip()).expanduser() / rel
        return None

    return Path(path_str).expanduser()


def _connect_snapshot(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def get_zotero_status(zotero_dir_str: str, attachment_base_dir: str = "") -> dict[str, Any]:
    if not zotero_dir_str.strip():
        return {
            "configured": False,
            "valid": False,
            "dataDir": "",
            "attachmentBaseDir": attachment_base_dir,
            "pdfCount": 0,
            "collectionCount": 0,
            "error": "尚未配置 Zotero 数据目录",
        }
    zdir = Path(zotero_dir_str.strip()).expanduser()
    try:
        snap = prepare_zotero_snapshot(zdir, force_refresh=False)
        conn = _connect_snapshot(snap)
        try:
            pdf_cnt = conn.execute(
                """
                SELECT COUNT(*) FROM itemAttachments ia
                JOIN items i ON i.itemID = ia.itemID
                WHERE ia.contentType = 'application/pdf'
                  AND i.itemID NOT IN (SELECT itemID FROM deletedItems)
                  AND (ia.parentItemID IS NULL OR ia.parentItemID NOT IN (SELECT itemID FROM deletedItems))
                """
            ).fetchone()[0]
            col_cnt = conn.execute(
                """
                SELECT COUNT(*) FROM collections
                WHERE collectionID NOT IN (SELECT collectionID FROM deletedCollections)
                """
            ).fetchone()[0]
        finally:
            conn.close()
        return {
            "configured": True,
            "valid": True,
            "dataDir": str(zdir.resolve()),
            "attachmentBaseDir": attachment_base_dir,
            "pdfCount": int(pdf_cnt),
            "collectionCount": int(col_cnt),
            "error": None,
        }
    except Exception as exc:
        return {
            "configured": True,
            "valid": False,
            "dataDir": str(zdir),
            "attachmentBaseDir": attachment_base_dir,
            "pdfCount": 0,
            "collectionCount": 0,
            "error": str(exc),
        }


def list_zotero_collections(zotero_dir_str: str, force_refresh: bool = False) -> list[dict[str, Any]]:
    zdir = Path(zotero_dir_str.strip()).expanduser()
    snap = prepare_zotero_snapshot(zdir, force_refresh=force_refresh)
    conn = _connect_snapshot(snap)
    try:
        rows = conn.execute(
            """
            SELECT c.collectionID, c.collectionName, c.parentCollectionID, c.key,
                   COUNT(DISTINCT ia.itemID) AS pdf_count
            FROM collections c
            LEFT JOIN collectionItems ci ON ci.collectionID = c.collectionID
            LEFT JOIN itemAttachments ia
              ON (ia.parentItemID = ci.itemID OR ia.itemID = ci.itemID)
              AND ia.contentType = 'application/pdf'
              AND ia.itemID NOT IN (SELECT itemID FROM deletedItems)
              AND (ia.parentItemID IS NULL OR ia.parentItemID NOT IN (SELECT itemID FROM deletedItems))
            WHERE c.collectionID NOT IN (SELECT collectionID FROM deletedCollections)
            GROUP BY c.collectionID
            ORDER BY c.collectionName COLLATE NOCASE ASC
            """
        ).fetchall()
    finally:
        conn.close()

    by_parent: dict[int | None, list[sqlite3.Row]] = {}
    for r in rows:
        by_parent.setdefault(r["parentCollectionID"], []).append(r)

    ordered: list[dict[str, Any]] = []

    def walk(parent_id: int | None, depth: int) -> None:
        for r in by_parent.get(parent_id, []):
            cid = int(r["collectionID"])
            ordered.append(
                {
                    "id": cid,
                    "key": r["key"],
                    "name": r["collectionName"],
                    "parentId": r["parentCollectionID"],
                    "depth": depth,
                    "pdfCount": int(r["pdf_count"]),
                }
            )
            walk(cid, depth + 1)

    walk(None, 0)
    return ordered


def _collect_descendant_collections(conn: sqlite3.Connection, root_id: int) -> list[int]:
    rows = conn.execute(
        """
        SELECT collectionID, parentCollectionID FROM collections
        WHERE collectionID NOT IN (SELECT collectionID FROM deletedCollections)
        """
    ).fetchall()
    children: dict[int | None, list[int]] = {}
    for r in rows:
        children.setdefault(r["parentCollectionID"], []).append(int(r["collectionID"]))
    result: list[int] = []
    stack = [root_id]
    seen: set[int] = set()
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        result.append(cur)
        stack.extend(children.get(cur, []))
    return result


def query_zotero_pdf_items(
    zotero_dir_str: str,
    attachment_base_dir: str = "",
    *,
    query: str = "",
    collection_id: int | None = None,
    attachment_item_ids: list[int] | None = None,
    limit: int = 100,
    force_refresh: bool = False,
) -> list[dict[str, Any]]:
    zdir = Path(zotero_dir_str.strip()).expanduser().resolve()
    snap = prepare_zotero_snapshot(zdir, force_refresh=force_refresh)
    conn = _connect_snapshot(snap)
    try:
        where_clauses = [
            "ia.contentType = 'application/pdf'",
            "att.itemID NOT IN (SELECT itemID FROM deletedItems)",
            "(ia.parentItemID IS NULL OR ia.parentItemID NOT IN (SELECT itemID FROM deletedItems))",
        ]
        params: list[Any] = []

        if attachment_item_ids:
            ph = ",".join("?" for _ in attachment_item_ids)
            where_clauses.append(f"ia.itemID IN ({ph})")
            params.extend(attachment_item_ids)

        if collection_id is not None:
            col_ids = _collect_descendant_collections(conn, collection_id)
            ph = ",".join("?" for _ in col_ids)
            where_clauses.append(
                f"""
                EXISTS (
                    SELECT 1 FROM collectionItems ci
                    WHERE ci.collectionID IN ({ph})
                      AND (ci.itemID = ia.parentItemID OR ci.itemID = ia.itemID)
                )
                """
            )
            params.extend(col_ids)

        sql = f"""
            SELECT
                ia.itemID AS attachment_item_id,
                ia.parentItemID AS parent_item_id,
                ia.path AS raw_path,
                att.key AS attachment_key,
                COALESCE(par.dateAdded, att.dateAdded) AS date_added,
                COALESCE(par.dateModified, att.dateModified) AS date_modified
            FROM itemAttachments ia
            JOIN items att ON att.itemID = ia.itemID
            LEFT JOIN items par ON par.itemID = ia.parentItemID
            WHERE {' AND '.join(where_clauses)}
            ORDER BY date_added DESC
        """
        att_rows = conn.execute(sql, params).fetchall()
        if not att_rows:
            return []

        target_item_ids = list(
            {
                int(r["parent_item_id"] if r["parent_item_id"] is not None else r["attachment_item_id"])
                for r in att_rows
            }
        )
        # 批量加载字段元数据（标题、日期、期刊、会议、DOI）与标签
        fields_by_item: dict[int, dict[str, str]] = {}
        creators_by_item: dict[int, list[str]] = {}
        tags_by_item: dict[int, list[str]] = {}
        chunk_size = 450
        for i in range(0, len(target_item_ids), chunk_size):
            batch = target_item_ids[i : i + chunk_size]
            ph = ",".join("?" for _ in batch)
            frows = conn.execute(
                f"""
                SELECT id.itemID, f.fieldName, idv.value
                FROM itemData id
                JOIN fields f ON f.fieldID = id.fieldID
                JOIN itemDataValues idv ON idv.valueID = id.valueID
                WHERE id.itemID IN ({ph})
                  AND f.fieldName IN ('title', 'date', 'publicationTitle', 'proceedingsTitle', 'conferenceName', 'DOI')
                """,
                batch,
            ).fetchall()
            for fr in frows:
                fields_by_item.setdefault(int(fr["itemID"]), {})[fr["fieldName"]] = str(fr["value"])

            crows = conn.execute(
                f"""
                SELECT ic.itemID, c.firstName, c.lastName
                FROM itemCreators ic
                JOIN creators c ON c.creatorID = ic.creatorID
                WHERE ic.itemID IN ({ph})
                ORDER BY ic.itemID, ic.orderIndex ASC
                """,
                batch,
            ).fetchall()
            for cr in crows:
                last = (cr["lastName"] or "").strip()
                first = (cr["firstName"] or "").strip()
                name = last if last else first
                if first and last and not any("\u4e00" <= ch <= "\u9fff" for ch in last):
                    name = f"{last}"
                elif first and last:
                    name = f"{last}{first}"
                if name:
                    creators_by_item.setdefault(int(cr["itemID"]), []).append(name)

            try:
                trows = conn.execute(
                    f"""
                    SELECT it.itemID, t.name, it.type
                    FROM itemTags it
                    JOIN tags t ON t.tagID = it.tagID
                    WHERE it.itemID IN ({ph})
                    ORDER BY it.type ASC, t.name ASC
                    """,
                    batch,
                ).fetchall()
                for tr in trows:
                    tname = str(tr["name"] or "").strip()
                    if tname:
                        tags_by_item.setdefault(int(tr["itemID"]), []).append(tname)
            except sqlite3.OperationalError:
                pass
    finally:
        conn.close()

    tokens = [t.lower() for t in re.split(r"\s+", query.strip()) if t]
    items: list[dict[str, Any]] = []
    seen_dedup: set[tuple[str, int]] = set()

    for r in att_rows:
        att_id = int(r["attachment_item_id"])
        parent_id = r["parent_item_id"]
        meta_id = int(parent_id if parent_id is not None else att_id)
        fmap = fields_by_item.get(meta_id, {})
        authors_list = creators_by_item.get(meta_id, [])
        tags_list = tags_by_item.get(meta_id, [])
        authors_str = (
            ", ".join(authors_list[:3]) + (" 等" if len(authors_list) > 3 else "")
            if authors_list
            else ""
        )
        date_str = fmap.get("date", "")
        ym = YEAR_RE.search(date_str)
        year = ym.group(0) if ym else ""
        publication = (
            fmap.get("publicationTitle")
            or fmap.get("proceedingsTitle")
            or fmap.get("conferenceName")
            or ""
        )
        doi = fmap.get("DOI", "")

        resolved_path = _resolve_attachment_file(
            r["raw_path"], r["attachment_key"], zdir, attachment_base_dir
        )
        filename = resolved_path.name if resolved_path else (r["raw_path"] or f"{r['attachment_key']}.pdf")
        title = fmap.get("title") or Path(filename).stem

        if tokens:
            haystack = " ".join(
                [title, " ".join(authors_list), " ".join(tags_list), year, publication, doi, filename]
            ).lower()
            if not all(tok in haystack for tok in tokens):
                continue

        exists = bool(resolved_path and resolved_path.is_file())
        size_bytes = resolved_path.stat().st_size if exists and resolved_path else 0

        # 列表展示时自动合并 Zotero 重复条目（按标题 + 文件大小去重，避免同一篇论文出现两行）
        if not attachment_item_ids:
            dedup_key = (title.strip().lower(), size_bytes)
            if dedup_key in seen_dedup:
                continue
            seen_dedup.add(dedup_key)

        items.append(
            {
                "attachmentItemId": att_id,
                "parentItemId": int(parent_id) if parent_id is not None else None,
                "attachmentKey": r["attachment_key"],
                "title": title,
                "authors": authors_str,
                "tags": tags_list[:6],
                "year": year,
                "publication": publication,
                "doi": doi,
                "filename": filename,
                "pdfPath": str(resolved_path) if resolved_path else None,
                "exists": exists,
                "sizeBytes": size_bytes,
                "dateAdded": r["date_added"] or "",
            }
        )
        if not attachment_item_ids and len(items) >= limit:
            break

    return items
