# SKILL: pdf-to-markdown (qiq-pdf2md)

本 Skill 用于将 **PDF 本地转换为 Markdown**，在不依赖外部 API、大模型或云服务的前提下，尽量保留 PDF 中的**文字、图片、表格、公式和页面阅读顺序**。对于复杂论文、双栏排版、扫描版 PDF 等场景，会优先使用本地规则引擎与可选 OCR/版面增强能力；当表格、公式或扫描页无法稳定结构化还原时，会自动降级为对应区域截图或整页截图，确保输出结果不为空且资源引用可用。

> **Version**: 0.4.0
> **Category**: document-processing / local-only
> **Entry point**: `pdf2md.adapters.entry:pdf_to_markdown`
> **Companion metadata**: [`skill.yaml`](./skill.yaml)

---

## WHEN to use

当用户意图涉及以下任一情形时，Agent 应触发本 Skill：

- **转换**：把 PDF 文件转换为 Markdown（例如"把 report.pdf 转成 md"、"convert this paper to markdown"）；
- **阅读论文**：希望以 Markdown / 结构化形式阅读 PDF 论文（"读一下这篇论文"、"总结这份 PDF"之前需要先转换）；
- **内容提取**：需要从 PDF 中提取**图片 / 表格 / 公式**并以可引用的资源文件形式输出；
- **扫描件兜底**：面对扫描版 PDF，希望至少获得 OCR 文本或整页截图。

**触发词参考（中英）**：
`pdf 转 md`、`pdf2md`、`提取 pdf 图片`、`提取 pdf 表格`、`转成 markdown`、`读 pdf 论文`、`把 pdf 变成 md`、
`convert pdf to markdown`、`extract tables from pdf`、`parse this pdf`、`ocr this scanned pdf`。

---

## WHAT it guarantees

调用 `pdf_to_markdown(pdf_path, options)` 成功返回后，保证：

1. **时长可预测**：单次调用耗时 ≤ `options.max_seconds`（默认 **3600 秒 / 60 分钟**）；
2. **资源真实存在**：`output.md` 中引用的所有图片、表格截图、公式截图、整页截图路径在 `assets_dir` 中真实存在；
3. **扫描页兜底**：扫描版 PDF 至少返回 OCR 文本或整页截图，不会只输出空 Markdown；
4. **结构化返回**：始终返回 `SkillResult`（含 `status / tier / warnings / quality_report`），即使转换失败；**不会以异常中断 Agent 调用链**；
5. **质量报告可读**：若 `quality_report.json` 指出问题，`SkillResult.warnings` 中会写明关键症状和建议动作，便于 Agent 决策；
6. **无外部依赖**：完全本地执行，不调用任何 API / LLM / 云服务。

---

## WHAT it does NOT do

本 Skill **不负责**以下事项；Agent 需要自己处理或调用其他 Skill：

- ❌ 语义理解、摘要、翻译、改写（上游可串联 LLM Skill）；
- ❌ 手写公式识别、低清晰度扫描件的 100% 结构化还原；
- ❌ 调用 OpenAI / Claude / Gemini / 任何在线 OCR 或文档服务；
- ❌ 输出 DOCX、HTML 站点、PDF 再生——**只输出 Markdown + 资源目录 + 质量报告**；
- ❌ 持久化到云端存储——产物写到调用方指定的本地目录；
- ❌ 修改源 PDF 文件。

---

## INPUT contract

```python
def pdf_to_markdown(
    pdf_path: str,
    options: SkillOptions | dict | None = None,
) -> SkillResult
```

### Required

| 参数 | 类型 | 说明 |
| --- | --- | --- |
| `pdf_path` | str | PDF 文件的**绝对路径**。相对路径行为未定义。 |

### SkillOptions (all optional)

| 字段 | 类型 | 默认 | 说明 |
| --- | --- | --- | --- |
| `output_dir` | str | 同 PDF 目录 | 输出目录；生成 `<stem>.md` 和 `<stem>_assets/` |
| `max_seconds` | int | **3600** | 任务级总预算（秒）；超预算剩余页走整页截图兜底 |
| `max_seconds_per_page` | int | 30 | 单页硬超时 |
| `soft_timeout_seconds` | int | 25 | 单页软超时（超过则跳过高成本步骤） |
| `enable_ocr` | bool | true | 是否允许启用 OCR |
| `enable_layout_model` | bool | false | 是否允许启用增强版面分析（需 paddle） |
| `enable_table_structure` | bool | true | 是否尝试结构化解析表格 |
| `enable_formula_crop` | bool | true | 是否允许公式截图兜底 |
| `quality_threshold` | float | 0.90 | 质量通过阈值 |
| `render_dpi` | int | 200 | 主渲染 DPI |
| `fallback_render_dpi` | int | 150 | 兜底渲染 DPI |
| `retry_on_low_quality` | bool | false | **是否允许单次针对性重试**（由 Agent 决策） |
| `max_retry_per_page` | int | 2 | 单次重试中单页最多再试几次 |
| `log_level` | enum | `"info"` | 日志级别：`debug / info / warn / error`（ADR-005） |
| `include_events` | bool | true | 是否在 SkillResult 中包含关键事件列表 |
| `log_file` | str \| null | null | 若非空，JSON 事件日志同时写入该文件（每行一个事件） |

---

## OUTPUT contract

`SkillResult` 是 dataclass / dict，Agent 可直接读字段：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `status` | `"ok" \| "partial" \| "failed"` | 成功 / 部分成功（如预算耗尽）/ 失败 |
| `output_md_path` | str \| null | 生成的 Markdown 文件绝对路径 |
| `assets_dir` | str \| null | 资源目录绝对路径 |
| `report_path` | str \| null | `quality_report.json` 绝对路径 |
| `quality_report` | object | 内嵌的质量报告（passed, score, threshold, issues[], retry_plan[]） |
| `capabilities_used` | list[str] | 实际使用到的可选能力，如 `["pymupdf","pdfplumber","tesseract"]` |
| `tier` | `"basic" \| "standard" \| "enhanced"` | 当前运行环境能力档位 |
| `warnings` | list[str] | 关键警告；Agent 决策时优先读这个 |
| `elapsed_seconds` | float | 本次调用总耗时 |
| `pages_total` | int | 总页数 |
| `pages_fallback` | int | 走整页截图兜底的页数 |
| `trace_id` | str | **本次调用唯一 ID**；用于 `grep` JSON 日志还原全链路（ADR-005） |
| `events` | list[object] | **关键事件列表**（默认只包含 warn 及以上 + 阶段边界 + 预算/降级事件）。可通过 `include_events=false` 关闭 |
| `stage_timings` | object | **各 Stage 耗时（毫秒）**，便于 Agent 一眼看出瓶颈，如 `{"analyze":120,"extract":48000,"compose":1100,"inspect":340}` |

### 典型返回（示例）

```json
{
  "status": "ok",
  "output_md_path": "/data/paper.md",
  "assets_dir": "/data/paper_assets",
  "report_path": "/data/paper.quality_report.json",
  "quality_report": {
    "passed": true,
    "score": 0.94,
    "threshold": 0.90,
    "issues": [],
    "retry_plan": []
  },
  "capabilities_used": ["pymupdf", "pdfplumber", "tesseract"],
  "tier": "standard",
  "warnings": [],
  "elapsed_seconds": 38.2,
  "pages_total": 12,
  "pages_fallback": 0,
  "trace_id": "7af3b9e2-...",
  "events": [
    {"ts":"...","stage":"entry","event":"pipeline_start","level":"info"},
    {"ts":"...","stage":"capabilities","event":"capability_probed","level":"info","data":{"tier":"standard"}},
    {"ts":"...","stage":"entry","event":"pipeline_end","level":"info","elapsed_ms":38200}
  ],
  "stage_timings": { "analyze": 120, "extract": 35800, "compose": 1900, "inspect": 380 }
}
```

### 部分成功（预算耗尽）

```json
{
  "status": "partial",
  "quality_report": { "passed": false, "score": 0.78, "...": "..." },
  "warnings": [
    "Task budget exhausted after page 120; remaining 45 pages fell back to full-page screenshots.",
    "3 tables on pages 23,41,88 degraded to table_image; consider re-running with retry_on_low_quality=true."
  ],
  "pages_total": 165,
  "pages_fallback": 45,
  "trace_id": "3e77b8a1-...",
  "events": [
    {"ts":"...","stage":"budget","event":"budget_warning","level":"warn","data":{"remaining_seconds":720,"pages_left":75}},
    {"ts":"...","stage":"budget","event":"budget_exhausted","level":"warn","data":{"pages_fallback":45}},
    {"ts":"...","stage":"fallback","event":"degraded","level":"warn","page_index":23,"data":{"from":"table_md","to":"table_image","reason":"low_confidence"}}
  ],
  "stage_timings": { "analyze": 310, "extract": 3598000, "compose": 800, "inspect": 290 }
}
```

---

## HOW Agent should decide next steps

Agent 拿到 `SkillResult` 后，建议的决策流：

```
if status == "ok" and quality_report.passed:
    直接使用结果
elif status == "ok" and not passed:
    读 warnings 判断问题严重性:
      - 若用户只需正文摘要, 接受结果
      - 若表格/公式质量是硬需求, 二次调用: retry_on_low_quality=True
elif status == "partial":
    读 pages_fallback 决定:
      - 若可接受部分降级, 使用结果
      - 若不可接受, 增大 max_seconds 重新调用
      - 或使用分段调用策略 (按页范围多次调用)
elif status == "failed":
    读 warnings 中的错误码:
      - "INPUT_NOT_FOUND" / "INPUT_CORRUPTED" → 告知用户
      - 其他 → 提示用户或向运维反馈
```

---

## CAPABILITY TIERS

本 Skill 在运行时探测可选依赖，自动落入一个 tier：

| Tier | 必备 | 具备的能力 |
| --- | --- | --- |
| `basic` | `pymupdf` | 原生文字 PDF、内嵌图片；扫描页只能输出整页截图 |
| `standard` | + `pdfplumber` + `tesseract` | 结构化表格（Markdown/HTML）、扫描页 OCR、双栏阅读顺序 |
| `enhanced` | + `paddleocr` | 复杂版面分析、扫描论文增强 |

Agent 在调用前可读取 `skill.yaml` 的 `capabilities` 字段了解当前环境 tier，避免对能力做错误假设。

---

## OBSERVABILITY（ADR-005）

本 Skill 内建**结构化事件流**，便于 Agent 观测执行过程和定位问题。事件由 `observability.py` 统一产生，有三个出口：

### 1. JSON 日志（stderr 或 `log_file`）

每行一个事件：

```json
{"ts":"2026-04-29T10:12:03.145+08:00","trace_id":"7af3...","stage":"extract","event":"page_end","level":"info","page_index":17,"elapsed_ms":2380,"data":{"strategy":"native+ocr","blocks":14}}
```

运维可用 `jq`/`grep trace_id` 按调用还原全链路。

### 2. `SkillResult.events`

Agent 读取返回值中的 `events` 即可**无需读日志**定位问题。默认只返回关键事件：`pipeline_start/end`、`stage_start/end`、`capability_probed`、`budget_*`、`provider_error / provider_unavailable`、`degraded`、`quality_issue`、`retry_attempt`、页级超时。

### 3. `SkillResult.stage_timings`

形如 `{"analyze":120,"extract":48000,"compose":1100,"inspect":340}`，单位毫秒。Agent 一眼判断：哪个 Stage 是瓶颈？

### 常见排障姿势

| 现象 | Agent 操作 |
|---|---|
| 调用慢 | 读 `stage_timings` 找最耗时 Stage；读 `events` 中该 Stage 的 `page_*` |
| 质量低 | 读 `events` 中所有 `degraded` 与 `quality_issue` |
| 超时返回 `partial` | 看有无 `budget_warning` / `budget_exhausted`；下次加大 `max_seconds` |
| Provider 静默 | 查 `provider_error` / `provider_unavailable` |

### 降噪开关

- `options.log_level = "warn"` 减少 JSON 日志量（默认 `info`）；
- `options.include_events = False` 让 `SkillResult.events = []`（极简返回）；
- `options.log_file` 指定独立日志文件。

---

## SAFETY & LIMITS

- **本地执行**：不会向任何网络地址发出请求；
- **只读输入**：不修改源 PDF；
- **限幅资源**：默认 60 分钟预算；DPI 可调；**不会**因为单次调用耗尽磁盘（assets 目录大小与页数成线性）；
- **错误安全**：所有异常均被 pipeline 捕获并转换为 `status="failed"` + `warnings`，不会让 Agent 调用链崩溃。

---

## VERSIONING

- 对外契约（`pdf_to_markdown` 签名、`SkillOptions` 字段、`SkillResult` 字段）遵循 **semver**；
- 字段**新增**为 minor 版本；字段**删除/改语义**为 major 版本；
- 详情见 `docs/adr/` 与 CHANGELOG。
