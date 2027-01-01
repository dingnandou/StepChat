from __future__ import annotations

import csv
import io
import json
import os
import re
import statistics
import time
from collections import Counter
from pathlib import Path
from typing import Any

from .config import get_data_paths

HYPHEN_BREAK_RE = re.compile(r"([A-Za-z]{2,})[-‐‑]\s*\r?\n\s*([a-z]{2,})")
WATERMARK_LINE_RE = re.compile(
    r"(?:downloaded\s+from\s+https?://|wiley\s+online\s+library|see\s+the\s+terms\s+and\s+conditions|"
    r"authorized\s+licensed\s+use\s+limited\s+to|ieee\s+xplore|all\s+rights\s+reserved)",
    re.IGNORECASE,
)

HEADING_RE = re.compile(
    r"^(?:"
    r"(?:abstract|introduction|background|related\s+work|method(?:s|ology)?|theory|model|"
    r"experiment(?:s|al)?|results?(?:\s+and\s+discussion)?|discussion|conclusion(?:s)?|"
    r"acknowledg(?:e)?ments?|references?|appendix)"
    r"|(?:[0-9]{1,2}(?:\.[0-9]{1,2})*\.?\s+\S.{1,80})"
    r"|(?:[IVXLC]{1,5}\.\s+\S.{1,80})"
    r"|(?:[一二三四五六七八九十]+[、.．]\s*\S.{1,60})"
    r"|(?:第[一二三四五六七八九十0-9]+[章节]\s*\S.{0,60})"
    r")$",
    re.IGNORECASE,
)


def _detect_section_title(lines: list[str], fallback: str = "") -> str:
    for raw in lines[:12]:
        line = raw.strip()
        if 2 <= len(line) <= 90 and HEADING_RE.match(line):
            return line
    return fallback


def _extract_page_text_smart(page: Any) -> str:
    """智能提取 PDF 单页文本：自动识别双栏学术论文并按正确阅读顺序重排。"""
    width = float(page.rect.width or 600.0)
    height = float(page.rect.height or 800.0)
    mid_x = width / 2.0

    raw_blocks = page.get_text("blocks")
    text_blocks: list[tuple[float, float, float, float, str]] = []
    for b in raw_blocks:
        if len(b) < 7 or b[6] != 0:  # 0 = text block
            continue
        txt = (b[4] or "").strip()
        if not txt:
            continue
        text_blocks.append((float(b[0]), float(b[1]), float(b[2]), float(b[3]), txt))

    if not text_blocks:
        return ""

    # 判定是否为双栏布局：统计严格落在左半边或右半边的窄块数量
    left_blocks = []
    right_blocks = []
    wide_blocks = []
    margin = width * 0.03

    for blk in text_blocks:
        x0, y0, x1, y1, _ = blk
        blk_width = x1 - x0
        cx = (x0 + x1) / 2.0
        if blk_width < width * 0.54 and (x1 <= mid_x + margin or (x0 < mid_x * 0.6 and cx < mid_x)):
            left_blocks.append(blk)
        elif blk_width < width * 0.54 and (x0 >= mid_x - margin or (x0 >= mid_x * 0.85 and cx > mid_x)):
            right_blocks.append(blk)
        else:
            wide_blocks.append(blk)

    is_two_column = (
        len(left_blocks) >= 2
        and len(right_blocks) >= 2
        and (len(left_blocks) + len(right_blocks)) >= len(text_blocks) * 0.5
    )

    if not is_two_column:
        ordered = sorted(text_blocks, key=lambda item: (round(item[1], 1), round(item[0], 1)))
        return "\n\n".join(item[4] for item in ordered)

    # 双栏阅读顺序：顶部跨栏标题/摘要 -> 左栏自上而下 -> 右栏自上而下 -> 底部跨栏脚注
    first_col_y = min(b[1] for b in (left_blocks + right_blocks))
    last_col_y = max(b[3] for b in (left_blocks + right_blocks))
    top_wide = [b for b in wide_blocks if b[3] <= first_col_y + 12 or b[1] < height * 0.25]
    bottom_wide = [b for b in wide_blocks if b not in top_wide and b[1] >= last_col_y - 12]
    middle_wide = [b for b in wide_blocks if b not in top_wide and b not in bottom_wide]

    top_wide.sort(key=lambda b: (b[1], b[0]))
    left_blocks.sort(key=lambda b: (b[1], b[0]))
    right_blocks.sort(key=lambda b: (b[1], b[0]))
    middle_wide.sort(key=lambda b: (b[1], b[0]))
    bottom_wide.sort(key=lambda b: (b[1], b[0]))

    ordered = top_wide + left_blocks + middle_wide + right_blocks + bottom_wide
    return "\n\n".join(item[4] for item in ordered)


_LIST_OR_CAPTION_START_RE = re.compile(
    r"^(?:[-*•·▪▸]\s+|\d+[.)]\s+|\([a-z0-9]+\)\s+|\[\d+\]\s+|fig(?:ure)?\.?\s*\d|table\s*\d|eq(?:uation)?\.?\s*\(?)",
    re.IGNORECASE,
)


def _is_english_prose_line(line: str) -> bool:
    s = line.strip()
    if len(s) < 28:
        return False
    ascii_letters = sum(1 for ch in s if "a" <= ch.lower() <= "z")
    return ascii_letters / len(s) >= 0.55


def _unwrap_english_paragraph_lines(text: str) -> str:
    """将英文双栏正文段落内部的窄栏视觉单换行合并为空格，保留真正段落空行、标题、列表与公式换行。"""
    if not text:
        return ""
    blocks = text.split("\n\n")
    out_blocks: list[str] = []
    for blk in blocks:
        lines = [ln.strip() for ln in blk.splitlines() if ln.strip()]
        if len(lines) <= 1:
            if lines:
                out_blocks.append(lines[0])
            continue
        merged: list[str] = [lines[0]]
        for nxt in lines[1:]:
            prev = merged[-1]
            can_join = (
                _is_english_prose_line(prev)
                and not HEADING_RE.match(prev)
                and not HEADING_RE.match(nxt)
                and not prev.endswith(":")
                and not _LIST_OR_CAPTION_START_RE.match(nxt)
                and bool(re.match(r'^[A-Za-z0-9(\["“\'‘]', nxt))
            )
            if can_join:
                merged[-1] = f"{prev} {nxt}"
            else:
                merged.append(nxt)
        out_blocks.append("\n".join(merged))
    return "\n\n".join(out_blocks)


def _dehyphenate_english_text(text: str) -> str:
    """合并英文双栏 PDF 行尾断词连字符（如 hyper-\\nspectral -> hyperspectral），不误伤公式与专有名词。"""
    if not text:
        return ""
    return HYPHEN_BREAK_RE.sub(r"\1\2", text)


def _norm_margin_line(line: str) -> str:
    cleaned = re.sub(r"\d+", "#", line.strip().lower())
    return re.sub(r"\s+", " ", cleaned)


_PAGE_NUM_LINE_RE = re.compile(
    r"^(?:page\s*)?\d+\s*(?:of|/)\s*\d+$|^(?:page|p\.)\s*\d+$|^\d{1,4}$",
    re.IGNORECASE,
)


def _strip_repeated_headers_footers(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """剔除多页英文论文中反复出现的页眉、页脚、页码行及侧边下载版权水印，节省 Token 且更干净。"""
    total_pages = len(pages)
    if total_pages < 3:
        return pages

    # 仅统计每页最前 2 行与最后 2 行的短文本（<= 100 字符），避免误伤正文段落
    doc_freq: Counter[str] = Counter()
    for p in pages:
        lines = [ln.strip() for ln in (p.get("text_content") or "").splitlines() if ln.strip()]
        if len(lines) < 3:
            continue
        candidates = set()
        for ln in lines[:2] + lines[-2:]:
            if len(ln) <= 100 and (_PAGE_NUM_LINE_RE.match(ln) or not HEADING_RE.match(ln)):
                norm = _norm_margin_line(ln)
                if len(norm) >= 2:
                    candidates.add(norm)
        for norm in candidates:
            doc_freq[norm] += 1

    min_repeat = max(3, int(total_pages * 0.4))
    repeated_norms = {norm for norm, cnt in doc_freq.items() if cnt >= min_repeat}

    cleaned_pages: list[dict[str, Any]] = []
    for p in pages:
        raw_text = p.get("text_content") or ""
        blocks = raw_text.split("\n\n")
        total_blocks = len(blocks)
        kept_blocks: list[str] = []
        for idx_b, blk in enumerate(blocks):
            lines = blk.splitlines()
            is_edge = total_blocks >= 3 and (idx_b == 0 or idx_b == total_blocks - 1)
            kept_lines: list[str] = []
            for ln in lines:
                s = ln.strip()
                if not s:
                    continue
                if WATERMARK_LINE_RE.search(s) and len(s) <= 320:
                    continue
                if is_edge and len(s) <= 100 and _norm_margin_line(s) in repeated_norms:
                    continue
                kept_lines.append(ln)
            if kept_lines:
                kept_blocks.append("\n".join(kept_lines))
        cleaned_pages.append({**p, "text_content": "\n\n".join(kept_blocks)})
    return cleaned_pages


def _shrink_fitz_memory(fitz_mod: Any) -> None:
    """主动释放 PyMuPDF 底层 C 语言字体与图像缓存，防止后端常驻内存膨胀。"""
    try:
        fitz_mod.TOOLS.store_shrink(100)
    except Exception:
        pass


_CAPTION_START_RE = re.compile(
    r"^(?:fig(?:ure)?\.?\s*\d+|extended\s+data\s+fig(?:ure)?\.?\s*\d+|"
    r"supplementary\s+(?:fig(?:ure)?|table)\.?\s*\d+|table\s*\d+|box\s*\d+)\b",
    re.IGNORECASE,
)
_REF_OR_LIST_RE = re.compile(r"^(?:\[\d+\]\s+|\d{1,3}\.\s+(?=[A-Z])|[•·▪▸\-–]\s+)")
_BOLD_FONT_RE = re.compile(r"(?:bold|\.b\b|black|heavy|demi|semibold|medi)", re.IGNORECASE)
_ITALIC_FONT_RE = re.compile(r"(?:italic|oblique|\.i\b|slant)", re.IGNORECASE)
_LINK_TOKEN_RE = re.compile(
    r"(https?://[^\s<>()]+|[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})"
)
_SECTION_NUM_RE = re.compile(
    r"^(?:[0-9]{1,2}(?:\.[0-9]{1,2})*\.?\s+[A-Za-z\u4e00-\u9fff]|[IVXLC]{1,5}\.\s+[A-Za-z])"
)
_KNOWN_HEADINGS = {
    "abstract",
    "introduction",
    "background",
    "related work",
    "methods",
    "method",
    "methodology",
    "results",
    "results and discussion",
    "discussion",
    "conclusions",
    "conclusion",
    "outlook",
    "summary",
    "acknowledgements",
    "acknowledgments",
    "references",
    "appendix",
    "data availability",
    "code availability",
    "author contributions",
    "competing interests",
}


def _split_links_in_runs(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """将普通正文 run 中的 URL 与邮箱自动拆分为可点击链接 run，并合并相邻同样式 run。"""
    expanded: list[dict[str, Any]] = []
    for run in runs:
        text = run.get("text") or ""
        if not text:
            continue
        if run.get("sup") or run.get("sub") or run.get("link"):
            expanded.append(run)
            continue
        pos = 0
        for m in _LINK_TOKEN_RE.finditer(text):
            start, end = m.span()
            if start > pos:
                expanded.append({**run, "text": text[pos:start]})
            token = m.group(0)
            # 去掉句末紧贴的标点符号，不把句号逗号吃进链接
            trail = ""
            while token and token[-1] in ".,;:]":
                trail = token[-1] + trail
                token = token[:-1]
            if token:
                href = token if token.lower().startswith(("http://", "https://")) else f"mailto:{token}"
                expanded.append({**run, "text": token, "link": href})
            if trail:
                expanded.append({**run, "text": trail})
            pos = end
        if pos < len(text):
            expanded.append({**run, "text": text[pos:]})

    merged: list[dict[str, Any]] = []
    for r in expanded:
        if not r.get("text"):
            continue
        if merged:
            prev = merged[-1]
            if (
                bool(prev.get("bold")) == bool(r.get("bold"))
                and bool(prev.get("italic")) == bool(r.get("italic"))
                and bool(prev.get("sup")) == bool(r.get("sup"))
                and bool(prev.get("sub")) == bool(r.get("sub"))
                and prev.get("link") == r.get("link")
            ):
                prev["text"] += r["text"]
                continue
        clean_run: dict[str, Any] = {"text": r["text"]}
        if r.get("bold"):
            clean_run["bold"] = True
        if r.get("italic"):
            clean_run["italic"] = True
        if r.get("sup"):
            clean_run["sup"] = True
        if r.get("sub"):
            clean_run["sub"] = True
        if r.get("link"):
            clean_run["link"] = r["link"]
        merged.append(clean_run)
    return merged


# 科研英文中常见带连字符的复合词前半部分（跨行时保留连字符，如 light-matter / intensity-dependent / high-dimensional）
_COMPOUND_HYPHEN_PREFIXES = {
    "light", "high", "low", "single", "multi", "full", "real", "two", "three", "four",
    "all", "self", "non", "sub", "co", "pre", "post", "end", "time", "deep", "data",
    "intensity", "angle", "wavelength", "polarization", "space", "phase", "optical",
    "on", "in", "wide", "large", "small", "cross", "broad", "narrow", "long", "short",
    "near", "far", "open", "closed", "well", "state", "first", "second", "half", "zero",
    "parameter", "learning", "physics", "hardware", "software", "diffraction", "field",
    "wave", "ai", "ml", "dl", "3d", "2d", "4d", "square", "point", "pixel", "chip",
    "noise", "loss", "cost", "task", "model", "event", "frame", "ultra", "meta",
    "encoder", "decoder", "sensor", "image", "spectral", "spatial", "temporal",
}


def _join_line_runs(target_runs: list[dict[str, Any]], next_runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """将下一视觉行的 runs 拼到当前段落末尾，自动处理英文行尾连字符断词与复合词连字符保留。"""
    if not target_runs:
        return [dict(r) for r in next_runs]
    if not next_runs:
        return target_runs

    last_text = target_runs[-1].get("text") or ""
    first_text = next_runs[0].get("text") or ""

    # 英文断词连字符（区分真正复合词如 light-matter 与纯跨行断词如 computa-tional）
    hyphen_m = re.search(r"([A-Za-z0-9]{2,})([-‐‑])$", last_text)
    if (
        hyphen_m
        and not target_runs[-1].get("sup")
        and not next_runs[0].get("sup")
        and re.match(r"^[a-z]{2,}", first_text)
    ):
        prefix_word = hyphen_m.group(1).lower()
        if prefix_word in _COMPOUND_HYPHEN_PREFIXES:
            # 复合词保留标准 ASCII 连字符，紧密连接不加空格
            target_runs[-1]["text"] = last_text[:-1] + "-"
        else:
            target_runs[-1]["text"] = last_text[:-1]
        return target_runs + [dict(r) for r in next_runs]

    # 判断两端是否需要插入空格
    need_space = (
        bool(last_text)
        and bool(first_text)
        and not last_text.endswith((" ", "\t", "(", "[", "“", "‘", "/"))
        and not first_text.startswith((" ", "\t", ",", ".", ";", ":", ")", "]", "?", "!", "”", "’"))
        and not next_runs[0].get("sup")
    )
    if need_space:
        # 避免给中日韩汉字之间额外插空格
        if not ("\u4e00" <= last_text[-1] <= "\u9fff" and "\u4e00" <= first_text[0] <= "\u9fff"):
            target_runs.append({"text": " "})
    return target_runs + [dict(r) for r in next_runs]


_LIGATURE_TABLE = str.maketrans(
    {
        "\ufb00": "ff",
        "\ufb01": "fi",
        "\ufb02": "fl",
        "\ufb03": "ffi",
        "\ufb04": "ffl",
        "\ufb05": "ft",
        "\ufb06": "st",
    }
)


def _extract_visual_lines_from_page(page: Any) -> list[dict[str, Any]]:
    """提取单页所有水平文本行并合并同一视觉基线上的碎片（如被上标拆开的作者/正文行）。"""
    width = float(page.rect.width or 600.0)
    mid_x = width / 2.0
    raw = page.get_text("dict")
    raw_lines: list[dict[str, Any]] = []

    for blk in raw.get("blocks", []):
        if blk.get("type") != 0:
            continue
        for ln in blk.get("lines", []):
            # 跳过竖排侧边下载水印等旋转文本
            direction = ln.get("dir") or (1.0, 0.0)
            if abs(float(direction[0])) < 0.7:
                continue
            spans = []
            for sp in ln.get("spans", []):
                t = sp.get("text") or ""
                if not t or not t.strip():
                    # 保留有意义的单个空格 span 以便行内词间衔接
                    if t and spans:
                        spans.append(sp)
                    continue
                spans.append(sp)
            # 去除首尾空白 span
            while spans and not (spans[0].get("text") or "").strip():
                spans.pop(0)
            while spans and not (spans[-1].get("text") or "").strip():
                spans.pop()
            if not spans:
                continue

            x0 = min(float(s["bbox"][0]) for s in spans)
            y0 = min(float(s["bbox"][1]) for s in spans)
            x1 = max(float(s["bbox"][2]) for s in spans)
            y1 = max(float(s["bbox"][3]) for s in spans)
            if x1 <= x0 or y1 <= y0:
                continue

            raw_lines.append({"x0": x0, "y0": y0, "x1": x1, "y1": y1, "spans": spans})

    if not raw_lines:
        return []

    # 粗略判断是否双栏，防止合并视觉同行时跨栏把左右栏粘到一起
    margin = width * 0.03
    left_cnt = sum(1 for ln in raw_lines if (ln["x1"] - ln["x0"]) < width * 0.52 and ln["x1"] <= mid_x + margin)
    right_cnt = sum(1 for ln in raw_lines if (ln["x1"] - ln["x0"]) < width * 0.52 and ln["x0"] >= mid_x - margin)
    two_col_hint = left_cnt >= 4 and right_cnt >= 4

    def _side_key(ln: dict[str, Any]) -> int:
        if not two_col_hint:
            return 0
        if (ln["x1"] - ln["x0"]) >= width * 0.54:
            return 0
        if ln["x1"] <= mid_x + margin:
            return 1
        if ln["x0"] >= mid_x - margin:
            return 2
        return 0

    raw_lines.sort(key=lambda ln: (_side_key(ln), round((ln["y0"] + ln["y1"]) / 2.0, 1), ln["x0"]))

    # 合并同栏、纵向重叠且水平相邻的碎片行（含比正文略偏上的上标数字碎片，支持左右任意先后次序）
    merged_lines: list[dict[str, Any]] = []
    for ln in raw_lines:
        matched_prev = None
        # 回看同栏最近最多 3 条候选行，避免上标因纵坐标偏高几像素而插在正文行之前
        for cand in reversed(merged_lines[-3:]):
            if _side_key(cand) != _side_key(ln):
                continue
            overlap_y = min(cand["y1"], ln["y1"]) - max(cand["y0"], ln["y0"])
            h_a = max(1.0, cand["y1"] - cand["y0"])
            h_b = max(1.0, ln["y1"] - ln["y0"])
            min_h = min(h_a, h_b)
            max_h = max(h_a, h_b)
            gap_x = max(ln["x0"] - cand["x1"], cand["x0"] - ln["x1"])
            # 正常同行碎片或紧贴行上沿的小字号上标碎片
            vertical_ok = overlap_y >= min_h * 0.35 or (
                min_h <= max_h * 0.82 and overlap_y >= -2.5 and abs(((cand["y0"] + cand["y1"]) - (ln["y0"] + ln["y1"])) / 2.0) <= max_h * 0.72
            )
            if vertical_ok and gap_x <= max(18.0, max_h * 1.9):
                matched_prev = cand
                break
        if matched_prev is not None:
            matched_prev["spans"].extend(ln["spans"])
            matched_prev["x0"] = min(matched_prev["x0"], ln["x0"])
            matched_prev["y0"] = min(matched_prev["y0"], ln["y0"])
            matched_prev["x1"] = max(matched_prev["x1"], ln["x1"])
            matched_prev["y1"] = max(matched_prev["y1"], ln["y1"])
        else:
            merged_lines.append(ln)

    # 格式化每行内部 spans -> runs（识别加粗、斜体、上标、下标与词间空格）
    out_lines: list[dict[str, Any]] = []
    for ln in merged_lines:
        spans = sorted(ln["spans"], key=lambda s: float(s["bbox"][0]))
        # 计算本行主体字号与基线中心（按非空白字符数加权）
        size_weights: Counter[float] = Counter()
        for sp in spans:
            t = (sp.get("text") or "").strip()
            if t:
                size_weights[round(float(sp["size"]), 1)] += len(t)
        if not size_weights:
            continue
        base_size = size_weights.most_common(1)[0][0]

        base_spans = [
            sp for sp in spans
            if (sp.get("text") or "").strip() and abs(float(sp["size"]) - base_size) <= 1.2
        ]
        if base_spans:
            base_cy = statistics.median((float(s["bbox"][1]) + float(s["bbox"][3])) / 2.0 for s in base_spans)
            base_h = max(4.0, statistics.median(float(s["bbox"][3]) - float(s["bbox"][1]) for s in base_spans))
        else:
            base_cy = (ln["y0"] + ln["y1"]) / 2.0
            base_h = max(4.0, ln["y1"] - ln["y0"])

        runs: list[dict[str, Any]] = []
        prev_x1: float | None = None
        bold_chars = 0
        total_chars = 0
        plain_parts: list[str] = []

        for sp in spans:
            txt = (sp.get("text") or "").translate(_LIGATURE_TABLE)
            if not txt:
                continue
            sx0, sy0, sx1, sy1 = [float(v) for v in sp["bbox"]]
            sp_size = float(sp["size"])
            sp_flags = int(sp.get("flags") or 0)
            sp_font = str(sp.get("font") or "")
            sp_cy = (sy0 + sy1) / 2.0

            is_bold = bool(sp_flags & 16) or bool(_BOLD_FONT_RE.search(sp_font))
            is_italic = bool(sp_flags & 2) or bool(_ITALIC_FONT_RE.search(sp_font))
            is_small = sp_size <= base_size * 0.82
            # 识别上标：PyMuPDF 上标标记，或显著缩小且中心明显偏上
            is_sup = is_small and (bool(sp_flags & 1) or sp_cy < base_cy - base_h * 0.13)
            is_sub = (not is_sup) and is_small and (sp_cy > base_cy + base_h * 0.16)

            # 若两个相邻 span 之间有明显水平间隙但都没有空格，补一个空格
            if prev_x1 is not None and (sx0 - prev_x1) > max(1.4, base_size * 0.16):
                if runs and not (runs[-1]["text"].endswith(" ")) and not txt.startswith(" "):
                    if not is_sup and not is_sub and not txt.startswith((",", ".", ";", ":", ")", "]")):
                        runs.append({"text": " "})
                        plain_parts.append(" ")

            run: dict[str, Any] = {"text": txt}
            if is_bold:
                run["bold"] = True
            if is_italic:
                run["italic"] = True
            if is_sup:
                run["sup"] = True
            if is_sub:
                run["sub"] = True
            runs.append(run)
            plain_parts.append(txt)

            stripped = txt.strip()
            if stripped and not is_sup and not is_sub:
                total_chars += len(stripped)
                if is_bold:
                    bold_chars += len(stripped)
            prev_x1 = max(prev_x1, sx1) if prev_x1 is not None else sx1

        plain = re.sub(r"\s+", " ", "".join(plain_parts)).strip()
        if not plain:
            continue

        out_lines.append(
            {
                "x0": ln["x0"],
                "y0": ln["y0"],
                "x1": ln["x1"],
                "y1": ln["y1"],
                "size": base_size,
                "is_bold": total_chars > 0 and (bold_chars / total_chars) >= 0.72,
                "plain": plain,
                "runs": runs,
            }
        )
    return out_lines


def _order_page_lines_into_columns(
    lines: list[dict[str, Any]],
    page_width: float,
    page_height: float,
    body_size: float = 10.0,
    page_num: int = 1,
) -> list[tuple[str, list[dict[str, Any]]]]:
    """按阅读顺序将页面视觉行划分为有序栏目组（单栏返回 1 组；双栏返回顶跨栏/左栏/中跨栏/右栏/底跨栏）。"""
    if not lines:
        return []
    mid_x = page_width / 2.0
    margin = page_width * 0.03

    left_lines: list[dict[str, Any]] = []
    right_lines: list[dict[str, Any]] = []
    wide_lines: list[dict[str, Any]] = []

    for ln in lines:
        w = ln["x1"] - ln["x0"]
        cx = (ln["x0"] + ln["x1"]) / 2.0
        # 首页顶部大字号标题（包括多行主标题较短的末行）始终归入跨栏顶区，不误划进左栏
        if page_num == 1 and ln["size"] >= body_size * 1.35 and ln["y0"] < page_height * 0.42:
            wide_lines.append(ln)
        elif w < page_width * 0.54 and (ln["x1"] <= mid_x + margin or (ln["x0"] < mid_x * 0.6 and cx < mid_x)):
            left_lines.append(ln)
        elif w < page_width * 0.54 and (ln["x0"] >= mid_x - margin or (ln["x0"] >= mid_x * 0.85 and cx > mid_x)):
            right_lines.append(ln)
        else:
            wide_lines.append(ln)

    is_two_col = (
        len(left_lines) >= 4
        and len(right_lines) >= 4
        and (len(left_lines) + len(right_lines)) >= len(lines) * 0.48
    )

    if not is_two_col:
        ordered = sorted(lines, key=lambda ln: (round(ln["y0"], 1), ln["x0"]))
        return [("single", ordered)]

    first_col_y = min(ln["y0"] for ln in (left_lines + right_lines))
    last_col_y = max(ln["y1"] for ln in (left_lines + right_lines))
    top_wide = [ln for ln in wide_lines if ln["y1"] <= first_col_y + 12 or ln["y0"] < page_height * 0.25]
    bottom_wide = [ln for ln in wide_lines if ln not in top_wide and ln["y0"] >= last_col_y - 12]
    middle_wide = [ln for ln in wide_lines if ln not in top_wide and ln not in bottom_wide]

    groups: list[tuple[str, list[dict[str, Any]]]] = []
    for name, grp in (
        ("top", top_wide),
        ("left", left_lines),
        ("middle", middle_wide),
        ("right", right_lines),
        ("bottom", bottom_wide),
    ):
        if grp:
            grp.sort(key=lambda ln: (round(ln["y0"], 1), ln["x0"]))
            groups.append((name, grp))
    return groups


def _classify_heading_level(ln: dict[str, Any], body_size: float, page_num: int) -> int:
    """判断单行是否为标题（返回 1/2/3；0 表示普通正文）。"""
    text = ln["plain"]
    if len(text) < 2 or len(text) > 150:
        return 0
    if _CAPTION_START_RE.match(text):
        return 0
    # 末尾带句号且较长的句子不是标题
    if text.endswith((".", ",", ";")) and len(text) > 45:
        return 0

    size = ln["size"]
    ratio = size / max(6.0, body_size)
    lower = text.lower().strip(" :.")

    if page_num == 1 and ratio >= 1.42 and len(text) <= 140:
        return 1
    if ratio >= 1.24 and len(text) <= 120:
        return 2
    if lower in _KNOWN_HEADINGS and (ln["is_bold"] or ratio >= 1.04 or len(text) <= 32):
        return 2
    if _SECTION_NUM_RE.match(text) and len(text) <= 95 and not text.endswith("."):
        if ln["is_bold"] or ratio >= 1.04:
            # 1. Introduction -> h2; 3.2.1 Polarization -> h3
            depth = text.split()[0].rstrip(".").count(".")
            return 2 if depth == 0 else 3
    if ln["is_bold"] and ratio >= 1.06 and len(text) <= 85 and not text.endswith((".", ",", ";")):
        return 3
    # 期刊同字号加粗三级小标题（如 "Disordered metasurface array"、"Operation scheme"）
    if (
        ln["is_bold"]
        and ratio >= 0.94
        and 3 <= len(text) <= 72
        and len(text.split()) <= 10
        and not text.endswith((".", ",", ";", ":"))
        and not re.match(r"^(?:received|accepted|published|correspondence|check for updates)\b", lower)
    ):
        return 3
    return 0


def _build_blocks_from_column_lines(
    lines: list[dict[str, Any]],
    body_size: float,
    page_num: int,
    col_name: str,
) -> list[dict[str, Any]]:
    """将同一栏目内按顺序排列的视觉行智能聚合为标题、自然段、图注与列表块。"""
    if not lines:
        return []

    # 计算该栏基准左右边界与自适应行距（同时兼容紧凑双栏与双倍行距单栏论文）
    body_lines = [ln for ln in lines if abs(ln["size"] - body_size) <= 1.5 and len(ln["plain"]) >= 25]
    ref_lines = body_lines if len(body_lines) >= 3 else lines
    x0_sorted = sorted(ln["x0"] for ln in ref_lines)
    x1_sorted = sorted(ln["x1"] for ln in ref_lines)
    col_left = x0_sorted[max(0, int(len(x0_sorted) * 0.15))]
    col_right = x1_sorted[min(len(x1_sorted) - 1, int(len(x1_sorted) * 0.85))]
    col_width = max(80.0, col_right - col_left)

    steps: list[float] = []
    for a, b in zip(lines, lines[1:]):
        dy = b["y0"] - a["y0"]
        if body_size * 0.8 <= dy <= body_size * 3.1:
            steps.append(dy)
    median_step = statistics.median(steps) if steps else body_size * 1.35

    blocks: list[dict[str, Any]] = []
    cur_block: dict[str, Any] | None = None
    prev_ln: dict[str, Any] | None = None

    def _flush():
        nonlocal cur_block
        if cur_block is not None:
            runs = _split_links_in_runs(cur_block["runs"])
            if runs:
                blocks.append(
                    {
                        "type": cur_block["type"],
                        **({"level": cur_block["level"]} if cur_block["type"] == "heading" else {}),
                        "runs": runs,
                    }
                )
            cur_block = None

    for ln in lines:
        h_level = _classify_heading_level(ln, body_size, page_num)
        is_caption = bool(_CAPTION_START_RE.match(ln["plain"]))
        is_list = bool(_REF_OR_LIST_RE.match(ln["plain"])) and not is_caption and h_level == 0

        if h_level > 0:
            # 连续多行同级大标题（如首页 2~3 行论文主标题）自动合并
            if (
                cur_block is not None
                and cur_block["type"] == "heading"
                and cur_block["level"] == h_level
                and prev_ln is not None
                and abs(ln["size"] - prev_ln["size"]) <= 1.5
                and (ln["y0"] - prev_ln["y0"]) <= max(ln["size"] * 1.65, median_step * 1.45)
            ):
                cur_block["runs"] = _join_line_runs(cur_block["runs"], ln["runs"])
                prev_ln = ln
                continue
            _flush()
            cur_block = {"type": "heading", "level": h_level, "runs": [dict(r) for r in ln["runs"]]}
            prev_ln = ln
            continue

        if is_caption:
            _flush()
            cur_block = {"type": "caption", "runs": [dict(r) for r in ln["runs"]]}
            prev_ln = ln
            continue

        if is_list:
            _flush()
            cur_block = {"type": "list_item", "runs": [dict(r) for r in ln["runs"]]}
            prev_ln = ln
            continue

        # 判断是否续接上一个 paragraph / caption / list_item
        can_append = False
        if cur_block is not None and cur_block["type"] in ("paragraph", "caption", "list_item") and prev_ln is not None:
            dy = ln["y0"] - prev_ln["y0"]
            size_close = abs(ln["size"] - prev_ln["size"]) <= 1.4
            step_ok = 0 <= dy <= max(median_step * 1.38, prev_ln["size"] * 1.85)
            has_first_line_indent = (
                (ln["x0"] - col_left) >= body_size * 0.9
                and (prev_ln["x0"] - col_left) < body_size * 0.65
            )
            prev_plain = prev_ln["plain"]
            prev_short_end = (
                prev_ln["x1"] < (col_right - col_width * 0.16)
                and bool(re.search(r"[.!?。！？\])]$|\d$", prev_plain))
            )
            # 首页顶部作者/单位/邮箱元信息尽量不要和摘要/正文硬粘，且行距更大时不合
            is_author_meta_break = (
                page_num == 1
                and col_name in ("top", "single")
                and dy > median_step * 1.25
                and ("@" in prev_plain or "@" in ln["plain"] or "doi" in prev_plain.lower())
            )
            if size_close and step_ok and not has_first_line_indent and not prev_short_end and not is_author_meta_break:
                can_append = True

        if can_append and cur_block is not None:
            cur_block["runs"] = _join_line_runs(cur_block["runs"], ln["runs"])
        else:
            _flush()
            cur_block = {"type": "paragraph", "runs": [dict(r) for r in ln["runs"]]}
        prev_ln = ln

    _flush()
    return blocks


def extract_pdf_markdown_pages(file_path: Path) -> list[dict[str, Any]]:
    """
    基于 PyMuPDF 字号/粗细/基线/栏位几何信息提取结构化 Markdown 阅读页面：
    - 准确合并单栏宽行距与双栏紧凑论文的自然段，彻底消除每行空一行；
    - 还原标题层级（h1/h2/h3）、右上角上标引用（sup）、下标、加粗斜体、图注与可点链接；
    - 自动剔除重复页眉/页脚/侧边下载版权水印。
    """
    import pymupdf as fitz

    raw_pages_lines: list[tuple[int, float, float, list[dict[str, Any]]]] = []
    size_hist: Counter[float] = Counter()

    try:
        with fitz.open(str(file_path)) as doc:
            for idx in range(len(doc)):
                page = doc[idx]
                w = float(page.rect.width or 600.0)
                h = float(page.rect.height or 800.0)
                vlines = _extract_visual_lines_from_page(page)
                for ln in vlines:
                    sz = round(float(ln["size"]), 1)
                    if 6.0 <= sz <= 15.0:
                        size_hist[sz] += len(ln["plain"])
                raw_pages_lines.append((idx + 1, w, h, vlines))
    finally:
        _shrink_fitz_memory(fitz)

    body_size = size_hist.most_common(1)[0][0] if size_hist else 10.0

    # 跨页识别重复页眉/页脚
    total_pages = len(raw_pages_lines)
    repeated_norms: set[str] = set()
    if total_pages >= 3:
        doc_freq: Counter[str] = Counter()
        for _pnum, _w, h, vlines in raw_pages_lines:
            if len(vlines) < 3:
                continue
            by_y = sorted(vlines, key=lambda ln: ln["y0"])
            edge_cands = set()
            for ln in by_y[:2] + by_y[-2:]:
                txt = ln["plain"]
                if len(txt) <= 100 and (
                    ln["y0"] < h * 0.12 or ln["y1"] > h * 0.88
                ):
                    if _PAGE_NUM_LINE_RE.match(txt) or not HEADING_RE.match(txt):
                        norm = _norm_margin_line(txt)
                        if len(norm) >= 2:
                            edge_cands.add(norm)
            for norm in edge_cands:
                doc_freq[norm] += 1
        min_repeat = max(3, int(total_pages * 0.4))
        repeated_norms = {norm for norm, cnt in doc_freq.items() if cnt >= min_repeat}

    result_pages: list[dict[str, Any]] = []
    for pnum, w, h, vlines in raw_pages_lines:
        # 过滤水印与边缘重复页眉/页脚
        filtered: list[dict[str, Any]] = []
        for ln in vlines:
            txt = ln["plain"]
            if WATERMARK_LINE_RE.search(txt) and len(txt) <= 320:
                continue
            is_margin_pos = ln["y0"] < h * 0.12 or ln["y1"] > h * 0.88
            if is_margin_pos and len(txt) <= 100:
                if _norm_margin_line(txt) in repeated_norms or _PAGE_NUM_LINE_RE.match(txt):
                    continue
            filtered.append(ln)

        col_groups = _order_page_lines_into_columns(filtered, w, h, body_size=body_size, page_num=pnum)
        page_blocks: list[dict[str, Any]] = []
        for col_name, grp in col_groups:
            page_blocks.extend(_build_blocks_from_column_lines(grp, body_size, pnum, col_name))

        result_pages.append({"pageNum": pnum, "blocks": page_blocks})

    return result_pages


def plain_pages_to_markdown_blocks(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """非 PDF 文档或原 PDF 暂缺时的降级结构化转换，统一 Markdown 视图数据协议。"""
    out: list[dict[str, Any]] = []
    for p in pages:
        pnum = int(p.get("pageNum") or p.get("page_num") or 1)
        raw = str(p.get("text") or p.get("text_content") or "")
        blocks: list[dict[str, Any]] = []
        for chunk in raw.split("\n\n"):
            cleaned = re.sub(r"\s+", " ", chunk).strip()
            if not cleaned:
                continue
            if len(cleaned) <= 90 and HEADING_RE.match(cleaned):
                blocks.append({"type": "heading", "level": 2, "runs": [{"text": cleaned}]})
            elif _CAPTION_START_RE.match(cleaned):
                blocks.append({"type": "caption", "runs": _split_links_in_runs([{"text": cleaned}])})
            else:
                blocks.append({"type": "paragraph", "runs": _split_links_in_runs([{"text": cleaned}])})
        out.append({"pageNum": pnum, "blocks": blocks})
    return out


def parse_pdf(file_path: Path) -> list[dict[str, Any]]:
    import pymupdf as fitz

    pages: list[dict[str, Any]] = []
    current_section = ""
    try:
        with fitz.open(str(file_path)) as doc:
            for idx in range(len(doc)):
                page = doc[idx]
                text = _dehyphenate_english_text(_extract_page_text_smart(page))
                lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
                current_section = _detect_section_title(lines, current_section)
                pages.append(
                    {
                        "page_num": idx + 1,
                        "section_title": current_section,
                        "text_content": text,
                    }
                )
    finally:
        _shrink_fitz_memory(fitz)
    cleaned = _strip_repeated_headers_footers(pages)
    return [{**p, "text_content": _unwrap_english_paragraph_lines(p.get("text_content") or "")} for p in cleaned]


def parse_docx(file_path: Path) -> list[dict[str, Any]]:
    from docx import Document as DocxDocument

    doc = DocxDocument(str(file_path))
    parts: list[str] = []
    for para in doc.paragraphs:
        txt = para.text.strip()
        if txt:
            parts.append(txt)
    for table in doc.tables:
        rows = []
        for row in table.rows:
            cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
            rows.append(" | ".join(cells))
        if rows:
            parts.append("\n".join(rows))

    full_text = "\n\n".join(parts)
    return _chunk_text_as_pages(full_text)


def parse_csv(file_path: Path) -> list[dict[str, Any]]:
    raw = _read_text_auto_encoding(file_path)
    reader = csv.reader(io.StringIO(raw))
    lines = []
    for i, row in enumerate(reader):
        if i >= 2000:
            lines.append("... (已截断超出 2000 行的表格预览)")
            break
        lines.append(" | ".join(row))
    return _chunk_text_as_pages("\n".join(lines))


def parse_plain_text(file_path: Path) -> list[dict[str, Any]]:
    raw = _read_text_auto_encoding(file_path)
    return _chunk_text_as_pages(raw)


def _read_text_auto_encoding(file_path: Path) -> str:
    data = file_path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _chunk_text_as_pages(text: str, chars_per_page: int = 4000) -> list[dict[str, Any]]:
    if not text.strip():
        return [{"page_num": 1, "section_title": "", "text_content": ""}]
    pages: list[dict[str, Any]] = []
    paragraphs = text.split("\n\n")
    buf: list[str] = []
    buf_len = 0
    page_num = 1
    current_section = ""

    for para in paragraphs:
        if buf and buf_len + len(para) > chars_per_page:
            page_text = "\n\n".join(buf)
            current_section = _detect_section_title(page_text.splitlines(), current_section)
            pages.append(
                {
                    "page_num": page_num,
                    "section_title": current_section,
                    "text_content": page_text,
                }
            )
            page_num += 1
            buf = [para]
            buf_len = len(para)
        else:
            buf.append(para)
            buf_len += len(para) + 2

    if buf:
        page_text = "\n\n".join(buf)
        current_section = _detect_section_title(page_text.splitlines(), current_section)
        pages.append(
            {
                "page_num": page_num,
                "section_title": current_section,
                "text_content": page_text,
            }
        )
    return pages


def parse_document_file(file_path: Path, ext: str) -> list[dict[str, Any]]:
    ext = ext.lower().lstrip(".")
    if ext == "pdf":
        return parse_pdf(file_path)
    if ext == "docx":
        return parse_docx(file_path)
    if ext == "csv":
        return parse_csv(file_path)
    return parse_plain_text(file_path)


def save_parsed_json(sha256: str, pages: list[dict[str, Any]]) -> Path:
    paths = get_data_paths()
    out = paths.parsed_dir / f"{sha256}.json"
    if not out.exists():
        tmp = out.with_suffix(".tmp")
        tmp.write_text(json.dumps(pages, ensure_ascii=False), encoding="utf-8")
        tmp.replace(out)
    return out


def render_pdf_page_png(
    pdf_path: Path,
    sha256: str,
    page_num: int,
    dpi: int = 144,
    cache_limit_mb: int = 1024,
) -> Path:
    """按需渲染 PDF 指定页为 PNG，写入 cache/pdf_pages 并执行 LRU 缓存上限淘汰。"""
    paths = get_data_paths()
    cache_subdir = paths.cache_dir / "pdf_pages"
    cache_subdir.mkdir(parents=True, exist_ok=True)

    dpi = max(72, min(dpi, 240))
    target = cache_subdir / f"{sha256}_p{page_num}_d{dpi}.png"
    if target.exists():
        try:
            os.utime(target, None)
        except Exception:
            pass
        return target

    import pymupdf as fitz

    try:
        with fitz.open(str(pdf_path)) as doc:
            if page_num < 1 or page_num > len(doc):
                raise ValueError(f"页码超出范围（共 {len(doc)} 页）")
            page = doc[page_num - 1]
            zoom = dpi / 72.0
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            tmp = target.with_suffix(".tmp.png")
            pix.save(str(tmp))
            tmp.replace(target)
    finally:
        _shrink_fitz_memory(fitz)

    evict_lru_cache(paths.cache_dir, max_bytes=max(32, cache_limit_mb) * 1024 * 1024)
    return target


def extract_pdf_page_images(
    pdf_path: Path,
    sha256: str,
    page_num: int,
    cache_limit_mb: int = 128,
) -> list[dict[str, Any]]:
    """按需提取指定 PDF 页面中的嵌入图片至临时缓存。"""
    paths = get_data_paths()
    cache_subdir = paths.cache_dir / "pdf_images"
    cache_subdir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    import pymupdf as fitz

    try:
        with fitz.open(str(pdf_path)) as doc:
            if page_num < 1 or page_num > len(doc):
                raise ValueError(f"页码超出范围（共 {len(doc)} 页）")
            page = doc[page_num - 1]
            images = page.get_images(full=True)
            for idx, info in enumerate(images[:20]):
                xref = info[0]
                base_img = doc.extract_image(xref)
                if not base_img or not base_img.get("image"):
                    continue
                ext = base_img.get("ext", "png")
                fname = f"{sha256}_p{page_num}_img{idx}.{ext}"
                out = cache_subdir / fname
                if not out.exists():
                    out.write_bytes(base_img["image"])
                else:
                    try:
                        os.utime(out, None)
                    except Exception:
                        pass
                results.append(
                    {
                        "index": idx,
                        "filename": fname,
                        "width": base_img.get("width", 0),
                        "height": base_img.get("height", 0),
                        "size_bytes": len(base_img["image"]),
                    }
                )
    finally:
        _shrink_fitz_memory(fitz)

    evict_lru_cache(paths.cache_dir, max_bytes=max(32, cache_limit_mb) * 1024 * 1024)
    return results


def cleanup_stale_cache(
    cache_dir: Path,
    max_age_days: int = 7,
    max_bytes: int = 128 * 1024 * 1024,
) -> int:
    """自动清理超过指定天数的临时 PDF 渲染图/插图缓存，并执行总容量 LRU 淘汰。"""
    freed = 0
    cutoff = time.time() - max(1, max_age_days) * 86400
    for sub_name in ("pdf_pages", "pdf_images"):
        sub = cache_dir / sub_name
        if not sub.exists():
            continue
        for item in sub.rglob("*"):
            if not item.is_file():
                continue
            try:
                st = item.stat()
                if st.st_mtime < cutoff:
                    item.unlink()
                    freed += st.st_size
            except OSError:
                continue
    freed += evict_lru_cache(cache_dir, max_bytes=max(32 * 1024 * 1024, max_bytes))
    return freed


def evict_lru_cache(cache_dir: Path, max_bytes: int) -> int:
    """按最近访问/修改时间淘汰 cache_dir 中超出上限的临时缓存文件，返回清理字节数。"""
    if not cache_dir.exists():
        return 0
    files: list[tuple[float, int, Path]] = []
    total = 0
    for item in cache_dir.rglob("*"):
        if item.is_file():
            try:
                st = item.stat()
                files.append((st.st_mtime, st.st_size, item))
                total += st.st_size
            except OSError:
                continue

    if total <= max_bytes:
        return 0

    files.sort(key=lambda entry: entry[0])  # 最旧的优先淘汰
    freed = 0
    for _, size, path in files:
        if total - freed <= max_bytes:
            break
        try:
            path.unlink()
            freed += size
        except OSError:
            continue
    return freed
