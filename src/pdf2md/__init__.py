"""pdf2md — 中小型 Skill：本地 PDF → Markdown 转换。

公开 API：
    pdf_to_markdown(pdf_path, options) -> SkillResult
    SkillOptions / SkillResult / ObservabilityEvent

详见 docs/02-架构设计.md (V2.3) 与 SKILL.md。
"""
from pdf2md.adapters.entry import pdf_to_markdown
from pdf2md.core.models import (
    LayoutBlock,
    QualityReport,
    SkillOptions,
    SkillResult,
)
from pdf2md.observability import ObservabilityEvent

__all__ = [
    "pdf_to_markdown",
    "SkillOptions",
    "SkillResult",
    "LayoutBlock",
    "QualityReport",
    "ObservabilityEvent",
]

__version__ = "0.4.0"
