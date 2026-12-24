# Agent Note: 维护者 knowhow 技能并入 AGENTS.md

Status: implemented

## Problem

`maintainers/skills/short-drama-knowhow` 是只给维护者用的技能，要手动建软链才能调用。维护者本机的 Claude Code 与 Codex 都没有安装它，现存会话记录里也没有调用；近期的模型方言与工艺更新来自官方文档和生成实测，不走这套流程。它的规则分级、免盲评条件与 `CONTRIBUTING.md` 重复，全仓精简时还要跟着改。真正只写在它里面的是脱敏改写、隔离要求和盲评步骤。

## Decision

- 删除 `maintainers/` 整个目录。`AGENTS.md` 新增「从非公开材料提炼经验」一节，保留只读隔离、脱敏改写、反查与阻断级规则盲评；`CLAUDE.md` 引用 `AGENTS.md`，各宿主读到同一份。
- `CONTRIBUTING.md` 改为指向该节，去掉软链安装说明；按规则等级验证的要求不变。
- 测试不再扫描 `maintainers/`，只针对该目录的凭据扫描一并删除；`.omx/` 加入「私有材料必须被忽略且未入库」的断言。`.gitignore` 与测试里的 `maintainers/evals/` 一并删除，私有盲测材料只放仓库外或 `.omx/evals/`。
- 受保护发布门禁（`tests/private_release_gate.py`）不变。

本篇推翻 [私有 knowhow 技能与受保护发布门禁留在公共树之外](../process/2026-07-21-private-knowhow-and-protected-release-gate.md) 中保留独立维护者技能的部分，门禁部分仍然有效。

## Alternatives considered

- **保留技能**。最强理由：定期研读非公开材料时，技能能让 Agent 每次照完整流程走。不用：没有看到实际调用，关键步骤写进 `AGENTS.md` 后不必安装也能读到。
- **改成 `maintainers/private-material.md` 单独一份文档**。最强理由：不占每次会话的上下文。不用：为一份短文档留一个顶层目录，还要靠别处的链接才会被读到。

## Consequences

- **收益**：少一个技能和一个顶层目录；脱敏要求在每次会话里都可见，不依赖软链。
- **代价**：`AGENTS.md` 每次会话多载入一小节；研究笔记的五项要素、选样建议和虚构示例不再保留，需要时查 Git 历史。
