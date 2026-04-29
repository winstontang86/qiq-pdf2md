# ADR 索引

本目录记录 PDF2MD 项目的架构决策（Architecture Decision Record）。每条 ADR 回答三个问题：

1. **Context**：我们为什么需要做这个决定？
2. **Decision**：我们决定怎么做？
3. **Consequences**：有什么变容易了、什么变难了？

| 编号 | 标题 | 状态 |
| --- | --- | --- |
| ADR-001 | [Skill-First 架构, CLI 作为副产物](./ADR-001-skill-first.md) | Accepted |
| ADR-002 | [外置质量闭环, Pipeline 不自带重试](./ADR-002-外置质量闭环.md) | Accepted |
| ADR-003 | [LayoutBlock 保持扁平, 用 block_type 字面量替代子类继承](./ADR-003-扁平LayoutBlock.md) | Accepted |
| ADR-004 | [v0.1 不定义通用插件协议, 用可选依赖探测替代](./ADR-004-延迟插件协议.md) | Accepted |
| ADR-005 | [用结构化事件流作为可观测性原语, 不引入 OTel/Prometheus](./ADR-005-可观测性事件流.md) | Accepted |
| ADR-006 | [架构简化 · 压平 pipeline 子包, 合并 core 模块](./ADR-006-架构简化.md) | Accepted (部分被 ADR-007 / ADR-008 修正) |
| ADR-007 | [合并取舍修正 · services.py 拆回, ObservabilityEvent 归位](./ADR-007-合并取舍修正.md) | Accepted |
| ADR-008 | [中小型 Skill 精简三合一 · 合并 Adapter / 下沉 Capabilities / 删 Analyze Stage](./ADR-008-中小型Skill精简.md) | Accepted |

## 编写规范

- 编号递增，不复用已作废的编号；
- 一旦进入 `Accepted` 状态，不直接修改，而是用新 ADR `Supersedes` 它；
- 每条 ADR 至少说明**一个放弃的选项**和**放弃的理由**，避免"这是最佳实践"式空话。
