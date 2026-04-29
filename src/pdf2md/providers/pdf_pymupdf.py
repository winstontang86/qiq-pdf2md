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
