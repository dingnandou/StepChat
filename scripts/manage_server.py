"""StepChat 本地服务启停管理脚本：默认在 Edge 浏览器标签页打开（可选 --app 独立窗口），支持关闭后自动安全退出。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "config" / "runtime.json"
BACKEND_ENTRY = ROOT / "backend" / "run_server.py"
DIST_INDEX = ROOT / "frontend" / "dist" / "index.html"


def _local_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def check_running() -> tuple[bool, dict | None]:
    if not RUNTIME.exists():
        return False, None
    try:
        data = json.loads(RUNTIME.read_text(encoding="utf-8"))
        resp = _local_opener().open(f"{data['url']}/api/health", timeout=1.5)
        info = json.loads(resp.read().decode("utf-8"))
        if info.get("app") == "StepChat" and int(info.get("pid", -1)) == int(data.get("pid", -2)):
            return True, data
    except Exception:
        pass
    return False, None


def _find_edge_browser() -> str | None:
    """优先查找本机 Microsoft Edge 可执行文件。"""
    candidates = [
        Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("PROGRAMFILES", "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return shutil.which("msedge")


def _find_chromium_app_browser() -> str | None:
    """查找本机 Microsoft Edge 或 Google Chrome，用于可选的独立应用窗口模式。"""
    edge = _find_edge_browser()
    if edge:
        return edge
    candidates = [
        Path(os.environ.get("PROGRAMFILES", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
    ]
    for path in candidates:
        if path.is_file():
            return str(path)
    return shutil.which("chrome")


def _open_stepchat_window(url: str, app_window: bool = False) -> None:
    if sys.platform == "win32":
        if app_window:
            browser = _find_chromium_app_browser()
            if browser:
                subprocess.Popen(
                    [browser, f"--app={url}", "--window-size=1280,840"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                )
                return
        else:
            edge = _find_edge_browser()
            if edge:
                # 在 Edge 普通标签页中打开，方便与浏览器里其他 AI 网页同窗切换
                subprocess.Popen(
                    [edge, url],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                )
                return
    webbrowser.open(url)


def _backend_python() -> str:
    # 若当前由 pythonw.exe 启动，优先使用同目录 pythonw.exe 拉起后端，全程零黑窗
    cur = Path(sys.executable)
    if cur.name.lower() == "pythonw.exe":
        return str(cur)
    pyw = cur.with_name("pythonw.exe")
    if sys.platform == "win32" and pyw.exists():
        return str(pyw)
    return str(cur)


def cmd_start(open_browser: bool = True, auto_exit: bool = True, app_window: bool = False) -> int:
    if not DIST_INDEX.exists():
        print("[StepChat] 检测到前端尚未构建，正在构建一次前端静态产物...")
        res = subprocess.run(["npm", "run", "build"], cwd=str(ROOT / "frontend"), shell=True)
        if res.returncode != 0 or not DIST_INDEX.exists():
            print("[StepChat] 前端构建失败，请先双击运行 install.bat。")
            return 1

    alive, data = check_running()
    if alive and data:
        url = data["url"]
        print(f"[StepChat] 服务已在运行：{url} (PID: {data['pid']})")
        if open_browser:
            _open_stepchat_window(url, app_window=app_window)
        return 0

    RUNTIME.unlink(missing_ok=True)
    print("[StepChat] 正在启动本地科研 AI 服务 (仅监听 127.0.0.1)...")

    env = os.environ.copy()
    env["STEPCHAT_AUTO_EXIT"] = "1" if auto_exit else "0"

    creationflags = 0
    if sys.platform == "win32":
        creationflags = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )

    subprocess.Popen(
        [_backend_python(), str(BACKEND_ENTRY)],
        cwd=str(ROOT),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        close_fds=True,
    )

    for _ in range(90):
        time.sleep(0.3)
        alive, data = check_running()
        if alive and data:
            url = data["url"]
            print(f"[StepChat] 启动成功：{url} (PID: {data['pid']})")
            if auto_exit:
                print("[StepChat] 已开启自动退出：关闭所有 StepChat 标签页约 8 秒后将自动释放后台进程。")
            if open_browser:
                _open_stepchat_window(url, app_window=app_window)
            return 0

    print("[StepChat] 启动超时，请查看 data\\logs\\stepchat.log 排查原因。")
    return 1


def cmd_stop() -> int:
    alive, data = check_running()
    if alive and data:
        pid = int(data["pid"])
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        print(f"[StepChat] 已安全停止 StepChat 后台服务 (PID: {pid})。")
    else:
        print("[StepChat] 未检测到活跃的 StepChat 服务进程。")
    RUNTIME.unlink(missing_ok=True)
    return 0


def main() -> int:
    if sys.platform == "win32" and sys.stdout is not None:
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    action = sys.argv[1] if len(sys.argv) > 1 else "check"
    flags = set(sys.argv[2:])
    no_browser = "--no-browser" in flags
    no_auto_exit = "--keep-alive" in flags
    use_app = "--app" in flags

    if action == "start":
        return cmd_start(
            open_browser=not no_browser,
            auto_exit=not no_auto_exit,
            app_window=use_app,
        )
    if action == "stop":
        return cmd_stop()
    if action == "check":
        alive, data = check_running()
        if alive and data:
            print(data["url"])
            return 0
        return 1

    print(f"未知命令: {action}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
