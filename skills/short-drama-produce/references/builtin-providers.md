# 内置生成接口说明

内置脚本 `<SKILL_DIR>/scripts/provider_adapters.py` 仅使用 Python 3.9+ 标准库与供应商公开 HTTP 接口通信，通用输入输出协议与参考素材体积限制见 [生成接口协议规范](adapter-contract.md)（离线模拟测试夹具仅保存在仓库测试目录中，不随技能包分发）。

> 跨平台说明：将下文示例中的 `<SKILL_DIR>` 替换为本技能实际安装目录；Windows 下可将 `"python3"` 替换为 `"py", "-3"` 或 `"python"`。

## OpenAI 图片（GPT Image）

```json
{"command": ["python3", "<SKILL_DIR>/scripts/provider_adapters.py", "openai-image"], "timeout_seconds": 600}
```

- **必填环境变量**：`OPENAI_API_KEY`；模型 ID 须由 `parameters.model` 或 `OPENAI_IMAGE_MODEL` 显式配置（如 `gpt-image-2.6`，代码不硬编码任何模型版本；旧子命令 `"gpt-image-2"` 仅作向后兼容别名保留）。
- **可选环境变量**：`OPENAI_BASE_URL`（HTTPS 地址覆盖，默认 `https://api.openai.com/v1`）。
- **任务与路由**：`modality` 为 `image`，单次支持产出 1–16 张同格式图片（`.png`、`.jpg`/`.jpeg` 或 `.webp`），自动按 `n = len(outputs)` 请求并逐张解码 `b64_json` 写入临时中转目录。无参考图时调用 `POST /images/generations`；带 1–16 张参考图时调用 `POST /images/edits`（`image[]` 表单上传）。模型解析优先级为 `parameters.model` > `OPENAI_IMAGE_MODEL`（均缺失时在请求前安全失败）。
- **支持参数**：`model`（必填，或在环境变量 `OPENAI_IMAGE_MODEL` 中配置）、`width` + `height`（自动拼成 `size`）或直接传 `size`，另支持 `quality`、`background`（`auto` / `opaque` / `transparent`，按实际所选模型能力透传）与 `moderation`。

官方文档：[图片生成接口](https://developers.openai.com/api/reference/resources/images/methods/generate)、[图片编辑接口](https://developers.openai.com/api/reference/resources/images/methods/edit)。

## Seedance

```json
{"command": ["python3", "<SKILL_DIR>/scripts/provider_adapters.py", "seedance"], "timeout_seconds": 3600}
```

- **必填环境变量**：`ARK_API_KEY`。型号填账号已开通的模型或接入点 Endpoint ID，写在 `parameters.model`（优先，预览看得到）或环境变量 `SEEDANCE_MODEL`。
- **可选环境变量**：`SEEDANCE_BASE_URL`（默认 `https://ark.cn-beijing.volces.com/api/v3`）、`SEEDANCE_POLL_INTERVAL`（默认 `5` 秒）、`SEEDANCE_TIMEOUT_SECONDS`（默认 `1800` 秒）；`SEEDANCE_ALLOWED_RATIOS`、`SEEDANCE_MIN_DURATION` 与 `SEEDANCE_MAX_DURATION` 用于按当前接入点收窄画幅与时长范围（须成对配置起止秒数；未配置时回退内置合法全集 `16:9,4:3,1:1,3:4,9:16,21:9,adaptive` 与 `1–30` 秒）。
- **任务与多模态参考**：`modality` 为 `video`，单次产出 1 个 `.mp4`。可选传 `duration`（`duration: -1` 用于自适应时长或 2.5 / 2.6 `edit` 沿用原视频时长）、`ratio`、`resolution`、`generate_audio` 与 `omni_reference_task_type`（`reference|edit|extend|auto`）。当接口配置未显式填写 `reference_roles` 时，内置默认放行 `first_frame`、`last_frame`（各最多 1 张）、`reference_image`、`reference_video` 与 `reference_audio`；当提示词尚未逐项声明 `@图片N` / `@视频N` / `@音频N` 槽位时自动追加参考范围说明，已完整声明时不再重复追加尾巴。提交后轮询 `GET /contents/generations/tasks/{id}` 并下载 `content.video_url`。

### Seedance 2.6

项目里用 `seedance-2.6` 选择提示词写法，这不会改变实际调用的型号。型号在任务单里写 `"model": "doubao-seedance-2-6-261215"`，或运行时设 `SEEDANCE_MODEL=doubao-seedance-2-6-261215`，也可以填账号已开通的接入点 ID。脚本只对上述公开型号自动应用 2.6 限制。使用接入点 ID 时，按实际规格核对分辨率和参考方式，并将 `SEEDANCE_MIN_DURATION`、`SEEDANCE_MAX_DURATION` 分别设为 `4`、`30`。

以下是角色图配音色参考时的任务 `parameters`，提交前连同参考素材一起预览确认。

```json
{"model":"doubao-seedance-2-6-261215","duration":8,"ratio":"9:16","resolution":"1080p","generate_audio":true,"omni_reference_task_type":"reference","prompt_language":"zh-CN"}
```

- 固定时长 4–30 整秒，分辨率选 `720p`、`1080p` 或 `4k`。省略分辨率时沿用接口默认值。1080p 和 4K 输出采用 10bit HEVC，剪辑前先核对解码支持。
- 首帧或首尾帧任务省略 `ratio` 或填 `adaptive`，成片画幅跟随首帧图，提交前先核对首帧图就是成片画幅；不混挂普通参考图、视频或音色。全模态参考用 `reference_image`、`reference_audio`（WAV、MP3）等角色，内置任务合计最多 16 份参考，其中音频最多 10 段。
- 参考视频要求视频 URL 或素材 ID。内置命令只将项目文件转成 Base64，不代为上传视频。编辑、延长等依赖视频的任务走外部提交，续接路线选 `relay_external`。

官方文档：[火山引擎视频生成 API](https://www.volcengine.com/docs/82379/1520757)。

## MiniMax H3 视频

```json
{"command": ["python3", "<SKILL_DIR>/scripts/provider_adapters.py", "minimax-h3"], "timeout_seconds": 3600}
```

- **必填环境变量**：`MINIMAX_API_KEY`。型号填账号已开通的模型 ID，写在 `parameters.model`（优先，预览看得到）或环境变量 `MINIMAX_VIDEO_MODEL`。
- **可选环境变量**：`MINIMAX_VIDEO_BASE_URL`（默认海外站 `https://api.minimax.io/v2`；国内站账号请将域名改为 `api.minimaxi.com` 并保留 `/v2` 路径）、`MINIMAX_VIDEO_POLL_INTERVAL`（默认 `5` 秒）、`MINIMAX_VIDEO_TIMEOUT_SECONDS`（默认 `1800` 秒）；`MINIMAX_VIDEO_ALLOWED_RESOLUTIONS`（兼容 `MINIMAX_VIDEO_RESOLUTIONS`）、`MINIMAX_VIDEO_ALLOWED_RATIOS`（兼容 `MINIMAX_VIDEO_RATIOS`）、`MINIMAX_VIDEO_MIN_DURATION` 与 `MINIMAX_VIDEO_MAX_DURATION` 用于按模型档位收窄校验（未配置时回退内置合法全集 `480P,768P,2K`、`adaptive,1:1,3:4,4:3,9:16,16:9,21:9` 与 `1–30` 秒）。
- **参数与多模态 `content`**：`modality` 为 `video`，单次产出 1 个 `.mp4`（支持音画同次生成）；`duration` 与 `resolution` 必填，纯文生视频必填非 `adaptive` 的 `ratio`。当接口配置未显式填写 `reference_roles` 时，内置默认放行 `first_frame` / `last_frame`（首尾帧模式）或 `reference_image` ≤ 9、`reference_video` ≤ 3、`reference_audio` ≤ 3（全参考模式，两模式互斥）。`MiniMax-H3-Max` 与 `MiniMax-H3-Max-Turbo` 另可在任务参数里传 `prompt_expansion_mode`（`disabled` / `balanced` / `quality`），按原值写入请求体的 `extra.prompt_expansion_mode`；接口默认 `balanced` 会扩写提示词，需要逐字保留台词时传 `disabled`，其他型号传这个参数会被拒绝。提示词正文上限 7000 字符；已包含 `retention_analysis:` 原生结构或已显式写出全部 `<Picture N>` 等槽位时不再追加参考尾巴。提交 `POST {base}/video_generation` 后轮询 `GET {base}/query/video_generation/{task_id}` 下载成片。

官方文档：[MiniMax 视频生成 API](https://platform.minimax.io/docs/api-reference/video-generation-v2-create)。

## MiniMax 音乐

```json
{"command": ["python3", "<SKILL_DIR>/scripts/provider_adapters.py", "minimax-music"], "timeout_seconds": 600}
```

- **环境变量**：`MINIMAX_API_KEY`（必填）；模型 ID 须由 `parameters.model` 或 `MINIMAX_MUSIC_MODEL` 显式配置（代码不硬编码模型版本）；`MINIMAX_BASE_URL`（可选 HTTPS 地址覆盖，默认海外站 `https://api.minimax.io/v1`；国内站账号请将域名改为 `api.minimaxi.com` 并保留 `/v1` 路径）。
- **任务与调用**：`modality` 为 `music`，单次产出 1 个与 `format` 一致的 `.mp3` 或 `.wav`。`prompt` 填曲风、配器与情绪描述；支持 `model`（必填，解析优先级：`parameters.model` > `MINIMAX_MUSIC_MODEL`，均缺失时在请求前安全失败）、`lyrics`、`is_instrumental`、`sample_rate`、`bitrate` 与 `format`（不启用 `lyrics_optimizer` 自动改词：人声歌曲传定稿 `lyrics`，纯配乐不传歌词并设 `is_instrumental: true`）。以 `output_format: "hex"` 调用 `POST /music_generation` 并解码 `data.audio`。

官方文档：[MiniMax 音乐生成 API](https://platform.minimax.io/docs/api-reference/music-generation)。

## MiniMax 语音

```json
{"command": ["python3", "<SKILL_DIR>/scripts/provider_adapters.py", "minimax-speech"], "timeout_seconds": 600}
```

- **环境变量**：`MINIMAX_API_KEY`（必填）；`MINIMAX_BASE_URL`（可选 HTTPS 地址覆盖，默认海外站 `https://api.minimax.io/v1`；国内站账号请将域名改为 `api.minimaxi.com` 并保留 `/v1` 路径）。
- **任务与调用**：`modality` 为 `tts`，单次产出 1 个与 `format` 一致的 `.mp3` 或 `.wav`。`prompt` 只放纯台词原文；必填 `model` 与预设 `voice_id`（取自 `short-drama-assets` 技能在《视觉设定.md》登记的角色声线设定），可选 `emotion`（`happy`、`sad`、`angry`、`fearful`、`disgusted`、`surprised`、`neutral`）、`speed`、`vol`、`pitch`、`sample_rate`、`bitrate` 与 `format`。本内置接口使用预设 `voice_id` 调用 `POST /t2a_v2` 合成；需上传角色参考录音做音色绑定的场景请走支持 `reference_audio` 的视频生成接口或自定义语音接口。

官方文档：[MiniMax 语音合成 API](https://platform.minimax.io/docs/api-reference/speech-t2a-http)。

## MiniMax 国内站与海外站地址说明

内置默认值面向海外站（`.minimax.io`）：`MINIMAX_BASE_URL` 默认 `https://api.minimax.io/v1`（音乐/语音），`MINIMAX_VIDEO_BASE_URL` 默认 `https://api.minimax.io/v2`（视频）。
若使用 MiniMax **国内站**账号与 API Key，请在运行环境中将上述两个变量的主机名从 `api.minimax.io` 覆盖为 `api.minimaxi.com`（协议仍为 HTTPS，路径分别保持 `/v1` 与 `/v2`，且不要混用国内站与海外站 Key）：

- `MINIMAX_BASE_URL`：指向国内站主机 `api.minimaxi.com` 的 `/v1` 接口
- `MINIMAX_VIDEO_BASE_URL`：指向国内站主机 `api.minimaxi.com` 的 `/v2` 接口

## HiAPI 统一多模态通道（Unified Multimodal Gateway）

HiAPI 提供单一 API Key 与统一的 `/v1/tasks` 异步任务协议，一套配置即可路由图片、视频、配乐与语音模型（One API key, unified `/v1/tasks` async API for image, video, music, and TTS models）。

```json
{"command": ["python3", "<SKILL_DIR>/scripts/provider_adapters.py", "hiapi"], "timeout_seconds": 3600}
```

当视频任务需要使用音色参考（`reference_audio`）或限定特定参考角色时，按 [生成接口协议规范](adapter-contract.md) 在接口配置中显式声明能力（例如面向全模态视频模型时声明 `"audio_capable": true` 与 `"reference_roles"`）：

```json
{
  "command": ["python3", "<SKILL_DIR>/scripts/provider_adapters.py", "hiapi"],
  "timeout_seconds": 3600,
  "audio_capable": true,
  "reference_roles": ["first_frame", "last_frame", "reference_image", "reference_video", "reference_audio"]
}
```

- **获取 API Key（Get an API Key）**：通过 [HiAPI × drama-skills 专属通道](https://hiapi.ai/invite/drama-skills?utm_source=github&utm_medium=sponsor&utm_campaign=drama-skills&utm_content=skill_doc) 注册账号并在控制台创建 Key（Drama Skills 专享：注册立送 200 免费积分，首充在官网最高 12% 加赠基础上再额外多送 5%；按量付费无月费，任务失败自动退额），写入环境变量 `HIAPI_API_KEY`（严禁写入项目目录或接口配置文件）。
- **必填环境变量**：`HIAPI_API_KEY`；模型 ID 须显式配置（代码不硬编码任何模型版本），解析优先级为 `parameters.model` > 按模态环境变量（`HIAPI_IMAGE_MODEL` / `HIAPI_VIDEO_MODEL` / `HIAPI_MUSIC_MODEL` / `HIAPI_TTS_MODEL`）> `HIAPI_MODEL`，均缺失时在发包前安全失败（`submitted: false`，不核销确认码）。
- **可选环境变量**：`HIAPI_BASE_URL`（HTTPS 地址覆盖，默认 `https://api.hiapi.sh`）、`HIAPI_POLL_INTERVAL`（轮询间隔秒数，默认 `5` 秒）、`HIAPI_TIMEOUT_SECONDS`（轮询超时秒数，默认 `1800` 秒）。
- **任务、参考素材与轮询**：支持 `image`（`.png`/`.jpg`/`.jpeg`/`.webp`，默认每条任务出一张：多张候选拆成多条任务放进同一批次；型号支持 `num_images` 时，写成与输出文件数相同的数，`kling-image-4.0` 的张数字段是 `count`）、`video`（`.mp4`/`.mov`/`.webm`）、`music` 与 `tts`（`.mp3`/`.wav`/`.flac`/`.m4a`/`.aac`/`.opus`）。带本地参考素材时，先经 `POST /v1/uploads` 免费上传为 24 小时临时 HTTPS URL，再按目标模型字段规范写入 `input`（如图片模型 `image_urls` / `image_input` / `input_urls`、首尾帧 `first_frame_url` / `last_frame_url` 或 `kling-4.5-preview`、HappyWan `start_image_url` / `end_image_url`、全模态参考 `reference_image_urls` / `reference_video_urls` / `reference_audio_urls`），自动把 `ratio` 映射为 `aspect_ratio`，并支持可选顶层 `route`、`storage`（`temp`/`persistent`）及透传模型专属字段的 `parameters.input`。`parameters` 与 `input` 不写提示词、台词，也不重复写同一项；已有参考绑定时不再写素材地址，否则提交前报错；蒙版 `mask_url`、标注图 `markup_url` 可以照写，没绑定参考音频时口播音频 `audio_url`、`target_audio_url` 也可以。型号的参考图字段与默认不同时写 `reference_field`；以 `_url` 结尾的字段只收一份，绑定多份会在提交前报错。提交 `POST /v1/tasks`（自动将 `run_id` 作为 `Idempotency-Key` 防重扣费）后立即落盘 `handle_path` 以便 `collect` 断连恢复，轮询 `GET /v1/tasks/{taskId}`（`queued` / `handling` / `archiving` → `success` / `fail`）并按模态类型筛出主产物下载至临时中转目录。
- **常用模型 ID 示例（以在线目录为准，请通过配置显式指定）**：
  - 图片（`image`）：`seedream-5.5`、`nano-banana-3`、`gpt-image-2.6-flare/text-to-image`、`gpt-image-2.6-flare/image-to-image`
  - 视频（`video`）：`seedance-2.6/text-to-video`、`seedance-2.6/image-to-video`、`seedance-2.6/reference-to-video`、`kling-4.5-preview/image-to-video`、`veo-3.1/image-to-video`、`happywan-prime/reference-to-video`
  - 音乐 / 语音（`music` / `tts`）：`minimax-music-2.6`、`minimax-music-1.5`、`eleven-v4`、`qwen-audio-3.1-tts-flash`

各型号的参数名不同，下表列出适配器会代为处理的部分。其余字段原样转发，以在线目录为准。

| 型号 | 写法 |
|---|---|
| `eleven-v4` | 声线写 `voice`（`voice_id` 自动改名）。没有 `emotion`，情绪用台词里的语音标签，如 `[whispering]`。只出 `.mp3` 和 `.opus` |
| `qwen-audio-*` | 声线写 `voice`（`voice_id` 自动改名）。没有 `emotion`，情绪和语速写进 `instruction` |
| `minimax-music-2.6` | 纯配乐设 `is_instrumental: true`，人声歌曲传 `lyrics`，两者必选其一 |
| `minimax-music-1.5`、`minimax-music-3` | 只出人声歌曲，`lyrics` 必填 |
| `gpt-image-2.6-*`、`gpt-image-2.5-*@pro` | 尺寸写 `ratio` 加 `resolution`，或写 `width` 加 `height`（自动改成 `aspect_ratio: "宽x高"`） |
| `gpt-image-2/*`、`gpt-image-2.5-*` | 只收固定比例：写 `ratio` 加 `resolution`，写宽高时提交前报错（`gpt-image-2` 的 beta 通道除外，它收 `size`）。`gpt-image-2/image-to-image` 默认通道的参考图自动放进 `input_urls` |
| `kling-image-4.0` | 张数写 `count`（`num_images` 自动改名） |
| `kling-2.5-turbo`、`kling-3.0*`、`kling-4.0*` | 首帧、尾帧和参考图都放进 `image_urls`，首帧排第一，尾帧其次。目录没写尾帧怎么认，要尾帧请先单条试跑，或改用 `kling-4.5-preview/image-to-video` |
| `kling-3.0`、`kling-3.0-omni` 的文生和图生视频 | 声音默认关，要声音得写明 `generate_audio: true`：前者自动改成 `sound`，后者改成 `audio` |
| `kling-*/motion-control` | 绑定一张人物图和一段动作参考视频，分别放进 `image_url` 和 `video_url` |
| 数字人 `heygen-avatar-iv`、`heygen-avatar-6-turbo`、`omnihuman-2.0`、`p-video-2-pro-avatar` | 绑定一张人像，自动放进 `image_url`；口播音频写 `audio_url` |
| `happywan*`、`wan3.0*` | 声音开关叫 `audio`（`generate_audio` 自动改名） |
| `seedance-2.6/*` | 时长 4–30 整秒，没有 480p |

上表的语音型号按音色名选声线，不收参考录音。要固定角色样音，用收 `reference_audio` 的视频型号或自定义语音接口。

**输出格式**：没写格式时，适配器按输出文件的扩展名向 `seedream-5.5`、`nano-banana-3`、`gpt-image-2.6`、`gpt-image-2.5-*@pro`、`hunyuan-image-3.0`、`qwen-image-3.0`、`minimax-music-1.5` / `2.6`、`eleven-v4`、`qwen-audio-3.0` 和 Seedance 2.5 / 2.6 指定格式，型号出不了该格式时提交前报错。对这些型号，格式写在 `format`、`output_format` 还是 `audio_format` 都行，适配器会换成型号认的字段。写明的格式与扩展名不符时，任何型号都在提交前报错；`seed-audio-1.5/video-translation` 这类视频型号写的是音频格式，原样转发。其余型号要自己核对默认格式：返回的文件与扩展名对不上会取不回来，费用照扣。

**Seedance 2.6 走 HiAPI**：按生成方式拆成三个型号，一批里混用时逐条写 `parameters.model`。`text-to-video` 不收参考素材；`image-to-video` 必须有首帧，画幅只能跟随首帧，不混挂参考图或音色；`reference-to-video` 不收首帧。目录把 `reference-to-video` 的参考视频标为必填，却又写着音频可单独作参考，只有角色图和音色时先单条试跑，或改用 Seedance 直连。这三个型号没有 `omni_reference_task_type`，不要从直连示例照抄。

官方文档：[HiAPI 媒体生成异步 API 指南](https://hiapi.ai/en/docs/api-guides/media-generation)、[创建任务接口](https://hiapi.ai/en/docs/api-references/media-generation/create-task)、[在线模型目录 JSON](https://hiapi.ai/docs/models.json)。

## ImagineArt 图片与视频

```json
{"command": ["python3", "<SKILL_DIR>/scripts/provider_adapters.py", "imagineart"], "timeout_seconds": 3600}
```

- **必填环境变量**：`IMAGINE_API_KEY`；模型 ID 须显式配置（代码不硬编码模型版本），解析优先级为 `parameters.model` > 按模态环境变量（`IMAGINEART_IMAGE_MODEL` / `IMAGINEART_VIDEO_MODEL`）> `IMAGINEART_MODEL`，均缺失时在发包前安全失败。
- **可选环境变量**：`IMAGINEART_BASE_URL`（HTTPS 地址覆盖，默认 `https://api.imagine.art/v1`）、`IMAGINEART_POLL_INTERVAL`（默认 `5` 秒）、`IMAGINEART_TIMEOUT_SECONDS`（默认 `1800` 秒）。
- **任务与轮询**：支持 `image`（单次 1 张，`.png`/`.jpg`/`.jpeg`/`.webp`）与 `video`（单次 1 个，`.mp4`/`.mov`/`.webm`）。共享参数 `ratio` 自动映射为 `aspect_ratio`，另支持 `duration`、`resolution`、`style`、`generate_audio`；各模型专属字段（例如首帧 `image_url`）经 `parameters.input` 透传，本地参考文件不由本适配器上传，请绑定已托管的 HTTPS URL。提交 `POST /image/generate` 或 `POST /video/generate` 后立即落盘 `handle_path`，轮询 `GET /generations/{id}/status`（`pending` / `processing` → `completed` / `failed`）并下载 `images` / `videos` 中的产物 URL（签名链接有时效，落盘后以本地文件为准）。

官方文档：[ImagineArt API](https://platform.imagine.art/docs)。

## v2.0 适配器外置路线图（Externalization Roadmap）

- **v1.x（当前）**：`provider_adapters.py` 继续随技能内置，保持零第三方依赖与开箱即用；同时 `production_tool.py` 已优先读取配置文件中的 `reference_roles` / `audio_capable` 能力声明，不再把能力判断绑定在 `provider_adapters.py` 文件名上。
- **v2.0（规划）**：随供应商接口与模型版本快速迭代，各供应商具体 HTTP 适配器计划拆分为独立发行的外置工具包（`drama-providers`），本技能核心保留协议稳定的 `production_tool.py` 与确认/断点/审计机制。
- **外置包安全红线**：接入外置 `drama-providers` 时，**务必锁定精确版本**（如 `drama-providers==X.Y.Z`）或使用明确核验过的本地脚本路径；**严禁**在携带真实付费 API Key 时运行未锁版本的浮动远端包。
