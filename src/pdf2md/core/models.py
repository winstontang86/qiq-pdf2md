"""
pdf2md.core.models — 所有 PDF 领域数据结构

本模块按 ADR-003（扁平 LayoutBlock + Literal）与 ADR-007（数据归 core，事件归 observability）组织。
含数据类型、字面量、运行时上下文（TaskContext / TaskBudget）与 validate_block 校验。

注意：ObservabilityEvent 定义在 pdf2md.observability 模块，不在此文件。
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:  # 避免运行时循环 import
    from pdf2md.core.assets import AssetManager
    from pdf2md.observability import ObservabilityEvent

# ---------------------------------------------------------------------------
# 字面量类型
# ---------------------------------------------------------------------------

BlockType = Literal[
    "text",
    "heading",
    "image",
    # V2.4 起主流程只生成 table_image；保留 table_md/table_html 字面量以
    # 兼容旧快照与外部自定义扩展，但 extract/compose 不再主动产生这些类型。
    "table_md",
    "table_html",
    "table_image",
    "formula_text",
    "formula_image",
    "code_block",
    "page_fallback",
]

BlockSource = Literal[
    "native",
    "ocr",
    "cropped",
    "fallback",
    "plugin",
    # V2.4 新增：图片质量门控的来源标签
    "native_image",       # 可靠单张原始位图
    "region_crop",        # 区域截图（矢量/复合/多位图）
    "fallback_crop",      # 原图提取失败或质量不过关而截图
    "vector_crop",        # 仅含矢量的复合区域（历史命名，继续沿用）
]

Status = Literal["ok", "partial", "failed"]
Tier = Literal["basic", "standard", "enhanced"]
LogLevel = Literal["debug", "info", "warn", "error"]
Severity = Literal["low", "medium", "high", "critical"]

# ---------------------------------------------------------------------------
# 核心数据结构
# ---------------------------------------------------------------------------


@dataclass
class LayoutBlock:
    """统一布局块。所有内容（文本 / 图 / 表 / 公式 / 兜底）都用这一个 dataclass。"""

    page_index: int
    block_id: str
    block_type: BlockType
    bbox: tuple[float, float, float, float]
    content: str | None = None
    markdown: str | None = None
    asset_path: str | None = None
    confidence: float = 1.0
    source: BlockSource = "native"
    metadata: dict = field(default_factory=dict)


@dataclass
class PageResult:
    page_index: int
    blocks: list[LayoutBlock]
    elapsed_seconds: float
    strategy: str
    warnings: list[str] = field(default_factory=list)
    retry_count: int = 0


@dataclass
class QualityIssue:
    page_index: int  # -1 表示文档级问题
    code: str
    message: str
    severity: Severity
    retry_action: str | None = None


RetryActionKind = Literal[
    "rerun_table_with_image_fallback",
    "rerun_formula_as_image",
    "rerun_image_extraction",
    "rerun_image_as_crop",
    "rerun_ocr_higher_dpi",
    "rerun_alt_reading_order",
    "fullpage_fallback",
]


@dataclass
class RetryAction:
    page_index: int
    action: RetryActionKind
    reason: str
    max_retries: int = 1


@dataclass
class QualityReport:
    passed: bool
    score: float
    threshold: float
    issues: list[QualityIssue] = field(default_factory=list)
    retry_plan: list[RetryAction] = field(default_factory=list)
    per_page_scores: dict[int, float] = field(default_factory=dict)


@dataclass
class DocumentProfile:
    """_build_document_profile 输出，驱动 extract 策略选择。"""

    page_count: int
    is_scanned_majority: bool
    has_dual_column_pages: bool
    pdf_metadata: dict = field(default_factory=dict)
    recommended_strategies: dict[int, str] = field(default_factory=dict)
    # A 方案：References 段开始的 page_index；None 表示未检测到或禁用截断
    references_from_page: int | None = None


@dataclass(frozen=True)
class Capabilities:
    has_pymupdf: bool
    has_pdfplumber: bool
    has_tesseract: bool
    has_paddle: bool

    @property
    def tier(self) -> Tier:
        if self.has_paddle:
            return "enhanced"
        if self.has_pdfplumber and self.has_tesseract:
            return "standard"
        return "basic"

    def used(self) -> list[str]:
        used: list[str] = []
        if self.has_pymupdf:
            used.append("pymupdf")
        if self.has_pdfplumber:
            used.append("pdfplumber")
        if self.has_tesseract:
            used.append("tesseract")
        if self.has_paddle:
            used.append("paddleocr")
        return used

    def missing(self) -> list[str]:
        missing: list[str] = []
        if not self.has_pdfplumber:
            missing.append("pdfplumber")
        if not self.has_tesseract:
            missing.append("pytesseract")
        if not self.has_paddle:
            missing.append("paddleocr")
        return missing


# ---------------------------------------------------------------------------
# Skill 契约
# ---------------------------------------------------------------------------


@dataclass
class SkillOptions:
    output_dir: str | None = None
    max_seconds: int = 3600
    max_seconds_per_page: int = 30
    soft_timeout_seconds: int = 25
    enable_ocr: bool = True                    # 仅用于扫描页/低覆盖正文 OCR
    enable_layout_model: bool = False
    enable_table_structure: bool = True        # 表格区域检测开关；输出始终是 table_image
    enable_formula_crop: bool = True
    # 矢量图形聚合截图（LaTeX/Beamer 论文的 Figure 常是矢量，不是位图）
    enable_vector_figure_crop: bool = True
    # 启用 FigureRegion 统一通道（B 方案）：把 image+drawings 整块合并后截图
    # 关闭时回退到旧的 extract_images + extract_vector_figures 各自为政的行为
    enable_figure_regions: bool = True
    # V2.4 保真优先：
    # - 表格固定 image_only；off 时不输出表格块（Agent 可用于仅要正文场景）
    # - 图片 auto_quality_gate：可靠单张位图保原图，否则区域截图
    #   crop_only：一律区域截图；native_only：强行保留原图（不推荐）
    table_strategy: Literal["image_only", "off"] = "image_only"
    image_strategy: Literal["auto_quality_gate", "crop_only", "native_only"] = "auto_quality_gate"
    # 图片质量门控阈值；低于该分直接走 fallback_crop
    image_quality_threshold: float = 0.85
    # 图片质量门控最小面积比例（占页面面积比例），低于视为噪声
    image_min_area_ratio: float = 0.002
    # 表格截图与 figure 区域截图的渲染 DPI
    table_render_dpi: int = 220
    figure_render_dpi: int = 220
    # References 之后的页面默认不输出（A 方案）
    truncate_at_references: bool = True
    quality_threshold: float = 0.90
    render_dpi: int = 200
    fallback_render_dpi: int = 150
    retry_on_low_quality: bool = False
    max_retry_per_page: int = 2
    # 可观测性（ADR-005）
    log_level: LogLevel = "info"
    include_events: bool = True
    log_file: str | None = None

    @classmethod
    def from_any(cls, obj: "SkillOptions | dict | None") -> "SkillOptions":
        if obj is None:
            return cls()
        if isinstance(obj, cls):
            return obj
        if isinstance(obj, dict):
            # 允许未知字段被悄悄忽略，保持向前兼容
            known = {f for f in cls.__dataclass_fields__}
            return cls(**{k: v for k, v in obj.items() if k in known})
        raise TypeError(f"options must be SkillOptions | dict | None, got {type(obj).__name__}")


@dataclass
class SkillResult:
    status: Status
    output_md_path: str | None
    assets_dir: str | None
    report_path: str | None
    quality_report: QualityReport
    capabilities_used: list[str]
    tier: Tier
    warnings: list[str]
    elapsed_seconds: float
    pages_total: int
    pages_fallback: int
    # 可观测性字段（ADR-005）
    trace_id: str
    events: list["ObservabilityEvent"]
    stage_timings: dict[str, int]


# ---------------------------------------------------------------------------
# 运行时上下文
# ---------------------------------------------------------------------------


class TaskBudget:
    """任务级预算（单线程）。"""

    def __init__(self, max_seconds: int):
        self.max_seconds = max_seconds
        self._start = time.monotonic()
        self._warned_80pct = False

    def elapsed(self) -> float:
        return time.monotonic() - self._start

    def remaining(self) -> float:
        return max(0.0, float(self.max_seconds) - self.elapsed())

    def exhausted(self) -> bool:
        return self.remaining() <= 0

    def check_warning(self) -> bool:
        """首次达到 80% 时返回 True。"""
        if not self._warned_80pct and self.elapsed() >= 0.8 * self.max_seconds:
            self._warned_80pct = True
            return True
        return False


@dataclass
class TaskContext:
    pdf_path: str
    options: SkillOptions
    output_dir: str
    assets_dir: str
    report_path: str
    md_path: str

    trace_id: str
    budget: TaskBudget
    capabilities: Capabilities | None = None  # 由 pipeline._detect_capabilities 填充
    asset_manager: "AssetManager | None" = None

    # 累加器
    events: list["ObservabilityEvent"] = field(default_factory=list)
    stage_timings: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    pages_total: int = 0
    pages_fallback: int = 0

    @classmethod
    def create(cls, pdf_path: str, options: SkillOptions) -> "TaskContext":
        """规范化路径、生成 trace_id、初始化 AssetManager。

        注意：capabilities 不在此处探测（需要发 observability 事件），由 pipeline.run 首步负责。
        """
        from pdf2md.core.assets import AssetManager  # 局部 import 避免循环

        pdf = Path(pdf_path).expanduser().resolve()
        out_dir_raw = options.output_dir
        output_dir = (
            Path(out_dir_raw).expanduser().resolve() if out_dir_raw else pdf.parent
        )
        stem = pdf.stem
        assets_dir = output_dir / f"{stem}_assets"
        md_path = output_dir / f"{stem}.md"
        report_path = output_dir / f"{stem}.quality_report.json"

        output_dir.mkdir(parents=True, exist_ok=True)
        assets_dir.mkdir(parents=True, exist_ok=True)

        ctx = cls(
            pdf_path=str(pdf),
            options=options,
            output_dir=str(output_dir),
            assets_dir=str(assets_dir),
            report_path=str(report_path),
            md_path=str(md_path),
            trace_id=uuid.uuid4().hex,
            budget=TaskBudget(options.max_seconds),
        )
        ctx.asset_manager = AssetManager(str(assets_dir))
        return ctx


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------


def validate_block(b: LayoutBlock) -> list[str]:
    """返回一组问题描述；空列表表示合规。"""
    problems: list[str] = []
    if b.page_index < 0:
        problems.append(f"{b.block_id}: page_index must be >= 0")
    if not (0.0 <= b.confidence <= 1.0):
        problems.append(f"{b.block_id}: confidence out of range")
    x0, y0, x1, y1 = b.bbox
    if x1 < x0 or y1 < y0:
        problems.append(f"{b.block_id}: bbox is invalid")
    if b.block_type in ("image", "table_image", "formula_image", "page_fallback"):
        if not b.asset_path:
            problems.append(f"{b.block_id}: {b.block_type} requires asset_path")
    if b.block_type in ("text", "heading", "table_md", "table_html", "formula_text"):
        if not (b.content or b.markdown):
            problems.append(f"{b.block_id}: {b.block_type} requires content or markdown")
    return problems


def make_block_id(page_index: int, seq: int) -> str:
    return f"p{page_index:03d}_b{seq:03d}"
