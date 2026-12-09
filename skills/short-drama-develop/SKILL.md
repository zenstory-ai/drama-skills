---
name: short-drama-develop
description: 将短剧/漫剧点子、梗概、已拆解的原著材料或多集完整剧本整理为改编方案、立项简报、导演阐述、核心冲突设定与分集大纲。用户说“开发短剧”“做故事设定/分集规划”“写导演阐述”“从多集剧本补分集大纲”时使用；不含长篇拆书、项目配置或单集写作。
license: MIT
---

# 短剧开发

把创作者的原始想法落成能推着人物做抉择、付代价、变局面的故事框架，守住创作者对题材、结局走向和尺度的拍板权。常见桥段套路仅作备选参考。

## 快速开始

> 下文命令中 `<SKILL_DIR>` 指本 `SKILL.md` 所在目录，`<PYTHON>` 指 Python 3.9+ 解释器（Unix/macOS 用 `python3`，Windows 用 `py -3` 或 `python`）。

为多集完整剧本建立精确分集字节索引，或校验已编写的 `episode-map.jsonl` 结构与原著章节映射：

```bash
<PYTHON> "<SKILL_DIR>/scripts/episode_intake.py" index <多集完整剧本> --out <episode-intake-index.json>
<PYTHON> "<SKILL_DIR>/scripts/episode_intake.py" check-map <episode-map.jsonl> [--novel-index <_index.json>]
```

> **无终端 / 无 Python 兜底**：若当前对话环境不支持执行本地脚本，故事开发、简报编写、单集/多集分集大纲规划均可直接在对话中完成；多集来稿由用户按集或分批粘贴正文即可逐批梳理分集大纲，无需强求脚本切片。

## 开始前

本技能可独立运行；若已安装 `short-drama` 技能且处于项目内，可交由其读取全局配置或写入已确认的节奏与制作配置。[开发阶段职责与规则](references/stage-contract.md) 说明本环节职责范围、画风/制作形态要求与 `STY-*` 规则表，无需读取其他技能的文件。

## 按体量选入口，不设多余门禁

1. **轻量单集或迷你短篇项目**：支持直接在 `creative-brief.md` 写一份**合一简纲**（意图 + 核心冲突 + 简明分场/分集脉络），不强制拆 `story-engine.md` 与 `episode-map.jsonl`，写完即可交 `short-drama-write` 技能开写剧本。
2. **已有明确设定、详细梗概或原著材料**：**直接顺着既有方向深挖落地，不再强行停下来凑 2～3 个备选方向等拍板**；只在缺失信息会颠覆主角立场、核心矛盾或结局底线时才追问。
3. **只有模糊点子、题材或情绪**：给出两三个打法真正不同的备选方向（换破局手段、压制方式或代价落点，不只改剧名职业）供创作者挑选。
4. **已有单集剧本**：不硬补开发文档；写剧本或改稿交 `short-drama-write` 技能，拆视觉设定或后续制作直接从对应技能切入。
5. **已有多集完整剧本/选集稿，要生成或更新分集大纲**：原稿不动，加载 [多集完整剧本导入与分段续拆](references/multi-episode-intake.md)（支持从非第 1 集起步、跳集选拆与批次覆盖更新）。

## 核心开发步骤（按项目体量裁剪）

### 1. 敲定创作底线与核心看点

理清不能改的关键事实/主题/人物/结局走向、可发挥的留白、制作条件限制与核心看点兑现。新项目复制 [creative-brief.md](assets/creative-brief.md)；改动已确认设定时说明改动点及下游影响，不静默覆盖。

- 核心看点、主线矛盾引擎与人物弧光推演（含系统/规则类的机制循环）：读 [故事核与人物开发](references/story-and-character-craft.md)。
- 题材落位：从 [genre-cards.md](references/genre-cards.md) 按需查取 **1 张**主赛道题材卡找准阻力与细节（内部参考，不写入交付文档）。
- 跨题材开场钩子对比，或带有重生预知、系统外挂等高概念奇招：读 [genre-and-hook-playbook.md](references/genre-and-hook-playbook.md)（首集 3 秒强冲突拍脸仅作常规爽剧默认做法，悬疑、温情生活流、年代情感等题材可采用环境异象、点睛独白或日常切口开场）。

### 2. 搭好核心矛盾与人物关系网（中长篇适用）

多集连载项目复制 [story-engine.md](assets/story-engine.md)，写清危机触发、主角破局路数与软肋、对手变招反扑、主要人物小传与双向拿捏关系、信息差与伏笔台账。人物前史切入、弧光成长与跨集连戏备忘同样见 [故事核与人物开发](references/story-and-character-craft.md)。

### 3. 按需编制分集大纲 (`episode-map.jsonl`)

`episode-map.jsonl` 定位为**多集连载长剧的按需轻量分集状态账**。需要排多集连载时，读 [分集架构与节奏设计](references/episode-architecture.md) 并复制 [episode-map.jsonl](assets/episode-map.jsonl)（12 个精简扁平核心键：`episode_id`、`title`、`goal`、`hook`、`conflict`、`turn`、`climax`、`ending_hook`、`handoff_state`、`setup_payoff`、`locations`、`characters`），只记本集核心推进与单向交接，不重复抄写上一集状态。改编项目另加 `source_chapters`（如 `"1-5"`）写明本集取自原著哪几章，供 `check-map --novel-index` 核对章节区间。

- 常规连载集在抛出集尾悬念前宜先落定一个本集阶段结果；单元温情剧也可在情绪落点舒缓收束。
- 按制作形态提出节奏参考起点，经创作者确认后由 `short-drama` 技能写入 `creator_authority.rhythm_profile`。写单集剧本时若发现原分集切分或节奏排布存在结构卡点，路由回 `short-drama-develop` 技能更新 `episode-map.jsonl` / `adaptation-map.jsonl`，不由下游技能直接改写。

### 4. 自检并交接

提交前核对：集号与伏笔埋收编号前后一致、未定项已标明；每次冲突升级带来实质处境变化；改编项目保住原著核心人物立场与主线脉络，重要新增项已单列说明。已编写 `episode-map.jsonl` 时，可运行 `<PYTHON> "<SKILL_DIR>/scripts/episode_intake.py" check-map <episode-map.jsonl> [--novel-index <_index.json>]` 做确定性语法、集号唯一递增、12 个核心键及可选原著章节区间核对（结构错误阻断，空字段或区间越界仅软提醒）。需要独立审稿结论时调用 `short-drama-review` 技能；需要起草全剧视听总纲或拆解对标材料时读 [director-brief-craft.md](references/director-brief-craft.md)。

## 产物与边界

规则分级与阻断级 `STY` 不变量见 [stage-contract.md](references/stage-contract.md)。本技能按需维护：

- `项目开发/creative-brief.md`（轻量项目可直接含合一简纲）
- `项目开发/story-engine.md`（中长篇或复杂人物关系按需使用）
- `项目开发/episode-map.jsonl`（多集连载按需分集状态账）
- `项目开发/director-brief.md`（按需）
- `项目开发/adaptation-map.jsonl`（百万字级长篇或大跨度重排按需使用，例见 [adaptation-map.example.jsonl](assets/adaptation-map.example.jsonl)）
- `项目开发/episode-intake-index.json`（多集剧本导入时可随时重建的字节索引）

不写具体场次动作与台词（归 `short-drama-write` 技能），不拆视觉设定，不写生图/视频提示词，不生成媒体文件，也不出具终审结论。

## 按需加载

- **核心看点、矛盾引擎、机制循环、人物前史与弧光、信息差与伏笔回收**：[story-and-character-craft.md](references/story-and-character-craft.md)
- **分集状态账、首集切入与钩子、揭秘反转兑现、前因后果节拍与节奏参考标准**：[episode-architecture.md](references/episode-architecture.md)
- **已有多集完整剧本/选集稿，精确切片、分段续拆与批次覆盖合并**：[multi-episode-intake.md](references/multi-episode-intake.md)
- **小说改编必保取舍、支线删并、文字外化与高光前移因果修补**：[adaptation-craft.md](references/adaptation-craft.md)
- **跨题材推进对比、多元开场留钩语法与高概念奇招（重生/系统限制底表）**：[genre-and-hook-playbook.md](references/genre-and-hook-playbook.md)
- **题材目录与 15 张赛道参考卡（每次按需读一张）**：[genre-cards.md](references/genre-cards.md)
- **导演阐述写法、对标作品门道提炼与分集字数参考区间**：[director-brief-craft.md](references/director-brief-craft.md)
- **本阶段职责边界、制作形态四要素与 `STY` 规则表**：[stage-contract.md](references/stage-contract.md)
