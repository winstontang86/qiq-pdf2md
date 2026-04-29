from pdf2md.core.models import LayoutBlock, make_block_id
from pdf2md.core.ordering import detect_columns, reorder


def _text(page, seq, x0, y0, x1, y1, content="t"):
    return LayoutBlock(
        page_index=page,
        block_id=make_block_id(page, seq),
        block_type="text",
        bbox=(float(x0), float(y0), float(x1), float(y1)),
        content=content,
    )


def test_single_column_sorted_by_y():
    blocks = [
        _text(0, 1, 10, 300, 400, 320, "middle"),
        _text(0, 0, 10, 50, 400, 70, "top"),
        _text(0, 2, 10, 600, 400, 620, "bottom"),
    ]
    ordered = reorder(blocks)
    assert [b.content for b in ordered] == ["top", "middle", "bottom"]


def test_multi_page_grouped():
    blocks = [
        _text(1, 0, 10, 10, 400, 30, "p1"),
        _text(0, 0, 10, 10, 400, 30, "p0"),
    ]
    ordered = reorder(blocks)
    assert [b.page_index for b in ordered] == [0, 1]


def test_detect_columns_dual():
    # 左侧 3 块 + 右侧 3 块，每边都有足够数量
    blocks = [
        _text(0, i, 50, 100 + i * 20, 280, 110 + i * 20) for i in range(3)
    ] + [
        _text(0, 10 + i, 320, 100 + i * 20, 540, 110 + i * 20) for i in range(3)
    ]
    kind = detect_columns(blocks, (0.0, 0.0, 600.0, 800.0))
    assert kind == 2


def test_dual_column_reorder_left_then_right():
    # 构造双栏：左列 top(y=100)/mid(y=200)，右列 top(y=100)/mid(y=200)
    blocks = [
        _text(0, 0, 50, 100, 280, 120, "L1"),
        _text(0, 1, 50, 200, 280, 220, "L2"),
        _text(0, 2, 50, 300, 280, 320, "L3"),
        _text(0, 3, 320, 100, 540, 120, "R1"),
        _text(0, 4, 320, 200, 540, 220, "R2"),
        _text(0, 5, 320, 300, 540, 320, "R3"),
    ]
    ordered = reorder(blocks)
    seq = [b.content for b in ordered]
    # 左列整块先于右列，同栏内 y 从小到大
    assert seq.index("L1") < seq.index("R1")
    assert seq.index("L1") < seq.index("L2") < seq.index("L3")
    assert seq.index("R1") < seq.index("R2") < seq.index("R3")
