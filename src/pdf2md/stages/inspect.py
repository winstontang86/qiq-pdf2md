"""
pdf2md.stages.inspect — 质量检测（S1：覆盖率 + 资源完整性）。

S1 仅实现两个维度以通过验收清单；其他维度在 S2/S3 补齐，但评分逻辑已准备好权重结构。
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from pdf2md.core.models import (
    LayoutBlock,
    PageResult,
    QualityIssue,
    QualityReport,
    RetryAction,
)
from pdf2md.observability import emit

if TYPE_CHECKING:
    from pdf2md.core.models import TaskContext


# 权重（V2.4 · 保真优先：新增 images 维度，略降 coverage/ordering 权重）
_WEIGHTS = {
    "coverage": 25,
    "assets": 15,
    "ordering": 15,
    "tables": 10,
    "images": 10,
    "formulas": 10,
    "ocr": 10,
    "performance": 5,
}


# =============================================================
# A: 维度检测
# =============================================================


def _score_coverage(
    ctx: "TaskContext", page_results: list[PageResult], blocks: list[LayoutBlock]
) -> tuple[float, list[QualityIssue]]:
    """覆盖率：非空内容页数 / 总页数；fullpage 兜底页视为部分覆盖。"""
    issues: list[QualityIssue] = []
    total = max(1, ctx.pages_total)
    non_empty = 0
    for pr in page_results:
        has_non_fallback = any(b.block_type != "page_fallback" for b in pr.blocks)
        if has_non_fallback:
            non_empty += 1
        else:
            issues.append(
                QualityIssue(
                    page_index=pr.page_index,
                    code="COVERAGE_LOW",
                    message=f"第 {pr.page_index + 1} 页仅含整页兜底，结构化内容覆盖率过低",
                    severity="high",
                    retry_action="rerun_ocr_higher_dpi",
                )
            )
    return non_empty / total, issues


def _score_assets(
    ctx: "TaskContext", blocks: list[LayoutBlock]
) -> tuple[float, list[QualityIssue]]:
    """资源完整性：所有 asset_path 必须真实存在。"""
    issues: list[QualityIssue] = []
    asset_blocks = [b for b in blocks if b.asset_path]
    if not asset_blocks:
        return 1.0, issues

    assets_dir = Path(ctx.assets_dir)
    missing = 0
    for b in asset_blocks:
        rel = b.asset_path or ""
        if not (assets_dir / rel).exists():
            missing += 1
            issues.append(
                QualityIssue(
                    page_index=b.page_index,
                    code="ASSET_MISSING",
                    message=f"引用的资源不存在: {rel}",
                    severity="critical",
                    retry_action="rerun_image_extraction",
                )
            )
    ratio = 1.0 - (missing / len(asset_blocks))
    return max(0.0, ratio), issues


def _score_ordering(
    ctx: "TaskContext", page_results: list[PageResult], blocks: list[LayoutBlock]
) -> tuple[float, list[QualityIssue]]:
    """阅读顺序：检查同页内块按 (y, x) 单调（允许少量乱序）。"""
    issues: list[QualityIssue] = []
    if not blocks:
        return 1.0, issues

    # 按页分组评估
    from collections import defaultdict

    by_page: dict[int, list[LayoutBlock]] = defaultdict(list)
    for b in blocks:
        by_page[b.page_index].append(b)

    total_pages = max(1, len(by_page))
    bad_pages = 0
    for pi, bs in by_page.items():
        # 跳过只有 fallback 的页
        non_fb = [b for b in bs if b.block_type != "page_fallback"]
        if len(non_fb) < 2:
            continue
        inversions = 0
        for i in range(1, len(non_fb)):
            prev = non_fb[i - 1]
            cur = non_fb[i]
            # y 递减视为乱序（除非 cur 是同 y 附近的右栏）
            if cur.bbox[1] + 2.0 < prev.bbox[1]:
                inversions += 1
        if inversions > max(1, len(non_fb) // 5):
            bad_pages += 1
            issues.append(
                QualityIssue(
                    page_index=pi,
                    code="ORDER_COLUMN_WRONG",
                    message=f"第 {pi + 1} 页检测到 {inversions} 处阅读顺序逆序",
                    severity="medium",
                    retry_action="rerun_alt_reading_order",
                )
            )

    score = 1.0 - (bad_pages / total_pages) * 0.5  # 最多扣到 0.5
    return max(0.0, score), issues


def _score_tables(
    ctx: "TaskContext", blocks: list[LayoutBlock]
) -> tuple[float, list[QualityIssue]]:
    """表格：V2.4 起表格固定为 `table_image`，评估侧重截图覆盖质量。

    评分原则：
      - 没有表格块视为无表格页，返回 1.0；
      - 所有 table_image 的 asset_path 存在且 bbox 合法 → 满分；
      - 否则返回低分并生成对应 issue（由 `_score_assets` 负责资源完整性）。
    """
    tbs = [b for b in blocks if b.block_type == "table_image"]
    if not tbs:
        return 1.0, []
    issues: list[QualityIssue] = []
    bad = 0
    for b in tbs:
        x0, y0, x1, y1 = b.bbox
        if x1 <= x0 or y1 <= y0:
            bad += 1
            issues.append(
                QualityIssue(
                    page_index=b.page_index,
                    code="TABLE_CROP_TOO_SMALL",
                    message=(
                        f"第 {b.page_index + 1} 页 table_image 的 bbox 非法，"
                        "疑似定位失败，已记录供 Agent 决策"
                    ),
                    severity="medium",
                    retry_action="rerun_table_with_image_fallback",
                )
            )
    score = 1.0 - (bad / max(1, len(tbs))) * 0.5
    return max(0.6, score), issues


def _score_images(
    ctx: "TaskContext", blocks: list[LayoutBlock]
) -> tuple[float, list[QualityIssue]]:
    """图片：V2.4 图片质量门控评分。

    规则：
      - 无图片块视为无图页，返回 1.0；
      - 所有 image 块的 asset_path 存在即得基础分；
      - fallback_crop 记录性 issue（低严重度），不大幅扣分；
      - native_image 质量门控不通过 / 保存失败由 _score_assets 捕获。
    """
    imgs = [b for b in blocks if b.block_type == "image"]
    if not imgs:
        return 1.0, []
    issues: list[QualityIssue] = []
    fallback_count = 0
    for b in imgs:
        meta = b.metadata or {}
        if meta.get("fallback_reason"):
            fallback_count += 1
            issues.append(
                QualityIssue(
                    page_index=b.page_index,
                    code="IMAGE_FALLBACK_CROP_USED",
                    message=(
                        f"第 {b.page_index + 1} 页图片通过区域截图兜底"
                        f"（原因：{meta.get('fallback_reason')}）"
                    ),
                    severity="low",
                    retry_action=None,
                )
            )
    # fallback 本身不算缺陷，只是记录性质；少量不扣分
    ratio = fallback_count / max(1, len(imgs))
    score = 1.0 - min(0.2, ratio * 0.1)
    return max(0.7, score), issues


def _score_ocr(
    ctx: "TaskContext", blocks: list[LayoutBlock]
) -> tuple[float, list[QualityIssue]]:
    """OCR：若有 ocr 来源块，以平均 confidence 评分；否则视为 1.0（无需 OCR）。"""
    ocr_blocks = [b for b in blocks if b.source == "ocr"]
    if not ocr_blocks:
        return 1.0, []
    avg = sum(b.confidence for b in ocr_blocks) / len(ocr_blocks)
    issues: list[QualityIssue] = []
    if avg < 0.6:
        issues.append(
            QualityIssue(
                page_index=-1,
                code="OCR_LOW_CONFIDENCE",
                message=f"OCR 平均置信度 {avg:.2f} 低于 0.6",
                severity="medium",
                retry_action="rerun_ocr_higher_dpi",
            )
        )
    return max(0.0, min(1.0, avg)), issues


def _check_md_structure(ctx: "TaskContext") -> list[QualityIssue]:
    """docs/01 §4.8 Markdown 结构合法性维度。

    只做文档级检查：
      - 代码块 fence (```) 成对出现；
      - Markdown 表格行列数一致；
      - 图片引用的相对路径可在 assets_dir 下找到。
    发现问题以 critical issue 形式返回，不参与加权总分，但会使 passed=False。
    """
    from pathlib import Path

    md_path = Path(ctx.md_path)
    if not md_path.exists():
        return [
            QualityIssue(
                page_index=-1,
                code="MD_STRUCTURE_INVALID",
                message="output.md 不存在",
                severity="critical",
            )
        ]

    text = md_path.read_text(encoding="utf-8")
    issues: list[QualityIssue] = []

    # 1) code fence 成对
    fences = text.count("```")
    if fences % 2 != 0:
        issues.append(
            QualityIssue(
                page_index=-1,
                code="MD_STRUCTURE_INVALID",
                message=f"未闭合的代码块（``` 出现 {fences} 次）",
                severity="critical",
            )
        )

    # 2) Markdown 表格行列数一致
    import re

    current_block: list[str] = []
    for line in text.splitlines() + [""]:
        if line.lstrip().startswith("|") and line.rstrip().endswith("|"):
            current_block.append(line)
        else:
            if len(current_block) >= 2:
                # 第 2 行应为分隔行，其余为数据行；统一 cell count
                col_counts = [
                    len([c for c in re.split(r"(?<!\\)\|", ln) if c.strip() != ""]) for ln in current_block
                ]
                if len(set(col_counts)) > 1:
                    issues.append(
                        QualityIssue(
                            page_index=-1,
                            code="MD_STRUCTURE_INVALID",
                            message=f"Markdown 表格列数不一致: {col_counts}",
                            severity="critical",
                        )
                    )
            current_block = []

    # 3) 图片引用可达性
    assets_root = md_path.parent
    for m in re.finditer(r"!\[[^\]]*\]\(([^)]+)\)", text):
        rel = m.group(1)
        if not (assets_root / rel).exists():
            issues.append(
                QualityIssue(
                    page_index=-1,
                    code="MD_STRUCTURE_INVALID",
                    message=f"Markdown 引用的资源不存在: {rel}",
                    severity="critical",
                )
            )
            break  # 一处即足够提示，避免日志爆炸

    return issues


def _score_formulas(
    ctx: "TaskContext", blocks: list[LayoutBlock]
) -> tuple[float, list[QualityIssue]]:
    """公式：没有公式 → 1.0；否则按 formula_text / formula_image 比例。

    截图兜底是"合格但不完美"——维持 0.6 下限（与表格对齐）。
    """
    formula_types = {"formula_text", "formula_image"}
    fbs = [b for b in blocks if b.block_type in formula_types]
    if not fbs:
        return 1.0, []
    text_like = sum(1 for b in fbs if b.block_type == "formula_text")
    ratio = text_like / len(fbs)
    issues: list[QualityIssue] = []
    if ratio < 0.3 and len(fbs) >= 3:
        issues.append(
            QualityIssue(
                page_index=-1,
                code="FORMULA_GARBLED",
                message=f"公式 {len(fbs)} 个中仅 {text_like} 个保留为文本，其余已截图",
                severity="medium",
                retry_action="rerun_formula_as_image",
            )
        )
    return max(0.6, ratio), issues


def _score_performance(
    ctx: "TaskContext", page_results: list[PageResult]
) -> tuple[float, list[QualityIssue]]:
    """性能：有多少页超过 max_seconds_per_page。"""
    if not page_results:
        return 1.0, []
    limit = ctx.options.max_seconds_per_page
    bad = sum(1 for pr in page_results if pr.elapsed_seconds > limit)
    ratio_ok = 1.0 - (bad / len(page_results))
    issues: list[QualityIssue] = []
    if bad > 0:
        issues.append(
            QualityIssue(
                page_index=-1,
                code="PAGE_TIMEOUT_HARD",
                message=f"{bad} 页处理超过 {limit}s 硬超时",
                severity="high",
                retry_action="fullpage_fallback",
            )
        )
    return max(0.0, ratio_ok), issues


def _check_figure_coverage(
    ctx: "TaskContext", blocks: list[LayoutBlock]
) -> list[QualityIssue]:
    """探测"有矢量图但未截图"的页面。

    读取每一页的 drawings；若绘制元素密度很高（>= 20 个），但该页没有任何
    image / table_image / page_fallback 块，则判定图形被漏掉，生成
    `FIGURE_MISSED` warning（不阻塞 passed，仅提示用户/Agent）。
    """
    if not ctx.capabilities or not ctx.capabilities.has_pymupdf:
        return []

    from pdf2md.providers import pdf_pymupdf as _pdf

    # 按页索引已有图像/表格截图/兜底
    has_image_block: dict[int, bool] = {}
    for b in blocks:
        if b.block_type in ("image", "table_image", "page_fallback"):
            has_image_block[b.page_index] = True

    try:
        doc = _pdf.open_document(ctx.pdf_path)
    except Exception:
        return []

    issues: list[QualityIssue] = []
    try:
        for pi in range(ctx.pages_total):
            if has_image_block.get(pi):
                continue
            try:
                drawings = doc.load_page(pi).get_drawings() or []
            except Exception:
                continue
            if len(drawings) >= 20:
                issues.append(
                    QualityIssue(
                        page_index=pi,
                        code="FIGURE_MISSED",
                        message=(
                            f"第 {pi + 1} 页检测到 {len(drawings)} 个矢量绘制元素但"
                            "未输出任何图像块，可能是 Figure 被漏掉；"
                            "考虑开启 enable_vector_figure_crop 或提高 DPI 重试"
                        ),
                        severity="medium",
                        retry_action="fullpage_fallback",
                    )
                )
    finally:
        _pdf.close_document(doc)
    return issues


def _check_text_cluster_suspicious(
    ctx: "TaskContext", blocks: list[LayoutBlock]
) -> list[QualityIssue]:
    """疑似未识别表格：同页 ≥ 15 个"短数字文本块"，但本页没有 table_* / image 块。"""
    from collections import defaultdict

    by_page: dict[int, list[LayoutBlock]] = defaultdict(list)
    for b in blocks:
        by_page[b.page_index].append(b)

    issues: list[QualityIssue] = []
    for pi, bs in by_page.items():
        has_structural = any(
            b.block_type in ("table_md", "table_html", "table_image", "image", "page_fallback")
            for b in bs
        )
        if has_structural:
            continue
        short_num = 0
        for b in bs:
            if b.block_type != "text":
                continue
            txt = (b.content or "").strip()
            if not txt or "\n" in txt or len(txt) > 30:
                continue
            digits = sum(1 for c in txt if c.isdigit())
            if digits > 0 and digits / max(1, len(txt)) >= 0.4:
                short_num += 1
        if short_num >= 15:
            issues.append(
                QualityIssue(
                    page_index=pi,
                    code="TEXT_CLUSTER_SUSPICIOUS",
                    message=(
                        f"第 {pi + 1} 页检测到 {short_num} 个短数字文本块但无任何表格/图像输出,"
                        " 疑似未识别的表格。建议启用 rerun_table_as_image。"
                    ),
                    severity="medium",
                    retry_action="rerun_table_with_image_fallback",
                )
            )
    return issues


def _check_formula_fragmented(
    ctx: "TaskContext", blocks: list[LayoutBlock]
) -> list[QualityIssue]:
    """公式片段化：formula_text 以等号、上下标运算符、∑ 等"悬挂符号"结尾 → 跨行公式被切。"""
    issues: list[QualityIssue] = []
    trailing = ("=", "·", "+", "-", "×", "÷", "∑", "∏", "∫", "√", "^", "_", "(", "[", "{")
    for b in blocks:
        if b.block_type != "formula_text":
            continue
        txt = (b.content or "").strip()
        if not txt:
            continue
        last = txt.splitlines()[-1].strip()
        if last and last[-1] in trailing:
            issues.append(
                QualityIssue(
                    page_index=b.page_index,
                    code="FORMULA_FRAGMENTED",
                    message=f"第 {b.page_index + 1} 页公式块以悬挂符号 '{last[-1]}' 结尾,"
                    " 可能是跨行公式被截断",
                    severity="low",
                    retry_action="rerun_formula_as_image",
                )
            )
            # 一页最多一条，避免刷屏
            continue
    return issues


def _check_image_overlapping(
    ctx: "TaskContext", blocks: list[LayoutBlock]
) -> list[QualityIssue]:
    """同页 image / table_image 的 bbox 重叠面积 > 30% 视为重复截图。"""
    from collections import defaultdict

    by_page: dict[int, list[LayoutBlock]] = defaultdict(list)
    for b in blocks:
        if b.block_type in ("image", "table_image"):
            by_page[b.page_index].append(b)

    def _overlap_area(a, b):
        ix0 = max(a[0], b[0])
        iy0 = max(a[1], b[1])
        ix1 = min(a[2], b[2])
        iy1 = min(a[3], b[3])
        if ix1 <= ix0 or iy1 <= iy0:
            return 0.0
        return (ix1 - ix0) * (iy1 - iy0)

    issues: list[QualityIssue] = []
    for pi, bs in by_page.items():
        if len(bs) < 2:
            continue
        n = len(bs)
        reported = False
        for i in range(n):
            for j in range(i + 1, n):
                a, b = bs[i].bbox, bs[j].bbox
                area_a = max(1.0, (a[2] - a[0]) * (a[3] - a[1]))
                area_b = max(1.0, (b[2] - b[0]) * (b[3] - b[1]))
                ov = _overlap_area(a, b)
                if ov / min(area_a, area_b) > 0.3:
                    issues.append(
                        QualityIssue(
                            page_index=pi,
                            code="IMAGE_OVERLAPPING",
                            message=f"第 {pi + 1} 页有图像 bbox 重叠 (>30%),"
                            " 可能重复截图或子图被重复识别",
                            severity="low",
                            retry_action="rerun_image_extraction",
                        )
                    )
                    reported = True
                    break
            if reported:
                break
    return issues


def _check_post_references_content(
    ctx: "TaskContext", blocks: list[LayoutBlock]
) -> list[QualityIssue]:
    """若未启用 truncate_at_references 但 References 之后仍有正文。"""
    if ctx.options.truncate_at_references:
        return []
    # 扫描 blocks 找 References 起始块
    ref_page: int | None = None
    for b in blocks:
        if b.block_type != "heading":
            continue
        txt = (b.content or "").strip().lower()
        if txt in ("references", "参考文献", "bibliography"):
            ref_page = b.page_index
            break
    if ref_page is None:
        return []
    after_content = any(
        b.page_index > ref_page and b.block_type in ("text", "heading", "image", "table_md", "table_image")
        for b in blocks
    )
    if not after_content:
        return []
    return [
        QualityIssue(
            page_index=ref_page,
            code="POST_REFERENCES_CONTENT",
            message=(
                f"References 起始于第 {ref_page + 1} 页,之后仍有 {sum(1 for b in blocks if b.page_index > ref_page)} 个输出块;"
                "若这些是附录/引用列表,可设置 options.truncate_at_references=True 跳过。"
            ),
            severity="low",
            retry_action=None,
        )
    ]


# =============================================================
# B: 严重错误判定
# =============================================================


def _has_critical(issues: list[QualityIssue]) -> bool:
    return any(i.severity == "critical" for i in issues)


# =============================================================
# C: 重试计划
# =============================================================


def _build_retry_plan(issues: list[QualityIssue]) -> list[RetryAction]:
    plan: list[RetryAction] = []
    for iss in issues:
        if iss.retry_action is None:
            continue
        # 映射到 RetryActionKind，非法动作跳过
        try:
            plan.append(
                RetryAction(
                    page_index=iss.page_index,
                    action=iss.retry_action,  # type: ignore[arg-type]
                    reason=iss.message,
                )
            )
        except Exception:
            continue
    return plan


# =============================================================
# D: 顶层入口
# =============================================================


def run(
    ctx: "TaskContext", page_results: list[PageResult], blocks: list[LayoutBlock]
) -> QualityReport:
    issues: list[QualityIssue] = []
    per_page: dict[int, float] = {}

    cov_score, cov_issues = _score_coverage(ctx, page_results, blocks)
    issues.extend(cov_issues)

    asset_score, asset_issues = _score_assets(ctx, blocks)
    issues.extend(asset_issues)

    order_score, order_issues = _score_ordering(ctx, page_results, blocks)
    issues.extend(order_issues)

    table_score, table_issues = _score_tables(ctx, blocks)
    issues.extend(table_issues)

    image_score, image_issues = _score_images(ctx, blocks)
    issues.extend(image_issues)

    ocr_score, ocr_issues = _score_ocr(ctx, blocks)
    issues.extend(ocr_issues)

    formula_score, formula_issues = _score_formulas(ctx, blocks)
    issues.extend(formula_issues)

    perf_score, perf_issues = _score_performance(ctx, page_results)
    issues.extend(perf_issues)

    # Markdown 结构合法性（docs/01 §4.8）——不加权, 但可触发 critical
    issues.extend(_check_md_structure(ctx))

    # 矢量图形覆盖率（S5）——仅生成 warning，不参与评分
    issues.extend(_check_figure_coverage(ctx, blocks))

    # 真实性检测 D 方案（S6）
    issues.extend(_check_text_cluster_suspicious(ctx, blocks))
    issues.extend(_check_formula_fragmented(ctx, blocks))
    issues.extend(_check_image_overlapping(ctx, blocks))
    issues.extend(_check_post_references_content(ctx, blocks))

    dim_scores: dict[str, float] = {
        "coverage": cov_score,
        "assets": asset_score,
        "ordering": order_score,
        "tables": table_score,
        "images": image_score,
        "formulas": formula_score,
        "ocr": ocr_score,
        "performance": perf_score,
    }

    # 加权总分
    total_weight = sum(_WEIGHTS.values())
    weighted = sum(dim_scores[d] * _WEIGHTS[d] for d in _WEIGHTS) / total_weight
    # D 方案：真实性问题累计扣分（每 medium 扣 0.03, high 扣 0.08, 最低 0.6）
    realness_penalty = 0.0
    for iss in issues:
        if iss.code in (
            "TEXT_CLUSTER_SUSPICIOUS",
            "FIGURE_MISSED",
            "FORMULA_FRAGMENTED",
            "IMAGE_OVERLAPPING",
        ):
            if iss.severity == "medium":
                realness_penalty += 0.03
            elif iss.severity == "high":
                realness_penalty += 0.08
            elif iss.severity == "low":
                realness_penalty += 0.005
    weighted = max(0.6, weighted - realness_penalty)
    score = round(weighted, 4)

    # per-page：以覆盖率为主
    for pr in page_results:
        has_non_fallback = any(b.block_type != "page_fallback" for b in pr.blocks)
        per_page[pr.page_index] = 1.0 if has_non_fallback else 0.5

    passed = (score >= ctx.options.quality_threshold) and not _has_critical(issues)

    # 发事件
    for iss in issues:
        emit(
            ctx,
            "quality_issue",
            "inspect",
            level="warn" if iss.severity in ("low", "medium") else "error",
            page_index=iss.page_index,
            code=iss.code,
            severity=iss.severity,
            retry_action=iss.retry_action,
        )

    return QualityReport(
        passed=passed,
        score=score,
        threshold=ctx.options.quality_threshold,
        issues=issues,
        retry_plan=_build_retry_plan(issues),
        per_page_scores=per_page,
    )
