"""StepChat 本地单进程启动入口：自动记录 PID 与端口，仅监听 127.0.0.1，支持优雅自动退出。"""
from __future__ import annotations

import atexit
import json
import os
import socket
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import uvicorn  # noqa: E402

from app.config import CONFIG_DIR, get_host_port  # noqa: E402
from app.main import app, set_shutdown_callback  # noqa: E402

RUNTIME_FILE = CONFIG_DIR / "runtime.json"


def _is_port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def _pick_port(host: str, preferred: int) -> int:
    for p in range(preferred, preferred + 50):
        if _is_port_free(host, p):
            return p
    raise RuntimeError(f"无法在 {preferred}-{preferred + 49} 范围内找到可用本地端口")


def _cleanup_runtime() -> None:
    try:
        if RUNTIME_FILE.exists():
            data = json.loads(RUNTIME_FILE.read_text(encoding="utf-8"))
            if data.get("pid") == os.getpid():
                RUNTIME_FILE.unlink()
    except Exception:
        pass


def main() -> None:
    host, preferred_port = get_host_port()
    port = _pick_port(host, preferred_port)

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    RUNTIME_FILE.write_text(
        json.dumps(
            {
                "pid": os.getpid(),
                "host": host,
                "port": port,
                "url": f"http://{host}:{port}",
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    atexit.register(_cleanup_runtime)

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)

    def _request_exit() -> None:
        server.should_exit = True

    set_shutdown_callback(_request_exit)

    print(f"[StepChat] 服务启动中：http://{host}:{port} (PID: {os.getpid()})", flush=True)
    try:
        server.run()
    finally:
        _cleanup_runtime()


if __name__ == "__main__":
    main()
