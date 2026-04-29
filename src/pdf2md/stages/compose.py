"""
pdf2md.stages.compose — 合并 + 排序 + Markdown 渲染。

按开发手册 §4.2 的 section 组织：
  A: 合并 & 去重
  B: 阅读顺序（调用 core.ordering.reorder）
  C: Markdown 渲染（match block_type）
  D: 顶层 run
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from pdf2md.core.models import LayoutBlock, PageResult
from pdf2md.core.ordering import reorder

if TYPE_CHECKING:
    from pdf2md.core.models import TaskContext


# =============================================================
# A: 合并 & 去重
# =============================================================


def _merge_page_blocks(page_results: list[PageResult]) -> list[LayoutBlock]:
    blocks: list[LayoutBlock] = []
    for pr in page_results:
        blocks.extend(pr.blocks)
    return blocks


def _dedup(blocks: list[LayoutBlock]) -> list[LayoutBlock]:
    """去重 + 公式 / 图像阴影消除。

    1) 公式阴影：同一页、几乎相同 bbox 同时出现 text/heading 和 formula_*，
       保留 formula_*，删除 text/heading。
    2) 图像阴影（S5）：若 text/heading 的 bbox 落在某 image（vector_crop 来源）
       内部，则视作"图内标签"，从正文删除——避免 Figure 2 里的 "MTP Modules"
       等 label 漏进正文。仅对 source="vector_crop" 的 image 生效，
       因为真实嵌入图或表格截图通常不会和正文共享 bbox。
    3) 纯完全重复块（相同 bbox + type + content/asset）保留第一个。
    """
    # 公式位置索引
    formula_zones: dict[tuple[int, tuple], str] = {}
    # 矢量图像位置索引：(page_index) -> list[bbox]
    image_zones: dict[int, list[tuple[float, float, float, float]]] = {}
    for b in blocks:
        if b.block_type in ("formula_text", "formula_image"):
            formula_zones[
                (
                    b.page_index,
                    (
                        round(b.bbox[0], 0),
                        round(b.bbox[1], 0),
                        round(b.bbox[2], 0),
                        round(b.bbox[3], 0),
                    ),
                )
            ] = b.block_type
        if b.block_type == "image" and b.source == "vector_crop":
            image_zones.setdefault(b.page_index, []).append(b.bbox)

    def _inside(tb: tuple[float, float, float, float], box: tuple[float, float, float, float]) -> bool:
        # text 块中心落在 image bbox 内且宽高都不超过它即视为"图内标签"
        cx = (tb[0] + tb[2]) / 2
        cy = (tb[1] + tb[3]) / 2
        return (
            box[0] - 0.5 <= cx <= box[2] + 0.5
            and box[1] - 0.5 <= cy <= box[3] + 0.5
            and tb[2] - tb[0] <= (box[2] - box[0]) + 1.0
            and tb[3] - tb[1] <= (box[3] - box[1]) + 1.0
        )

    seen: set[tuple] = set()
    out: list[LayoutBlock] = []
    for b in blocks:
        if b.block_type in ("text", "heading"):
            shadow_key = (
                b.page_index,
                (
                    round(b.bbox[0], 0),
                    round(b.bbox[1], 0),
                    round(b.bbox[2], 0),
                    round(b.bbox[3], 0),
                ),
            )
            if shadow_key in formula_zones:
                continue
            # 图内标签屏蔽
            zones = image_zones.get(b.page_index)
            if zones and any(_inside(b.bbox, z) for z in zones):
                continue

        key = (
            b.page_index,
            b.block_type,
            round(b.bbox[0], 1),
            round(b.bbox[1], 1),
            round(b.bbox[2], 1),
            round(b.bbox[3], 1),
            (b.content or "")[:32],
            b.asset_path,
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(b)
    return out


def _merge_adjacent_formulas(blocks: list[LayoutBlock]) -> list[LayoutBlock]:
    """F 方案：跨行公式合并。

    典型场景：公式的 ∑ 主符号、上标 N、下标 i=1、分式主体分别是独立 text block；
    `_formula_signal` 只把主符号和部分判成 formula_text，其它仍是 text，
    最终 md 里公式被撕成两个 `$$` + 一段裸文本。

    合并规则：同页内若两个相邻块（y 差 < 1.5 × 高度 且 x 区间重叠）同时：
      - 前块是 formula_text，后块是 formula_text 或"短 text（≤ 60 字符、含数学符号）"；
      → 把后块 content 追加到前块 content，删除后块。
    循环直到稳定。"text→formula" 的吞并只在短 text（含数学符号）时启用，避免吞正文。
    """
    from collections import defaultdict

    by_page: dict[int, list[int]] = defaultdict(list)
    for i, b in enumerate(blocks):
        by_page[b.page_index].append(i)

    removed = [False] * len(blocks)
    changed = True
    while changed:
        changed = False
        for page, indices in by_page.items():
            for k, i in enumerate(indices):
                if removed[i]:
                    continue
                a = blocks[i]
                if a.block_type != "formula_text":
                    continue
                # 找本页下一个未删除的块
                for j in indices[k + 1 :]:
                    if removed[j]:
                        continue
                    b = blocks[j]
                    # y 邻近
                    h_a = a.bbox[3] - a.bbox[1]
                    if b.bbox[1] - a.bbox[3] > max(25.0, h_a * 1.5):
                        break  # y 太远，后面的块更远，跳出
                    # x 重叠
                    if b.bbox[2] < a.bbox[0] or b.bbox[0] > a.bbox[2]:
                        continue
                    if b.block_type == "formula_text":
                        a_new = _concat_formula(a, b)
                        blocks[i] = a_new
                        removed[j] = True
                        changed = True
                        break
                    if b.block_type == "text":
                        txt = (b.content or "").strip()
                        if len(txt) <= 60 and _looks_like_formula_fragment(txt):
                            a_new = _concat_formula(a, b)
                            blocks[i] = a_new
                            removed[j] = True
                            changed = True
                            break
                    # 其它块中断合并
                    break
    return [b for idx, b in enumerate(blocks) if not removed[idx]]


def _concat_formula(a: LayoutBlock, b: LayoutBlock) -> LayoutBlock:
    a_text = (a.content or "").strip()
    b_text = (b.content or "").strip()
    merged = f"{a_text}\n{b_text}" if a_text and b_text else (a_text or b_text)
    return LayoutBlock(
        page_index=a.page_index,
        block_id=a.block_id,
        block_type="formula_text",
        bbox=(
            min(a.bbox[0], b.bbox[0]),
            min(a.bbox[1], b.bbox[1]),
            max(a.bbox[2], b.bbox[2]),
            max(a.bbox[3], b.bbox[3]),
        ),
        content=merged,
        source=a.source,
    )


def _looks_like_formula_fragment(text: str) -> bool:
    """短文本是否看起来像公式的尾巴——含数学符号 / 上下标 / 等号 / 希腊字母。"""
    if not text:
        return False
    t = text.strip()
    if any(ch in t for ch in "∑∏∫∮√∞±×÷≤≥≠≈≡∈∉⟨⟩·"):
        return True
    if any(ch in t for ch in "αβγδεζηθικλμνξοπρστυφχψωΑΒΓΔΘΛΣΦΨΩ"):
        return True
    if "=" in t and len(t) <= 40:
        return True
    # "_" / "^" / "\\frac" 等 LaTeX 片段
    if any(ch in t for ch in "_^{}\\"):
        return True
    # 纯短数字片段（如 "𝑖=1" "𝑁"）
    if 1 <= len(t) <= 8 and any(c.isdigit() for c in t):
        return True
    return False


# =============================================================
# C: Markdown 渲染
# =============================================================


def _md_escape(text: str) -> str:
    # S1 不做激进转义，保留原文；仅将极端情况（# 开头但非 heading）做最小保护
    return text


def _render_block(b: LayoutBlock, assets_rel_prefix: str) -> str:
    match b.block_type:
        case "heading":
            txt = (b.content or b.markdown or "").strip()
            # 默认二级标题；若形如 "1 Introduction" 仍用 ## 级别
            return f"## {_md_escape(txt)}\n\n"
        case "text":
            txt = (b.content or b.markdown or "").strip()
            return f"{_md_escape(txt)}\n\n"
        case "image":
            alt = f"第 {b.page_index + 1} 页图片"
            path = f"{assets_rel_prefix}/{b.asset_path}" if b.asset_path else ""
            return f"![{alt}]({path})\n\n"
        case "table_md":
            return f"{b.markdown or b.content or ''}\n\n"
        case "table_html":
            return f"{b.markdown or b.content or ''}\n\n"
        case "table_image":
            alt = f"第 {b.page_index + 1} 页表格"
            path = f"{assets_rel_prefix}/{b.asset_path}" if b.asset_path else ""
            return f"![{alt}]({path})\n\n"
        case "formula_text":
            src = (b.content or b.markdown or "").strip()
            return f"$$\n{src}\n$$\n\n"
        case "formula_image":
            alt = f"第 {b.page_index + 1} 页公式"
            path = f"{assets_rel_prefix}/{b.asset_path}" if b.asset_path else ""
            return f"![{alt}]({path})\n\n"
        case "code_block":
            src = (b.content or b.markdown or "").strip()
            return f"```\n{src}\n```\n\n"
        case "page_fallback":
            alt = f"第 {b.page_index + 1} 页整页兜底"
            path = f"{assets_rel_prefix}/{b.asset_path}" if b.asset_path else ""
            return f"> 本页未能可靠结构化，已降级为整页截图：\n\n![{alt}]({path})\n\n"
        case _:
            raise AssertionError(f"unhandled block_type: {b.block_type}")


def _write_md(ctx: "TaskContext", blocks: list[LayoutBlock]) -> None:
    from pathlib import Path

    assets_rel_prefix = Path(ctx.assets_dir).name
    lines: list[str] = []
    current_page: int | None = None

    for b in blocks:
        if current_page != b.page_index:
            current_page = b.page_index
            lines.append(f"<!-- page: {current_page + 1} -->\n\n")
        lines.append(_render_block(b, assets_rel_prefix))

    Path(ctx.md_path).write_text("".join(lines), encoding="utf-8")


# =============================================================
# D: 顶层入口
# =============================================================


def run(ctx: "TaskContext", page_results: list[PageResult]) -> list[LayoutBlock]:
    blocks = _merge_page_blocks(page_results)
    blocks = _dedup(blocks)
    ordered = reorder(blocks)
    ordered = _merge_adjacent_formulas(ordered)
    _write_md(ctx, ordered)
    return ordered
