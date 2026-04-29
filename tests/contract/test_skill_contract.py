"""契约测试：守 SkillResult 字段 schema 稳定。"""
import dataclasses

from pdf2md.core.models import SkillOptions, SkillResult


def test_skill_result_required_fields():
    names = {f.name for f in dataclasses.fields(SkillResult)}
    required = {
        "status",
        "output_md_path",
        "assets_dir",
        "report_path",
        "quality_report",
        "capabilities_used",
        "tier",
        "warnings",
        "elapsed_seconds",
        "pages_total",
        "pages_fallback",
        "trace_id",
        "events",
        "stage_timings",
    }
    missing = required - names
    assert not missing, f"SkillResult missing fields: {missing}"


def test_skill_options_has_observability_fields():
    names = {f.name for f in dataclasses.fields(SkillOptions)}
    for n in ("log_level", "include_events", "log_file", "max_seconds"):
        assert n in names, f"SkillOptions missing {n}"


def test_skill_options_from_dict_allows_unknown_keys():
    o = SkillOptions.from_any({"max_seconds": 10, "unknown_key": "ignored"})
    assert o.max_seconds == 10
