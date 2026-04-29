"""契约测试：核心事件名稳定；调用后能拿到合规事件流。"""
from pdf2md import pdf_to_markdown

CORE_EVENTS = {
    "pipeline_start",
    "pipeline_end",
    "capability_probed",
    "stage_start",
    "stage_end",
    "page_start",
    "page_end",
    "page_timeout",
    "budget_warning",
    "budget_exhausted",
    "provider_unavailable",
    "provider_error",
    "degraded",
    "quality_issue",
    "retry_attempt",
}


def test_events_are_subset_of_core(native_single_column_pdf, tmp_path):
    result = pdf_to_markdown(
        str(native_single_column_pdf),
        {"output_dir": str(tmp_path), "log_level": "warn"},
    )
    assert result.trace_id
    names = {e.event for e in result.events}
    unknown = names - CORE_EVENTS
    assert not unknown, f"unknown event names emitted: {unknown}"


def test_stage_timings_has_four_keys(native_single_column_pdf, tmp_path):
    result = pdf_to_markdown(
        str(native_single_column_pdf),
        {"output_dir": str(tmp_path), "log_level": "warn"},
    )
    # ADR-008: analyze/extract/compose/inspect 四个 key 必须都在
    for k in ("analyze", "extract", "compose", "inspect"):
        assert k in result.stage_timings, f"stage_timings missing '{k}': {result.stage_timings}"
