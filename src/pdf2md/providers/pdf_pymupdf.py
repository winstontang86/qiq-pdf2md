"""pdf2md.providers.pdf_pymupdf — PyMuPDF 封装（必选）。

提供：
- open_document / close_document
- render_page_png (bytes)
- extract_text_blocks  → list[dict{bbox, text, confidence, font}]
- extract_images       → list[dict{bbox, bytes, ext}]
- get_page_bbox        → (0, 0, width, height)
"""
from __future__ import annotations

from typing import Any

try:
    import fitz  # PyMuPDF
    AVAILABLE = True
except ImportError:  # pragma: no cover
    fitz = None  # type: ignore
    AVAILABLE = False


def open_document(pdf_path: str):
    if not AVAILABLE:
        raise RuntimeError("PyMuPDF (fitz) is required but not installed")
    return fitz.open(pdf_path)


def close_document(doc) -> None:
    try:
        doc.close()
    except Exception:
        pass


def get_page_count(doc) -> int:
    return int(doc.page_count)


def get_page_bbox(doc, page_index: int) -> tuple[float, float, float, float]:
    page = doc.load_page(page_index)
    rect = page.rect
    return (float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1))


def get_metadata(doc) -> dict:
    return dict(doc.metadata or {})


def render_page_png(doc, page_index: int, dpi: int = 200) -> bytes:
    page = doc.load_page(page_index)
    # 72 DPI 是 PDF 默认, zoom = dpi / 72
    zoom = dpi / 72.0
    mat = fitz.Matrix(zoom, zoom)
    pix = page.get_pixmap(matrix=mat, alpha=False)
    return pix.tobytes("png")


def render_clip_png(
    doc,
    page_index: int,
    bbox: tuple[float, float, float, float],
    dpi: int = 200,
) -> bytes:
    """按页面坐标 bbox 截图为 PNG。失败时抛异常交给调用方处理。"""
    page = doc.load_page(page_index)
    zoom = dpi / 72.0
    mat = fitz.Matrix(zoom, zoom)
    clip = fitz.Rect(*bbox)
    pix = page.get_pixmap(matrix=mat, clip=clip, alpha=False)
    return pix.tobytes("png")


def extract_text_blocks(doc, page_index: int) -> list[dict[str, Any]]:
    """返回文本块列表：[{bbox, text, font, size_avg, size_max, is_bold, is_italic}]。

    使用 page.get_text("dict")：
      dict → blocks[] → lines[] → spans[]；每个 span 自带 font/size/flags/bbox。
    本函数把同一文字块的 spans 聚合为一行合并文本，并统计字体信号。
    """
    page = doc.load_page(page_index)
    page_dict = page.get_text("dict") or {}
    out: list[dict[str, Any]] = []
    for block in page_dict.get("blocks", []) or []:
        if block.get("type", 1) != 0:
            continue
        bbox = block.get("bbox")
        if not bbox or len(bbox) != 4:
            continue
        lines = block.get("lines", []) or []
        if not lines:
            continue
        texts: list[str] = []
        sizes: list[float] = []
        font_counter: dict[str, int] = {}
        bold_hits = 0
        italic_hits = 0
        span_total = 0
        for line in lines:
            spans = line.get("spans", []) or []
            line_text_parts: list[str] = []
            for s in spans:
                t = s.get("text", "")
                if not t:
                    continue
                line_text_parts.append(t)
                sz = float(s.get("size", 0.0) or 0.0)
                if sz > 0:
                    sizes.append(sz)
                fnt = str(s.get("font", "") or "")
                if fnt:
                    font_counter[fnt] = font_counter.get(fnt, 0) + 1
                # PyMuPDF flags 位掩码：bit 4 (16) = bold, bit 1 (2) = italic
                flags = int(s.get("flags", 0) or 0)
                if flags & 16:
                    bold_hits += 1
                if flags & 2:
                    italic_hits += 1
                span_total += 1
            if line_text_parts:
                texts.append("".join(line_text_parts))
        full_text = "\n".join(texts).strip()
        if not full_text:
            continue
        font = max(font_counter, key=font_counter.get) if font_counter else ""
        size_avg = round(sum(sizes) / len(sizes), 2) if sizes else 0.0
        size_max = round(max(sizes), 2) if sizes else 0.0
        out.append(
            {
                "bbox": (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])),
                "text": full_text,
                "font": font,
                "size_avg": size_avg,
                "size_max": size_max,
                "is_bold": span_total > 0 and bold_hits / span_total >= 0.5,
                "is_italic": span_total > 0 and italic_hits / span_total >= 0.5,
            }
        )
    return out


def extract_images(doc, page_index: int) -> list[dict[str, Any]]:
    """返回内嵌图片：[{bbox, bytes, ext}]。S1 实现优先 get_images 路径。"""
    page = doc.load_page(page_index)
    out: list[dict[str, Any]] = []
    try:
        images = page.get_images(full=True) or []
    except Exception:
        images = []
    for img in images:
        xref = img[0]
        try:
            info = doc.extract_image(xref)
        except Exception:
            continue
        image_bytes = info.get("image")
        ext = info.get("ext", "png")
        if not image_bytes:
            continue
        # 取图片在页面的 bbox（可能多个位置引用同一 xref，取第一次）
        try:
            rects = page.get_image_rects(xref) or []
        except Exception:
            rects = []
        if rects:
            r = rects[0]
            bbox = (float(r.x0), float(r.y0), float(r.x1), float(r.y1))
        else:
            # 兜底给页面左上一个占位 bbox
            rect = page.rect
            bbox = (float(rect.x0), float(rect.y0), float(rect.x1), float(rect.y1))
        out.append({"bbox": bbox, "bytes": image_bytes, "ext": ext})
    return out


# ---------------------------------------------------------------------------
# 矢量图形检测（docs/01 §4.4 所谓"原始图片无法提取时，按照图片区域截图"）
# ---------------------------------------------------------------------------


def extract_vector_figures(
    doc,
    page_index: int,
    *,
    min_drawings: int = 8,
    merge_gap: float = 12.0,
    min_area: float = 2500.0,
    page_margin_ratio: float = 0.05,
) -> list[dict[str, Any]]:
    """将页面内相邻的矢量绘制聚合为候选"图表区域"。

    返回 [{bbox, drawing_count}]，bbox 为 PDF 坐标，供上层 render_clip_png 截图。

    算法（S5，启发式）：
      1. page.get_drawings() 取所有矢量路径的外接 bbox；
      2. 过滤：面积 < min_area / 0.01 页面面积 的噪声点剔除；
      3. 过滤 page margin（通常页眉页脚线）；
      4. 轴向合并：若两 bbox 在 x 或 y 方向距离 < merge_gap，合并为一组；
      5. 循环直到稳定；丢弃 drawing_count < min_drawings 的组；
      6. 返回每个 cluster 的 bbox + 元素数。
    """
    page = doc.load_page(page_index)
    try:
        drawings = page.get_drawings() or []
    except Exception:
        return []
    if not drawings:
        return []

    page_rect = page.rect
    page_w = float(page_rect.x1 - page_rect.x0)
    page_h = float(page_rect.y1 - page_rect.y0)
    if page_w <= 0 or page_h <= 0:
        return []

    top_margin = page_rect.y0 + page_h * page_margin_ratio
    bottom_margin = page_rect.y1 - page_h * page_margin_ratio

    boxes: list[list[float]] = []
    for d in drawings:
        r = d.get("rect")
        if r is None:
            continue
        try:
            x0, y0, x1, y1 = float(r.x0), float(r.y0), float(r.x1), float(r.y1)
        except Exception:
            continue
        if x1 <= x0 or y1 <= y0:
            continue
        area = (x1 - x0) * (y1 - y0)
        if area < min_area / 100.0:  # 极小的描点
            continue
        # 去除页眉页脚的孤立长直线
        if y1 <= top_margin or y0 >= bottom_margin:
            # 但允许大的绘制块（标题装饰线除外）
            if area < 1000.0:
                continue
        boxes.append([x0, y0, x1, y1, 1.0])

    if not boxes:
        return []

    def _intersects_expanded(a, b, gap):
        return not (
            a[2] + gap < b[0]
            or b[2] + gap < a[0]
            or a[3] + gap < b[1]
            or b[3] + gap < a[1]
        )

    # 迭代合并
    changed = True
    while changed:
        changed = False
        new_boxes: list[list[float]] = []
        used = [False] * len(boxes)
        for i, bi in enumerate(boxes):
            if used[i]:
                continue
            cx0, cy0, cx1, cy1, cnt = bi
            used[i] = True
            for j in range(i + 1, len(boxes)):
                if used[j]:
                    continue
                bj = boxes[j]
                if _intersects_expanded(
                    (cx0, cy0, cx1, cy1), (bj[0], bj[1], bj[2], bj[3]), merge_gap
                ):
                    cx0 = min(cx0, bj[0])
                    cy0 = min(cy0, bj[1])
                    cx1 = max(cx1, bj[2])
                    cy1 = max(cy1, bj[3])
                    cnt += bj[4]
                    used[j] = True
                    changed = True
            new_boxes.append([cx0, cy0, cx1, cy1, cnt])
        boxes = new_boxes

    out: list[dict[str, Any]] = []
    min_cluster_area = page_w * page_h * 0.005  # 占页面 0.5% 以上
    for x0, y0, x1, y1, cnt in boxes:
        if cnt < min_drawings:
            continue
        if (x1 - x0) * (y1 - y0) < min_cluster_area:
            continue
        # 稍微外扩 2pt 留白，避免截到描边
        pad = 2.0
        x0 = max(page_rect.x0, x0 - pad)
        y0 = max(page_rect.y0, y0 - pad)
        x1 = min(page_rect.x1, x1 + pad)
        y1 = min(page_rect.y1, y1 + pad)
        out.append(
            {
                "bbox": (float(x0), float(y0), float(x1), float(y1)),
                "drawing_count": int(cnt),
            }
        )
    return out


# ---------------------------------------------------------------------------
# FigureRegion 统一通道（B 方案）—— 替代 extract_images + extract_vector_figures
# 的分立行为，统一输出"整块图区域"
# ---------------------------------------------------------------------------


def extract_figure_regions(
    doc,
    page_index: int,
    *,
    merge_gap: float = 40.0,
    min_area_ratio: float = 0.005,
    page_margin_ratio: float = 0.04,
) -> list[dict[str, Any]]:
    """返回整合后的"图形区域"：包含位图和/或矢量绘制的 bbox 集合。

    返回 [{bbox, raw_image_bytes | None, has_raster, has_vector, drawing_count}]。
    - 若区域只含单张 raster 且没矢量元素 → raw_image_bytes 非空，调用方可保留原图；
    - 若含矢量或多 raster → raw_image_bytes=None，调用方必须整块截图。

    算法：
      1. 收集 (a) get_images 的 rect + xref 映射；(b) get_drawings 的 rect；
      2. 过滤 margin 内的细长装饰线、极小的描点；
      3. 以 merge_gap 做空间聚类（横纵双向），合并到稳定；
      4. 每个聚类保留 raster 计数 / vector 计数 / drawings 数；
      5. 丢掉 area < page * min_area_ratio 的小块；
      6. 返回外扩 2pt 的 bbox 列表。
    """
    page = doc.load_page(page_index)
    page_rect = page.rect
    page_w = float(page_rect.x1 - page_rect.x0)
    page_h = float(page_rect.y1 - page_rect.y0)
    if page_w <= 0 or page_h <= 0:
        return []

    top_margin = page_rect.y0 + page_h * page_margin_ratio
    bottom_margin = page_rect.y1 - page_h * page_margin_ratio

    # 每条记录 [x0, y0, x1, y1, has_raster, raster_xref, drawing_count]
    items: list[list] = []

    # 1) raster：get_images
    try:
        raster_list = page.get_images(full=True) or []
    except Exception:
        raster_list = []
    for img in raster_list:
        xref = img[0]
        try:
            rects = page.get_image_rects(xref) or []
        except Exception:
            rects = []
        for r in rects:
            x0, y0, x1, y1 = float(r.x0), float(r.y0), float(r.x1), float(r.y1)
            if x1 <= x0 or y1 <= y0:
                continue
            items.append([x0, y0, x1, y1, True, xref, 0])

    # 2) vector：get_drawings
    try:
        drawings = page.get_drawings() or []
    except Exception:
        drawings = []
    for d in drawings:
        r = d.get("rect")
        if r is None:
            continue
        try:
            x0, y0, x1, y1 = float(r.x0), float(r.y0), float(r.x1), float(r.y1)
        except Exception:
            continue
        if x1 <= x0 or y1 <= y0:
            continue
        area = (x1 - x0) * (y1 - y0)
        # 丢描点
        if area < 16.0:
            continue
        # 页眉/页脚的细长装饰线：y 很靠上或靠下 + 高度很小
        if (y1 <= top_margin or y0 >= bottom_margin) and (y1 - y0) < 5.0:
            continue
        items.append([x0, y0, x1, y1, False, None, 1])

    if not items:
        return []

    def _touch(a, b, gap):
        return not (
            a[2] + gap < b[0]
            or b[2] + gap < a[0]
            or a[3] + gap < b[1]
            or b[3] + gap < a[1]
        )

    def _as_xref_set(value) -> set:
        if value is None:
            return set()
        if isinstance(value, (list, tuple, set)):
            return {v for v in value if v is not None}
        return {value}

    # 3) 聚类合并（两轮：先 gap=merge_gap，再 gap=merge_gap*0.6 做收敛）
    def _merge_round(data: list[list], gap: float) -> list[list]:
        used = [False] * len(data)
        out_rounds: list[list] = []
        for i, a in enumerate(data):
            if used[i]:
                continue
            x0, y0, x1, y1 = a[0], a[1], a[2], a[3]
            has_raster = bool(a[4])
            raster_xrefs = _as_xref_set(a[5])
            drawing_count = int(a[6])
            used[i] = True
            # 不断尝试合并
            expanded = True
            while expanded:
                expanded = False
                for j in range(len(data)):
                    if used[j]:
                        continue
                    b = data[j]
                    if _touch((x0, y0, x1, y1), (b[0], b[1], b[2], b[3]), gap):
                        x0 = min(x0, b[0])
                        y0 = min(y0, b[1])
                        x1 = max(x1, b[2])
                        y1 = max(y1, b[3])
                        has_raster = has_raster or bool(b[4])
                        raster_xrefs.update(_as_xref_set(b[5]))
                        drawing_count += int(b[6])
                        used[j] = True
                        expanded = True
            out_rounds.append(
                [x0, y0, x1, y1, has_raster, list(raster_xrefs), drawing_count]
            )
        return out_rounds

    clusters = _merge_round(items, merge_gap)
    clusters = _merge_round(clusters, merge_gap * 0.6)

    min_area = page_w * page_h * min_area_ratio
    out: list[dict[str, Any]] = []
    for c in clusters:
        x0, y0, x1, y1, has_raster, raster_xrefs, dc = c
        if (x1 - x0) * (y1 - y0) < min_area:
            continue
        # 高度过细（< 20pt）且没有 raster 时也跳过——多半是分隔线
        if not has_raster and (y1 - y0) < 20.0:
            continue
        has_vector = dc > 0
        # 若只含一张 raster 且没有任何矢量元素 → 优先保留原图
        raw_bytes = None
        if has_raster and not has_vector and len(raster_xrefs) == 1:
            xref = raster_xrefs[0]
            try:
                info = doc.extract_image(xref)
                raw_bytes = info.get("image")
            except Exception:
                raw_bytes = None
        pad = 2.0
        x0 = max(page_rect.x0, x0 - pad)
        y0 = max(page_rect.y0, y0 - pad)
        x1 = min(page_rect.x1, x1 + pad)
        y1 = min(page_rect.y1, y1 + pad)
        out.append(
            {
                "bbox": (float(x0), float(y0), float(x1), float(y1)),
                "raw_image_bytes": raw_bytes,
                "has_raster": bool(has_raster),
                "has_vector": bool(has_vector),
                "drawing_count": int(dc),
                "raster_count": len(raster_xrefs),
            }
        )
    # 按 (y0, x0) 排序便于阅读顺序
    out.sort(key=lambda r: (r["bbox"][1], r["bbox"][0]))
    return out
