"""
pdf2md.adapters.entry — Skill API + CLI 单文件双入口（ADR-001, ADR-008）

顶部两个分区：
  ===================== Skill API =====================
  pdf_to_markdown(pdf_path, options) -> SkillResult
  ===================== CLI 入口 =====================
  main(argv) -> int
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import time
from pathlib import Path

from pdf2md.core.models import (
    QualityReport,
    SkillOptions,
    SkillResult,
    TaskContext,
)
from pdf2md.observability import configure as _configure_obs
from pdf2md.observability import emit, new_trace_id


# ==============================================================
#                        Skill API
# ==============================================================


def pdf_to_markdown(
    pdf_path: str,
    options: SkillOptions | dict | None = None,
) -> SkillResult:
    """Skill 唯一 canonical 入口。

    契约：
        - 任何情况下都返回 SkillResult，不向上抛异常。
        - 调用时长 <= options.max_seconds（默认 3600s）。
        - 输出文件路径、trace_id、events、stage_timings 全部在返回值中。
    """
    t0 = time.monotonic()
    opts = SkillOptions.from_any(options)
    _configure_obs(level=opts.log_level, log_file=opts.log_file)

    # 基础输入校验（在构造 ctx 之前）
    trace_id = new_trace_id()
    pdf_file = Path(pdf_path).expanduser()
    if not pdf_file.exists():
        return _build_failed_result(
            pdf_path=pdf_path,
            opts=opts,
            trace_id=trace_id,
            code="INPUT_NOT_FOUND",
            message=f"PDF file not found: {pdf_path}",
            elapsed=time.monotonic() - t0,
        )
    if pdf_file.suffix.lower() != ".pdf":
        return _build_failed_result(
            pdf_path=pdf_path,
            opts=opts,
            trace_id=trace_id,
            code="INPUT_NOT_PDF",
            message=f"File is not a PDF: {pdf_path}",
            elapsed=time.monotonic() - t0,
        )

    # 构造 TaskContext（可能因输出目录问题抛，统一捕获）
    try:
        ctx = TaskContext.create(str(pdf_file.resolve()), opts)
        ctx.trace_id = trace_id  # 用前面生成的 id（pre-context 事件也用得上）
    except Exception as e:
        return _build_failed_result(
            pdf_path=pdf_path,
            opts=opts,
            trace_id=trace_id,
            code="OUTPUT_DIR_UNWRITABLE",
            message=f"failed to setup output dir: {e}",
            elapsed=time.monotonic() - t0,
        )

    emit(
        ctx,
        "pipeline_start",
        "entry",
        pdf_path=ctx.pdf_path,
        options_digest=_digest_options(opts),
    )

    # 核心 pipeline；任何异常都转 failed
    try:
        from pdf2md.pipeline import run as _run  # 惰性 import

        result = _run(ctx)
    except RuntimeError as re:
        msg = str(re)
        code = "CORE_PROVIDER_MISSING" if "CORE_PROVIDER_MISSING" in msg else "INPUT_CORRUPTED"
        emit(ctx, "pipeline_end", "entry", level="error", status="failed", code=code, error=msg)
        return _build_failed_result(
            pdf_path=pdf_path,
            opts=opts,
            trace_id=ctx.trace_id,
            code=code,
            message=msg,
            elapsed=time.monotonic() - t0,
            events=list(ctx.events),
            stage_timings=dict(ctx.stage_timings),
        )
    except Exception as e:  # noqa: BLE001
        emit(
            ctx,
            "pipeline_end",
            "entry",
            level="error",
            status="failed",
            error=f"{type(e).__name__}: {e}",
        )
        return _build_failed_result(
            pdf_path=pdf_path,
            opts=opts,
            trace_id=ctx.trace_id,
            code="INPUT_CORRUPTED",
            message=f"unexpected error: {type(e).__name__}: {e}",
            elapsed=time.monotonic() - t0,
            events=list(ctx.events),
            stage_timings=dict(ctx.stage_timings),
        )

    emit(
        ctx,
        "pipeline_end",
        "entry",
        status=result.status,
        elapsed_ms=int(result.elapsed_seconds * 1000),
        pages_total=result.pages_total,
        pages_fallback=result.pages_fallback,
    )
    # result.events 是对 ctx.events 的活引用（见 pipeline.run），上面的 emit 会自动出现在 result.events。
    return result


# ==============================================================
#                        CLI 入口
# ==============================================================


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pdf2md",
        description="本地 PDF -> Markdown 转换（Skill 薄封装）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # convert
    p_conv = sub.add_parser("convert", help="将 PDF 转换为 Markdown")
    p_conv.add_argument("pdf", help="PDF 文件路径")
    p_conv.add_argument("-o", "--output", help="输出 md 路径（默认与 PDF 同目录）")
    p_conv.add_argument("--assets", default=None, help="资源输出目录（默认 <stem>_assets）")
    p_conv.add_argument("--quality-report", dest="quality_report", default=None,
                        help="质量报告写入路径（默认 <stem>.quality_report.json）")
    p_conv.add_argument("--max-seconds", type=int, default=None)
    p_conv.add_argument("--max-seconds-per-page", type=int, default=None)
    p_conv.add_argument("--enable-ocr", action="store_true", default=None)
    p_conv.add_argument("--no-ocr", dest="enable_ocr", action="store_false")
    p_conv.add_argument("--enable-layout-model", action="store_true", default=None,
                        help="启用 PaddleOCR Structure（需 enhanced tier）")
    p_conv.add_argument("--quality-threshold", type=float, default=None)
    p_conv.add_argument("--log-level", default=None, choices=["debug", "info", "warn", "error"])
    p_conv.add_argument("--log-file", default=None)
    p_conv.add_argument("--retry-until-pass", action="store_true", default=False)

    # quality-check
    p_qc = sub.add_parser("quality-check", help="对已有 Markdown 输出做独立质量检查")
    p_qc.add_argument("pdf")
    p_qc.add_argument("md")
    p_qc.add_argument("--assets", default=None)
    p_qc.add_argument("--report", dest="report", default=None,
                      help="额外校验该质量报告 JSON（若提供）")

    # inspect
    p_ins = sub.add_parser("inspect", help="查看单页解析结果（含栏检测/候选区域）")
    p_ins.add_argument("pdf")
    p_ins.add_argument("--page", type=int, required=True)

    args = parser.parse_args(argv)

    if args.command == "convert":
        return _cli_convert(args)
    if args.command == "quality-check":
        return _cli_quality_check(args)
    if args.command == "inspect":
        return _cli_inspect(args)
    return 2


def _cli_convert(args) -> int:
    opts_kwargs: dict = {}
    if args.max_seconds is not None:
        opts_kwargs["max_seconds"] = args.max_seconds
    if args.max_seconds_per_page is not None:
        opts_kwargs["max_seconds_per_page"] = args.max_seconds_per_page
    if args.enable_ocr is not None:
        opts_kwargs["enable_ocr"] = args.enable_ocr
    if args.enable_layout_model is not None:
        opts_kwargs["enable_layout_model"] = args.enable_layout_model
    if args.quality_threshold is not None:
        opts_kwargs["quality_threshold"] = args.quality_threshold
    if args.log_level is not None:
        opts_kwargs["log_level"] = args.log_level
    if args.log_file:
        opts_kwargs["log_file"] = args.log_file
    if args.output:
        opts_kwargs["output_dir"] = str(Path(args.output).resolve().parent)

    def _call() -> SkillResult:
        return pdf_to_markdown(
            args.pdf,
            {**opts_kwargs, "retry_on_low_quality": args.retry_until_pass},
        )

    if args.retry_until_pass:
        result = _call()
        tries = 1
        while (not result.quality_report.passed) and tries < 3 and result.status == "ok":
            result = _call()
            tries += 1
    else:
        result = _call()

    # 把输出重命名到用户指定位置（docs/01 §5.1）
    import shutil as _sh

    if result.status != "failed":
        if args.output:
            want_md = Path(args.output).resolve()
            src_md = Path(result.output_md_path) if result.output_md_path else None
            if src_md and src_md.exists() and src_md != want_md:
                want_md.parent.mkdir(parents=True, exist_ok=True)
                _sh.move(str(src_md), str(want_md))
                result.output_md_path = str(want_md)
        if args.assets and result.assets_dir:
            want_assets = Path(args.assets).resolve()
            src_assets = Path(result.assets_dir)
            if src_assets.exists() and src_assets != want_assets:
                if want_assets.exists():
                    _sh.rmtree(str(want_assets))
                want_assets.parent.mkdir(parents=True, exist_ok=True)
                _sh.move(str(src_assets), str(want_assets))
                result.assets_dir = str(want_assets)
        if args.quality_report and result.report_path:
            want_rp = Path(args.quality_report).resolve()
            src_rp = Path(result.report_path)
            if src_rp.exists() and src_rp != want_rp:
                want_rp.parent.mkdir(parents=True, exist_ok=True)
                _sh.move(str(src_rp), str(want_rp))
                result.report_path = str(want_rp)

        # 若用户指定了 --assets，移动资源目录后必须同步改写 Markdown 内的相对链接。
        if args.assets and result.output_md_path and result.assets_dir:
            old_assets_name = Path(result.assets_dir).name
            # 注意：如果上方已移动 assets，result.assets_dir 已是新位置；否则仍是默认位置。
            # 真实 old name 应取 pipeline 初始默认名：PDF stem + "_assets"。
            old_assets_name = f"{Path(args.pdf).resolve().stem}_assets"
            _rewrite_asset_links(
                md_path=Path(result.output_md_path),
                old_assets_name=old_assets_name,
                new_assets_dir=Path(result.assets_dir),
            )

    print(
        json.dumps(
            {
                "status": result.status,
                "tier": result.tier,
                "output_md_path": result.output_md_path,
                "assets_dir": result.assets_dir,
                "report_path": result.report_path,
                "pages_total": result.pages_total,
                "pages_fallback": result.pages_fallback,
                "elapsed_seconds": result.elapsed_seconds,
                "trace_id": result.trace_id,
                "warnings": result.warnings,
                "stage_timings": result.stage_timings,
                "quality_report": {
                    "passed": result.quality_report.passed,
                    "score": result.quality_report.score,
                    "threshold": result.quality_report.threshold,
                    "issues_count": len(result.quality_report.issues),
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    )

    if result.status == "failed":
        return 1
    return 0


# ==============================================================
#              CLI · quality-check（独立质检）
# ==============================================================


def _cli_quality_check(args) -> int:
    """对已有 md + assets + quality_report 做独立质量检查。

    输出结构与 pipeline 的 quality_report 对齐，并额外补充 Markdown 结构和资源完整性：
      - passed / score / threshold
      - issues / retry_plan / per_page_scores
      - referenced_assets / missing_assets / md_structure_issues
    """
    md_path = Path(args.md).resolve()
    if not md_path.exists():
        print(
            json.dumps({"passed": False, "error": f"md not found: {md_path}"}),
            file=sys.stderr,
        )
        return 1

    assets_dir = (
        Path(args.assets).resolve()
        if args.assets
        else md_path.parent / f"{md_path.stem}_assets"
    )
    md_text = md_path.read_text(encoding="utf-8")

    import re

    missing: list[str] = []
    refs = re.findall(r"!\[[^\]]*\]\(([^)]+)\)", md_text)
    for ref in refs:
        # Markdown 链接以 md 所在目录为基准；若用户传 --assets，仅用于报告展示，不改解析语义。
        candidate = md_path.parent / ref
        if not candidate.exists():
            missing.append(ref)

    # 读取 quality_report：显式 --report 优先；否则尝试同名默认报告。
    report_path = Path(args.report).resolve() if args.report else md_path.with_suffix(".quality_report.json")
    report_data: dict = {}
    report_issues: list[dict] = []
    retry_plan: list[dict] = []
    per_page_scores: dict = {}
    report_error: str | None = None
    if report_path.exists():
        try:
            report_data = json.loads(report_path.read_text(encoding="utf-8"))
            report_issues = list(report_data.get("issues", []) or [])
            retry_plan = list(report_data.get("retry_plan", []) or [])
            per_page_scores = dict(report_data.get("per_page_scores", {}) or {})
        except Exception as e:  # noqa: BLE001
            report_error = f"failed to read report: {type(e).__name__}: {e}"
    elif args.report:
        report_error = f"report not found: {report_path}"

    # 复用 inspect 的 Markdown 结构检查。
    from pdf2md.core.models import SkillOptions
    from pdf2md.stages.inspect import _check_md_structure

    class _Ctx:
        pass

    _ctx = _Ctx()
    _ctx.md_path = str(md_path)
    _ctx.options = SkillOptions()
    _ctx.pages_total = 0

    md_structure_issues = [
        {
            "page_index": i.page_index,
            "code": i.code,
            "message": i.message,
            "severity": i.severity,
            "retry_action": i.retry_action,
        }
        for i in _check_md_structure(_ctx)
    ]

    synthetic_issues: list[dict] = []
    if not md_text.strip():
        synthetic_issues.append(
            {
                "page_index": -1,
                "code": "MD_EMPTY",
                "message": "Markdown 文件为空",
                "severity": "critical",
                "retry_action": None,
            }
        )
    for ref in missing:
        synthetic_issues.append(
            {
                "page_index": -1,
                "code": "ASSET_MISSING",
                "message": f"Markdown 引用的资源不存在: {ref}",
                "severity": "critical",
                "retry_action": "rerun_image_extraction",
            }
        )
    if report_error:
        synthetic_issues.append(
            {
                "page_index": -1,
                "code": "REPORT_INVALID",
                "message": report_error,
                "severity": "critical",
                "retry_action": None,
            }
        )

    all_issues = report_issues + md_structure_issues + synthetic_issues
    report_passed = bool(report_data.get("passed", True)) if report_data else True
    passed = report_passed and not all_issues
    score = report_data.get("score", 1.0 if passed else 0.0)
    threshold = report_data.get("threshold", 0.9)

    out = {
        "passed": passed,
        "score": score,
        "threshold": threshold,
        "md_path": str(md_path),
        "assets_dir": str(assets_dir) if assets_dir.exists() else None,
        "report_path": str(report_path) if report_path.exists() else None,
        "referenced_assets": len(refs),
        "missing_assets": missing,
        "md_non_empty": bool(md_text.strip()),
        "issues": all_issues,
        "retry_plan": retry_plan,
        "per_page_scores": per_page_scores,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if passed else 1


# ==============================================================
#              CLI · inspect（单页诊断）
# ==============================================================


def _cli_inspect(args) -> int:
    """以只读方式查看单页的原生/OCR 提取结果，便于调试。"""
    from pdf2md.core.models import LayoutBlock, make_block_id
    from pdf2md.core.ordering import detect_columns
    from pdf2md.providers import pdf_pymupdf as _pdf
    from pdf2md.providers import table_pdfplumber as _tab

    pdf_path = Path(args.pdf)
    if not pdf_path.exists():
        print(
            json.dumps({"error": "INPUT_NOT_FOUND", "path": str(pdf_path)}),
            file=sys.stderr,
        )
        return 1

    if not _pdf.AVAILABLE:
        print(
            json.dumps({"error": "CORE_PROVIDER_MISSING", "provider": "pymupdf"}),
            file=sys.stderr,
        )
        return 1

    doc = _pdf.open_document(str(pdf_path))
    try:
        page_count = _pdf.get_page_count(doc)
        pi = args.page - 1  # 用户输入 1-based
        if pi < 0 or pi >= page_count:
            print(
                json.dumps(
                    {"error": "PAGE_OUT_OF_RANGE", "page": args.page, "total": page_count}
                ),
                file=sys.stderr,
            )
            return 1

        text_blocks = _pdf.extract_text_blocks(doc, pi)
        try:
            imgs = _pdf.extract_images(doc, pi)
        except Exception:
            imgs = []

        # 栏检测：把文本块构造成 LayoutBlock 后让 core.ordering 判定
        mock_blocks = [
            LayoutBlock(
                page_index=pi,
                block_id=make_block_id(pi, i),
                block_type="text",
                bbox=tb["bbox"],
                content=tb["text"],
            )
            for i, tb in enumerate(text_blocks)
        ]
        page_bbox = _pdf.get_page_bbox(doc, pi)
        columns = detect_columns(mock_blocks, page_bbox) if mock_blocks else 1

        # 表格候选区域
        tables: list[dict] = []
        if getattr(_tab, "AVAILABLE", False):
            for t in _tab.extract_tables(str(pdf_path), pi):
                tables.append(
                    {
                        "bbox": list(t["bbox"]),
                        "n_rows": t["n_rows"],
                        "n_cols": t["n_cols"],
                        "reliable": _tab.is_reliable(t),
                    }
                )

        report = {
            "pdf": str(pdf_path),
            "page": args.page,
            "total_pages": page_count,
            "page_bbox": list(page_bbox),
            "columns_detected": columns,
            "text_blocks_count": len(text_blocks),
            "images_count": len(imgs),
            "tables_count": len(tables),
            "text_blocks": [
                {
                    "bbox": list(tb["bbox"]),
                    "font": tb.get("font", ""),
                    "size_avg": tb.get("size_avg", 0.0),
                    "is_bold": tb.get("is_bold", False),
                    "text_preview": tb["text"][:100],
                }
                for tb in text_blocks[:20]
            ],
            "images": [{"bbox": list(im["bbox"]), "ext": im["ext"]} for im in imgs],
            "tables": tables,
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    finally:
        _pdf.close_document(doc)


# ==============================================================
#                        私有辅助
# ==============================================================


def _rewrite_asset_links(md_path: Path, old_assets_name: str, new_assets_dir: Path) -> None:
    """移动 assets 目录后，重写 Markdown 图片链接。

    compose 阶段写出的链接总是 `<old_assets_name>/xxx.png`。当 CLI 用户指定
    `--assets other_dir` 时，需要把这些链接改成相对 md 文件的新路径。
    """
    if not md_path.exists():
        return
    text = md_path.read_text(encoding="utf-8")
    if old_assets_name not in text:
        return

    import os
    import re

    rel_assets = os.path.relpath(new_assets_dir, md_path.parent).replace("\\", "/")

    def _replace(match: re.Match) -> str:
        alt = match.group(1)
        url = match.group(2)
        prefix = old_assets_name + "/"
        if url == old_assets_name:
            new_url = rel_assets
        elif url.startswith(prefix):
            new_url = rel_assets.rstrip("/") + "/" + url[len(prefix):]
        else:
            return match.group(0)
        return f"![{alt}]({new_url})"

    new_text = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", _replace, text)
    if new_text != text:
        md_path.write_text(new_text, encoding="utf-8")


def _digest_options(opts: SkillOptions) -> dict:
    """压缩 options 关键字段成一个小 dict，避免日志过大。"""
    return {
        "max_seconds": opts.max_seconds,
        "enable_ocr": opts.enable_ocr,
        "enable_layout_model": opts.enable_layout_model,
        "quality_threshold": opts.quality_threshold,
        "retry_on_low_quality": opts.retry_on_low_quality,
    }


def _build_failed_result(
    *,
    pdf_path: str,
    opts: SkillOptions,
    trace_id: str,
    code: str,
    message: str,
    elapsed: float,
    events: list | None = None,
    stage_timings: dict | None = None,
) -> SkillResult:
    """失败路径统一出口。对无 ctx 场景（前置校验失败）生成最小可观测事件序列。"""
    # 若调用方没传 events，说明是"pre-context"失败；补一对 pipeline_start/end 事件以保持契约一致
    if events is None:
        from pdf2md.observability import ObservabilityEvent, now_iso

        ts = now_iso()
        events = [
            ObservabilityEvent(
                ts=ts,
                trace_id=trace_id,
                stage="entry",
                event="pipeline_start",
                level="info",
                data={"pdf_path": pdf_path},
            ),
            ObservabilityEvent(
                ts=ts,
                trace_id=trace_id,
                stage="entry",
                event="pipeline_end",
                level="error",
                elapsed_ms=int(elapsed * 1000),
                data={"status": "failed", "code": code, "error": message},
            ),
        ]
    return SkillResult(
        status="failed",
        output_md_path=None,
        assets_dir=None,
        report_path=None,
        quality_report=QualityReport(
            passed=False, score=0.0, threshold=opts.quality_threshold
        ),
        capabilities_used=[],
        tier="basic",
        warnings=[f"{code}: {message}"],
        elapsed_seconds=round(elapsed, 3),
        pages_total=0,
        pages_fallback=0,
        trace_id=trace_id,
        events=events if opts.include_events else [],
        stage_timings=stage_timings or {},
    )
