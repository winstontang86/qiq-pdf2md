# ADR-001: Skill-First 架构, CLI 作为副产物

## Status

Accepted — 2026-04-29

## Context

PDF2MD 的真实调用方是 **WorkBuddy / OpenClaw 等 Agent**，而非人类终端用户。然而 V1 架构（`docs/02-架构设计.md` V1 版，已归档）把入口定义为 3 条 CLI 命令：

```bash
pdf2md convert input.pdf -o output.md
pdf2md quality-check ...
pdf2md inspect ...
```

这种设计对人友好，但对 Agent 有 3 个问题：

1. **参数组合复杂**：Agent 不擅长选择并组合 flag；
2. **错误返回是 exit code**：Agent 难以据此决策；
3. **没有自描述**：Agent 不知道该 Skill 的触发时机、能力边界、输入输出契约。

我们也考虑过其他选项：

- **选项 A**：只做 CLI。优点：简单。缺点：Agent 用起来费劲，每次都得让 LLM 造 bash 命令。
- **选项 B**：只做 Skill（Python 函数）。优点：Agent 友好。缺点：失去人类调试/诊断场景。
- **选项 C**：双入口，一个为主，一个薄封装——**选择其一作为 canonical 入口**。

## Decision

采用**选项 C，且 Skill 为主、CLI 为副**：

1. 唯一 canonical 入口是 `pdf2md.adapters.skill_entry.pdf_to_markdown(pdf_path, options) -> SkillResult`；
2. CLI（`pdf2md.adapters.cli`）**仅仅是这个函数的薄封装**，不持有独立业务逻辑；
3. 所有新能力**先在 Skill 契约（`SkillOptions` / `SkillResult`）里设计**，再决定是否暴露为 CLI flag；
4. 根目录提供 **通用版 `SKILL.md`（自描述）+ `skill.yaml`（机器可读元数据）**，供 WorkBuddy / OpenClaw 等 Agent 注册发现。

## Consequences

### 变易

- Agent 通过单个函数调用即可使用全部能力；
- `SkillResult` 结构化可被 LLM 直接解析（含 `status`、`tier`、`warnings`、`quality_report`）；
- Skill 的注册发现、版本升级可以由 Agent 平台统一处理；
- CLI 代码量显著减少（≈ 80 行 click/typer 封装即可），维护成本下降。

### 变难

- 新增能力必须先评估 `SkillOptions` / `SkillResult` 契约是否需要扩展，流程多一步；
- 需要持续维护 `SKILL.md` / `skill.yaml` 与代码实际能力的一致性（通过 `tests/test_skill_contract.py` 契约测试保证）；
- 纯 CLI 用户少了一些专属"捷径 flag"（但可以通过 `options` 透传补齐）。

### 放弃的选项与理由

- **只做 CLI**：放弃。与项目目标（给 Agent 用）不符。
- **只做 Skill，不要 CLI**：放弃。调试和本地手动跑需要 CLI；且 CLI 作为薄封装成本很低。
- **双入口但地位平等**：放弃。平等的双入口会导致契约分裂——两边会逐渐不一致。必须钦定一个为 canonical。

## Reversibility

高。Skill Adapter 本质是一个函数；若未来发现方向错误，删掉 `adapters/skill_entry.py` 和根目录 `SKILL.md` / `skill.yaml`，把 `pipeline.run()` 改造回以 CLI 为中心，约 1 天工作量。
