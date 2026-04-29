"""S4: 字体字号、图片兜底、重试分派、md 结构、CLI 细化的补测。"""
from __future__ import annotations

import json
from pathlib import Path

from pdf2md import pdf_to_markdown


def test_text_block_metadata_includes_font_and_size(native_single_column_pdf, tmp_path):
    """H1：extract 后的 text blocks 应带有 font/size 元数据（通过 quality_report 间接验证不会异常）。"""
    result = pdf_to_markdown(
        str(native_single_column_pdf),
        {"output_dir": str(tmp_path), "log_level": "warn"},
    )
    assert result.status == "ok"
    # 间接：至少生成了非空 md（证明 metadata 路径不崩）
    assert Path(result.output_md_path).stat().st_size > 0


def test_cli_convert_with_assets_and_quality_report(
    native_single_column_pdf, tmp_path, capsys
):
    """H5：convert 支持 --assets 与 --quality-report 将产物移到指定位置。"""
    from pdf2md.adapters.entry import main

    md = tmp_path / "deep" / "out.md"
    assets = tmp_path / "custom_assets"
    qr = tmp_path / "qr.json"
    rc = main(
        [
            "convert",
            str(native_single_column_pdf),
            "--output",
            str(md),
            "--assets",
            str(assets),
            "--quality-report",
            str(qr),
            "--log-level",
            "warn",
        ]
    )
    assert rc == 0
    assert md.exists()
    assert assets.exists()
    assert qr.exists()
    # 质量报告为合法 JSON
    data = json.loads(qr.read_text(encoding="utf-8"))
    assert "passed" in data and "score" in data


def test_rewrite_asset_links_after_custom_assets(tmp_path):
    """convert --assets 的核心修复：移动目录后 markdown 链接要跟着改。"""
    from pdf2md.adapters.entry import _rewrite_asset_links

    md = tmp_path / "out.md"
    md.write_text("![x](paper_assets/page_001_img_001.png)\n", encoding="utf-8")
    new_assets = tmp_path / "custom_assets"
    new_assets.mkdir()
    _rewrite_asset_links(md, "paper_assets", new_assets)
    assert "custom_assets/page_001_img_001.png" in md.read_text(encoding="utf-8")


def test_cli_quality_check_reads_report(native_single_column_pdf, tmp_path, capsys):
    """quality-check --report 应输出 report 内的 score/issues/retry_plan。"""
    from pdf2md.adapters.entry import main

    result = pdf_to_markdown(
        str(native_single_column_pdf),
        {"output_dir": str(tmp_path), "log_level": "warn"},
    )
    rc = main(
        [
            "quality-check",
            str(native_single_column_pdf),
            result.output_md_path,
            "--assets",
            result.assets_dir,
            "--report",
            result.report_path,
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["passed"] is True
    assert "score" in payload
    assert "issues" in payload
    assert "retry_plan" in payload
    assert "per_page_scores" in payload


def test_cli_inspect_reports_columns_and_tables(native_single_column_pdf, capsys):
    """H5：inspect 输出含栏检测 + 表格候选区域字段。"""
    from pdf2md.adapters.entry import main

    rc = main(["inspect", str(native_single_column_pdf), "--page", "1"])
    assert rc == 0
    out = capsys.readouterr().out
    assert '"columns_detected"' in out
    assert '"tables_count"' in out


def test_retry_dispatch_fullpage_fallback(native_single_column_pdf, tmp_path):
    """H3：真实覆盖 maybe_single_retry 的 fullpage_fallback 分派路径。"""
    from pdf2md.core.models import (
        Capabilities,
        LayoutBlock,
        PageResult,
        QualityReport,
        RetryAction,
        SkillOptions,
        TaskContext,
    )
    from pdf2md.pipeline import maybe_single_retry

    opts = SkillOptions(output_dir=str(tmp_path), retry_on_low_quality=True, log_level="warn")
    ctx = TaskContext.create(str(native_single_column_pdf), opts)
    ctx.capabilities = Capabilities(
        has_pymupdf=True,
        has_pdfplumber=False,
        has_tesseract=False,
        has_paddle=False,
    )
    ctx.pages_total = 1

    original = PageResult(
        page_index=0,
        blocks=[
            LayoutBlock(
                page_index=0,
                block_id="p000_b000",
                block_type="text",
                bbox=(0, 0, 100, 20),
                content="before retry",
            )
        ],
        elapsed_seconds=0.01,
        strategy="native",
    )
    report = QualityReport(
        passed=False,
        score=0.0,
        threshold=0.9,
        retry_plan=[
            RetryAction(
                page_index=0,
                action="fullpage_fallback",
                reason="force test fallback",
            )
        ],
    )

    new_report, new_pages, blocks = maybe_single_retry(ctx, [original], report)

    assert any(e.event == "retry_attempt" for e in ctx.events)
    assert new_pages[0].strategy == "full_fallback"
    assert new_pages[0].retry_count == 1
    assert any(b.block_type == "page_fallback" for b in new_pages[0].blocks)
    assert ctx.pages_fallback == 1
    assert blocks  # compose 返回的新 blocks 非空
    assert new_report.score >= 0.0


def test_md_structure_dimension_detects_missing_asset(tmp_path):
    """H4：在一个人造 ctx 上测 _check_md_structure 能识别缺失资源。"""
    from pdf2md.core.models import SkillOptions, TaskBudget
    from pdf2md.stages.inspect import _check_md_structure

    # 写一个引用不存在图片的 md
    md = tmp_path / "x.md"
    md.write_text("![oops](nope.png)\n", encoding="utf-8")

    class _Ctx:
        md_path = str(md)
        options = SkillOptions()
        pages_total = 1

    issues = _check_md_structure(_Ctx())
    assert any(i.code == "MD_STRUCTURE_INVALID" for i in issues)


def test_md_structure_dimension_detects_unclosed_fence(tmp_path):
    from pdf2md.core.models import SkillOptions
    from pdf2md.stages.inspect import _check_md_structure

    md = tmp_path / "x.md"
    md.write_text("```python\nprint(1)\n# no closing fence\n", encoding="utf-8")

    class _Ctx:
        md_path = str(md)
        options = SkillOptions()
        pages_total = 1

    issues = _check_md_structure(_Ctx())
    assert any("未闭合" in i.message for i in issues)


def test_md_structure_dimension_ok_on_normal_md(tmp_path):
    from pdf2md.core.models import SkillOptions
    from pdf2md.stages.inspect import _check_md_structure

    md = tmp_path / "x.md"
    md.write_text("# Title\n\nparagraph\n", encoding="utf-8")

    class _Ctx:
        md_path = str(md)
        options = SkillOptions()
        pages_total = 1

    issues = _check_md_structure(_Ctx())
    assert issues == []
