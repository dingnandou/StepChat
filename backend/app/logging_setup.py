from __future__ import annotations

import logging
import re
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import get_data_paths

_SECRET_PATTERNS = [
    re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]{8,}", re.IGNORECASE),
    re.compile(r"(sk-[A-Za-z0-9_\-]{6,})", re.IGNORECASE),
    re.compile(r'("api_key"\s*:\s*")[^"]+(")', re.IGNORECASE),
    re.compile(r"(x-api-key[\"']?\s*[:=]\s*[\"']?)[^\s\"',}]+", re.IGNORECASE),
]


def redact_sensitive(text: str) -> str:
    result = text
    result = _SECRET_PATTERNS[0].sub(r"\1***REDACTED***", result)
    result = _SECRET_PATTERNS[1].sub("sk-***REDACTED***", result)
    result = _SECRET_PATTERNS[2].sub(r"\1***REDACTED***\2", result)
    result = _SECRET_PATTERNS[3].sub(r"\1***REDACTED***", result)
    return result


class SensitiveFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_sensitive(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    redact_sensitive(arg) if isinstance(arg, str) else arg
                    for arg in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: redact_sensitive(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
        return True


def setup_logging(log_dir: Path | None = None) -> logging.Logger:
    paths = get_data_paths()
    target_dir = log_dir or paths.logs_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    log_file = target_dir / "stepchat.log"

    logger = logging.getLogger("stepchat")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    # 清理旧 handler（支持数据目录迁移后重建日志路径）
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=5 * 1024 * 1024,  # 单文件上限 5MB
        backupCount=3,             # 最多保留 3 份轮转日志
        encoding="utf-8",
    )
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler.setFormatter(formatter)
    file_handler.addFilter(SensitiveFilter())
    logger.addHandler(file_handler)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    stream_handler.addFilter(SensitiveFilter())
    logger.addHandler(stream_handler)

    return logger


def get_logger() -> logging.Logger:
    logger = logging.getLogger("stepchat")
    if not logger.handlers:
        return setup_logging()
    return logger
