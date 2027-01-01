"""生成 StepChat 原创极简科研图标，并同步更新桌面快捷方式与网页 Favicon。"""
from __future__ import annotations

import ctypes
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
ICON_PATH = ROOT / "config" / "stepchat.ico"
ASSETS_DIR = ROOT / "frontend" / "src" / "assets"
PYTHONW = ROOT / ".venv" / "Scripts" / "pythonw.exe"
MANAGE_SCRIPT = ROOT / "scripts" / "manage_server.py"

# StepChat 原创极简科研几何图标：
# 深墨蓝圆角徽章 (#0F172A) + 抽象三阶「阶跃文献条」（品牌蓝 #4D6BFE 与纯白 #FFFFFF），
# 寓意“拾级而上精读文献（Step + Paper + Chat）”，16px ~ 256px 全尺寸清晰锐利。
STEPCHAT_ICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512">
  <rect x="24" y="24" width="464" height="464" rx="116" fill="#0F172A"/>
  <rect x="116" y="316" width="164" height="60" rx="30" fill="#FFFFFF"/>
  <rect x="174" y="226" width="196" height="60" rx="30" fill="#4D6BFE"/>
  <rect x="232" y="136" width="164" height="60" rx="30" fill="#FFFFFF"/>
  <circle cx="152" cy="166" r="30" fill="#60A5FA"/>
</svg>
"""


def render_stepchat_icon(size: int = 512) -> Image.Image:
    """采用 4 倍超采样（2048x2048）精确绘制 StepChat 原创极简图标，抗锯齿锐利。"""
    scale = 4
    canvas_size = 512 * scale  # 2048
    img = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 深墨蓝圆角底板
    draw.rounded_rectangle(
        (24 * scale, 24 * scale, 488 * scale - 1, 488 * scale - 1),
        radius=116 * scale,
        fill=(15, 23, 42, 255),
    )

    # 三阶跃升胶囊条（象征阶跃思考 + 文献段落对照）
    draw.rounded_rectangle(
        (116 * scale, 316 * scale, 280 * scale - 1, 376 * scale - 1),
        radius=30 * scale,
        fill=(255, 255, 255, 255),
    )
    draw.rounded_rectangle(
        (174 * scale, 226 * scale, 370 * scale - 1, 286 * scale - 1),
        radius=30 * scale,
        fill=(77, 107, 254, 255),
    )
    draw.rounded_rectangle(
        (232 * scale, 136 * scale, 396 * scale - 1, 196 * scale - 1),
        radius=30 * scale,
        fill=(255, 255, 255, 255),
    )

    # 左上高亮灵感圆点
    draw.ellipse(
        (122 * scale, 136 * scale, 182 * scale - 1, 196 * scale - 1),
        fill=(96, 165, 250, 255),
    )

    if size != canvas_size:
        img = img.resize((size, size), Image.Resampling.LANCZOS)
    return img


def generate_icons() -> Path:
    """生成桌面快捷方式 .ico 以及前端任务栏/浏览器用 favicon.ico、PNG 和 SVG。"""
    ICON_PATH.parent.mkdir(parents=True, exist_ok=True)
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)

    (ASSETS_DIR / "favicon.svg").write_text(STEPCHAT_ICON_SVG, encoding="utf-8")

    img512 = render_stepchat_icon(512)
    img512.save(str(ASSETS_DIR / "icon-512.png"), format="PNG", optimize=True)

    img192 = render_stepchat_icon(192)
    img192.save(str(ASSETS_DIR / "icon-192.png"), format="PNG", optimize=True)

    img64 = render_stepchat_icon(64)
    img64.save(str(ASSETS_DIR / "favicon.png"), format="PNG", optimize=True)

    ico_sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)]
    img512.save(str(ICON_PATH), format="ICO", sizes=ico_sizes)
    img512.save(str(ASSETS_DIR / "favicon.ico"), format="ICO", sizes=ico_sizes)
    return ICON_PATH


def create_desktop_shortcut() -> Path:
    icon_file = generate_icons()
    target = PYTHONW if PYTHONW.exists() else Path(sys.executable)
    arguments = f'"{MANAGE_SCRIPT}" start'

    ps_script = f"""
$ErrorActionPreference = 'Stop'
$shell = New-Object -ComObject WScript.Shell
$desktop = [Environment]::GetFolderPath('Desktop')
$lnkPath = Join-Path $desktop 'StepChat.lnk'
$shortcut = $shell.CreateShortcut($lnkPath)
$shortcut.TargetPath = '{str(target).replace("'", "''")}'
$shortcut.Arguments = '{arguments.replace("'", "''")}'
$shortcut.WorkingDirectory = '{str(ROOT).replace("'", "''")}'
$shortcut.IconLocation = '{str(icon_file).replace("'", "''")},0'
$shortcut.Description = 'StepChat 本地科研 AI 文献精读工作台（关闭标签页后自动退出后台服务）'
$shortcut.Save()
Write-Output $lnkPath
"""
    out = subprocess.check_output(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
        text=True,
    ).strip()
    if sys.platform == "win32":
        try:
            ctypes.windll.shell32.SHChangeNotify(0x08000000, 0x0000, None, None)
        except Exception:
            pass
    return Path(out)


def main() -> int:
    if sys.platform == "win32" and sys.stdout is not None:
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    if "--icons-only" in sys.argv:
        ico = generate_icons()
        print(f"[StepChat] 已更新原创高精图标：{ico}")
        return 0
    lnk = create_desktop_shortcut()
    print(f"[StepChat] 已更新桌面快捷方式：{lnk}")
    print(f"[StepChat] 图标路径：{ICON_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
