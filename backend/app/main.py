from __future__ import annotations

import asyncio
import json
import mimetypes
import os
import signal
import time
import uuid
from contextlib import asynccontextmanager
from urllib.parse import urlparse

mimetypes.types_map.update({
    ".js": "text/javascript",
    ".mjs": "text/javascript",
    ".wasm": "application/wasm",
})

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .config import FRONTEND_DIST_DIR, get_data_dir, get_data_paths
from .db import db_session, get_all_settings, init_db
from .logging_setup import get_logger, setup_logging
from .pdf_parser import cleanup_stale_cache
from .routers import chat, files, providers, sessions, settings_storage, zotero

ALLOWED_HOSTS = {"127.0.0.1", "localhost", "testserver"}

# 活跃前端标签页追踪（用于“关闭网页自动退出程序”）
# 优先通过 SSE 长连接 (/api/client/watch) 实时感知标签页开关，彻底规避 Edge 后台标签页定时器节流/休眠误退；
# 同时保留 HTTP 心跳 (/api/client/heartbeat) 作为兼容兜底。
_active_streams: dict[str, str] = {}  # conn_id -> client_id
_active_clients: dict[str, float] = {}  # client_id -> last_heartbeat_monotonic
_had_client = False
_empty_since: float | None = None
_started_at = time.monotonic()
_shutdown_event: asyncio.Event | None = None

HEARTBEAT_TIMEOUT_SEC = 180.0
GRACE_AFTER_DISCONNECT_SEC = 8.0   # 预留 F5 刷新与 EventSource 自动重连窗口，不误关
NO_CLIENT_STARTUP_TIMEOUT_SEC = 90.0


def _active_client_count() -> int:
    return len(set(_active_streams.values()) | set(_active_clients.keys()))


def _reset_client_tracker() -> None:
    global _had_client, _empty_since, _started_at, _shutdown_event
    _active_streams.clear()
    _active_clients.clear()
    _had_client = False
    _empty_since = None
    _started_at = time.monotonic()
    _shutdown_event = asyncio.Event()


_shutdown_callback = None


def set_shutdown_callback(cb) -> None:
    global _shutdown_callback
    _shutdown_callback = cb


def _trigger_graceful_shutdown() -> None:
    logger = get_logger()
    logger.info("所有 StepChat 窗口均已关闭，后台服务自动安全退出。")
    if _shutdown_event is not None:
        _shutdown_event.set()
    if _shutdown_callback is not None:
        _shutdown_callback()
    else:
        os.kill(os.getpid(), signal.SIGTERM)


async def _auto_exit_watchdog() -> None:
    global _empty_since
    grace = float(os.environ.get("STEPCHAT_EXIT_GRACE_SEC", str(GRACE_AFTER_DISCONNECT_SEC)))
    while True:
        await asyncio.sleep(1.5)
        now = time.monotonic()
        # 仅清理兼容模式下的过期 HTTP 心跳；SSE 长连接由连接断开事件实时清理，不受后台切页时长限制
        expired = [cid for cid, ts in _active_clients.items() if now - ts > HEARTBEAT_TIMEOUT_SEC]
        for cid in expired:
            _active_clients.pop(cid, None)

        if _active_client_count() > 0:
            _empty_since = None
            continue

        if _had_client:
            if _empty_since is None:
                _empty_since = now
            elif now - _empty_since >= grace:
                _trigger_graceful_shutdown()
                return
        else:
            if now - _started_at >= NO_CLIENT_STARTUP_TIMEOUT_SEC:
                _trigger_graceful_shutdown()
                return


@asynccontextmanager
async def lifespan(_: FastAPI):
    _reset_client_tracker()
    paths = get_data_paths()
    setup_logging(paths.logs_dir)
    init_db(paths.db_file)

    def _run_cache_housekeeping() -> None:
        try:
            with db_session() as conn:
                limit_mb = max(32, int(get_all_settings(conn).get("cacheLimitMb", 128)))
            freed = cleanup_stale_cache(
                paths.cache_dir, max_age_days=7, max_bytes=limit_mb * 1024 * 1024
            )
            if freed > 0:
                get_logger().info("已自动清理过期/超限临时缓存：%.2f MB", freed / (1024 * 1024))
        except Exception:
            pass

    await asyncio.to_thread(_run_cache_housekeeping)
    auto_exit = os.environ.get("STEPCHAT_AUTO_EXIT", "0") == "1"
    get_logger().info(
        "StepChat 后端已启动，数据目录：%s（自动退出：%s）",
        str(paths.root),
        "开启" if auto_exit else "关闭",
    )
    watchdog_task = asyncio.create_task(_auto_exit_watchdog()) if auto_exit else None
    try:
        yield
    finally:
        if _shutdown_event is not None:
            _shutdown_event.set()
        if watchdog_task:
            watchdog_task.cancel()
        await asyncio.to_thread(_run_cache_housekeeping)
        get_logger().info("StepChat 后端已安全关闭")


app = FastAPI(title="StepChat Local Backend", version="1.0.0", lifespan=lifespan)


@app.middleware("http")
async def local_security_middleware(request: Request, call_next):
    host_header = (request.headers.get("host") or "").split(":")[0].lower()
    if host_header and host_header not in ALLOWED_HOSTS:
        return JSONResponse(status_code=403, content={"detail": "仅允许本机回环地址访问 StepChat"})

    origin = request.headers.get("origin")
    if origin:
        parsed = urlparse(origin)
        if (parsed.hostname or "").lower() not in ALLOWED_HOSTS:
            return JSONResponse(status_code=403, content={"detail": "拒绝来自非本机源的跨站请求"})

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.get("/api/health")
def health() -> dict:
    return {
        "ok": True,
        "app": "StepChat",
        "pid": os.getpid(),
        "dataDir": str(get_data_dir()),
        "autoExit": os.environ.get("STEPCHAT_AUTO_EXIT", "0") == "1",
        "activeClients": _active_client_count(),
    }


async def _read_client_id(request: Request) -> str:
    raw = await request.body()
    if raw:
        try:
            payload = json.loads(raw.decode("utf-8"))
            if isinstance(payload, dict) and payload.get("clientId"):
                return str(payload["clientId"])[:64]
        except Exception:
            pass
    return "default"


@app.get("/api/client/watch")
async def client_watch(request: Request, clientId: str = Query(default="default")):
    """通过轻量 SSE 长连接实时监测标签页存活：切后台再久不断连，真关标签页即刻感知。"""
    global _had_client, _empty_since
    cid = (clientId or "default")[:64]
    conn_id = f"{cid}:{uuid.uuid4().hex[:8]}"
    _active_streams[conn_id] = cid
    _had_client = True
    _empty_since = None

    async def event_gen():
        global _empty_since
        try:
            yield 'retry: 2000\nevent: connected\ndata: {"ok": true}\n\n'
            while _shutdown_event is None or not _shutdown_event.is_set():
                if await request.is_disconnected():
                    break
                # 每 25 秒发极简注释帧保活（零 JS 唤醒开销），每秒检测一次断开与关闭信号
                for _ in range(25):
                    if (_shutdown_event is not None and _shutdown_event.is_set()) or await request.is_disconnected():
                        return
                    await asyncio.sleep(1.0)
                yield ": keepalive\n\n"
        except asyncio.CancelledError:
            raise
        finally:
            _active_streams.pop(conn_id, None)
            if _active_client_count() == 0 and _had_client and _empty_since is None:
                _empty_since = time.monotonic()

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/client/heartbeat")
async def client_heartbeat(request: Request) -> dict:
    global _had_client, _empty_since
    cid = await _read_client_id(request)
    _active_clients[cid] = time.monotonic()
    _had_client = True
    _empty_since = None
    return {"ok": True, "activeClients": _active_client_count()}


@app.post("/api/client/disconnect")
async def client_disconnect(request: Request) -> dict:
    global _empty_since
    cid = await _read_client_id(request)
    _active_clients.pop(cid, None)
    stale_conns = [k for k, v in _active_streams.items() if v == cid]
    for k in stale_conns:
        _active_streams.pop(k, None)
    if _active_client_count() == 0 and _had_client and _empty_since is None:
        _empty_since = time.monotonic()
    return {"ok": True, "activeClients": _active_client_count()}


app.include_router(sessions.router)
app.include_router(chat.router)
app.include_router(files.router)
app.include_router(providers.router)
app.include_router(settings_storage.router)
app.include_router(zotero.router)

if FRONTEND_DIST_DIR.exists():
    _STATIC_MEDIA_TYPES = {
        ".ico": "image/x-icon",
        ".svg": "image/svg+xml",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".webmanifest": "application/manifest+json",
        ".html": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
        ".json": "application/json",
        ".js": "text/javascript; charset=utf-8",
        ".mjs": "text/javascript; charset=utf-8",
        ".wasm": "application/wasm",
        ".woff2": "font/woff2",
        ".woff": "font/woff",
        ".ttf": "font/ttf",
        ".pfb": "application/octet-stream",
        ".bcmap": "application/octet-stream",
    }

    class _SafeStaticFiles(StaticFiles):
        def file_response(self, full_path, stat_result, scope, status_code=200):
            ext = os.path.splitext(str(full_path))[1].lower()
            media_type = _STATIC_MEDIA_TYPES.get(ext) or "application/octet-stream"
            return FileResponse(
                full_path,
                status_code=status_code,
                stat_result=stat_result,
                media_type=media_type,
            )

    static_dir = FRONTEND_DIST_DIR / "static"
    if static_dir.exists():
        app.mount("/static", _SafeStaticFiles(directory=str(static_dir)), name="static")

    @app.get("/{full_path:path}")
    async def serve_spa(full_path: str):
        if full_path.startswith("api/"):
            return JSONResponse(status_code=404, content={"detail": "Not Found"})
        candidate = (FRONTEND_DIST_DIR / full_path).resolve()
        try:
            candidate.relative_to(FRONTEND_DIST_DIR.resolve())
            if full_path and candidate.is_file():
                media_type = _STATIC_MEDIA_TYPES.get(candidate.suffix.lower())
                headers = (
                    {"Cache-Control": "no-cache, no-store, must-revalidate"}
                    if candidate.suffix.lower() == ".html"
                    else None
                )
                return FileResponse(str(candidate), media_type=media_type, headers=headers)
        except ValueError:
            pass
        return FileResponse(
            str(FRONTEND_DIST_DIR / "index.html"),
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )
