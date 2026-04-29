"""tests/conftest.py — 合成 PDF fixture 生成。

不使用真实 PDF，依赖 reportlab（dev extra）生成小样本；若 reportlab 缺失，测试会 skip。
"""
from __future__ import annotations

from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
FIXTURES.mkdir(exist_ok=True)


def _make_native_single_column_pdf(path: Path) -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=A4)
    width, height = A4
    for page_no in (1, 2, 3):
        c.setFont("Helvetica-Bold", 20)
        c.drawString(72, height - 72, f"Abstract {page_no}")
        c.setFont("Helvetica", 12)
        y = height - 110
        for line in [
            f"This is page {page_no} of the synthetic PDF used for pdf2md tests.",
            "It contains only native text, laid out in a single column,",
            "so the basic tier should produce a clean Markdown output.",
            "",
            "Section 1. Introduction",
            "We describe the motivation and scope in three short paragraphs.",
            "",
            "Section 2. Method",
            "Method details go here. They are placeholders for testing only.",
        ]:
            c.drawString(72, y, line)
            y -= 18
        c.showPage()
    c.save()


@pytest.fixture(scope="session")
def native_single_column_pdf() -> Path:
    path = FIXTURES / "native_single_column.pdf"
    if not path.exists():
        try:
            _make_native_single_column_pdf(path)
        except ImportError:
            pytest.skip("reportlab not installed; skipping synthetic PDF generation")
    return path


def _make_corrupted_file(path: Path) -> None:
    path.write_bytes(b"this is not a pdf file")


@pytest.fixture(scope="session")
def corrupted_pdf() -> Path:
    path = FIXTURES / "corrupted.pdf"
    if not path.exists():
        _make_corrupted_file(path)
    return path


# ---------------------------------------------------------------------------
# S3 fixtures
# ---------------------------------------------------------------------------


def _make_pdf_with_formula(path: Path) -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=A4)
    width, height = A4
    c.setFont("Helvetica", 12)
    c.drawString(72, height - 72, "Theorem 1. Let a and b be real numbers.")
    c.drawString(72, height - 100, "E = m c ^ 2")
    c.drawString(72, height - 130, "The sigma sum = a + b + c is finite.")
    c.drawString(72, height - 160, "See the paragraph below for details.")
    c.showPage()
    c.save()


@pytest.fixture(scope="session")
def formula_pdf() -> Path:
    path = FIXTURES / "with_formulas.pdf"
    if not path.exists():
        try:
            _make_pdf_with_formula(path)
        except ImportError:
            pytest.skip("reportlab not installed")
    return path


def _make_pdf_with_header_and_pagenum(path: Path) -> None:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    c = canvas.Canvas(str(path), pagesize=A4)
    width, height = A4
    for page_no in (1, 2, 3, 4):
        # 顶部页眉（每页完全相同）
        c.setFont("Helvetica", 9)
        c.drawString(72, height - 30, "Confidential QiQ Internal Use Only")
        # 正文
        c.setFont("Helvetica", 12)
        c.drawString(72, height - 120, f"Chapter {page_no}. Main content goes here.")
        c.drawString(72, height - 150, f"This is regular body text on page {page_no}.")
        # 底部页码
        c.setFont("Helvetica", 9)
        c.drawCentredString(width / 2, 30, str(page_no))
        c.showPage()
    c.save()


@pytest.fixture(scope="session")
def header_pagenum_pdf() -> Path:
    path = FIXTURES / "with_header_pagenum.pdf"
    if not path.exists():
        try:
            _make_pdf_with_header_and_pagenum(path)
        except ImportError:
            pytest.skip("reportlab not installed")
    return path
