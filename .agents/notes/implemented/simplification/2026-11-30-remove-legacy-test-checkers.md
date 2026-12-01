# Agent Note: 删除 tests/legacy 与旧格式回归，测试里的正则只做抽取

Status: implemented

## Problem

[旧 JSON 检查器移出技能](2026-10-20-retire-legacy-json-checkers.md) 把九个退役检查器搬进 `tests/legacy/`，只为让旧结构化格式的 `examples/golden-project/` 与 `evaluations/让你管账号/reference-run` 两套回归继续跑。之后 `screenplay_index.py` 也迁了进去。结果仓库里还养着一套没人用的检查口径：约 1,500 行旧索引器、八个旧检查器、四个专测它们的测试文件，以及一个只为旧项目改写引用写法的 `tools/compact_refs.py`。现行五文档工作流不产出这些 JSON/JSONL，维护者要求不再保留 legacy。

同一轮对测试里正则的审查发现五处问题，其中四处在测试里用关键字猜语义或根本没在验东西：

- `test_output_language.py` 的 `HARDCODED_PROMPT_BODY_RE` 扫全部参考文档找「in Chinese」等词：`Mandarin Chinese` 这种写台词口语语种的句子会误报，`write the prompt body in Simplified Chinese` 却漏报。同文件的 `HARDCODED_LANGUAGE_RE` 与 `assertIn("#/format/prompt_language")` 也是钉文案。三个提示词技能早已没有 `assets/` 模板，这些检查没有结构上的对象可守。
- `test_suite_anatomy.py` 的 `DiagnosticCatalogueTests` 找 `_finding("...")`，现行脚本都用 `{"code": ...}` 字典，收集到的诊断码恒为 0，测试永远通过。
- `test_shipping_boundaries.py` 的网络导入检查用行首正则：`import json, socket` 绕得过去，docstring 里一行 `import requests` 却会误报；`runtime_lookup` 用 `.{0,32}` 猜「查数据库」的意图，注释就能触发。

## Decision

- 删除 `tests/legacy/` 全部九个脚本，以及只测它们的 `tests/test_motion_timing_check.py`、`tests/test_structural_validators.py`、`tests/test_screenplay_index.py`、`tests/test_golden_project.py`。`test_guards_bite.py` 去掉四个依赖旧检查器的类，其余照旧。
- 混在旧测试文件里、实际测 `duration_estimate.py` 的用例搬到新文件 `tests/test_duration_estimate_grammar.py`：纯现行脚本的用例原样搬，同时调用旧索引器和 `duration_estimate` 的六个用例只保留 `duration_estimate` 那一半。
- 删除 `examples/golden-project/`、`tools/compact_refs.py`，以及用早期字段名写成、不兼容现行检查器的 `examples/excerpt-chain/` 历史节选；`examples/` 只剩 `creator-first/`。`test_reference_integrity.py` 只保留检查现行模板指针的 `ShippedTemplateReferenceTests`。`tests/fixtures/authoring-records/` 仍被这条检查与 `test_suite_anatomy.py` 读取，保留。
- `evaluations/让你管账号/reference-run` 保留：公开文档链接它，发布候选的主工作流实跑也用它的原著。`test_workflow_evaluation.py` 不再用旧检查器扫它，只用现行脚本核对章节索引能否重算、剧本估时是否不变、项目状态是否全部 `accepted`。
- 删除两条语言关键字测试和诊断码目录测试；网络导入检查改为一个按语法树读取 `import`、`from ... import`、`__import__("x")`、`importlib.import_module("x")` 的 `outbound_clients()`，主脚本与创作台共用，并加一条用例证明注释、docstring 不再误报，`import json, socket` 不再漏报；`runtime_lookup` 删除。
- CI 的测试名单与路径门控去掉 golden-project；`examples/README.md`、`evaluations/README.md` 与 `.gitignore` 注释同步。

## Alternatives considered

- **保留 golden-project，只删检查器**。最强理由：八集完整项目是仓库里唯一能全量解析引用的样本，`ReferenceIntegrityTests` 靠它抓到过悬空指针。不用：它是旧 JSON 格式，现行工作流不再产出这些引用；指针检查真正要守的是会被复制的现行模板，那部分保留了。
- **连 reference-run 一起删**。最强理由：它也是旧格式产物，删了仓库更干净。不用：公开文档逐条链接它的拆解产物，发布候选实跑要用它的原著；它现在只作历史记录和输入，不再要求旧检查器认可。
- **把语言关键字正则收紧成词边界匹配**。最强理由：改动小，保留一道防线。不用：问题在于用词汇判断一句话的意思，收紧只换一批误报和漏报；这类判断按规则分级属于审稿，不写成测试。
- **诊断码测试改用 `ast` 收集 `"code"` 常量再对照文档**。最强理由：确定性，能真正发现未登记的码。不用：现行技能没有维护诊断码目录，先要定目录格式再谈对照，这次不造新契约。

## Consequences

- **收益**：
  - 仓库只剩一套检查口径，枚举脚本的人或 agent 不会再碰到退役检查器。
  - 测试数从 982 降到 870，删掉的都是只验旧代码或空跑的用例；现行脚本的用例全部保留。
  - 网络导入检查读语法树，不再受注释和 import 写法影响。
- **代价**：
  - 旧索引器与 `duration_estimate` 的跨解析器一致性对照随旧索引器一起消失。
  - `skills/short-drama/scripts/creator_markdown_check.py` 与 `creator_views.py` 的注释仍提到已删除的 `screenplay_index.py`；改它们会变动技能包字节，留到下次改这两个脚本时一起更正。
  - 若以后需要完整项目级回归，要用五文档格式另做一份夹具。
