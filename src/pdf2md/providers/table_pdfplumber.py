"""pdf2md.providers.table_pdfplumber — pdfplumber 表格封装（可选, standard tier）。

对外导出：
    AVAILABLE: bool
    extract_tables(pdf_path, page_index) -> list[dict{bbox, cells, n_rows, n_cols}]

cells 是二维列表（row → col）的字符串。pdfplumber 的坐标系与 PyMuPDF 完全一致（PDF 点）。
"""
from __future__ import annotations

from typing import Any

try:
    import pdfplumber  # type: ignore
    AVAILABLE = True
except ImportError:
    pdfplumber = None  # type: ignore
    AVAILABLE = False


def extract_tables(pdf_path: str, page_index: int) -> list[dict[str, Any]]:
    """双策略串联：先 lines（带边框线的表格），再 text（纯文字锚点的三线表）。

    返回 [{bbox, cells, n_rows, n_cols, strategy}]。`strategy` 字段是 "lines" 或 "text"，
    供上层判断可靠性与展示方式。
    """
    if not AVAILABLE:
        return []
    try:
        with pdfplumber.open(pdf_path) as pdf:
            if page_index < 0 or page_index >= len(pdf.pages):
                return []
            page = pdf.pages[page_index]
            out: list[dict[str, Any]] = []

            # 档 1：lines 策略
            try:
                found = page.find_tables() or []
            except Exception:
                found = []
            _append_found(out, found, "lines")

            # 档 2：若 lines 未检出，尝试 text 策略（对 LaTeX 三线表更友好）
            if not out:
                try:
                    found = page.find_tables(
                        table_settings={
                            "vertical_strategy": "text",
                            "horizontal_strategy": "text",
                            "intersection_x_tolerance": 5,
                            "intersection_y_tolerance": 5,
                        }
                    ) or []
                except Exception:
                    found = []
                _append_found(out, found, "text")

            return out
    except Exception:
        return []


def _append_found(out: list[dict[str, Any]], found, strategy: str) -> None:
    for t in found:
        try:
            cells = t.extract() or []
        except Exception:
            continue
        if not cells:
            continue
        n_cols = max((len(r) for r in cells), default=0)
        if n_cols < 2:
            continue
        norm: list[list[str]] = []
        for r in cells:
            row = [(c if c is not None else "") for c in r]
            if len(row) < n_cols:
                row.extend([""] * (n_cols - len(row)))
            norm.append([str(c) for c in row])
        try:
            bbox = tuple(float(x) for x in t.bbox)
        except Exception:
            continue
        out.append(
            {
                "bbox": bbox,
                "cells": norm,
                "n_rows": len(norm),
                "n_cols": n_cols,
                "strategy": strategy,
            }
        )


# ---------------------------------------------------------------------------
# 表格质量评估 + Markdown 渲染
# ---------------------------------------------------------------------------


def is_reliable(table: dict[str, Any]) -> bool:
    """评估是否值得转为 Markdown 表格。

    规则（全部满足视为可靠）：
      - 至少 2 行 × 2 列；
      - 空单元格比例 < 40%；
      - 没有任何单元格含换行符（复杂表格信号）。
    """
    cells = table.get("cells") or []
    if len(cells) < 2 or (cells and len(cells[0]) < 2):
        return False
    total = sum(len(r) for r in cells)
    if total == 0:
        return False
    empty = sum(1 for row in cells for c in row if not (c or "").strip())
    if empty / total >= 0.4:
        return False
    if any("\n" in c for row in cells for c in row):
        return False
    return True


def to_markdown(table: dict[str, Any]) -> str:
    """将 cells 二维列表渲染为 GitHub Markdown 表格。"""
    cells = table.get("cells") or []
    if not cells:
        return ""
    header = cells[0]
    rows = cells[1:] if len(cells) > 1 else []
    header_line = "| " + " | ".join(_escape(c) for c in header) + " |"
    sep_line = "| " + " | ".join("---" for _ in header) + " |"
    body = "\n".join(
        "| " + " | ".join(_escape(c) for c in row) + " |" for row in rows
    )
    parts = [header_line, sep_line]
    if body:
        parts.append(body)
    return "\n".join(parts)


def _escape(cell: str) -> str:
    return (cell or "").replace("|", "\\|").replace("\n", " ").strip()


# ---------------------------------------------------------------------------
# 启发式表格候选检测（C 方案第 3 档）：
# 当 pdfplumber 两策略都扑空时，扫描本页 text blocks，寻找"数字密集的短文本簇"。
# 成功则返回一个 bbox，表示该区域可能是未识别的表格 → 调用方截图兜底。
# ---------------------------------------------------------------------------


def heuristic_table_region(text_blocks: list[dict]) -> dict | None:
    """在 text blocks 里扫描可能的表格区域。

    规则：
      - 选取长度 <= 30 字符的"短文本块"；
      - 其中数字比例 >= 40% 的为"table-cell-like";
      - 若某页有 >= 15 个 table-cell-like 块 且它们的 y 范围跨越 >= 100pt
        → 合并其外接 bbox 视为候选表格区域。
    返回 {bbox, count} 或 None。
    """
    cell_like: list[dict] = []
    for tb in text_blocks:
        t = (tb.get("text") or "").strip()
        if not t or len(t) > 30 or "\n" in t:
            continue
        digits = sum(1 for c in t if c.isdigit())
        if digits == 0:
            continue
        if digits / max(1, len(t)) >= 0.4:
            cell_like.append(tb)

    if len(cell_like) < 15:
        return None

    x0 = min(tb["bbox"][0] for tb in cell_like)
    y0 = min(tb["bbox"][1] for tb in cell_like)
    x1 = max(tb["bbox"][2] for tb in cell_like)
    y1 = max(tb["bbox"][3] for tb in cell_like)
    if y1 - y0 < 100.0:
        return None

    return {"bbox": (x0, y0, x1, y1), "count": len(cell_like)}
