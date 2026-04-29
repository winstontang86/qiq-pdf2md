"""pdf2md.providers.ocr_tesseract — pytesseract 封装（可选, standard tier）。

对外只暴露 AVAILABLE 与 recognize()。
recognize 返回 list[dict{bbox, text, confidence}]，单位均已换算到"渲染图像像素坐标系"。
调用方负责把像素坐标映射回 PDF 坐标系（使用 dpi scale）。
"""
from __future__ import annotations

import io
from typing import Any

try:
    import pytesseract  # type: ignore
    from PIL import Image  # type: ignore
    AVAILABLE = True
except ImportError:
    pytesseract = None  # type: ignore
    Image = None  # type: ignore
    AVAILABLE = False


def recognize(
    image_bytes: bytes,
    lang: str = "eng+chi_sim",
    min_confidence: int = 30,
) -> list[dict[str, Any]]:
    """对一张 PNG 图做行级 OCR。

    返回：[{bbox:(x0,y0,x1,y1)(pixel), text, confidence(0-100)}]
    - 过滤空文本和置信度 < min_confidence 的行；
    - 若 tesseract 本身不可用（引擎未装），静默返回 []。
    """
    if not AVAILABLE:
        return []
    if not image_bytes:
        return []

    try:
        img = Image.open(io.BytesIO(image_bytes))
    except Exception:
        return []

    try:
        data = pytesseract.image_to_data(
            img, lang=lang, output_type=pytesseract.Output.DICT
        )
    except Exception:
        # tesseract 二进制未装 / 语言包缺失 → 静默降级
        return []

    out: list[dict[str, Any]] = []
    n = len(data.get("text", []))
    # 按 (block_num, par_num, line_num) 聚合成行，避免过碎
    from collections import defaultdict

    lines: dict[tuple, dict] = defaultdict(
        lambda: {"words": [], "x0": 1e9, "y0": 1e9, "x1": 0, "y1": 0, "confs": []}
    )
    for i in range(n):
        txt = (data["text"][i] or "").strip()
        if not txt:
            continue
        try:
            conf = int(float(data["conf"][i]))
        except (TypeError, ValueError):
            conf = -1
        if conf < min_confidence:
            continue
        key = (
            int(data.get("block_num", [0] * n)[i]),
            int(data.get("par_num", [0] * n)[i]),
            int(data.get("line_num", [0] * n)[i]),
        )
        left = int(data["left"][i])
        top = int(data["top"][i])
        width = int(data["width"][i])
        height = int(data["height"][i])
        bucket = lines[key]
        bucket["words"].append(txt)
        bucket["confs"].append(conf)
        bucket["x0"] = min(bucket["x0"], left)
        bucket["y0"] = min(bucket["y0"], top)
        bucket["x1"] = max(bucket["x1"], left + width)
        bucket["y1"] = max(bucket["y1"], top + height)

    for bucket in lines.values():
        if not bucket["words"]:
            continue
        text = " ".join(bucket["words"])
        avg_conf = sum(bucket["confs"]) / len(bucket["confs"])
        out.append(
            {
                "bbox": (
                    float(bucket["x0"]),
                    float(bucket["y0"]),
                    float(bucket["x1"]),
                    float(bucket["y1"]),
                ),
                "text": text,
                "confidence": round(avg_conf / 100.0, 3),
            }
        )
    return out
