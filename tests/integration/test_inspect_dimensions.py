"""S2: inspect 新维度（ordering / tables / ocr / performance）的行为验证。"""
from __future__ import annotations

from pdf2md import pdf_to_markdown
from pdf2md.core.models import LayoutBlock, PageResult, make_block_id
from pdf2md.stages.inspect import (
    _score_ordering,
    _score_performance,
    _score_tables,
)


class _FakeCtx:
    def __init__(self, pages_total=3):
        self.pages_total = pages_total

        class _Opts:
            max_seconds_per_page = 30

        self.options = _Opts()


def _blk(page, seq, y, block_type="text", **kw):
    return LayoutBlock(
        page_index=page,
        block_id=make_block_id(page, seq),
        block_type=block_type,
        bbox=(0.0, float(y), 100.0, float(y) + 10.0),
        content="x",
        **kw,
    )


def test_score_ordering_detects_inversions():
    # 构造 6 个块，2 处明显逆序（y 回退 > 2.0）
    blocks = [
        _blk(0, 0, 10),
        _blk(0, 1, 100),
        _blk(0, 2, 20),   # 逆序 1
        _blk(0, 3, 200),
        _blk(0, 4, 50),   # 逆序 2
        _blk(0, 5, 300),
    ]
    ctx = _FakeCtx()
    score, issues = _score_ordering(ctx, [], blocks)
    # 2/6 inversions 超过 max(1, 6//5)=1 阈值 -> 扣分
    assert score < 1.0
    assert any(i.code == "ORDER_COLUMN_WRONG" for i in issues)


def test_score_ordering_ok_on_monotone():
    blocks = [_blk(0, i, i * 10) for i in range(6)]
    ctx = _FakeCtx()
    score, issues = _score_ordering(ctx, [], blocks)
    assert score == 1.0
    assert issues == []


def test_score_tables_no_tables_full_score():
    ctx = _FakeCtx()
    score, _ = _score_tables(ctx, [_blk(0, 0, 0, "text")])
    assert score == 1.0


def test_score_tables_mixed_ratio():
    ctx = _FakeCtx()
    blocks = [
        _blk(0, 0, 0, "table_md", markdown="| a | b |"),
        _blk(0, 1, 0, "table_md", markdown="| a | b |"),
        _blk(0, 2, 0, "table_image", asset_path="t.png"),
    ]
    score, _ = _score_tables(ctx, blocks)
    # 2/3 md + 1/3 image，score = max(0.6, 2/3)
    assert 0.66 <= score <= 0.67


def test_score_performance_flags_slow_pages():
    ctx = _FakeCtx()
    prs = [
        PageResult(page_index=0, blocks=[], elapsed_seconds=5.0, strategy="native"),
        PageResult(page_index=1, blocks=[], elapsed_seconds=40.0, strategy="native"),
    ]
    score, issues = _score_performance(ctx, prs)
    assert score == 0.5
    assert any(i.code == "PAGE_TIMEOUT_HARD" for i in issues)


def test_end_to_end_still_passes(native_single_column_pdf, tmp_path):
    """确保扩展维度后，原 basic-tier 集成仍过。"""
    result = pdf_to_markdown(
        str(native_single_column_pdf),
        {"output_dir": str(tmp_path), "log_level": "warn"},
    )
    assert result.status == "ok"
    assert result.quality_report.passed
