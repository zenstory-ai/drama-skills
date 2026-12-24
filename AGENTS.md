# AGENTS.md

短剧技能套件：一组把小说或创意做成短剧、漫剧的 agent skill，覆盖拆原著、写剧本、视觉设定、
分镜、图片与视频提示词、生产、剪辑、审查和本地创作台（Dashboard）。本文件是 agent 改这个
仓库时的约定；细则与理由见 [CONTRIBUTING.md](CONTRIBUTING.md)、[DESIGN.md](DESIGN.md) 和
`.agents/notes/`。

## 仓库结构

- `skills/*`：面向创作者的技能，每个目录是独立安装单元（`SKILL.md`、`references/`、
  `scripts/` 等）。`skills/short-drama` 负责项目初始化、跨阶段路由和 Dashboard。
- `src/_shared/` 与 `tools/sync_shared.py`：跨技能共享纯逻辑的权威源码及构建期同步工具，
  按标记区回填进独立技能脚本，保持运行时零跨目录依赖。
- `tests/`：unittest 测试（含 `tests/remotion-typecheck/` 独立 Remotion TypeScript 类型检查）；
  `evaluations/`：主工作流评估与人工实跑做法；`examples/`：合成示例。
- `pyproject.toml`：`ruff` 规则与 `py39` 目标版本配置；`.release/policy.json`：发布策略；
  `.clawhub/`：ClawHub 分发清单，说明见 `.clawhub/README.md`。

## 改动前

- 读 CONTRIBUTING.md；改创作台（`skills/short-drama/assets/dashboard/`、
  `skills/short-drama/scripts/dashboard_server.py`）先读 DESIGN.md。
- 非平凡改动先搜决策笔记，见下文「重要改动必须留笔记」。

## 硬规则

1. **技能自包含**：改一个技能，改动只落在它自己的目录。技能内 Markdown 相对链接解析后必须
   仍在本目录（`tests/test_installation_resolution.py` 检查）；跨技能只按技能名路由
   （如 `short-drama-review`），不链对方的文件。
2. **知识与做法优先（硬门禁 vs 软门禁）**：新能力先写进 `SKILL.md` 工作流或 `references/`；
   脚本遵循**软门禁原则**——只有 100% 确定性的机械/安全检查（ID 存在性与唯一性、本地文件路径与
   符号链接安全、时长算术加总、下游必需字段、付费/外发确认令牌）设为硬阻断 `ERROR`
   （对应 `structural_invariant`）；其余一切启发式检查、跨语种提示词名称提醒、语义保真或正文锁词
   核查一律做成**软门禁**（脚本输出 `WARNING` 提醒 Agent 重点复核而不粗暴报错，或交由
   `short-drama-review` 按 `reviewed_invariant` 结合上下文审定），不把创作判断写成规则代码。
3. **规则分级**：每条规范归入 `structural_invariant`（100% 确定性硬门禁，脚本阻断） /
   `reviewed_invariant`（需结合上下文与语义审定的内容底线，由审稿或脚本软 `WARNING` 提醒把关） /
   `craft_default` / `taste_option`；不得把统一的字数、比例、数量配方设为质量门槛。
4. **所有权与审查分离**：每个产物只有一个负责技能；修订不能冒充审查 verdict，自检要如实标注。
5. **来源边界**：不得提交非公开项目内容、内部标识、私有网址、供应商任务或媒体文件，
   示例一律合成改写；私有词表、扫描命中和私有来源指纹不得提交或写入公共日志。
6. **测试证明行为，不钉死文案**：不得新增只断言文档或源码包含/不包含某个字符串的测试。
7. **Python 下限 3.9**：`skills/*/scripts/*.py` 不得使用高于下限的标准库 API；下限同时写在
   各脚本的 `MINIMUM_PYTHON` 与两份 README，测试核对三处一致。
8. **创作台**：只用 Python 标准库服务端与原生 HTML/CSS/JS，不加依赖；仅回环访问、Host/Origin
   校验、路径约束、拒绝符号链接、原子保存与并发编辑保护都不得去掉；不把项目 HTML 注入 DOM；
   每个 server action 要有单元与 HTTP 测试。

## 从非公开材料提炼经验

只在维护者明确授权时做，日常创作与普通改动用不到。

1. **只读与隔离**：未获授权或无法确认只读就停下，改用虚构样例。原文、媒体、凭据、来源名称和
   研究笔记只留在仓库外或已忽略的 `.omx/evals/`，不写进仓库、测试样例或公共日志。
2. **只带走做法**：写清「解决什么问题、在什么前提下怎么做、什么情况不适用」。单个项目的口味和
   偶然数字不当通则；成因说不清就先不写。
3. **脱敏改写**：删净项目、人物、机构、编号、路径和原稿字句；打散可辨认的「题材 + 人物关系 +
   场景 + 道具 + 反转」组合；示例换全新的题材、关系和动作重编，只换人名、地名、性别或年代仍算照搬。
4. **反查**：拿草稿对照研究笔记，仍能凭顺序、用词或设定认出原项目，就继续改写或放弃。
5. **盲评**：只有新增或收紧 `structural_invariant` / `reviewed_invariant` 才需要。用虚构测试题
   （至少一组目标场景、一组反例场景），让两个干净子会话各用匿名 A / B 版技能生成样本，再由未参与
   起草的第三个子会话在不知新旧的情况下评：硬伤是否消除、反例是否误伤、指令是否变重、有无来源
   痕迹。有误伤或增益不明就降为 `craft_default` 或放弃。

## 验证

每次改动后必跑：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests -v
ruff check --no-cache .
python3 tools/sync_shared.py --check
```

- 改了 `skills/*/scripts/` 时，按 CONTRIBUTING.md「Python 版本下限」在 3.9 解释器上再跑一次；
  改了 `src/_shared/` 需先跑 `python3 tools/sync_shared.py --write` 再校验。
- CI（`.github/workflows/ci.yml`）按改动路径门控并统一汇总至 `ci-gate`：纯文档 PR 走快速
  `docs-checks` 契约检查；代码 PR 与 `main` 推送另跑 Python 3.9/3.14 测试矩阵（含
  `FFMPEG_REQUIRED=1` fail-closed 媒体测试）、按 `pyproject.toml` 配置的固定版本 `ruff` 与
  覆盖 Python 3.9 下限及 3.10+ 的严格 `mypy`、Remotion TypeScript 类型检查
  （`tests/remotion-typecheck/`）、Dashboard 真实浏览器回归（`tests.test_dashboard_browser`，
  需 Playwright）和 Windows 回归。
- 发布候选另跑 `python3 -m unittest tests.test_workflow_evaluation`，并按
  [evaluations/README.md](evaluations/README.md) 在固定提交上人工实跑一次。
- 受保护发布检查（仓库外私有词表、fail-closed）见 CONTRIBUTING.md；普通开发不能声称已做过。

## 版本与发布

- 版本号遵循语义化版本，只写在根目录 `VERSION`（`.release/policy.json` 的 `versionFiles`
  唯一一项）。ClawHub 各技能的版本在 `.clawhub/publish.json` 单独维护，何时更新见
  `.clawhub/README.md`。
- `CHANGELOG.md`：待发布改动写进 `## [Unreleased]`；版本节为 `## [X.Y.Z] - YYYY-MM-DD`，
  小节只用 `Added` / `Changed` / `Deprecated` / `Removed` / `Fixed` / `Security`，正文中文；
  底部每个版本一行 compare 链接；历史小节不回头改写。归类判据见 CONTRIBUTING.md「更新日志」。
- 发版走 PR：`release: vX.Y.Z — 主题`，改 `VERSION` 与 CHANGELOG；合并后在 main 上打
  `vX.Y.Z` tag，由 `.github/workflows/release.yml` 建 Source release 并交接 ClawHub。
  打 tag 是单独的发布操作，只在维护者明确要求时做。
- 提交信息沿用 `feat(edit): …`、`fix: …`、`docs(readme): …` 的格式，描述用中文，说明
  哪个技能的哪类知识或确定性工作变了。

## 重要改动必须留笔记

决策笔记放在 `.agents/notes/{proposed,implemented,rejected}/{feature,bug-fix,simplification,architecture,process,testing}/yyyy-mm-dd-topic.md`，沿用 DeepSeek Harness 的 agent-notes 约定（方法见 <https://github.com/czm15053/write-notes-like-deepseek>）。正文中文，小节标题保留英文。

1. 非平凡改动（改了行为、架构、跨文件或跨 skill 契约、流程与工具链、测试策略、落盘格式）动手前，先在 `.agents/notes/` 里搜同主题旧笔记：有归属就地更新事实；没有就先写 `proposed/`，落地时随同代码改动在同一次提交里转 `implemented/`。纯机械改动（排版、改名、版本号、不改行为的补丁、常规 CRUD）直接提交，不写。
2. 笔记开头是 `# Agent Note: <标题>`、空行、`Status: <状态>`。每篇必有 `## Problem`、`## Decision`（现在时，只写已落地事实）或 `## Proposal`、`## Alternatives considered`（每个被否方案先写它最强的理由再写为何不用，没考虑过的不要编）、`## Consequences`（收益和代价都写）。
3. 禁止把一篇笔记改写成相反的决定：事实（路径、名字、默认值）就地改；决定翻转就另开一篇并互链。
4. 不建 `INDEX.md`，目录位置就是状态；检索用 `rg --hidden .agents/notes/`。
