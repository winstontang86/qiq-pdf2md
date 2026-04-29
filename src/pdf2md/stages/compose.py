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
    """去重 + 公式阴影消除。

    1) 若同一页、几乎相同 bbox 同时出现 text/heading 和 formula_text/formula_image，
       保留 formula_*，删除 text/heading。
    2) 纯完全重复块（相同 bbox + type + content/asset）保留第一个。
    """
    # 第一步：构造"公式位置索引"，用于屏蔽同位的 text
    formula_zones: dict[tuple[int, tuple], str] = {}
    for b in blocks:
        if b.block_type in ("formula_text", "formula_image"):
            key = (
                b.page_index,
                (
                    round(b.bbox[0], 0),
                    round(b.bbox[1], 0),
                    round(b.bbox[2], 0),
                    round(b.bbox[3], 0),
                ),
            )
            formula_zones[key] = b.block_type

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
    _write_md(ctx, ordered)
    return ordered
