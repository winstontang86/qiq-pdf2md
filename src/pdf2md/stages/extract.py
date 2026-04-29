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


_PSEUDOCODE_LINE = re.compile(r"^\s*\d{1,3}:\s")


def _merge_pseudocode_blocks(blocks: list[LayoutBlock], page_index: int) -> list[LayoutBlock]:
    """把"连续 ≥ 3 个以 `<数字>:` 开头的 text 块"合并成一个 code_block。

    规则（E 方案）：
      - 扫描按 y 近邻排序的 text/heading 块（不含 image/table/formula）；
      - 以连续性为分组依据，若一组里至少 3 个命中 _PSEUDOCODE_LINE，整组（包括组内未命中但夹在中间的行）合并为 code_block；
      - block_id 复用第一个块的；bbox 取外接矩形；content 用 "\n" 拼接；
      - 其他块保持不变。
    """
    if not blocks:
        return blocks

    # 按 y0 排序便于识别连续行
    indexed = list(enumerate(blocks))
    ordered = sorted(indexed, key=lambda kv: (kv[1].bbox[1], kv[1].bbox[0]))

    kept: list[LayoutBlock | None] = [b for b in blocks]

    i = 0
    while i < len(ordered):
        orig_idx, b = ordered[i]
        if b.block_type not in ("text", "heading"):
            i += 1
            continue
        txt = (b.content or "").strip()
        if not _PSEUDOCODE_LINE.match(txt.split("\n", 1)[0]):
            i += 1
            continue
        # 向后找连续命中组（允许中间夹 1-2 个非命中行，如注释或 for/end）
        group = [(orig_idx, b)]
        j = i + 1
        while j < len(ordered):
            oj, bj = ordered[j]
            if bj.block_type not in ("text", "heading"):
                break
            tj = (bj.content or "").strip()
            first_line = tj.split("\n", 1)[0]
            # 允许：命中行号格式，或 'for ... do' / 'end for' / 'Require:' / 'Ensure:' 等
            if _PSEUDOCODE_LINE.match(first_line) or first_line.lower().startswith(
                ("for ", "end for", "end if", "end while", "while ", "if ", "require:", "ensure:", "return ", "output ")
            ):
                group.append((oj, bj))
                j += 1
                continue
            break
        hits = sum(
            1 for _, g in group if _PSEUDOCODE_LINE.match((g.content or "").strip().split("\n", 1)[0])
        )
        if hits >= 3 and len(group) >= 3:
            # 合并
            x0 = min(g.bbox[0] for _, g in group)
            y0 = min(g.bbox[1] for _, g in group)
            x1 = max(g.bbox[2] for _, g in group)
            y1 = max(g.bbox[3] for _, g in group)
            merged_text = "\n".join((g.content or "").strip() for _, g in group)
            first_oidx = group[0][0]
            first = blocks[first_oidx]
            kept[first_oidx] = LayoutBlock(
                page_index=first.page_index,
                block_id=first.block_id,
                block_type="code_block",
                bbox=(x0, y0, x1, y1),
                content=merged_text,
                source=first.source,
            )
            for oj, _ in group[1:]:
                kept[oj] = None
            i = j
        else:
            i += 1

    return [b for b in kept if b is not None]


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
    """图片提取（V2.4 保真优先）。

    默认走 **FigureRegion 统一通道**（B 方案）：
      把位图 (get_images) 与矢量 (get_drawings) 合并到同一套聚类，
      相邻 (gap<=40pt) 的组件合并成一个"图区域"。

    图片质量门控（image_strategy="auto_quality_gate"，默认）：
      - 单张纯位图 + 原图字节存在：优先保留原图；再做尺寸 / 面积 / 保存成功性检查；
        通过则 source="native_image"，不通过则退回区域截图，source="fallback_crop"。
      - 复合区域 / 矢量图 / 多位图：直接区域截图，source="region_crop"
        （仅含矢量的区域仍标记 "vector_crop"，保留 compose 阶段的 shadow 去重语义）。

    其它 image_strategy：
      - "crop_only"：一律区域截图；
      - "native_only"：强行保留原图（失败仍会退为截图）。

    若 `enable_figure_regions=False`，回退到旧路径（原图 + 矢量聚类各自输出）。
    """
    if getattr(ctx.options, "enable_figure_regions", True):
        return _extract_images_regions(ctx, doc, page_index, seq_start)
    return _extract_images_legacy(ctx, doc, page_index, seq_start)


def _evaluate_image_quality(
    ctx: "TaskContext",
    doc,
    page_index: int,
    region: dict,
    asset_rel_path: str | None,
) -> tuple[bool, float, str]:
    """评估原生图片提取质量。

    规则（任一失败即不通过）：
      - asset_rel_path 必须存在；
      - 资产文件非空，大小 >= 256 字节；
      - bbox 面积占页面比例 >= options.image_min_area_ratio；
      - bbox 合法（x1 > x0 and y1 > y0）。
    返回 (passed, score, reason)，score 取 [0,1]。
    """
    import os

    from pdf2md.providers import pdf_pymupdf as _pdf

    bbox = region.get("bbox") or (0.0, 0.0, 0.0, 0.0)
    x0, y0, x1, y1 = bbox
    if not (x1 > x0 and y1 > y0):
        return False, 0.0, "invalid_bbox"

    if not asset_rel_path:
        return False, 0.0, "asset_not_saved"

    assert ctx.asset_manager is not None
    abs_path = os.path.join(ctx.assets_dir, asset_rel_path)
    if not os.path.exists(abs_path):
        return False, 0.0, "asset_missing"
    try:
        size = os.path.getsize(abs_path)
    except OSError:
        return False, 0.0, "asset_unreadable"
    if size < 256:
        return False, 0.2, "asset_too_small"

    try:
        page_bbox = _pdf.get_page_bbox(doc, page_index)
    except Exception:
        page_bbox = None
    area_ratio = 1.0
    if page_bbox is not None:
        pw = max(1.0, page_bbox[2] - page_bbox[0])
        ph = max(1.0, page_bbox[3] - page_bbox[1])
        area_ratio = max(0.0, (x1 - x0) * (y1 - y0) / (pw * ph))

    min_ratio = getattr(ctx.options, "image_min_area_ratio", 0.002)
    if area_ratio < min_ratio:
        return False, 0.3, f"area_ratio_below_{min_ratio}"

    # 综合打分：基础分 0.6 + 面积比例加成 + 资产体积加成
    score = 0.6 + min(0.3, area_ratio * 10.0) + min(0.1, size / 1_000_000.0)
    score = float(min(1.0, score))
    threshold = getattr(ctx.options, "image_quality_threshold", 0.85)
    if score < threshold:
        return False, score, f"score_below_{threshold}"
    return True, score, "ok"


def _extract_images_regions(
    ctx: "TaskContext", doc, page_index: int, seq_start: int
) -> tuple[list[LayoutBlock], int]:
    """FigureRegion 通道：位图 + 矢量统一聚合后整块输出。

    V2.4 改动：
      - 引入 image_strategy 控制原图/截图优先级；
      - 单张纯位图走原图路径后，通过质量门控决定是否保留；
      - 区域截图默认 DPI 由 options.figure_render_dpi 控制。
    """
    from pdf2md.providers import pdf_pymupdf as _pdf

    assert ctx.asset_manager is not None
    blocks: list[LayoutBlock] = []
    seq = seq_start

    try:
        regions = _pdf.extract_figure_regions(doc, page_index)
    except Exception as e:
        emit(
            ctx,
            "provider_error",
            "extract",
            level="warn",
            page_index=page_index,
            provider="pdf_pymupdf.extract_figure_regions",
            error=str(e),
        )
        regions = []

    strategy = getattr(ctx.options, "image_strategy", "auto_quality_gate")
    figure_dpi = getattr(ctx.options, "figure_render_dpi", ctx.options.render_dpi)

    for i, reg in enumerate(regions, start=1):
        bbox = reg["bbox"]
        rel: str | None = None
        source: str = "native_image"
        asset_mode: str = "region_crop"
        quality_score: float = 1.0
        fallback_reason: str | None = None

        is_pure_single_raster = bool(
            reg.get("raw_image_bytes")
            and not reg["has_vector"]
            and reg["raster_count"] == 1
        )

        # 1) 先尝试保留原图（仅纯单张位图，且策略允许）
        if strategy != "crop_only" and is_pure_single_raster:
            try:
                rel = ctx.asset_manager.save_image(
                    page_index=page_index,
                    seq=i,
                    image_bytes=reg["raw_image_bytes"],
                    kind="img",
                )
            except Exception:
                rel = None

            if rel is not None and strategy == "auto_quality_gate":
                passed, score, reason = _evaluate_image_quality(
                    ctx, doc, page_index, reg, rel
                )
                quality_score = score
                if not passed:
                    rel = None  # 清掉原图结果；进入 fallback 截图分支
                    fallback_reason = reason
                    emit(
                        ctx,
                        "degraded",
                        "fallback",
                        level="info",
                        page_index=page_index,
                        **{
                            "from": "native_image",
                            "to": "fallback_crop",
                            "reason": reason,
                            "score": round(score, 3),
                        },
                    )
                else:
                    asset_mode = "native_image"
                    source = "native_image"

        # 2) 复合区域 / 矢量 / 多位图 / 原图被退回：统一区域截图
        if rel is None:
            try:
                png = _pdf.render_clip_png(
                    doc, page_index, bbox, dpi=figure_dpi
                )
                rel = ctx.asset_manager.save_image(
                    page_index=page_index,
                    seq=i,
                    image_bytes=png,
                    kind="figure",
                )
                if reg["has_vector"] or reg["drawing_count"] > 0:
                    # 仅含矢量/矢量+位图的复合区域：compose 需要 shadow 去重语义
                    source = "vector_crop"
                    asset_mode = "region_crop"
                else:
                    # 多位图组合或原图退回：标记为 fallback_crop
                    source = "fallback_crop" if fallback_reason else "region_crop"
                    asset_mode = "region_crop"
                emit(
                    ctx,
                    "degraded",
                    "fallback",
                    level="info",
                    page_index=page_index,
                    **{
                        "from": "figure_region",
                        "to": "image_crop",
                        "reason": fallback_reason or "composite_region",
                        "has_raster": reg["has_raster"],
                        "has_vector": reg["has_vector"],
                        "drawing_count": reg["drawing_count"],
                    },
                )
            except Exception as e:
                emit(
                    ctx,
                    "provider_error",
                    "extract",
                    level="warn",
                    page_index=page_index,
                    provider="figure_region_crop",
                    error=str(e),
                )
                continue

        blocks.append(
            LayoutBlock(
                page_index=page_index,
                block_id=make_block_id(page_index, seq),
                block_type="image",
                bbox=bbox,
                asset_path=rel,
                source=source,
                metadata={
                    "has_raster": reg["has_raster"],
                    "has_vector": reg["has_vector"],
                    "drawing_count": reg["drawing_count"],
                    "raster_count": reg["raster_count"],
                    "asset_mode": asset_mode,
                    "quality_score": round(quality_score, 3),
                    "fallback_reason": fallback_reason,
                },
            )
        )
        seq += 1

    return blocks, seq


def _extract_images_legacy(
    ctx: "TaskContext", doc, page_index: int, seq_start: int
) -> tuple[list[LayoutBlock], int]:
    """旧路径：原图 + 矢量聚类各自输出。保留作为 enable_figure_regions=False 的回退。"""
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
        try:
            rel = ctx.asset_manager.save_image(
                page_index=page_index,
                seq=i + 1,
                image_bytes=im["bytes"],
                kind="img",
            )
        except Exception:
            rel = None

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
            except Exception:
                continue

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

    if getattr(ctx.options, "enable_vector_figure_crop", True):
        try:
            figures = _pdf.extract_vector_figures(doc, page_index)
        except Exception:
            figures = []
        existing_bboxes = [b.bbox for b in blocks if b.block_type == "image"]

        def _overlaps(a, b) -> bool:
            return not (a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1])

        for fi, fig in enumerate(figures, start=1):
            bbox = fig["bbox"]
            if any(_overlaps(bbox, eb) for eb in existing_bboxes):
                continue
            try:
                png = _pdf.render_clip_png(doc, page_index, bbox, dpi=ctx.options.render_dpi)
                rel = ctx.asset_manager.save_image(
                    page_index=page_index,
                    seq=len(existing_bboxes) + fi,
                    image_bytes=png,
                    kind="figure",
                )
            except Exception:
                continue
            blocks.append(
                LayoutBlock(
                    page_index=page_index,
                    block_id=make_block_id(page_index, seq),
                    block_type="image",
                    bbox=bbox,
                    asset_path=rel,
                    source="vector_crop",
                    metadata={"drawing_count": fig["drawing_count"]},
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
    """表格提取（V2.4 · image-only）：只定位表格区域并截图输出。

    架构决策：表格统一以 `table_image` 形式插入 Markdown，不尝试 OCR 或重建
    Markdown/HTML 表格。原因是合并单元格、多层表头、脚注、数学符号等复杂结构
    强行转 Markdown 容易失真，甚至误导用户。

    流程：
      1. pdfplumber lines/text 策略定位表格 bbox（`table_pdfplumber.extract_tables`）；
      2. 成功定位后统一截图为 `table_image`（DPI 由 options.table_render_dpi 控制）；
      3. 若 pdfplumber 全部扑空，继续用数字密集文本簇启发式定位并截图；
      4. `options.table_strategy == "off"` 时直接返回空列表。
    """
    # 表格策略 off：一律不输出表格块（Agent 仅要正文时使用）
    if getattr(ctx.options, "table_strategy", "image_only") == "off":
        return [], seq_start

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
    assert ctx.asset_manager is not None
    blocks: list[LayoutBlock] = []
    seq = seq_start
    table_dpi = getattr(ctx.options, "table_render_dpi", ctx.options.render_dpi)

    def _crop_as_table(bbox, asset_seq: int, reason: str, metadata: dict | None = None) -> LayoutBlock | None:
        try:
            png = _pdf.render_clip_png(doc, page_index, bbox, dpi=table_dpi)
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
            return None
        try:
            rel = ctx.asset_manager.save_image(
                page_index=page_index, seq=asset_seq, image_bytes=png, kind="table"
            )
        except Exception as e:
            emit(
                ctx,
                "provider_error",
                "extract",
                level="warn",
                page_index=page_index,
                provider="asset_manager.save_table",
                error=str(e),
            )
            return None
        emit(
            ctx,
            "degraded",
            "fallback",
            level="info",
            page_index=page_index,
            **{"from": "table_region", "to": "table_image", "reason": reason},
        )
        table_metadata = dict(metadata or {})
        table_metadata.setdefault("strategy", "image_only")
        table_metadata.setdefault("region_source", reason)
        return LayoutBlock(
            page_index=page_index,
            block_id=make_block_id(page_index, seq + len(blocks)),
            block_type="table_image",
            bbox=tuple(bbox),
            asset_path=rel,
            source="cropped",
            metadata=table_metadata,
        )

    for idx, t in enumerate(tables, start=1):
        bbox = t["bbox"]
        block = _crop_as_table(
            bbox,
            idx,
            "detected_table_region",
            {
                "n_rows": t.get("n_rows"),
                "n_cols": t.get("n_cols"),
                "strategy": t.get("strategy"),
            },
        )
        if block is not None:
            blocks.append(block)

    # pdfplumber 全扑空 → 启发式"数字密集文本簇"
    if not blocks:
        try:
            text_blocks = _pdf.extract_text_blocks(doc, page_index)
        except Exception:
            text_blocks = []
        region = _tab.heuristic_table_region(text_blocks)
        if region is not None:
            block = _crop_as_table(
                region["bbox"],
                1,
                "heuristic_density",
                {"heuristic_count": region["count"]},
            )
            if block is not None:
                blocks.append(block)

    return blocks, seq_start + len(blocks)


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
        # 伪代码行（以 `<数字>:` 开头）不参与公式判定，避免把 Algorithm 某一行判成公式
        first_line = (text or "").strip().split("\n", 1)[0]
        if _PSEUDOCODE_LINE.match(first_line):
            continue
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
        # E 方案：识别伪代码块（如 Algorithm 1 的行号格式），合并到 code_block
        text_blocks = _merge_pseudocode_blocks(text_blocks, page_index)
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
