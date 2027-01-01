"""实测 StepChat 安装体积、空闲内存占用与典型论文解析耗时/内存开销。"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))


def dir_size_mb(path: Path) -> float:
    if not path.exists():
        return 0.0
    total = sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
    return round(total / (1024 * 1024), 2)


def get_process_rss_mb(pid: int) -> float:
    out = subprocess.check_output(
        [
            "powershell",
            "-NoProfile",
            "-Command",
            f"(Get-Process -Id {pid}).WorkingSet64",
        ],
        text=True,
    ).strip()
    return round(int(out) / (1024 * 1024), 2)


def main() -> None:
    import pymupdf as fitz
    from app.pdf_parser import parse_pdf

    # 1. 安装目录体积实测
    sizes = {
        "backend_source_mb": dir_size_mb(ROOT / "backend"),
        "frontend_dist_mb": dir_size_mb(ROOT / "frontend" / "dist"),
        "frontend_node_modules_mb": dir_size_mb(ROOT / "frontend" / "node_modules"),
        "python_venv_mb": dir_size_mb(ROOT / ".venv"),
    }

    # 2. 典型 10 页双栏科研论文解析耗时与单页渲染耗时实测
    with tempfile.TemporaryDirectory() as td:
        pdf_path = Path(td) / "sample_10p_two_col.pdf"
        doc = fitz.open()
        for pno in range(1, 11):
            page = doc.new_page(width=595, height=842)
            page.insert_text((72, 50), f"Section {pno}. Polarimetric Metasurface Analysis", fontsize=13)
            for row in range(20):
                y = 90 + row * 32
                page.insert_text((45, y), f"Left col p.{pno} line {row}: Jones matrix E_out = J E_in.", fontsize=9)
                page.insert_text((315, y), f"Right col p.{pno} line {row}: Stokes vector S = [S0, S1, S2, S3].", fontsize=9)
        doc.save(str(pdf_path))
        doc.close()

        t0 = time.perf_counter()
        pages = parse_pdf(pdf_path)
        parse_ms = round((time.perf_counter() - t0) * 1000, 2)

        t1 = time.perf_counter()
        with fitz.open(str(pdf_path)) as d2:
            pix = d2[0].get_pixmap(matrix=fitz.Matrix(2.0, 2.0), alpha=False)
            png_kb = round(len(pix.tobytes("png")) / 1024, 1)
        render_ms = round((time.perf_counter() - t1) * 1000, 2)

    # 3. 启动真实 FastAPI 单进程测量空闲内存与首页/健康接口响应
    proc = subprocess.Popen(
        [sys.executable, str(BACKEND / "run_server.py")],
        cwd=str(ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    idle_rss_mb = 0.0
    health_ok = False
    html_ok = False
    try:
        runtime_file = ROOT / "config" / "runtime.json"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        url = ""
        for _ in range(60):
            if runtime_file.exists():
                try:
                    d = json.loads(runtime_file.read_text(encoding="utf-8"))
                    if d.get("pid") == proc.pid:
                        url = d["url"]
                        r = opener.open(f"{url}/api/health", timeout=2)
                        if r.status == 200:
                            health_ok = True
                            break
                except Exception:
                    pass
            time.sleep(0.3)
        if health_ok and url:
            time.sleep(0.8)
            idle_rss_mb = get_process_rss_mb(proc.pid)
            r_home = opener.open(url, timeout=2)
            html_body = r_home.read().decode("utf-8", errors="replace")
            html_ok = r_home.status == 200 and "<title>StepChat</title>" in html_body
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    report = {
        "sizes_mb": sizes,
        "runtime_idle_rss_mb": idle_rss_mb,
        "server_health_ok": health_ok,
        "frontend_served_ok": html_ok,
        "pdf_10p_two_col_parse_ms": parse_ms,
        "pdf_10p_pages_extracted": len(pages),
        "pdf_single_page_render_144dpi_ms": render_ms,
        "pdf_single_page_png_kb": png_kb,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
