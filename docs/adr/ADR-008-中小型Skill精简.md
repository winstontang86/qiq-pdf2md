# ADR-008: 中小型 Skill 精简三合一 · 合并 Adapter / 下沉 Capabilities / 删 Analyze Stage

## Status

Accepted — 2026-04-29 · 作为 V2.2 的最终精简, 与 ADR-006/007 并行而不互相矛盾

## Context

项目定位是 **中小型 Skill**（预估 1500–3000 行代码、8–15 个模块）。V2.2 规划的 11 个模块卡在上限。

清零式审视 11 个模块后发现 3 处"为对称而对称"的抽象：

### 问题 1: `adapters/cli.py` 独立文件不划算

`cli.py` 的实际职责只有 **"argv 解析 → options 归一化 → 调 pdf_to_markdown"**, 代码量 < 30 行。变更频率与 `skill_entry.py` 几乎同步（都因 `SkillOptions` 字段变化而变化）。独立文件让同一个 option 新增需要改**两个**文件。

### 问题 2: `capabilities.py` 单函数独立文件

`capabilities.detect()` 是一个 ~60 行的 import-probe 函数。`Capabilities` dataclass 其实属于领域数据（已在 `core/models.py`）。独立文件只为一个函数服务, 是**过度抽象**。

### 问题 3: `stages/analyze.py` 过早抽象的 Stage

`analyze` Stage 产出 `DocumentProfile`, 其**唯一消费者是 extract Stage**。Profile 的 3 个核心字段：

- `page_count` → `doc.page_count` 直接取;
- `is_scanned_majority` → 采样 3-5 页判断;
- `has_dual_column_pages` → 可以**懒判断**（extract 时 per-page 判）。

这意味着 Analyze 不是真正的"可独立演化的 Stage", 只是 extract 的**准备步骤**。立成独立 Stage 是为了凑"完整 pipeline 四阶段"的美感。

## 考虑过的选项

- **选项 A**: 保持 V2.2 (11 模块).
  - 代价: 卡在中小型 Skill 规模上限, 继续加功能会越线.
- **选项 B**: 激进合并——把 stages/ 三个文件合成一个 `stages.py`.
  - 代价: `extract.py` 已经 ~500 行, 再加 compose/inspect 会变成 1000+ 行的巨型文件. **不可取**.
- **选项 C**: **精选合并**——只合并三处真正冗余的:
  - `cli.py` + `skill_entry.py` → `adapters/entry.py` 单文件;
  - `capabilities.py` → 下沉为 `pipeline.py` 内私有函数;
  - `stages/analyze.py` → 逻辑下沉到 `pipeline.py`, `DocumentProfile` 数据结构保留.

## Decision

采用**选项 C**. 最终目录:

```
src/pdf2md/
├── __init__.py               对外只导出 pdf_to_markdown / SkillResult
├── adapters/
│   └── entry.py              ← 合并 skill_entry + cli (单文件)
├── pipeline.py               ← 新增 _detect_capabilities + _build_document_profile
├── stages/                   ← 只剩 3 个 Stage
│   ├── extract.py
│   ├── compose.py
│   └── inspect.py
├── core/                     ← 不变 (ADR-007)
│   ├── models.py
│   ├── assets.py
│   └── ordering.py
├── observability.py          ← 不变 (ADR-005)
└── providers/                ← 不变 (ADR-004)
    ├── pdf_pymupdf.py
    ├── table_pdfplumber.py
    ├── ocr_tesseract.py
    └── layout_paddle.py
```

### 关键约束

1. **对外契约零变化**: `pdf_to_markdown()` 签名不变, `SkillOptions/SkillResult` 字段不变, 事件名不变, `SKILL.md/skill.yaml` 不变. Agent 调用方完全无感.
2. **事件模型保留 `stage="analyze"`**: 即便没有独立 `analyze.py` 文件, `_build_document_profile()` 仍被 `stage_timer(ctx, "analyze")` 包裹, 可观测性不变——Agent 读 `stage_timings` 看到的还是 4 个阶段.
3. **Capabilities dataclass 仍在 `core/models.py`**: 只下沉 `detect()` 函数到 pipeline 内部.
4. **文件命名更自然**: `adapters/entry.py` 同时导出 `pdf_to_markdown` (对 Skill) 和 `main` (对 CLI).

### 模块数量演进

V1 = 19 → V2 = 12 → V2.1 声称 10 → V2.2 实际 11 → **V2.3 = 8** (包含 observability).

相对 V1 减 11 个模块, **总代码行数仍在中小型 Skill 预期区间**.

## Consequences

### 变易

- **心智模型更小**: 新手看 `src/pdf2md/` 时只看到 `adapters/entry.py` + `pipeline.py` + `stages/ × 3` + `core/ × 3` + `observability.py` + `providers/ × 4`;
- **SkillOptions 新增字段只改一处**: `adapters/entry.py` 同时处理 Skill 和 CLI 参数;
- **`capabilities` 从 import 路径消失**: `from pdf2md.capabilities import detect` 这种 "只有一个函数的包" 消失;
- **analyze 的懒判断更灵活**: extract 可以 per-page 决定是否需要重新评估列数或扫描率, 避免启动时一次性全扫的开销;
- **Sprint S1 工程量略降**: 少写 3 个文件的骨架 + 3 个文件的单元测试壳.

### 变难

- **`adapters/entry.py` 单文件要同时处理两种入口**: 需要在文件顶端清晰分区 (`--- Skill API ---` / `--- CLI ---`); 建议用注释分隔或前置私有辅助函数.
- **`pipeline.py` 稍长** (~200 行): 比 V2.2 多 ~60 行 (capabilities + document_profile). 仍远低于合理上限, 可接受.
- **失去对"pipeline 四阶段完美对称"的美学追求**: 实际只有 3 个 Stage + 1 个 pipeline 内准备步骤. 用 `stage_timings` 的 4 个 key 保证**观测语义**仍完整.
- **ADR-006 的 "stages/ 四个 Stage" 描述过期**: 本 ADR 显式修正.

### 放弃的选项与理由

- **选项 A (保持 V2.2)**: 放弃. 3 处"为对称而对称"长期会变成改动税.
- **选项 B (合并 stages/ 三文件)**: 放弃. extract/compose/inspect 是真正不同的子领域, 各自 200-500 行, 合并会产生 1000+ 行巨型文件. **不可取**.

## Reversibility

高. 全部是**文件级移动 + import 路径调整**, 无逻辑变更:

- `adapters/entry.py` → 拆回 `skill_entry.py + cli.py`: 文本切割 + `git mv`, 15 分钟;
- `pipeline._detect_capabilities` → 抽回 `capabilities.py`: 剪切粘贴 + 加 import, 10 分钟;
- `pipeline._build_document_profile` → 抽回 `stages/analyze.py`: 同上, 10 分钟.

触发回退的条件:
- `detect()` 需要缓存 / 多次调用 / 单独监控 → 抽回 `capabilities.py`;
- analyze 阶段需要做语言检测 / 全局字体分析 / 复杂版面预判 (> 100 行) → 抽回 `stages/analyze.py`;
- CLI 长出独立参数体系 (非 `SkillOptions` 透传) → 拆回 `cli.py`.

## Relation to other ADRs

- **修正 ADR-006**: V2.1 宣称 "stages/ 四个 Stage" 改为 "三个 Stage + pipeline 内私有 analyze 步骤". `stage_timings` 的 key 不变.
- **不影响 ADR-001**: Skill-First 入口仍然是 `pdf_to_markdown`, 只是物理位置从 `skill_entry.py` 变 `entry.py`;
- **不影响 ADR-002**: 外置质量闭环不变;
- **不影响 ADR-003**: LayoutBlock 不变;
- **不影响 ADR-004**: providers 结构不变;
- **不影响 ADR-005**: 可观测性不变 (仍然 `stage="analyze"`);
- **不影响 ADR-007**: core/ 3 文件结构不变, ObservabilityEvent 归属不变.

## 最终模块清单 (V2.3)

| # | 路径 | 行数估算 | 职责 |
|---|---|---|---|
| 1 | `adapters/entry.py` | ~120 | Skill 入口 + CLI 入口 |
| 2 | `pipeline.py` | ~200 | 编排 + _detect_capabilities + _build_document_profile + maybe_single_retry |
| 3 | `stages/extract.py` | ~500 | 单页提取 (text/image/table/formula/ocr) |
| 4 | `stages/compose.py` | ~200 | 合并 + 排序 + Markdown 写入 |
| 5 | `stages/inspect.py` | ~250 | 质量检测 + 报告生成 |
| 6 | `core/models.py` | ~250 | 所有数据结构 |
| 7 | `core/assets.py` | ~120 | AssetManager (有状态) |
| 8 | `core/ordering.py` | ~200 | 阅读顺序算法 (纯函数) |
| 9 | `observability.py` | ~100 | 事件流 + trace_id + stage_timer |
| 10 | `providers/pdf_pymupdf.py` | ~150 | 必选 |
| 11 | `providers/table_pdfplumber.py` | ~100 | 可选 |
| 12 | `providers/ocr_tesseract.py` | ~80 | 可选 |
| 13 | `providers/layout_paddle.py` | ~80 | 可选 |

**合计 13 个 .py 文件**, 但在 **8 个导入路径**下组织 (adapters / pipeline / stages / core / observability / providers)——**心智规模是 8, 物理规模是 13**.

这是中小型 Skill 的合理形态.
