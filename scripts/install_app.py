"""StepChat 首次安装与环境初始化脚本（由 install.bat 调用）。"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENV_DIR = ROOT / ".venv"
VENV_PY = VENV_DIR / "Scripts" / "python.exe"


def run_step(cmd: list[str], cwd: Path | None = None, shell: bool = False) -> int:
    return subprocess.run(cmd, cwd=str(cwd or ROOT), shell=shell).returncode


def main() -> int:
    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    print("========================================================")
    print("  StepChat 首次安装与环境初始化 (Windows 11)")
    print("========================================================\n")

    print("[1/5] 检查 Node.js 与 Python 运行环境...")
    if not shutil.which("npm"):
        print("[错误] 未检测到 Node.js / npm，请先安装 Node.js 20+。")
        return 1
    print(f"Python: {sys.version.split()[0]}")

    print("\n[2/5] 初始化项目独立虚拟环境 (.venv)...")
    if not VENV_PY.exists():
        if run_step([sys.executable, "-m", "venv", str(VENV_DIR)]) != 0:
            print("[错误] 创建 Python 虚拟环境失败。")
            return 1
    if run_step([str(VENV_PY), "-m", "pip", "--version"]) != 0:
        print("正在初始化 pip...")
        run_step([str(VENV_PY), "-m", "ensurepip", "--upgrade"])

    print("\n[3/5] 安装后端轻量级 Python 依赖...")
    req = ROOT / "backend" / "requirements.txt"
    if run_step([str(VENV_PY), "-m", "pip", "install", "-r", str(req)]) != 0:
        print("[提示] 默认源安装失败，尝试使用国内阿里云镜像源...")
        if (
            run_step(
                [
                    str(VENV_PY),
                    "-m",
                    "pip",
                    "install",
                    "-i",
                    "https://mirrors.aliyun.com/pypi/simple/",
                    "-r",
                    str(req),
                ]
            )
            != 0
        ):
            print("[错误] Python 依赖安装失败，请检查网络。")
            return 1

    print("\n[4/5] 安装前端依赖并构建生产静态产物...")
    fe = ROOT / "frontend"
    if not (fe / "node_modules").exists():
        if run_step(["npm", "install", "--no-audit", "--no-fund"], cwd=fe, shell=True) != 0:
            if (
                run_step(
                    [
                        "npm",
                        "install",
                        "--registry=https://registry.npmmirror.com",
                        "--no-audit",
                        "--no-fund",
                    ],
                    cwd=fe,
                    shell=True,
                )
                != 0
            ):
                print("[错误] 前端依赖安装失败。")
                return 1
    if run_step(["npm", "run", "build"], cwd=fe, shell=True) != 0:
        print("[错误] 前端构建失败。")
        return 1

    print("\n[5/5] 创建数据目录并初始化 SQLite 数据库...")
    init_code = (
        "import sys; sys.path.insert(0, 'backend'); "
        "from app.config import get_data_paths; from app.db import init_db; "
        "p = get_data_paths(); init_db(p.db_file); "
        "print('数据目录:', p.root); print('数据库文件:', p.db_file)"
    )
    if run_step([str(VENV_PY), "-c", init_code]) != 0:
        print("[错误] 数据库初始化失败。")
        return 1

    if not (fe / "dist" / "index.html").exists():
        print("[错误] 未找到构建产物 frontend\\dist\\index.html。")
        return 1

    print("\n[附加] 创建桌面快捷方式 StepChat.lnk...")
    run_step([str(VENV_PY), str(ROOT / "scripts" / "create_shortcut.py")])

    print("\n========================================================")
    print("  安装完成！可直接双击桌面「StepChat」快捷方式或 start.bat 启动。")
    print("  默认在浏览器标签页打开，关闭所有 StepChat 标签页约 8 秒后")
    print("  后台服务会自动安全退出、释放内存。")
    print("  首次打开后，请在左下角「设置 -> 模型与 API」填写你的 API Key")
    print("  （支持阶跃星辰 Step Plan、DeepSeek、OpenAI 及任意兼容接口）。")
    print("========================================================")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
