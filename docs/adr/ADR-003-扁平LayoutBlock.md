# ADR-003: LayoutBlock 保持扁平, 用 block_type 字面量替代子类继承

## Status

Accepted — 2026-04-29

## Context

V1 架构（`docs/03-架构设计图.md` V1 版，已归档）把 `LayoutBlock` 设计为基类，并定义了 7 个子类：

```
LayoutBlock
├── TextBlock
├── ImageBlock
├── TableBlock
├── TableImageBlock
├── FormulaBlock
├── FormulaImageBlock
└── PageFallbackBlock
```

这在 OO 直觉上"干净"，但在本项目的现实里会带来问题：

1. **所有子类结构几乎相同**：都带 `bbox / content / markdown / asset_path / confidence / source / metadata`，差异只在 `block_type` 的语义；
2. **新增类型成本高**：未来加"代码块 / 引用块 / 列表块 / 脚注块"都要新建类、改类层级、调整序列化；
3. **类型分派并不是多态**：90% 的"根据类型不同行为"发生在 `compose.py` 的渲染逻辑里（`text → 正文段落`、`table_image → 图片引用`、`formula_image → 图片引用`），用 `if isinstance(...)` 链比用 `match block_type:` 反而更啰嗦。
4. **JSON 序列化困难**：继承层级给 Agent 返回数据时需要额外的类型标签（`__type__`）或自定义编码器。

我们考虑过：

- **选项 A**：V1 的基类 + 7 子类；
- **选项 B**：扁平 dataclass + `block_type: Literal[...]` 字面量；
- **选项 C**：用 Pydantic Discriminated Union。

## Decision

采用**选项 B**：

```python
BlockType = Literal[
    "text", "heading",
    "image",
    "table_image",  # V2.4 主流程唯一表格输出类型；table_md/table_html 已废弃
    "formula_text", "formula_image",
    "page_fallback",
]

@dataclass
class LayoutBlock:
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
```

新增类型 = 新增字面量，无需动类层级。类型相关的渲染逻辑统一在 `compose.py` 用 `match block_type:` 分派。

## Consequences

### 变易

- 新增 block 类型零重构成本；
- 直接 `asdict(block)` 即可 JSON 序列化，Agent 无需理解类型层级；
- 字段一致性由 dataclass 保证，不存在"某个子类少了某字段"的隐患；
- 单元测试更简单（不需要 mock 子类）。

### 变难

- 失去"某类型必须有/不能有某字段"的静态保证（例如 `text` 类型理论上不该有 `asset_path`）。**补偿**：在 `core/block_types.py` 中用函数做运行时校验：`validate_block(block) -> list[str]`。
- `match block_type` 分派的 `default` 分支必须显式处理（否则静默跳过新类型）。**补偿**：在 `compose.py` 的 match 语句中加 `case _: raise AssertionError(...)`。

### 放弃的选项与理由

- **选项 A (V1 的子类继承)**：放弃。前述 4 个问题不划算。
- **选项 C (Pydantic Discriminated Union)**：放弃。引入 Pydantic 依赖对一个**轻量 Skill** 过重；dataclass 足够。

## Reversibility

高。如果某天真的需要子类多态（例如某类型的行为完全不同于渲染分派），把 dataclass 改成 base class、针对少数类型派生子类即可，已有字段布局不变。
