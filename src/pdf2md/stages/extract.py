"""
pdf2md.stages.extract — 单页提取（文本 / OCR / 图片 / 表格 / 公式 / 兜底）

按开发手册 §4.1 的 section 组织：
  A: 公共辅助
  B: 文本提取（原生 + OCR）
  C: 图片提取（原图 + 区域截图兜底）
  D: 表格提取（Markdown 表格 + 表格截图兜底）
  E: 公式提取（formula_text + formula_image 兜底）
  F: 整页兜底
  G: 顶层 run()

本 Stage 只做页内提取与降级；跨页排序、页眉页脚过滤和 Markdown 渲染在 compose/ordering 完成。
"""
from __future__ import annotations

import time
from typing import TYPE_CHECKING

from pdf2md.core.models import (
    BlockType,
    DocumentProfile,
    LayoutBlock,
    PageResult,
    make_block_id,
)
from pdf2md.observability import emit

if TYPE_CHECKING:
    from pdf2md.core.models import TaskContext

# =============================================================
# Section A: 公共辅助
# =============================================================


def _soft_timeout_exceeded(ctx: "TaskContext", t0: float) -> bool:
    return (time.monotonic() - t0) >= ctx.options.soft_timeout_seconds


def _hard_timeout_exceeded(ctx: "TaskContext", t0: float) -> bool:
    return (time.monotonic() - t0) >= ctx.options.max_seconds_per_page


import re

_HEADING_KEYWORDS = (
    "abstract",
    "introduction",
    "conclusion",
    "references",
    "acknowledgement",
    "acknowledgements",
    "methodology",
    "method",
    "results",
    "discussion",
    "related work",
)

_HEADING_NUMBERED = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s+\S|chapter\s+\d+|section\s+\d+|第[一二三四五六七八九十百零\d]+[章节篇])",
    re.IGNORECASE,
)


def _heading_guess(text: str, size_hint: float | None = None) -> bool:
    """判断文本块是否像标题。

    规则（任一命中即视为 heading）：
      1. 短文本（<= 80 字符）且不含换行；且符合以下任一：
         - 以常见章节关键词开头（abstract/conclusion/…）；
         - 匹配编号模式（1. / 1.1 / 第三章 / Chapter 1 / Section 2）；
         - 全大写字母且包含 ≥ 2 个单词；
    """
    t = text.strip()
    if not t or "\n" in t:
        return False
    if len(t) > 80:
        return False
    low = t.lower()
    if any(low.startswith(k) for k in _HEADING_KEYWORDS):
        return True
    if _HEADING_NUMBERED.match(t):
        return True
    # 全大写的短标题（至少两个词）
    words = t.split()
    if len(words) >= 2 and all(w.isupper() for w in words if any(c.isalpha() for c in w)):
        return True
    return False


# =============================================================
# Section B: 文本提取
# =============================================================


def _extract_native_text(
    ctx: "TaskContext", doc, page_index: int, seq_start: int = 0
) -> tuple[list[LayoutBlock], int]:
    from pdf2md.providers import pdf_pymupdf as _pdf

    raw_blocks = _pdf.extract_text_blocks(doc, page_index)
    # 计算本页 size 中位数，作为"正文字号"基准
    sizes = [rb["size_avg"] for rb in raw_blocks if rb.get("size_avg", 0) > 0]
    median_size = 0.0
    if sizes:
        sorted_sizes = sorted(sizes)
        median_size = sorted_sizes[len(sorted_sizes) // 2]

    blocks: list[LayoutBlock] = []
    seq = seq_start
    for tb in raw_blocks:
        text = tb["text"]
        is_large = median_size > 0 and tb.get("size_max", 0) >= median_size * 1.3
        is_bold = bool(tb.get("is_bold"))
        # "大字号 + 加粗 + 短文本" 叠加启发式：比 docs/05 §7 中的关键词白名单更通用
        heading_by_style = is_large and is_bold and len(text.strip()) <= 100
        btype: BlockType = (
            "heading"
            if (_heading_guess(text) or heading_by_style)
            else "text"
        )
        blocks.append(
            LayoutBlock(
                page_index=page_index,
                block_id=make_block_id(page_index, seq),
                block_type=btype,
                bbox=tb["bbox"],
                content=text,
                source="native",
                metadata={
                    "font": tb.get("font", ""),
                    "size_avg": tb.get("size_avg", 0.0),
                    "size_max": tb.get("size_max", 0.0),
                    "is_bold": is_bold,
                    "is_italic": bool(tb.get("is_italic")),
                },
            )
        )
        seq += 1
    return blocks, seq


def _extract_ocr_text(
    ctx: "TaskContext", doc, page_index: int, seq_start: int
) -> tuple[list[LayoutBlock], int]:
    """渲染页面 → pytesseract → LayoutBlock(source='ocr')。

    仅在 capabilities.has_tesseract=True 时被调用；否则返回空。
    像素坐标转回 PDF 坐标：scale = 72/dpi。
    """
    caps = ctx.capabilities
    if caps is None or not caps.has_tesseract:
        return [], seq_start

    from pdf2md.providers import ocr_tesseract as _ocr
    from pdf2md.providers import pdf_pymupdf as _pdf

    if not _ocr.AVAILABLE:
        return [], seq_start

    dpi = ctx.options.render_dpi
    try:
        png = _pdf.render_page_png(doc, page_index, dpi=dpi)
    except Exception as e:
        emit(
            ctx,
            "provider_error",
            "extract",
            level="warn",
            page_index=page_index,
            provider="pdf_pymupdf.render_page_png",
            error=str(e),
        )
        return [], seq_start

    lines = _ocr.recognize(png, lang="eng+chi_sim")
    if not lines:
        return [], seq_start

    scale = 72.0 / float(dpi)  # pixel → PDF unit
    blocks: list[LayoutBlock] = []
    seq = seq_start
    for line in lines:
        x0, y0, x1, y1 = line["bbox"]
        pdf_bbox = (x0 * scale, y0 * scale, x1 * scale, y1 * scale)
        text = line["text"]
        btype: BlockType = "heading" if _heading_guess(text) else "text"
        blocks.append(
            LayoutBlock(
                page_index=page_index,
                block_id=make_block_id(page_index, seq),
                block_type=btype,
                bbox=pdf_bbox,
                content=text,
                confidence=line.get("confidence", 0.0),
                source="ocr",
            )
        )
        seq += 1
    return blocks, seq


# =============================================================
# Section C: 图片提取
# =============================================================


def _extract_images(
    ctx: "TaskContext", doc, page_index: int, seq_start: int
) -> tuple[list[LayoutBlock], int]:
    """图片提取三档（docs/01 §4.4）：
       原图 bytes 保存 → 失败则按 bbox 区域截图 → 依旧失败则跳过（整页 fallback 由 run 兜）。
    """
    from pdf2md.providers import pdf_pymupdf as _pdf

    assert ctx.asset_manager is not None
    blocks: list[LayoutBlock] = []
    seq = seq_start
    try:
        imgs = _pdf.extract_images(doc, page_index)
    except Exception as e:
        emit(
            ctx,
            "provider_error",
            "extract",
            level="warn",
            page_index=page_index,
            provider="pdf_pymupdf",
            error=str(e),
        )
        imgs = []

    for i, im in enumerate(imgs):
        rel: str | None = None
        source: str = "native"

        # 1) 原图保存
        try:
            rel = ctx.asset_manager.save_image(
                page_index=page_index,
                seq=i + 1,
                image_bytes=im["bytes"],
                kind="img",
            )
        except Exception as e:
            emit(
                ctx,
                "provider_error",
                "extract",
                level="warn",
                page_index=page_index,
                provider="asset_manager",
                error=str(e),
            )

        # 2) 原图失败 → 区域截图兜底
        if rel is None:
            try:
                png = _pdf.render_clip_png(
                    doc, page_index, im["bbox"], dpi=ctx.options.render_dpi
                )
                rel = ctx.asset_manager.save_image(
                    page_index=page_index,
                    seq=i + 1,
                    image_bytes=png,
                    kind="img",
                )
                source = "cropped"
                emit(
                    ctx,
                    "degraded",
                    "fallback",
                    level="warn",
                    page_index=page_index,
                    **{
                        "from": "image_native",
                        "to": "image_crop",
                        "reason": "native_extract_failed",
                    },
                )
            except Exception as e:
                emit(
                    ctx,
                    "provider_error",
                    "extract",
                    level="warn",
                    page_index=page_index,
                    provider="image_crop",
                    error=str(e),
                )
                continue  # 两种都失败 → 本图放弃

        blocks.append(
            LayoutBlock(
                page_index=page_index,
                block_id=make_block_id(page_index, seq),
                block_type="image",
                bbox=im["bbox"],
                asset_path=rel,
                source=source,
            )
        )
        seq += 1
    return blocks, seq


# =============================================================
# Section D: 表格
# =============================================================


def _extract_tables(
    ctx: "TaskContext", doc, page_index: int, seq_start: int
) -> tuple[list[LayoutBlock], int]:
    """S2：pdfplumber 提取 → 可靠则 table_md，不可靠则 table_image 兜底。"""
    caps = ctx.capabilities
    if (
        caps is None
        or not caps.has_pdfplumber
        or not ctx.options.enable_table_structure
    ):
        return [], seq_start

    from pdf2md.providers import pdf_pymupdf as _pdf
    from pdf2md.providers import table_pdfplumber as _tab

    tables = _tab.extract_tables(ctx.pdf_path, page_index)
    if not tables:
        return [], seq_start

    assert ctx.asset_manager is not None
    blocks: list[LayoutBlock] = []
    seq = seq_start

    for idx, t in enumerate(tables, start=1):
        bbox = t["bbox"]
        if _tab.is_reliable(t):
            md = _tab.to_markdown(t)
            blocks.append(
                LayoutBlock(
                    page_index=page_index,
                    block_id=make_block_id(page_index, seq),
                    block_type="table_md",
                    bbox=bbox,
                    markdown=md,
                    source="native",
                    metadata={"n_rows": t["n_rows"], "n_cols": t["n_cols"]},
                )
            )
            seq += 1
        else:
            # 不可靠 → 截图兜底
            try:
                page = doc.load_page(page_index)
                import fitz  # type: ignore

                clip = fitz.Rect(*bbox)
                zoom = ctx.options.render_dpi / 72.0
                mat = fitz.Matrix(zoom, zoom)
                pix = page.get_pixmap(matrix=mat, clip=clip, alpha=False)
                png = pix.tobytes("png")
                rel = ctx.asset_manager.save_image(
                    page_index=page_index, seq=idx, image_bytes=png, kind="table"
                )
                blocks.append(
                    LayoutBlock(
                        page_index=page_index,
                        block_id=make_block_id(page_index, seq),
                        block_type="table_image",
                        bbox=bbox,
                        asset_path=rel,
                        source="cropped",
                    )
                )
                seq += 1
                emit(
                    ctx,
                    "degraded",
                    "fallback",
                    level="warn",
                    page_index=page_index,
                    **{
                        "from": "table_md",
                        "to": "table_image",
                        "reason": "low_confidence",
                    },
                )
            except Exception as e:
                emit(
                    ctx,
                    "provider_error",
                    "extract",
                    level="warn",
                    page_index=page_index,
                    provider="table_crop",
                    error=str(e),
                )
                continue

    return blocks, seq


# =============================================================
# Section E: 公式
# =============================================================


# 常见数学 Unicode 符号
_MATH_CHARS = set(
    "∑∏∫∮√∞±×÷≤≥≠≈≡≅⊂⊃⊆⊇∈∉∩∪∀∃∂∇°⁰¹²³⁴⁵⁶⁷⁸⁹"
    "αβγδεζηθικλμνξοπρστυφχψωΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ"
    "ℝℕℤℚℂℵ⟨⟩∥∑∏"
)
# ASCII 符号中强提示公式的（同等权重）
_MATH_ASCII = set("=+*/^_{}\\$")


def _formula_signal(text: str) -> float:
    """返回 0~1 之间的"公式可能性"分数。

    规则：
      - 数学 Unicode 符号密度越高越像公式；
      - 行短且含 = 或 LaTeX 转义（\\frac、\\sum 等）视为强信号；
      - 全字母长文本视为非公式（分数拉低）。
    """
    t = text.strip()
    if not t or len(t) < 2:
        return 0.0
    n = len(t)
    math_hits = sum(1 for c in t if c in _MATH_CHARS) + sum(
        1 for c in t if c in _MATH_ASCII
    )
    density = math_hits / n

    latex_hint = 0.0
    low = t.lower()
    if "\\frac" in low or "\\sum" in low or "\\int" in low or "\\sqrt" in low:
        latex_hint = 0.4

    # 等号 + 短文本
    eq_hint = 0.0
    if "=" in t and n < 80:
        eq_hint = 0.15

    # 全字母比例过高 → 拉低
    letters = sum(1 for c in t if c.isalpha())
    letter_ratio = letters / n
    penalty = 0.0
    if letter_ratio > 0.7 and density < 0.05:
        penalty = 0.6

    score = min(1.0, density * 3.0 + latex_hint + eq_hint - penalty)
    return max(0.0, score)


def _extract_formulas(
    ctx: "TaskContext", doc, page_index: int, seq_start: int
) -> tuple[list[LayoutBlock], int]:
    """S3：从已提取的 native 文本中识别公式候选。

    本函数需要在 `_extract_native_text` 之后调用，但当前 pipeline 的节点是
    并行 extract。为避免重复解析，这里直接对本页原生文本块做判定，命中后：
      - 普通公式：转为 formula_text（保留原文）；
      - 复杂公式（多换行 + 超高密度）：截图为 formula_image。

    注意：本函数会 **替换** 原 text 块为 formula 块，所以返回一个
    "替换映射"给调用方。因 extract.run 内部是先收集 text_blocks 再扩展，
    这里采用"追加 formula 块并标记原 text 块 metadata['_shadowed']=True"
    的方式，compose 阶段再去重。
    """
    caps = ctx.capabilities
    if not ctx.options.enable_formula_crop and (caps is None or not caps.has_pymupdf):
        return [], seq_start

    from pdf2md.providers import pdf_pymupdf as _pdf

    # 需要再次取 text_blocks（开销可接受；也可以从 pipeline 传入，但保持 Stage 接口稳定）
    try:
        text_blocks = _pdf.extract_text_blocks(doc, page_index)
    except Exception:
        return [], seq_start

    if not text_blocks:
        return [], seq_start

    assert ctx.asset_manager is not None
    blocks: list[LayoutBlock] = []
    seq = seq_start
    threshold = 0.45

    for idx, tb in enumerate(text_blocks, start=1):
        text = tb["text"]
        score = _formula_signal(text)
        if score < threshold:
            continue

        bbox = tb["bbox"]
        # 复杂信号：多换行 + 非常高密度 → 截图兜底
        complex_signal = ("\n" in text) and score >= 0.8
        if complex_signal and ctx.options.enable_formula_crop:
            try:
                page = doc.load_page(page_index)
                import fitz  # type: ignore

                clip = fitz.Rect(*bbox)
                zoom = ctx.options.render_dpi / 72.0
                mat = fitz.Matrix(zoom, zoom)
                pix = page.get_pixmap(matrix=mat, clip=clip, alpha=False)
                png = pix.tobytes("png")
                rel = ctx.asset_manager.save_image(
                    page_index=page_index, seq=idx, image_bytes=png, kind="formula"
                )
                blocks.append(
                    LayoutBlock(
                        page_index=page_index,
                        block_id=make_block_id(page_index, seq),
                        block_type="formula_image",
                        bbox=bbox,
                        asset_path=rel,
                        source="cropped",
                        metadata={"shadows_text": text[:60]},
                    )
                )
                seq += 1
                emit(
                    ctx,
                    "degraded",
                    "fallback",
                    level="warn",
                    page_index=page_index,
                    **{
                        "from": "formula_text",
                        "to": "formula_image",
                        "reason": "complex_formula",
                    },
                )
            except Exception as e:
                emit(
                    ctx,
                    "provider_error",
                    "extract",
                    level="warn",
                    page_index=page_index,
                    provider="formula_crop",
                    error=str(e),
                )
                # 退化为 formula_text
                blocks.append(
                    LayoutBlock(
                        page_index=page_index,
                        block_id=make_block_id(page_index, seq),
                        block_type="formula_text",
                        bbox=bbox,
                        content=text,
                        source="native",
                    )
                )
                seq += 1
        else:
            blocks.append(
                LayoutBlock(
                    page_index=page_index,
                    block_id=make_block_id(page_index, seq),
                    block_type="formula_text",
                    bbox=bbox,
                    content=text,
                    source="native",
                    metadata={"formula_score": round(score, 3)},
                )
            )
            seq += 1

    return blocks, seq


# =============================================================
# Section F: 整页兜底
# =============================================================


def _fullpage_fallback(
    ctx: "TaskContext", doc, page_index: int, reason: str
) -> PageResult:
    from pdf2md.providers import pdf_pymupdf as _pdf

    t0 = time.monotonic()
    assert ctx.asset_manager is not None
    dpi = ctx.options.fallback_render_dpi
    blocks: list[LayoutBlock] = []
    try:
        png = _pdf.render_page_png(doc, page_index, dpi=dpi)
        rel = ctx.asset_manager.save_image(
            page_index=page_index, seq=1, image_bytes=png, kind="fullpage"
        )
        bbox = _pdf.get_page_bbox(doc, page_index)
        blocks.append(
            LayoutBlock(
                page_index=page_index,
                block_id=make_block_id(page_index, 0),
                block_type="page_fallback",
                bbox=bbox,
                asset_path=rel,
                source="fallback",
                metadata={"reason": reason},
            )
        )
        emit(
            ctx,
            "degraded",
            "fallback",
            level="warn",
            page_index=page_index,
            **{"from": "native", "to": "page_fallback", "reason": reason},
        )
    except Exception as e:
        emit(
            ctx,
            "provider_error",
            "extract",
            level="error",
            page_index=page_index,
            provider="pdf_pymupdf.render_page_png",
            error=str(e),
        )

    return PageResult(
        page_index=page_index,
        blocks=blocks,
        elapsed_seconds=time.monotonic() - t0,
        strategy="full_fallback",
        warnings=[f"fullpage_fallback: {reason}"],
    )


# =============================================================
# Section G: 顶层入口
# =============================================================


def run(
    ctx: "TaskContext",
    page_index: int,
    profile: DocumentProfile,
    doc=None,
) -> PageResult:
    """单页提取。

    若 ``doc`` 为 None，则本函数自己 open/close（用于单独调用/测试）；
    否则复用调用方传入的已打开句柄（pipeline 批量处理的常规路径）。
    """
    from pdf2md.providers import pdf_pymupdf as _pdf

    t0 = time.monotonic()
    own_doc = doc is None
    if own_doc:
        doc = _pdf.open_document(ctx.pdf_path)
    try:
        # 任务级预算耗尽：直接兜底
        if ctx.budget.exhausted():
            return _fullpage_fallback(
                ctx, doc, page_index, reason="budget_exhausted_before_extract"
            )

        blocks: list[LayoutBlock] = []
        seq = 0

        # B: 文本（原生 → 不足时 OCR 补齐）
        text_blocks, seq = _extract_native_text(ctx, doc, page_index, seq)
        blocks.extend(text_blocks)

        need_ocr = (
            ctx.options.enable_ocr
            and ctx.capabilities is not None
            and ctx.capabilities.has_tesseract
            and (len(text_blocks) == 0 or profile.is_scanned_majority)
        )
        ocr_used = False
        if need_ocr:
            ocr_blocks, seq = _extract_ocr_text(ctx, doc, page_index, seq)
            if ocr_blocks:
                ocr_used = True
                blocks.extend(ocr_blocks)

        if _hard_timeout_exceeded(ctx, t0):
            emit(
                ctx,
                "page_timeout",
                "extract",
                level="warn",
                page_index=page_index,
                soft_or_hard="hard",
            )
            return _fullpage_fallback(ctx, doc, page_index, reason="page_hard_timeout")

        # 软超时：跳过图片等高成本步骤，直接返回已有文本
        soft_hit = _soft_timeout_exceeded(ctx, t0)
        if soft_hit:
            emit(
                ctx,
                "page_timeout",
                "extract",
                level="warn",
                page_index=page_index,
                soft_or_hard="soft",
            )
        else:
            # C: 图片
            img_blocks, seq = _extract_images(ctx, doc, page_index, seq)
            blocks.extend(img_blocks)

            # D / E: 表格与公式
            t_blocks, seq = _extract_tables(ctx, doc, page_index, seq)
            blocks.extend(t_blocks)
            f_blocks, seq = _extract_formulas(ctx, doc, page_index, seq)
            blocks.extend(f_blocks)

        # 如果一整页什么都没提取出来 → 走兜底
        if not blocks:
            return _fullpage_fallback(ctx, doc, page_index, reason="empty_page_after_extract")

        strategy = "native+softtimeout" if soft_hit else ("native+ocr" if ocr_used else "native")
        return PageResult(
            page_index=page_index,
            blocks=blocks,
            elapsed_seconds=time.monotonic() - t0,
            strategy=strategy,
        )
    except Exception as e:
        emit(
            ctx,
            "provider_error",
            "extract",
            level="error",
            page_index=page_index,
            provider="pipeline",
            error=str(e),
        )
        return _fullpage_fallback(ctx, doc, page_index, reason=f"extract_error:{type(e).__name__}")
    finally:
        if own_doc:
            _pdf.close_document(doc)
