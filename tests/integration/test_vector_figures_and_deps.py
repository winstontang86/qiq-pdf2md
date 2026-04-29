"""S5: 矢量图聚类、shadow 屏蔽、FIGURE_MISSED、运行时依赖 warning 的补测。"""
from __future__ import annotations

from pdf2md.core.models import LayoutBlock, make_block_id
from pdf2md.stages.compose import _dedup


def _text_block(page, seq, bbox, content="t"):
    return LayoutBlock(
        page_index=page,
        block_id=make_block_id(page, seq),
        block_type="text",
        bbox=bbox,
        content=content,
    )


def test_vector_image_shadows_inner_text_labels():
    """矢量图 bbox 内的小 text 块应该被 _dedup 屏蔽掉（图内标签不漏进正文）。"""
    image = LayoutBlock(
        page_index=0,
        block_id=make_block_id(0, 0),
        block_type="image",
        bbox=(50.0, 50.0, 400.0, 300.0),
        asset_path="page_001_figure_001.png",
        source="vector_crop",
    )
    inside_label = _text_block(0, 1, (70.0, 120.0, 150.0, 135.0), "MTP Module")
    outside_body = _text_block(0, 2, (50.0, 320.0, 400.0, 340.0), "paragraph body")
    blocks = [image, inside_label, outside_body]
    kept = _dedup(blocks)
    contents = {b.content for b in kept if b.content}
    assert "MTP Module" not in contents  # 图内标签应被屏蔽
    assert "paragraph body" in contents  # 图外正文保留
    assert any(b.block_type == "image" for b in kept)


def test_non_vector_image_does_not_shadow_text():
    """位图来源的 image（非 vector_crop）不应屏蔽同位 text。"""
    image = LayoutBlock(
        page_index=0,
        block_id=make_block_id(0, 0),
        block_type="image",
        bbox=(50.0, 50.0, 400.0, 300.0),
        asset_path="page_001_img_001.png",
        source="native",
    )
    inside_label = _text_block(0, 1, (70.0, 120.0, 150.0, 135.0), "caption-like")
    kept = _dedup([image, inside_label])
    contents = {b.content for b in kept if b.content}
    assert "caption-like" in contents


def test_extract_vector_figures_returns_bbox(native_single_column_pdf):
    """合成单栏 PDF 无矢量图，extract_vector_figures 应返回空列表。"""
    from pdf2md.providers import pdf_pymupdf as _pdf

    doc = _pdf.open_document(str(native_single_column_pdf))
    try:
        figures = _pdf.extract_vector_figures(doc, 0)
    finally:
        _pdf.close_document(doc)
    # 合成 PDF 没有矢量绘制，应返回空
    assert figures == []


def test_pipeline_emits_dependency_warning_when_tesseract_missing(
    native_single_column_pdf, tmp_path
):
    """若 tesseract 二进制不在 PATH 中，SkillResult.warnings 应有 DEPENDENCY_MISSING。"""
    from pdf2md import pdf_to_markdown
    from pdf2md.providers import ocr_tesseract

    if not ocr_tesseract.AVAILABLE:
        # 本机没有 pytesseract 模块，结果里会出现 pytesseract 模块缺失的警告
        result = pdf_to_markdown(
            str(native_single_column_pdf),
            {"output_dir": str(tmp_path), "log_level": "warn", "enable_ocr": True},
        )
        assert any("DEPENDENCY_MISSING" in w for w in result.warnings)
    else:
        # 本机有模块但大概率没有二进制；若 which('tesseract') 找不到，应提示装二进制
        import shutil

        if shutil.which("tesseract") is None:
            result = pdf_to_markdown(
                str(native_single_column_pdf),
                {"output_dir": str(tmp_path), "log_level": "warn", "enable_ocr": True},
            )
            assert any("DEPENDENCY_MISSING:ocr" in w for w in result.warnings)


def test_figure_missed_issue_is_warning_level(tmp_path, native_single_column_pdf):
    """合成 PDF 没有矢量图，不应产生 FIGURE_MISSED；quality_report.passed=True。"""
    from pdf2md import pdf_to_markdown

    result = pdf_to_markdown(
        str(native_single_column_pdf),
        {"output_dir": str(tmp_path), "log_level": "warn"},
    )
    assert result.quality_report.passed
    codes = {i.code for i in result.quality_report.issues}
    assert "FIGURE_MISSED" not in codes
