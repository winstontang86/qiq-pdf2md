"""S3: 页眉/页脚/页码过滤（core.ordering.filter_header_footer）。"""
from __future__ import annotations

from pdf2md.core.models import LayoutBlock, make_block_id
from pdf2md.core.ordering import filter_header_footer


def _txt(page: int, seq: int, x0, y0, x1, y1, content: str) -> LayoutBlock:
    return LayoutBlock(
        page_index=page,
        block_id=make_block_id(page, seq),
        block_type="text",
        bbox=(float(x0), float(y0), float(x1), float(y1)),
        content=content,
    )


def test_filter_repeated_header_across_pages():
    """同一 y 带 + 相似文本出现在 3 页以上 → 视为页眉，删除。"""
    blocks = []
    for page in range(5):
        # 固定在 y≈20 的"本公司机密"页眉
        blocks.append(_txt(page, 0, 40, 18, 280, 30, "本公司机密"))
        # 正文
        blocks.append(_txt(page, 1, 40, 200, 400, 220, f"Body {page}"))
    out = filter_header_footer(blocks)
    contents = [b.content for b in out]
    assert "本公司机密" not in contents
    assert all(c.startswith("Body ") for c in contents)


def test_filter_page_numbers_in_margin():
    """纯数字页码在页面底部 margin 内 → 删除。"""
    blocks = []
    for page in range(3):
        blocks.append(_txt(page, 0, 50, 50, 400, 70, f"Section on page {page + 1}"))
        blocks.append(_txt(page, 1, 280, 780, 310, 795, str(page + 1)))  # 页码
    out = filter_header_footer(blocks)
    contents = [b.content for b in out]
    for s in ("1", "2", "3"):
        assert s not in contents
    assert any(c.startswith("Section") for c in contents)


def test_single_page_no_false_positive():
    """单页 PDF 不做页眉/页脚推断，避免误伤短文本。"""
    blocks = [
        _txt(0, 0, 40, 10, 280, 30, "短"),  # 虽然在顶部 margin，但单页不该被 R3 误杀
        _txt(0, 1, 40, 100, 280, 120, "正文段落"),
    ]
    out = filter_header_footer(blocks)
    contents = {b.content for b in out}
    assert contents == {"短", "正文段落"}


def test_non_text_types_untouched():
    """image/table/formula_* 块不受过滤影响。"""
    image_block = LayoutBlock(
        page_index=0,
        block_id="p000_b000",
        block_type="image",
        bbox=(10, 10, 30, 30),
        asset_path="a.png",
    )
    # 注意：必须让 total_pages>=3 才能触发 R3，但 R3 只看 text/heading，image 不受影响。
    blocks = [
        image_block,
        _txt(0, 1, 50, 50, 300, 70, "p0 body"),
        _txt(1, 0, 50, 50, 300, 70, "p1 body"),
        _txt(2, 0, 50, 50, 300, 70, "p2 body"),
    ]
    out = filter_header_footer(blocks)
    assert image_block in out
