from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = PROJECT_ROOT / "config"
LOCAL_CONFIG_FILE = CONFIG_DIR / "local.json"
FRONTEND_DIST_DIR = PROJECT_ROOT / "frontend" / "dist"
DEFAULT_DATA_DIR = PROJECT_ROOT / "data"

DEFAULT_STEP_PLAN_BASE_URL = "https://api.stepfun.com/step_plan/v1"
DEFAULT_STEP_MODEL = "step-5"
# 普通按量付费端点列表：Step Plan 供应商严禁回退至此
FORBIDDEN_PAYG_URLS = (
    "https://api.stepfun.com/v1",
    "https://api.stepfun.ai/v1",
)


@dataclass
class DataPaths:
    root: Path
    db_file: Path
    attachments_dir: Path
    papers_dir: Path
    images_dir: Path
    others_dir: Path
    parsed_dir: Path
    cache_dir: Path
    logs_dir: Path
    backups_dir: Path

    def ensure(self) -> None:
        for directory in (
            self.root,
            self.attachments_dir,
            self.papers_dir,
            self.images_dir,
            self.others_dir,
            self.parsed_dir,
            self.cache_dir,
            self.logs_dir,
            self.backups_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


def _read_local_config() -> dict:
    if not LOCAL_CONFIG_FILE.exists():
        return {}
    try:
        return json.loads(LOCAL_CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_local_config(payload: dict) -> None:
    LOCAL_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = LOCAL_CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(LOCAL_CONFIG_FILE)


def get_data_dir() -> Path:
    env_dir = os.environ.get("STEPCHAT_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    cfg = _read_local_config()
    configured = str(cfg.get("data_dir", "")).strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return DEFAULT_DATA_DIR.resolve()


def set_data_dir(new_dir: Path) -> None:
    cfg = _read_local_config()
    cfg["data_dir"] = str(new_dir.expanduser().resolve())
    _write_local_config(cfg)


def get_data_paths(base_dir: Path | None = None) -> DataPaths:
    root = (base_dir or get_data_dir()).expanduser().resolve()
    attachments_dir = root / "attachments"
    paths = DataPaths(
        root=root,
        db_file=root / "chat.db",
        attachments_dir=attachments_dir,
        papers_dir=attachments_dir / "papers",
        images_dir=attachments_dir / "images",
        others_dir=attachments_dir / "others",
        parsed_dir=root / "parsed",
        cache_dir=root / "cache",
        logs_dir=root / "logs",
        backups_dir=root / "backups",
    )
    paths.ensure()
    return paths


def safe_resolve_under(base: Path, relative_or_path: str) -> Path:
    """确保解析路径严格位于 base 目录之下，防止路径遍历。"""
    base_resolved = base.resolve()
    candidate = (base_resolved / relative_or_path).resolve()
    try:
        candidate.relative_to(base_resolved)
    except ValueError as exc:
        raise ValueError("非法路径：超出允许目录范围") from exc
    return candidate


def get_host_port() -> tuple[str, int]:
    # 强制默认仅监听本机 127.0.0.1，拒绝 0.0.0.0
    host = os.environ.get("STEPCHAT_HOST", "127.0.0.1").strip() or "127.0.0.1"
    if host not in ("127.0.0.1", "localhost"):
        host = "127.0.0.1"
    try:
        port = int(os.environ.get("STEPCHAT_PORT", "8765"))
    except ValueError:
        port = 8765
    return host, port
