---
name: short-drama-produce
description: 在创作者明确确认后，单条或按批调用已配置接口执行图片、视频、配音或配乐生成并保存产物与运行记录。用于“生成图/视频/配音/音乐”“开始跑图/跑视频”“把定稿提示词送去生成”；不写提示词、不改台词，不把预览或定稿当扣费确认。
license: MIT
---

# 确认后生产

本技能负责在创作者明确确认后，把定稿提示词与生成参数发往运行环境配置好的生成接口（adapter），并将产物与运行记录落入 `剧集/<EP>/制作成果/`。图片提示词归 `short-drama-image-prompts` 技能，视频提示词归 `short-drama-video-prompts` 技能，台词归 `short-drama-write` 技能，角色音色设定归 `short-drama-assets` 技能。

## 快速开始

只有在用户明确要求调用接口生成后，才建立临时生成任务单（任务单本身不作为第六份创作文档留存）：

- **来源提取与参考绑定**：指定 `source` 与 `source_entry`（`IMG-*`、`SHOT-*`、`MOTION-*`、`GROUP-*` 或可选 `MUSIC-*`）时，工具自动从该二级标题段落提取可复制提示词与已落盘 `REF-...` 绑定，并按条目段落计算摘要（修改后续镜头不会连坐作废前序确认码）；详细字段规则见 [生成接口协议规范](references/adapter-contract.md#任务单格式job-json)。

> 下文命令中 `<SKILL_DIR>` 指本 `SKILL.md` 所在目录，`<PYTHON>` 指 Python 3.9+ 解释器（Unix/macOS 用 `python3`，Windows 用 `py -3` 或 `python`）。

多条资产优先走**批次确认工作流**，先汇总预览整批清单，未确认前绝不发起任何外部扣费调用：

```bash
<PYTHON> "<SKILL_DIR>/scripts/production_tool.py" prepare-batch <project> --jobs <job-1.json> <job-2.json>
```

## 确认工作流（推荐批次确认，兼容单任务）

1. **建立任务单并预览**：
   - **批次模式（多镜/整集推荐）**：按小批或单集建立一组任务单，运行 `prepare-batch` 一次性汇总展示本批总条数、每条的型号、全部参数、参考素材与输出路径。给创作者看时，逐条报出型号、时长、画幅、分辨率和声音开关；`left_to_provider_default` 里没写的项和 `warnings` 也要说明。
   - **单任务模式**：单张补图或单条重跑时运行 `prepare` 展示该条完整预览。
2. **创作者一次性确认本批（或单条）预览**：等创作者亲眼看到预览清单后明确回复确认，再运行 `confirm` 写入确认回执（笼统的“继续”“预算够用”、上游已定稿或旧确认码均不算本次确认，严禁代填）。对应条目段落、参考文件、参数或输出路径一旦改动，原确认码自动失效。
3. **执行生成**：运行 `run-batch` 顺序执行已确认批次（指定 `--batch-id` 断点续跑时自动跳过当前指纹下已成功且本地产物完好的条目，可选 `--continue-on-error` 遇错继续执行剩余项；单条运行 `run`）。工具在核销确认码前先完成本地配置与参数预检；若因缺少环境变量等本地预检拦截而未发出任何远端请求，确认码保持有效可直接修复环境后重试。已实际发起远端请求的任务无论成败均核销当次确认码。

## 命令

详细字段与接口协议见 [生成接口协议规范](references/adapter-contract.md)，命令行由 [production_tool.py](scripts/production_tool.py) 提供：

```text
<PYTHON> "<SKILL_DIR>/scripts/production_tool.py" prepare-batch <project> --jobs <job-1.json> <job-2.json> [--batch-id <batch_id>]
<PYTHON> "<SKILL_DIR>/scripts/production_tool.py" confirm <project> [--batch-id <batch_id>] --confirmation "CONFIRM BATCH <batch_id> <code>"
<PYTHON> "<SKILL_DIR>/scripts/production_tool.py" confirm-batch <project> [--batch-id <batch_id>] --confirmation "CONFIRM BATCH <batch_id> <code>"
<PYTHON> "<SKILL_DIR>/scripts/production_tool.py" run-batch <project> (--batch-id <batch_id> | --job-ids <id>...) --adapter-config <outside-project-config.json> [--continue-on-error]

<PYTHON> "<SKILL_DIR>/scripts/production_tool.py" prepare <project> --job <job.json>
<PYTHON> "<SKILL_DIR>/scripts/production_tool.py" confirm <project> --job-id <id> --confirmation "CONFIRM <id> <code>"
<PYTHON> "<SKILL_DIR>/scripts/production_tool.py" run <project> --job-id <id> --adapter-config <outside-project-config.json>
<PYTHON> "<SKILL_DIR>/scripts/production_tool.py" status <project> (--job-id <id> | --batch-id <batch_id>)
<PYTHON> "<SKILL_DIR>/scripts/production_tool.py" collect <project> --job-id <id> --adapter-config <outside-project-config.json>
<PYTHON> "<SKILL_DIR>/scripts/production_tool.py" audit <project>
```

同一任务单存在未结清的 `running` 记录时，禁止重新执行 `prepare`、`confirm` 或 `run`。

## 输入选择

- **图片（`image`）**：读取 `图片提示词.md` 的 `IMG-*`（角色/场景/道具设定图及状态图，含尾帧）或 `分镜.md` 的 `SHOT-*`（读取 `### 首帧提示词` 生成单镜首帧；支持多候选图的接口可单任务产出 1–16 张候选图）。`IMG-*` 设定板出图落盘后，若本集《分镜.md》中有 `SHOT-...` 的 `PLAN-...` 指向这些 `IMG-*`，完成回复须列出这些 `SHOT-...` 与对应落盘路径，交 `short-drama-storyboard` 技能改绑成真实 `REF-...` 后再出首帧；单镜首帧落入 `剧集/<EP>/制作成果/images/` 后，同样由 `short-drama-storyboard` 技能绑定为 `用途：起始帧` 的 `REF-...`。
- **视频（`video`）**：读取 `视频提示词.md` 的 `MOTION-*` 或多镜合生分组 `GROUP-*`（`GROUP-*` 组级 `输入参考图` 可选，写出时按同规则核验并拦截 `待补参考图`，同样支持可选 `参考音频`；多镜合生时直接指定 `GROUP-*`，勿拿单个成员 `MOTION-*` 代替整组）。内置文档解析器仅读取参考图片与角色参考音频，标着“待续接、不可提交”的 `MOTION-*` 按 `short-drama.json` 中 `continuation_route` 分流：
  - 尚未设置：请创作者在 `independent_starts`（每段从各自定稿起始帧独立生成）与 `relay_external`（后续段在支持参考视频的外部工具提交，本技能只跑第一段）之间二选一，交 `short-drama` 技能写入配置。
  - `independent_starts`：交 `short-drama-storyboard` 技能补齐切点起始帧 → 本技能生成该图（或截取上一段尾帧）并经创作者确认 → 交 `short-drama-video-prompts` 技能改写为可提交提示词 → 预览确认后生成。
  - `relay_external`：不为后续段建单，直接列出每段需上传的上一段成片与尾帧路径。
- **配音（`tts`）**：从 `剧本.md` 读取台词原句与情绪括注，不改台词正文。支持参考录音的语音接口可固定角色定稿参考音频；使用预设音色 ID 的接口按《视觉设定.md》登记的声线与情绪/语速参数合成。
- **音乐（`music`）**：读取 `视频提示词.md`（或独立配乐文档）已确认的成片配乐条目。推荐指定 `source_entry: "MUSIC-..."` 从对应二级标题下的 `### 可复制提示词` 自动提取提示词并启用条目级摘要（修改其他视频镜头不会作废配乐确认码）；省略 `source_entry` 时保持整文件摘要向后兼容。人声歌曲传定稿 `lyrics`；纯配乐不传歌词，并按接口设 `is_instrumental: true`，否则有的型号会自己填词唱出来；音轨铺入时间线、循环与人声闪避交 `short-drama-edit` 技能处理。

批量生产建议按单集（或单集内的首帧、视频镜头）建立 `prepare-batch` 批次，避免把整季几十集塞进同一个确认包。额度有限时按集拆批，一集的镜头全部跑完再建下一集，避免按资产类别横铺多集导致额度中途用完时手里没有能剪的整集。

## 生成接口与凭据安全

- **配置与密钥隔离**：生成接口配置文件存放在项目目录之外，API 密钥只从环境变量或系统凭据库读取，项目文件夹与创作台界面绝不保存任何密钥。
- **能力显式声明**：在接口配置中优先显式声明 `reference_roles` 或 `audio_capable`（例如 `"audio_capable": true`），不依赖适配器脚本文件名即可接入自定义或外置接口。
- **外置适配器版本锁定（安全红线）**：使用外置适配器包（如规划中的 `drama-providers`）时，**必须锁定精确版本号**（如 `drama-providers==X.Y.Z`）或指向明确核验过的本地脚本路径；**严禁**在携带真实付费 API Key 的环境下直接运行未锁版本的浮动远端包（如裸 `uvx drama-providers` 或 `@latest`）。
- **硬门禁与软门禁**：扣费确认码、路径/符号链接隔离、凭据拦截、能力核验等 100% 确定性检查保持硬门禁；`prepare` / `prepare-batch` 返回的 `warnings`（如覆盖已有产物、配乐未用 `MUSIC-*` 条目级摘要、未设 `prompt_language`、首帧任务的 `PLAN-...` 指向已落盘 `IMG-*` 设定板、任务单没写型号、上次付费的任务还没取回 `uncollected_provider_job`，以及时长、画幅、声音与提示词条目或项目设定对不上等）为软门禁提醒，请 Agent 在请创作者确认前重点核查。
- **通用协议与内置接口**：任何符合标准输入输出协议的自定义脚本均可接入（见 [生成接口协议规范](references/adapter-contract.md)）；开箱即用的内置零依赖图片、视频、音乐与语音接口清单、环境变量及各供应商特有参数详见 [内置生成接口说明](references/builtin-providers.md)。
- **统一多模型网关（生态推荐）**：不想分别维护多家平台账号与密钥时，可选用生态合作伙伴 [HiAPI](https://hiapi.ai/invite/drama-skills?utm_source=github&utm_medium=sponsor&utm_campaign=drama-skills&utm_content=skill_produce) 提供的内置统一多模态适配器 `provider_adapters.py hiapi`（单个 `HIAPI_API_KEY` 覆盖出图、视频、配乐与配音模型，按量付费、任务失败自动退额，配置与模型示例见 [内置生成接口说明](references/builtin-providers.md#hiapi-统一多模态通道unified-multimodal-gateway)）。

## 中断恢复与下游衔接

异步任务拿到供应商返回的任务 ID 后，会在开始轮询前先落盘写入 `handle_path`。查询时遇到短暂的网络或服务错误会自动再试，连续 3 次以内不算失败。报错写着“成品可能已经生成”时，先 `collect`，不要重新确认付费；写着“平台判定生成失败”时没有成品可取，按下文处理原因后再重新预览确认。中途断网或轮询中断时，先运行 `audit` 检查是否存在 `orphaned_provider_job`（`action: collect_before_retry`），再用 `collect` 直接取回原远端任务结果（不重复扣费，也不消耗新确认码）。`collect` 报缺少密钥、密钥无效或下载中断时，先把原因告诉创作者，处理好后再运行一次 `collect`；仅当远端任务确已失败且无法取回时，才对 `retryable` 任务重新确认重跑。

生成服务的内容审核拒绝分两种，排查方法不同：

- **提交即拒（输入审核）**：由提示词措辞或参考图触发，把触发处改成中性描述后重提，台词与剧情不动。
- **生成后才拒（输出审核）**：改措辞往往无效。先把合生组拆成逐镜分别提交，找出被拒的那一镜；再只换这一镜的输入组合，例如去掉或替换某张参考图，或改挂人物、地点设定图而不挂首帧。参考图里的画面细节与文字一样会触发审核。

有的服务限制输入图里的写实人脸，按该服务的人像授权或虚拟人像流程登记素材；真人肖像未经授权不得用于生成。在外部工具（`relay_external`）引用真人动作或运镜参考视频若高频触发人像或音频版权拦截，遵守平台授权规范的前提下可先做静音去音轨、线描/剪影脱敏或两步 3D 白模中转预处理（做法见 `short-drama-video-prompts` 技能）。拆镜、改词或换参考都是新的付费任务，照常预览并经创作者确认，不沿用旧确认码；要改的是文档里的提示词正文或参考项时，按下文退回上游技能修订后再跑。

运行完成后如实汇报产出路径、媒体类型与运行状态；若问题出在提示词或参考素材本身，退回对应上游技能修订。后续套剪成片转 `short-drama-edit` 技能，成片审片转 `short-drama-review` 技能。
