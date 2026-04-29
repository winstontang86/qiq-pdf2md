"""
pdf2md.pipeline — 编排层（L2, ADR-006 压平 + ADR-008 精简）

对外：
    run(ctx) -> SkillResult

内部私有（ADR-008 下沉）：
    _detect_capabilities(ctx) -> Capabilities
    _build_document_profile(ctx) -> DocumentProfile
    maybe_single_retry(ctx, page_results, report) -> QualityReport
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from pdf2md.core.models import (
    Capabilities,
    DocumentProfile,
    LayoutBlock,
    PageResult,
    QualityReport,
    SkillResult,
    Status,
)
from pdf2md.observability import emit, stage_timer
from pdf2md.stages import compose as _compose_stage
from pdf2md.stages import extract as _extract_stage
from pdf2md.stages import inspect as _inspect_stage

if TYPE_CHECKING:
    from pdf2md.core.models import TaskContext


# =============================================================
# _detect_capabilities (原 capabilities.py, ADR-008 下沉)
# =============================================================


def _detect_capabilities(ctx: "TaskContext") -> Capabilities:
    from pdf2md.providers import layout_paddle as _paddle
    from pdf2md.providers import ocr_tesseract as _ocr
    from pdf2md.providers import pdf_pymupdf as _pdf
    from pdf2md.providers import table_pdfplumber as _tab

    has_pymupdf = bool(getattr(_pdf, "AVAILABLE", False))
    if not has_pymupdf:
        # 必选依赖缺失：记录事件，由调用方处理（抛 RuntimeError）
        emit(
            ctx,
            "provider_unavailable",
            "capabilities",
            level="error",
            provider="pymupdf",
            reason="import failed",
        )
        raise RuntimeError("CORE_PROVIDER_MISSING: PyMuPDF is required")

    opts = ctx.options
    pdfplumber_module = bool(getattr(_tab, "AVAILABLE", False))
    tesseract_module = bool(getattr(_ocr, "AVAILABLE", False))
    paddle_module = bool(getattr(_paddle, "AVAILABLE", False))

    # 运行时二进制存在性检测（仅对 tesseract，因为它不是纯 Python 包）
    tesseract_binary = False
    if tesseract_module:
        try:
            import shutil as _sh

            tesseract_binary = _sh.which("tesseract") is not None
        except Exception:
            tesseract_binary = False

    has_pdfplumber = pdfplumber_module and opts.enable_table_structure
    has_tesseract = tesseract_module and tesseract_binary and opts.enable_ocr
    has_paddle = paddle_module and opts.enable_layout_model

    caps = Capabilities(
        has_pymupdf=has_pymupdf,
        has_pdfplumber=has_pdfplumber,
        has_tesseract=has_tesseract,
        has_paddle=has_paddle,
    )

    # 缺失矩阵 → 结构化事件 + 用户可读 warnings（Agent 能直接读）
    missing_summary: list[dict[str, str]] = []
    if opts.enable_table_structure and not pdfplumber_module:
        missing_summary.append(
            {
                "provider": "pdfplumber",
                "reason": "module not installed",
                "capability": "table_structure",
                "install": "pip install pdfplumber",
            }
        )
    if opts.enable_ocr and not tesseract_module:
        missing_summary.append(
            {
                "provider": "pytesseract",
                "reason": "module not installed",
                "capability": "ocr",
                "install": "pip install pytesseract",
            }
        )
    if opts.enable_ocr and tesseract_module and not tesseract_binary:
        missing_summary.append(
            {
                "provider": "tesseract-ocr",
                "reason": "binary not found in PATH",
                "capability": "ocr",
                "install": "Install Tesseract OCR binary (winget install UB-Mannheim.TesseractOCR / apt install tesseract-ocr / brew install tesseract)",
            }
        )
    if opts.enable_layout_model and not paddle_module:
        missing_summary.append(
            {
                "provider": "paddleocr",
                "reason": "module not installed",
                "capability": "layout_enhanced",
                "install": "pip install paddleocr",
            }
        )

    for miss in missing_summary:
        emit(
            ctx,
            "provider_unavailable",
            "capabilities",
            level="warn",
            provider=miss["provider"],
            capability=miss["capability"],
            reason=miss["reason"],
            install_hint=miss["install"],
        )
        ctx.warnings.append(
            f"DEPENDENCY_MISSING:{miss['capability']}: {miss['reason']} — "
            f"run `{miss['install']}` to enable"
        )

    emit(
        ctx,
        "capability_probed",
        "capabilities",
        tier=caps.tier,
        capabilities_used=caps.used(),
        missing=caps.missing(),
    )
    return caps


# =============================================================
# _build_document_profile (原 stages/analyze.py, ADR-008 下沉)
# =============================================================


def _build_document_profile(ctx: "TaskContext", doc=None) -> DocumentProfile:
    from pdf2md.providers import pdf_pymupdf as _pdf

    own_doc = doc is None
    if own_doc:
        doc = _pdf.open_document(ctx.pdf_path)
    try:
        page_count = _pdf.get_page_count(doc)
        metadata = _pdf.get_metadata(doc)

        # 采样 3-5 页判断扫描率 & 双栏
        sample_indices = _sample_indices(page_count)
        scanned_count = 0
        dual_column_hit = False
        recs: dict[int, str] = {}

        for pi in sample_indices:
            try:
                tbs = _pdf.extract_text_blocks(doc, pi)
            except Exception:
                tbs = []
            is_scanned = len(tbs) == 0  # 没拿到任何原生文本 → 视为扫描页
            if is_scanned:
                scanned_count += 1
            # 粗略双栏判定：文本块 x 中心分布
            if tbs:
                xs = [(b["bbox"][0] + b["bbox"][2]) / 2 for b in tbs]
                page_right = _pdf.get_page_bbox(doc, pi)[2]
                if page_right > 0:
                    mid = page_right / 2
                    left_ratio = sum(1 for x in xs if x < mid) / len(xs)
                    if 0.3 <= left_ratio <= 0.7:
                        dual_column_hit = True
            recs[pi] = "native" if not is_scanned else "ocr_or_fallback"

        is_scanned_majority = scanned_count >= (len(sample_indices) + 1) // 2

        # A 方案：扫描 References 首次出现页（限制在后 30% 范围内，避免误伤小节）
        references_from_page: int | None = None
        if ctx.options.truncate_at_references and page_count >= 3:
            min_ref_page = max(2, int(page_count * 0.3))
            for pi in range(min_ref_page, page_count):
                try:
                    tbs = _pdf.extract_text_blocks(doc, pi)
                except Exception:
                    continue
                if _is_references_header_page(tbs):
                    references_from_page = pi
                    emit(
                        ctx,
                        "references_detected",
                        "analyze",
                        level="info",
                        page_index=pi,
                    )
                    break

        return DocumentProfile(
            page_count=page_count,
            is_scanned_majority=is_scanned_majority,
            has_dual_column_pages=dual_column_hit,
            pdf_metadata=metadata,
            recommended_strategies=recs,
            references_from_page=references_from_page,
        )
    finally:
        if own_doc:
            _pdf.close_document(doc)


def _is_references_header_page(text_blocks: list) -> bool:
    """判断某页是否是 References 起始页。

    规则（任一命中即成立）：
      - 某 text block 包含 "References" / "参考文献" / "Bibliography" 作为单独一行
        且字号较大（size_avg ≥ 14）或该行 is_bold；
      - 或者该页首个非空文本块就是以上关键词。
    """
    if not text_blocks:
        return False
    targets = ("references", "参考文献", "bibliography")
    for i, tb in enumerate(text_blocks[:5]):  # 只看页首 5 个块
        txt = (tb.get("text") or "").strip().lower()
        if not txt:
            continue
        # 去除编号前缀 "a." / "6." 等
        head = txt.split("\n", 1)[0].strip().lstrip(".0123456789 ")
        if head in targets or any(head.startswith(t) for t in targets):
            size = tb.get("size_avg", 0.0) or 0.0
            is_bold = bool(tb.get("is_bold"))
            # 标题特征：要么字号大，要么加粗
            if size >= 13.0 or is_bold or i == 0:
                return True
    return False


def _sample_indices(page_count: int) -> list[int]:
    if page_count <= 0:
        return []
    if page_count <= 3:
        return list(range(page_count))
    # 取首、中、尾、1/4、3/4 共 5 个
    picks = sorted(
        {0, page_count // 4, page_count // 2, (3 * page_count) // 4, page_count - 1}
    )
    return picks


# =============================================================
# maybe_single_retry
# =============================================================


def maybe_single_retry(
    ctx: "TaskContext",
    page_results: list[PageResult],
    report: QualityReport,
) -> tuple[QualityReport, list[PageResult], list[LayoutBlock]]:
    """按 RetryAction.action 分派真正的重试策略（docs/01 §4.9）。

    支持的动作：
      - ``fullpage_fallback``             → 直接替换为整页兜底，不再调 extract；
      - ``rerun_ocr_higher_dpi``          → 临时把 render_dpi 提高 1.5×，重跑该页；
      - ``rerun_table_with_image_fallback`` → 临时关闭结构化表格，重跑该页；
      - ``rerun_formula_as_image``        → 保证公式截图打开，重跑该页；
      - ``rerun_image_extraction`` / ``rerun_alt_reading_order`` / 其他 → 重跑 extract。
    """
    if not ctx.options.retry_on_low_quality or report.passed:
        return report, page_results, []
    if not report.retry_plan:
        return report, page_results, []
    if ctx.budget.exhausted():
        return report, page_results, []

    priority = {
        "fullpage_fallback": 0,
        "rerun_ocr_higher_dpi": 1,
        "rerun_alt_reading_order": 2,
        "rerun_table_with_image_fallback": 3,
        "rerun_formula_as_image": 4,
        "rerun_image_extraction": 5,
    }
    per_page_action: dict[int, str] = {}
    for a in report.retry_plan:
        if a.page_index < 0:
            continue
        existing = per_page_action.get(a.page_index)
        if existing is None or priority.get(a.action, 99) < priority.get(existing, 99):
            per_page_action[a.page_index] = a.action

    if not per_page_action:
        return report, page_results, []

    emit(
        ctx,
        "retry_attempt",
        "retry",
        level="info",
        scope="dispatched",
        page_indices=sorted(per_page_action.keys()),
        actions=per_page_action,
        round=1,
    )

    from pdf2md.providers import pdf_pymupdf as _pdf
    from pdf2md.stages.extract import _fullpage_fallback

    original_dpi = ctx.options.render_dpi
    original_table = ctx.options.enable_table_structure
    original_formula = ctx.options.enable_formula_crop

    new_page_results: list[PageResult] = list(page_results)
    doc = _pdf.open_document(ctx.pdf_path)
    try:
        dummy_profile = DocumentProfile(
            page_count=ctx.pages_total,
            is_scanned_majority=False,
            has_dual_column_pages=False,
        )
        for idx, pr in enumerate(page_results):
            action = per_page_action.get(pr.page_index)
            if action is None:
                continue
            if ctx.budget.exhausted():
                break

            new_pr: PageResult | None = None
            if action == "fullpage_fallback":
                new_pr = _fullpage_fallback(
                    ctx, doc, pr.page_index, reason="retry_fullpage_fallback"
                )
            elif action == "rerun_ocr_higher_dpi":
                ctx.options.render_dpi = max(int(original_dpi * 1.5), original_dpi + 50)
                try:
                    new_pr = _extract_stage.run(ctx, pr.page_index, dummy_profile, doc=doc)
                finally:
                    ctx.options.render_dpi = original_dpi
            elif action == "rerun_table_with_image_fallback":
                ctx.options.enable_table_structure = False
                try:
                    new_pr = _extract_stage.run(ctx, pr.page_index, dummy_profile, doc=doc)
                finally:
                    ctx.options.enable_table_structure = original_table
            elif action == "rerun_formula_as_image":
                ctx.options.enable_formula_crop = True
                try:
                    new_pr = _extract_stage.run(ctx, pr.page_index, dummy_profile, doc=doc)
                finally:
                    ctx.options.enable_formula_crop = original_formula
            else:
                new_pr = _extract_stage.run(ctx, pr.page_index, dummy_profile, doc=doc)

            if new_pr is not None:
                new_pr.retry_count = pr.retry_count + 1
                new_page_results[idx] = new_pr
                if new_pr.strategy == "full_fallback" and pr.strategy != "full_fallback":
                    ctx.pages_fallback += 1
    finally:
        _pdf.close_document(doc)

    with stage_timer(ctx, "compose"):
        blocks = _compose_stage.run(ctx, new_page_results)
    with stage_timer(ctx, "inspect"):
        new_report = _inspect_stage.run(ctx, new_page_results, blocks)

    return new_report, new_page_results, blocks


# =============================================================
# run()
# =============================================================


def run(ctx: "TaskContext") -> SkillResult:
    from pdf2md.providers import pdf_pymupdf as _pdf

    t0 = time.monotonic()

    # 1. 能力探测
    caps = _detect_capabilities(ctx)
    ctx.capabilities = caps

    # 打开一次 PDF，analyze + extract 全程复用（P0 优化）
    doc = _pdf.open_document(ctx.pdf_path)
    try:
        # 2. analyze (私有函数, 但仍用 stage_timer 保持可观测语义)
        with stage_timer(ctx, "analyze"):
            profile = _build_document_profile(ctx, doc=doc)
        ctx.pages_total = profile.page_count

        # 3. 逐页 extract
        page_results: list[PageResult] = []
        truncate_from = profile.references_from_page
        if truncate_from is not None:
            ctx.warnings.append(
                f"TRUNCATED_AT_REFERENCES: skipped pages {truncate_from + 1}..{profile.page_count}"
                " (set options.truncate_at_references=False to disable)"
            )
        with stage_timer(ctx, "extract"):
            for pi in range(profile.page_count):
                # A 方案：References 起始页及之后直接跳过（truncate_at_references）
                if truncate_from is not None and pi >= truncate_from:
                    emit(
                        ctx,
                        "page_skipped",
                        "extract",
                        level="info",
                        page_index=pi,
                        reason="after_references",
                    )
                    continue
                if ctx.budget.exhausted():
                    emit(
                        ctx,
                        "budget_exhausted",
                        "budget",
                        level="warn",
                        pages_fallback=profile.page_count - pi,
                    )
                    # 剩余页全部走兜底
                    remaining = list(range(pi, profile.page_count))
                    for rpi in remaining:
                        emit(ctx, "page_start", "extract", page_index=rpi)
                        pr = _extract_stage.run(ctx, rpi, profile, doc=doc)
                        page_results.append(pr)
                        if pr.strategy == "full_fallback":
                            ctx.pages_fallback += 1
                        emit(
                            ctx,
                            "page_end",
                            "extract",
                            page_index=rpi,
                            elapsed_ms=int(pr.elapsed_seconds * 1000),
                        )
                    break
                if ctx.budget.check_warning():
                    emit(
                        ctx,
                        "budget_warning",
                        "budget",
                        level="warn",
                        remaining_seconds=int(ctx.budget.remaining()),
                        pages_left=profile.page_count - pi,
                    )
                emit(ctx, "page_start", "extract", page_index=pi)
                pr = _extract_stage.run(ctx, pi, profile, doc=doc)
                page_results.append(pr)
                if pr.strategy == "full_fallback":
                    ctx.pages_fallback += 1
                emit(
                    ctx,
                    "page_end",
                    "extract",
                    page_index=pi,
                    elapsed_ms=int(pr.elapsed_seconds * 1000),
                    strategy=pr.strategy,
                )
    finally:
        _pdf.close_document(doc)

    # 4. compose
    with stage_timer(ctx, "compose"):
        blocks = _compose_stage.run(ctx, page_results)

    # 5. inspect
    with stage_timer(ctx, "inspect"):
        report = _inspect_stage.run(ctx, page_results, blocks)

    # 6. 可选单次重试
    if ctx.options.retry_on_low_quality and not report.passed:
        report, page_results, _ = maybe_single_retry(ctx, page_results, report)

    # 7. 写 quality_report.json
    Path(ctx.report_path).write_text(
        json.dumps(_report_to_dict(report), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    elapsed = time.monotonic() - t0
    status: Status
    if ctx.pages_fallback == 0 and report.passed:
        status = "ok"
    elif ctx.pages_fallback >= ctx.pages_total and ctx.pages_total > 0:
        status = "partial"
    elif ctx.budget.exhausted() and ctx.pages_fallback > 0:
        status = "partial"
    elif report.passed:
        status = "ok"
    else:
        # 非 critical 的轻度不达标仍算 ok（Agent 读 quality_report 决定）
        status = "ok"

    if ctx.pages_fallback > 0:
        ctx.warnings.append(f"PAGES_FALLBACK_COUNT:{ctx.pages_fallback}")
    if ctx.budget.exhausted():
        ctx.warnings.append("BUDGET_EXHAUSTED")

    # 不再保留 events 引用关系问题：直接使用 ctx.events
    return SkillResult(
        status=status,
        output_md_path=ctx.md_path,
        assets_dir=ctx.assets_dir,
        report_path=ctx.report_path,
        quality_report=report,
        capabilities_used=caps.used(),
        tier=caps.tier,
        warnings=list(ctx.warnings),
        elapsed_seconds=round(elapsed, 3),
        pages_total=ctx.pages_total,
        pages_fallback=ctx.pages_fallback,
        trace_id=ctx.trace_id,
        # 保留对 ctx.events 的活引用，entry 层在 pipeline.run 返回后仍可 emit
        # 新事件（如 pipeline_end），result.events 自动可见（ADR-005）。
        events=ctx.events if ctx.options.include_events else [],
        stage_timings=dict(ctx.stage_timings),
    )


# ---------------------------------------------------------------------------
# 序列化辅助
# ---------------------------------------------------------------------------


def _report_to_dict(report: QualityReport) -> dict:
    return {
        "passed": report.passed,
        "score": report.score,
        "threshold": report.threshold,
        "issues": [asdict(i) for i in report.issues],
        "retry_plan": [asdict(a) for a in report.retry_plan],
        "per_page_scores": report.per_page_scores,
    }
