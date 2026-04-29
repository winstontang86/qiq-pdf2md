"""
pdf2md.core.ordering — 阅读顺序算法（纯函数，ADR-007）

不持有状态、不做 IO。输入 blocks（可包含多页），输出排序后的 blocks。
S3 起支持跨页页眉/页脚/页码过滤（`filter_header_footer`）。
"""
from __future__ import annotations

import re
from collections import defaultdict
from typing import Literal

from pdf2md.core.models import LayoutBlock

ColumnKind = Literal[1, 2, 3]

# 归类为"跨栏"的块类型（默认整行输出）
_SPAN_TYPES = {"page_fallback"}

# ---------------------------------------------------------------------------
# 页眉页脚页码过滤（S3, docs/01 §4.7）
# ---------------------------------------------------------------------------

_PAGE_NUMBER_RE = re.compile(
    r"^(?:page\s*)?(?:-\s*)?\d{1,4}(?:\s*-)?\s*(?:/\s*\d{1,4})?$",
    re.IGNORECASE,
)


def filter_header_footer(blocks: list[LayoutBlock]) -> list[LayoutBlock]:
    """移除页眉/页脚/页码类块。

    三个启发规则（满足任一即剔除）：
      R1 页码：页面顶部或底部 15% 区间内，且内容匹配 `_PAGE_NUMBER_RE`；
      R2 跨页重复页眉/页脚：同一 y 带（10pt 一档）+ 相似文本（前 20 字相同），
         至少在 3 个不同页且至少占总页数 1/3 处重复出现，且文本块高度 < 25pt；
      R3 极短页眉（≤ 6 字符）且位于 margin 区。

    不动非 text/heading 类型的块。
    """
    if not blocks:
        return blocks

    by_page: dict[int, list[LayoutBlock]] = defaultdict(list)
    for b in blocks:
        by_page[b.page_index].append(b)

    page_bounds: dict[int, tuple[float, float]] = {}
    for pi, bs in by_page.items():
        ymin = min(b.bbox[1] for b in bs)
        ymax = max(b.bbox[3] for b in bs)
        page_bounds[pi] = (ymin, ymax)

    total_pages = len(by_page)

    # R2 预计算：按 (y_band, text_key) 统计出现过的页面
    # 只对"可能是页眉/页脚"的短文本做统计：长度 <= 40 且高度 < 25pt
    repeat_counter: dict[tuple[int, str], set[int]] = defaultdict(set)
    for b in blocks:
        if b.block_type not in ("text", "heading"):
            continue
        if (b.bbox[3] - b.bbox[1]) >= 25.0:
            continue
        text_key = (b.content or b.markdown or "").strip()
        if not text_key or len(text_key) > 40:
            continue
        y_band = int(round(b.bbox[1] / 10.0))
        repeat_counter[(y_band, text_key[:30])].add(b.page_index)

    def _is_page_num(text: str) -> bool:
        t = (text or "").strip()
        return bool(t) and bool(_PAGE_NUMBER_RE.match(t))

    def _is_in_margin(b: LayoutBlock, ymin: float, ymax: float) -> bool:
        h = ymax - ymin
        if h <= 0:
            return False
        margin = h * 0.15
        cy = (b.bbox[1] + b.bbox[3]) / 2
        return cy <= ymin + margin or cy >= ymax - margin

    out: list[LayoutBlock] = []
    for b in blocks:
        if b.block_type not in ("text", "heading"):
            out.append(b)
            continue

        text = (b.content or b.markdown or "").strip()
        ymin, ymax = page_bounds.get(b.page_index, (0.0, 0.0))

        # R1 页码
        if _is_page_num(text) and _is_in_margin(b, ymin, ymax):
            continue

        # R2 跨页重复页眉/页脚（仅"短文本 + margin 区"才算）
        y_band = int(round(b.bbox[1] / 10.0))
        text_key = text[:30]
        if len(text) <= 40 and _is_in_margin(b, ymin, ymax):
            occ = repeat_counter.get((y_band, text_key), set())
            if (
                len(occ) >= 3
                and len(occ) >= max(3, total_pages // 3)
                and (b.bbox[3] - b.bbox[1]) < 25.0
            ):
                continue

        # R3 极短 + margin 的 heading/text —— 仅在多页文档上启用，避免单页误伤
        if total_pages >= 3 and len(text) <= 6 and _is_in_margin(b, ymin, ymax):
            continue

        out.append(b)
    return out


def reorder(blocks: list[LayoutBlock]) -> list[LayoutBlock]:
    """先过滤页眉/页脚/页码，再按页分组 → 逐页排序 → 拼接。"""
    blocks = filter_header_footer(blocks)
    by_page: dict[int, list[LayoutBlock]] = defaultdict(list)
    for b in blocks:
        by_page[b.page_index].append(b)

    out: list[LayoutBlock] = []
    for page_idx in sorted(by_page.keys()):
        out.extend(_reorder_page(by_page[page_idx]))
    return out


# ---------------------------------------------------------------------------
# 单页排序
# ---------------------------------------------------------------------------


def _reorder_page(page_blocks: list[LayoutBlock]) -> list[LayoutBlock]:
    if not page_blocks:
        return []

    # 推断页面宽度（所有 bbox 右边界的最大值）
    page_right = max(b.bbox[2] for b in page_blocks)
    page_bottom = max(b.bbox[3] for b in page_blocks)

    columns = detect_columns(page_blocks, (0.0, 0.0, page_right, page_bottom))
    if columns == 1:
        return sorted(page_blocks, key=lambda b: (b.bbox[1], b.bbox[0]))
    # 双栏 / 多栏：按栏分组
    return _order_multi_column(page_blocks, columns, page_right)


def detect_columns(
    blocks: list[LayoutBlock],
    page_bbox: tuple[float, float, float, float],
) -> ColumnKind:
    """简单启发式：
    - 将页面水平等分为 2、3 栏，统计文本块的中心点分布；
    - 若双栏两侧块数均 >= 30% 则判双栏，三栏类同；否则单栏。

    用于 S1 阶段，后续可接版面模型替换。
    """
    # 只对"文本类块"做栏判定
    text_blocks = [b for b in blocks if b.block_type in ("text", "heading")]
    if len(text_blocks) < 4:  # 太少不做多栏判断
        return 1
    page_left, _, page_right, _ = page_bbox
    width = page_right - page_left
    if width <= 0:
        return 1

    mid = page_left + width / 2
    left_ratio = sum(1 for b in text_blocks if _center_x(b) < mid) / len(text_blocks)
    right_ratio = 1 - left_ratio

    if left_ratio >= 0.3 and right_ratio >= 0.3:
        return 2
    return 1


def _center_x(b: LayoutBlock) -> float:
    return (b.bbox[0] + b.bbox[2]) / 2


def _order_multi_column(
    page_blocks: list[LayoutBlock], columns: int, page_right: float
) -> list[LayoutBlock]:
    width = page_right
    col_width = width / columns

    # 区分：跨栏块（宽度占 > 0.7 * page_width）单独处理
    spans: list[LayoutBlock] = []
    cols: list[list[LayoutBlock]] = [[] for _ in range(columns)]

    for b in page_blocks:
        bw = b.bbox[2] - b.bbox[0]
        if bw >= 0.7 * width or b.block_type in _SPAN_TYPES:
            spans.append(b)
            continue
        cx = _center_x(b)
        col_idx = min(columns - 1, int(cx // col_width))
        cols[col_idx].append(b)

    for col in cols:
        col.sort(key=lambda b: (b.bbox[1], b.bbox[0]))
    spans.sort(key=lambda b: b.bbox[1])

    # 合并：对每个跨栏块，把它之前（y < block.y）的各栏内容先输出
    merged: list[LayoutBlock] = []
    col_cursors = [0] * columns
    for span in spans:
        y_gate = span.bbox[1]
        for ci in range(columns):
            while col_cursors[ci] < len(cols[ci]) and cols[ci][col_cursors[ci]].bbox[1] <= y_gate:
                merged.append(cols[ci][col_cursors[ci]])
                col_cursors[ci] += 1
        merged.append(span)

    # 剩余列内容
    for ci in range(columns):
        merged.extend(cols[ci][col_cursors[ci] :])

    return merged
