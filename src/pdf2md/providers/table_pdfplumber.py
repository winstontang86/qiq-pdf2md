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
    if not AVAILABLE:
        return []
    try:
        with pdfplumber.open(pdf_path) as pdf:
            if page_index < 0 or page_index >= len(pdf.pages):
                return []
            page = pdf.pages[page_index]
            found = page.find_tables() or []
            out: list[dict[str, Any]] = []
            for t in found:
                try:
                    cells = t.extract() or []
                except Exception:
                    continue
                if not cells:
                    continue
                # 规范化为统一列数
                n_cols = max((len(r) for r in cells), default=0)
                norm: list[list[str]] = []
                for r in cells:
                    row = [(c if c is not None else "") for c in r]
                    if len(row) < n_cols:
                        row.extend([""] * (n_cols - len(row)))
                    norm.append([str(c) for c in row])
                bbox = tuple(float(x) for x in t.bbox)  # (x0, y0, x1, y1)
                out.append(
                    {
                        "bbox": bbox,
                        "cells": norm,
                        "n_rows": len(norm),
                        "n_cols": n_cols,
                    }
                )
            return out
    except Exception:
        return []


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
