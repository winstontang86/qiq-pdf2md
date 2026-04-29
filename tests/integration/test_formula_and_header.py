"""S3: 端到端验证 formula_text 和 header/pagenum 过滤。"""
from __future__ import annotations

from pathlib import Path

from pdf2md import pdf_to_markdown


def test_formula_end_to_end_produces_formula_text(formula_pdf, tmp_path):
    result = pdf_to_markdown(
        str(formula_pdf),
        {"output_dir": str(tmp_path), "log_level": "warn"},
    )
    assert result.status == "ok"
    md = Path(result.output_md_path).read_text(encoding="utf-8")
    # formula_text 渲染为 $$...$$ 块（见 compose._render_block）
    assert "$$" in md, f"md missing formula block: {md}"


def test_header_and_pagenum_filtered(header_pagenum_pdf, tmp_path):
    result = pdf_to_markdown(
        str(header_pagenum_pdf),
        {"output_dir": str(tmp_path), "log_level": "warn"},
    )
    assert result.status == "ok"
    md = Path(result.output_md_path).read_text(encoding="utf-8")
    # 页眉应被过滤（repeat_counter >= 3 页）
    assert "Confidential" not in md, f"header should be removed: {md}"
    # 页码单独出现的 "1"/"2"/"3"/"4" 不应保留为独立行
    for line in md.splitlines():
        stripped = line.strip()
        if stripped in {"1", "2", "3", "4"}:
            raise AssertionError(f"page number leaked as line: {line}")
    # 正文应保留
    assert "Chapter 1" in md
    assert "Chapter 4" in md
