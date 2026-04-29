# CHANGELOG

遵循 [semver](https://semver.org/)；对外契约 = `pdf_to_markdown` 签名 + `SkillOptions` + `SkillResult` + 事件名。

## 0.4.2

- **表格策略简化**：native 后端不再尝试把表格重建为 Markdown；检测到表格区域后统一输出 `table_image` 截图，避免复杂表头、合并单元格、密集数值表在 Markdown 中失真。
- **FigureRegion 修复**：修复 `extract_figure_regions()` 第二轮聚类中 raster xref list 被加入 set 导致的 `unhashable type: 'list'`。
- **质量评分调整**：`table_image` 视为可接受表格产物，不再因未生成 `table_md` 扣分；历史 `table_md/table_html` 仍保持兼容。
- **重试逻辑调整**：`rerun_table_with_image_fallback` 保持表格检测开启，重跑后直接产出截图表格。

## 0.4.1

- **矢量图抓取**：针对 LaTeX/Beamer 导出的论文（Figure 是矢量绘制而非位图），
  新增 `providers.pdf_pymupdf.extract_vector_figures(doc, page)`，
  用空间聚类把 `get_drawings()` 合并成"图表区域"；`_extract_images` 追加第四档
  "矢量图截图"（source=`vector_crop`）。新增 `SkillOptions.enable_vector_figure_crop`（默认 True）。
- **图内标签屏蔽**：`compose._dedup` 扩展——`source="vector_crop"` 的 image bbox 内的
  text / heading 视作"图内标签"，整体从正文中删除，避免 Figure 标签漏进正文。
- **FIGURE_MISSED 维度**：`inspect._check_figure_coverage` 对高密度矢量绘制页面
  但无图像输出的情况发 warning，不影响 passed 但可进入 retry_plan。
- **运行时依赖检查**：`pipeline._detect_capabilities` 区分"Python 模块可用"与
  "系统二进制可用"（对 tesseract 用 `shutil.which`）；缺依赖时发 `provider_unavailable`
  事件并把具体的 `pip install` / `winget install` 命令写进 `SkillResult.warnings`，
  Agent 可直接读取处理。
- **Skill 安装器** `tools/install_skill.py`：端到端一步安装——解压 zip + 自动
  `pip install pdfplumber pytesseract` + 导入校验。
  - `python tools/install_skill.py <zip>` 默认装到 `~/.workbuddy/skills/<name>/`；
  - `--dest` 自定义；`--no-deps` 跳过依赖；`--python` 绑定指定解释器。
- 修复 `core/assets.AssetManager` 缺失 `figure` kind 导致扩展名回落到 `.bin`。
- 新增 5 个针对矢量图 / shadow 去重 / 依赖警告的集成测试；全量 63 → 68 仍 100% 通过。

## 打包与安装流程修复 (Unreleased · earlier)

- **打包工具** `tools/build_skill.py`：零依赖、可重现（sha256 稳定）的 Skill 打包脚本；
  产出 `dist/qiq-pdf2md-<version>.zip` + `.sha256` + `.manifest.json`。
  - `python tools/build_skill.py` 直接打包；
  - `--check` 干跑列出文件；
  - `--format tar` 改生成 tar.gz；
  - Zip 内所有条目以 `qiq-pdf2md-<version>/` 为前缀，解压自成一目录。
- `.gitignore` 完整化：忽略 `.workbuddy/`、`.codebuddy/`、`.pytest_cache/`、
  `dist/`、`build/`、`*.egg-info/`、`__pycache__/`、tests/fixtures 生成物等。
- 新增 5 个 build_skill 集成测试；全量测试 56 → 61 仍 100% 通过。
- 审计修复：
  - 清理本地 `__pycache__/.pytest_cache/dist-audit` 等临时产物；
  - `quality-check` 读取 `--report`，输出 `score/issues/retry_plan/per_page_scores`；
  - `convert --assets` 移动资源目录后同步重写 Markdown 图片链接；
  - 将 `test_retry_dispatch_fullpage_fallback` 从 `assert True` 改为真实覆盖 `maybe_single_retry` 分派；
  - 更新 `extract.py` 顶部过期 S1/S2 占位注释。

## 0.4.0 (S4) — 完整度补齐

- **H1** 字体字号元信息：`pdf_pymupdf.extract_text_blocks` 升级到 `get_text("dict")`，
  每个 text 块带 `font/size_avg/size_max/is_bold/is_italic`，存入 `LayoutBlock.metadata`；
  heading 判定叠加"大字号 + 加粗 + 短文本"启发。
- **H2** 图片区域截图兜底（docs/01 §4.4 第二档）：原图提取失败时按 bbox 截图，
  新增 `providers.pdf_pymupdf.render_clip_png` 公共函数。
- **H3** 重试策略分派（docs/01 §4.9）：`maybe_single_retry` 真正按 `RetryAction.action` 执行——
  `fullpage_fallback` 直接整页 / `rerun_ocr_higher_dpi` 临时 1.5× DPI /
  `rerun_table_with_image_fallback` 临时关结构化表格 / `rerun_formula_as_image` 强制公式截图 / 其他默认重跑。
- **H4** Markdown 结构合法性维度（docs/01 §4.8）：`_check_md_structure` 检查
  代码块 fence 成对 + Markdown 表格列数一致 + 图片引用可达；不加权总分，但可触发
  `MD_STRUCTURE_INVALID` critical issue 使 `passed=False`。
- **H5** CLI 细化（docs/01 §5.1/§5.3）：
  - `convert` 新增 `--assets --quality-report --max-seconds-per-page --enable-layout-model`；
  - `inspect` 输出新增 `columns_detected / tables_count / text_blocks[].font·size_avg·is_bold`。
- 版本：`0.3.0 → 0.4.0`；测试 49 → 56。

## 0.3.0 (S3) — enhanced tier + 页眉/公式打磨

- 公式检测（`_formula_signal`）：基于数学符号密度 + LaTeX 关键词 + 等号短文本的启发；
  - 普通公式 → `formula_text` 块（`$$...$$` 渲染）；
  - 复杂公式（多换行 + 超高密度）→ `formula_image` 截图 + `degraded` 事件；
  - compose 层对 formula 位置的 text 块做阴影去重。
- `core.ordering.filter_header_footer`：跨页重复检测 / 纯页码 / margin 内极短文本三条启发；
  - `reorder` 内部自动调用，对外无需改变；
  - 单页 PDF 不触发以避免误伤。
- PaddleOCR Structure 封装 (`providers/layout_paddle`) 完备化：
  - 惰性单例构造，失败后标记不重试；
  - `AVAILABLE` 探测只 import 不加载模型。
- `inspect` 新增 `_score_formulas` 维度；`FORMULA_GARBLED` 问题码可进入 retry_plan。
- 新增测试（+14）：头脚过滤、公式信号、formula_text 端对端、`--retry-until-pass` 冒烟。
- 版本：`0.2.0 → 0.3.0`。

## 0.2.0 (S2) — standard tier

- OCR（pytesseract）：真实 `recognize`，行级聚合 + 置信度过滤 + 像素→PDF 坐标转换。
- 表格（pdfplumber）：`extract_tables` + `is_reliable` + `to_markdown`；
  - 三档降级：`table_md` → `table_image` → 整页兜底。
- `inspect` 维度扩展：coverage/assets 外新增 ordering/tables/ocr/performance。
- CLI 子命令落地：`quality-check`（资源完整性）、`inspect`（单页诊断）。
- 代码质量修复：
  - P0 pipeline 一次 open/close PDF（性能提升 10×）；
  - P1 `SkillResult.events` 改活引用，`pipeline_end` 自动闭合；
  - P6 失败路径也产出最小事件序列；
  - P7 `_heading_guess` 增强（关键词白名单 + 编号正则 + 全大写检测）。
- 新增测试（+12）：预算耗尽、inspect 各维度、CLI 子命令。

## 0.1.0 (S1) — basic tier

- Skill-First 三层架构（ADR-001~008）落地：
  - `adapters/entry.py` 单文件双入口；
  - `pipeline.py` 含 `_detect_capabilities` + `_build_document_profile`；
  - `stages/{extract,compose,inspect}` 三个 Stage；
  - `core/{models,assets,ordering}` 三文件；
  - `observability.py` 事件流 + trace_id + stage_timings；
  - `providers/` 四个可选依赖薄封装。
- basic tier 闭环：原生文本 + 内嵌图片 + 整页兜底。
- 23 个测试全绿，CLI `convert` 子命令可用。
