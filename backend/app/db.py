from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .config import DEFAULT_STEP_MODEL, DEFAULT_STEP_PLAN_BASE_URL, get_data_paths

SCHEMA_VERSION = 1

DEFAULT_CATEGORIES = [
    ("cat-papers", "论文精读", 1),
    ("cat-translate", "文献翻译", 2),
    ("cat-math", "公式与推导", 3),
    ("cat-code", "代码与实验", 4),
    ("cat-research", "课题研究", 5),
    ("cat-daily", "日常对话", 6),
]

DEFAULT_SETTINGS = {
    "locale": "zh-CN",
    "themePreference": "system",
    "fontSize": "medium",         # small | medium | large
    "contentWidth": "standard",   # narrow | standard | wide
    "thinkingDefaultOpen": True,
    "codeWrap": False,
    "thinking": True,
    "reasoningEffort": "medium",  # low | medium | high | xhigh | max
    "webSearch": True,            # 默认开启按需自动联网（可手动关闭）
    "siderCollapsed": False,
    "cacheLimitMb": 128,          # 默认缓存上限 128 MB（原生 PDF 几乎不产生 PNG 缓存）
    "requestTimeoutSec": 180,
    "autoTitleMode": "local",     # local | ai
    "maxAutoBackups": 5,
    "contextBudgetRatio": 0.75,   # 默认最多占用上下文窗口 75%
    "activeProviderId": "stepfun-step-plan",
    "activeModelId": DEFAULT_STEP_MODEL,
    "zoteroDataDir": "",
    "zoteroAttachmentBaseDir": "",
}

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS categories (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS providers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    protocol TEXT NOT NULL DEFAULT 'openai',
    base_url TEXT NOT NULL,
    is_step_plan INTEGER NOT NULL DEFAULT 0,
    allow_fallback INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS models (
    id TEXT PRIMARY KEY,
    provider_id TEXT NOT NULL,
    model_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    context_window INTEGER NOT NULL DEFAULT 128000,
    max_output_tokens INTEGER NOT NULL DEFAULT 8192,
    supports_vision INTEGER NOT NULL DEFAULT 0,
    supports_reasoning INTEGER NOT NULL DEFAULT 0,
    reasoning_efforts_json TEXT NOT NULL DEFAULT '[]',
    supports_stream INTEGER NOT NULL DEFAULT 1,
    is_default INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (provider_id) REFERENCES providers(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL DEFAULT '',
    category_id TEXT NULL,
    pinned INTEGER NOT NULL DEFAULT 0,
    archived INTEGER NOT NULL DEFAULT 0,
    provider_id TEXT NULL,
    model_id TEXT NULL,
    root_message_id TEXT NULL,
    context_summary TEXT NULL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    FOREIGN KEY (category_id) REFERENCES categories(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_sessions_updated ON sessions(archived, pinned DESC, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_category ON sessions(category_id, archived, updated_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    parent_id TEXT NULL,
    selected_child_id TEXT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    blocks_json TEXT NOT NULL DEFAULT '[]',
    provider_id TEXT NULL,
    model_id TEXT NULL,
    thinking_enabled INTEGER NOT NULL DEFAULT 0,
    reasoning_effort TEXT NULL,
    status TEXT NOT NULL DEFAULT 'done',
    stop_reason TEXT NULL,
    error_json TEXT NULL,
    prompt_tokens INTEGER NULL,
    completion_tokens INTEGER NULL,
    cached_tokens INTEGER NULL,
    token_estimated INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    FOREIGN KEY (session_id) REFERENCES sessions(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_messages_session_created ON messages(session_id, created_at ASC);
CREATE INDEX IF NOT EXISTS idx_messages_parent ON messages(session_id, parent_id);

CREATE TABLE IF NOT EXISTS attachments (
    id TEXT PRIMARY KEY,
    sha256 TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'imported',
    original_name TEXT NOT NULL,
    stored_path TEXT NULL,
    external_path TEXT NULL,
    mime_type TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    is_image INTEGER NOT NULL DEFAULT 0,
    page_count INTEGER NOT NULL DEFAULT 0,
    parse_status TEXT NOT NULL DEFAULT 'pending',
    parse_error TEXT NULL,
    parsed_path TEXT NULL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_attachments_sha256_mode ON attachments(sha256, mode);
CREATE INDEX IF NOT EXISTS idx_attachments_external_path ON attachments(external_path);

CREATE TABLE IF NOT EXISTS message_attachments (
    message_id TEXT NOT NULL,
    attachment_id TEXT NOT NULL,
    sort_order INTEGER NOT NULL DEFAULT 0,
    selected_pages_json TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (message_id, attachment_id),
    FOREIGN KEY (message_id) REFERENCES messages(id) ON DELETE CASCADE,
    FOREIGN KEY (attachment_id) REFERENCES attachments(id) ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_msg_att_attachment ON message_attachments(attachment_id);

CREATE TABLE IF NOT EXISTS document_pages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    attachment_id TEXT NOT NULL,
    page_num INTEGER NOT NULL,
    section_title TEXT NOT NULL DEFAULT '',
    text_content TEXT NOT NULL DEFAULT '',
    FOREIGN KEY (attachment_id) REFERENCES attachments(id) ON DELETE CASCADE,
    UNIQUE(attachment_id, page_num)
);

CREATE INDEX IF NOT EXISTS idx_doc_pages_att ON document_pages(attachment_id, page_num);

CREATE TABLE IF NOT EXISTS usage_logs (
    id TEXT PRIMARY KEY,
    session_id TEXT NULL,
    message_id TEXT NULL,
    provider_id TEXT NOT NULL,
    model_id TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cached_tokens INTEGER NOT NULL DEFAULT 0,
    is_estimated INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_usage_created ON usage_logs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_usage_model ON usage_logs(provider_id, model_id, created_at DESC);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
    session_id UNINDEXED,
    message_id UNINDEXED,
    title,
    content,
    attachment_names,
    tokenize = 'unicode61'
);

CREATE VIRTUAL TABLE IF NOT EXISTS document_pages_fts USING fts5(
    attachment_id UNINDEXED,
    page_num UNINDEXED,
    section_title,
    text_content,
    tokenize = 'unicode61'
);
"""


def now_ms() -> int:
    return int(time.time() * 1000)


def connect_db(db_path: Path | None = None) -> sqlite3.Connection:
    target = db_path or get_data_paths().db_file
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    return conn


@contextmanager
def db_session(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    conn = connect_db(db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: Path | None = None) -> None:
    ts = now_ms()
    with db_session(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        conn.execute(
            "INSERT OR IGNORE INTO schema_meta(key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        # 平滑列迁移：为旧版 attachments 表补充 metadata_json（保存 Zotero 题录元数据）
        att_cols = {r["name"] for r in conn.execute("PRAGMA table_info(attachments)").fetchall()}
        if "metadata_json" not in att_cols:
            conn.execute("ALTER TABLE attachments ADD COLUMN metadata_json TEXT NULL")
        # 检查异常关闭遗留的 streaming / pending 消息，安全置为 stopped
        conn.execute(
            "UPDATE messages SET status = 'stopped' WHERE status IN ('pending', 'streaming')"
        )

        # 仅在首次初始化（categories 为空且未标记）时写入默认科研分类
        seeded = conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'defaults_seeded'"
        ).fetchone()
        if not seeded:
            for cat_id, name, order in DEFAULT_CATEGORIES:
                conn.execute(
                    "INSERT OR IGNORE INTO categories(id, name, sort_order, created_at) VALUES (?, ?, ?, ?)",
                    (cat_id, name, order, ts),
                )

            # 初始化阶跃星辰 Step Plan（默认启用）与可扩展供应商
            conn.execute(
                """
                INSERT OR IGNORE INTO providers
                (id, name, protocol, base_url, is_step_plan, allow_fallback, enabled, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "stepfun-step-plan",
                    "阶跃星辰 Step Plan",
                    "openai",
                    DEFAULT_STEP_PLAN_BASE_URL,
                    1,
                    0,
                    1,
                    ts,
                    ts,
                ),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO models
                (id, provider_id, model_id, display_name, context_window, max_output_tokens,
                 supports_vision, supports_reasoning, reasoning_efforts_json, supports_stream, is_default)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "stepfun-step-plan::step-5",
                    "stepfun-step-plan",
                    DEFAULT_STEP_MODEL,
                    "Step 5 (Step Plan)",
                    1000000,
                    65536,
                    1,
                    1,
                    json.dumps(["low", "medium", "high", "xhigh", "max"]),
                    1,
                    1,
                ),
            )

            for key, val in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO app_settings(key, value_json) VALUES (?, ?)",
                    (key, json.dumps(val, ensure_ascii=False)),
                )

            conn.execute(
                "INSERT OR REPLACE INTO schema_meta(key, value) VALUES ('defaults_seeded', '1')"
            )

    # 启用 SQLite 增量自动空间回收（auto_vacuum = INCREMENTAL），删除对话/附件后自动缩减空页
    conn = connect_db(db_path)
    try:
        av = conn.execute("PRAGMA auto_vacuum;").fetchone()[0]
        if int(av) != 2:
            conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
            conn.execute("VACUUM;")
    finally:
        conn.close()


def incremental_vacuum_db(conn: sqlite3.Connection, pages: int = 64) -> None:
    try:
        conn.execute(f"PRAGMA incremental_vacuum({max(1, int(pages))});")
    except Exception:
        pass


def get_all_settings(conn: sqlite3.Connection) -> dict:
    result = dict(DEFAULT_SETTINGS)
    rows = conn.execute("SELECT key, value_json FROM app_settings").fetchall()
    for row in rows:
        try:
            result[row["key"]] = json.loads(row["value_json"])
        except Exception:
            pass
    return result


def update_settings(conn: sqlite3.Connection, updates: dict) -> dict:
    for key, val in updates.items():
        if key in DEFAULT_SETTINGS:
            conn.execute(
                "INSERT OR REPLACE INTO app_settings(key, value_json) VALUES (?, ?)",
                (key, json.dumps(val, ensure_ascii=False)),
            )
    return get_all_settings(conn)


def upsert_message_fts(
    conn: sqlite3.Connection,
    session_id: str,
    message_id: str,
    title: str,
    content: str,
    attachment_names: str = "",
) -> None:
    conn.execute("DELETE FROM messages_fts WHERE message_id = ?", (message_id,))
    conn.execute(
        """
        INSERT INTO messages_fts(session_id, message_id, title, content, attachment_names)
        VALUES (?, ?, ?, ?, ?)
        """,
        (session_id, message_id, title, content, attachment_names),
    )


def update_session_title_fts(conn: sqlite3.Connection, session_id: str, title: str) -> None:
    rows = conn.execute(
        "SELECT message_id, content, attachment_names FROM messages_fts WHERE session_id = ?",
        (session_id,),
    ).fetchall()
    conn.execute("DELETE FROM messages_fts WHERE session_id = ?", (session_id,))
    for row in rows:
        conn.execute(
            """
            INSERT INTO messages_fts(session_id, message_id, title, content, attachment_names)
            VALUES (?, ?, ?, ?, ?)
            """,
            (session_id, row["message_id"], title, row["content"], row["attachment_names"]),
        )


def delete_session_fts(conn: sqlite3.Connection, session_id: str) -> None:
    conn.execute("DELETE FROM messages_fts WHERE session_id = ?", (session_id,))


def safe_sqlite_backup(src_db: Path, dst_db: Path) -> None:
    """使用 SQLite 官方在线备份 API 生成一致性备份，安全兼容 WAL 模式。"""
    dst_db.parent.mkdir(parents=True, exist_ok=True)
    src = connect_db(src_db)
    dst = sqlite3.connect(str(dst_db))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def vacuum_db(db_path: Path | None = None) -> None:
    conn = connect_db(db_path)
    try:
        conn.execute("PRAGMA auto_vacuum = INCREMENTAL;")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        conn.execute("VACUUM;")
    finally:
        conn.close()
