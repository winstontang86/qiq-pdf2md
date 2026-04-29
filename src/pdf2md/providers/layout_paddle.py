"""pdf2md.providers.layout_paddle — PaddleOCR PP-Structure 封装（可选, enhanced tier）。

设计目标：
- `AVAILABLE` 探测只做 import 级别检查，不加载模型（避免冷启动代价）；
- 真实的模型对象用 lazy 单例，首次调用 `analyze_layout` 时才实例化；
- 任何加载或推理异常都捕获并返回 []，并交由上层 emit provider_error。
"""
from __future__ import annotations

import io
import threading
from typing import Any

try:
    import paddleocr  # type: ignore  # noqa: F401
    AVAILABLE = True
except Exception:
    AVAILABLE = False

_engine_lock = threading.Lock()
_engine = None  # 惰性构造的 PP-Structure 引擎
_engine_failed = False  # 标记：构造过一次但失败，不再重试


def _get_engine():
    """惰性构造 PP-Structure 引擎。失败后记录，后续直接返回 None。"""
    global _engine, _engine_failed
    if _engine is not None or _engine_failed:
        return _engine
    if not AVAILABLE:
        return None
    with _engine_lock:
        if _engine is not None or _engine_failed:
            return _engine
        try:
            from paddleocr import PPStructure  # type: ignore

            # 最小安全参数；更高级的配置由调用方通过环境变量覆盖
            _engine = PPStructure(show_log=False, lang="en", use_gpu=False)
        except Exception:
            _engine = None
            _engine_failed = True
    return _engine


def analyze_layout(image_bytes: bytes) -> list[dict[str, Any]]:
    """对一张 PNG 做版面分析，返回 list[dict{type, bbox(pixel)}]。

    - 缺依赖 / 缺模型 / 运行异常 → 返回 []；
    - type 可能是 'text' / 'title' / 'table' / 'figure' / 'equation' 等；
    - bbox 为像素坐标，调用方负责用 DPI 缩放到 PDF 坐标。
    """
    if not AVAILABLE or not image_bytes:
        return []

    engine = _get_engine()
    if engine is None:
        return []

    try:
        import numpy as np
        from PIL import Image

        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        arr = np.array(img)
        result = engine(arr)
    except Exception:
        return []

    out: list[dict[str, Any]] = []
    for item in result or []:
        try:
            bbox = item.get("bbox") or []
            t = item.get("type", "text")
            if len(bbox) != 4:
                continue
            x0, y0, x1, y1 = [float(v) for v in bbox]
            out.append({"type": str(t), "bbox": (x0, y0, x1, y1)})
        except Exception:
            continue
    return out
