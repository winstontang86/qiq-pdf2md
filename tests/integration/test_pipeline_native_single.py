"""S1 基础集成测试：单栏原生 PDF 闭环。"""
import re
from pathlib import Path

from pdf2md import pdf_to_markdown


def test_native_single_column_end_to_end(native_single_column_pdf, tmp_path):
    result = pdf_to_markdown(
        str(native_single_column_pdf),
        {"output_dir": str(tmp_path), "log_level": "warn"},
    )

    # 顶层状态
    assert result.status == "ok"
    assert result.tier in ("basic", "standard", "enhanced")
    assert result.pages_total == 3
    assert result.pages_fallback == 0

    # 可观测性字段
    assert result.trace_id and len(result.trace_id) >= 8
    assert isinstance(result.events, list) and len(result.events) > 0
    assert "analyze" in result.stage_timings
    assert "extract" in result.stage_timings

    # 文件齐全
    md_path = Path(result.output_md_path)
    assert md_path.exists() and md_path.stat().st_size > 0
    assets_dir = Path(result.assets_dir)
    assert assets_dir.exists()

    # md 内部的资源引用必须存在于磁盘
    md_text = md_path.read_text(encoding="utf-8")
    for match in re.finditer(r"!\[[^\]]*\]\(([^)]+)\)", md_text):
        rel = match.group(1)
        # 相对 md 所在目录
        expect = md_path.parent / rel
        assert expect.exists(), f"referenced asset missing: {rel}"

    # 质量报告 JSON 能被解析
    rp = Path(result.report_path)
    assert rp.exists()
    import json

    obj = json.loads(rp.read_text(encoding="utf-8"))
    assert "passed" in obj and "score" in obj


def test_input_not_found_returns_failed(tmp_path):
    result = pdf_to_markdown(str(tmp_path / "no_such.pdf"), {"output_dir": str(tmp_path)})
    assert result.status == "failed"
    assert any("INPUT_NOT_FOUND" in w for w in result.warnings)
    # 即使失败仍然有 trace_id
    assert result.trace_id


def test_corrupted_pdf_returns_failed(corrupted_pdf, tmp_path):
    result = pdf_to_markdown(str(corrupted_pdf), {"output_dir": str(tmp_path)})
    assert result.status == "failed"
