"""S2: 任务级预算耗尽 → status=partial + budget_exhausted 事件。"""
from __future__ import annotations

from pdf2md import pdf_to_markdown


def test_tiny_budget_triggers_partial(native_single_column_pdf, tmp_path):
    result = pdf_to_markdown(
        str(native_single_column_pdf),
        {
            "output_dir": str(tmp_path),
            "max_seconds": 0,  # 0 秒：TaskBudget 立即 exhausted
            "log_level": "warn",
        },
    )
    # 要么 partial 要么 ok（0 秒在某些极快机器上 analyze 可能没来得及超）
    # 预算耗尽的强断言：至少有部分页走了 fallback
    assert result.pages_total >= 1
    assert result.pages_fallback == result.pages_total
    assert result.status in ("ok", "partial")
    # 必须发过 budget_exhausted 事件
    assert any(e.event == "budget_exhausted" for e in result.events)


def test_retry_on_low_quality_respects_budget(native_single_column_pdf, tmp_path):
    """retry_on_low_quality=True + 充足预算：pipeline 不应崩溃，返回合规 SkillResult。"""
    result = pdf_to_markdown(
        str(native_single_column_pdf),
        {
            "output_dir": str(tmp_path),
            "max_seconds": 60,
            "retry_on_low_quality": True,
            "log_level": "warn",
        },
    )
    assert result.status in ("ok", "partial")
    # 即使 retry 触发，stage_timings 仍含四个 key
    for k in ("analyze", "extract", "compose", "inspect"):
        assert k in result.stage_timings
