# Kling 4.0 提示词写法

在目标模型配置明确指定 `target_video_model: kling-4.0`（或快速版 `kling-4.0-flash`）时使用。推荐配置：

```json
{
  "target_video_model": "kling-4.0",
  "video_prompt_dialect": "kling-4.0",
  "video_prompt_language": "en",
  "native_duration_seconds": {"min": 3, "max": 30},
  "supported_generation_modes": ["text", "first_frame", "first_last_frame", "reference", "edit"],
  "audio_generation": "same_pass"
}
```

Kling 4.0 的画面描写用英文，台词保留原语种写在引号里；素材用 `@Image1`、`@Video1` 点名，编号对应本镜同类参考项的 `顺序`（直连接口时把素材的 `id` 设成 `Image1`、`Video1`，与正文一致），不混用 `@图片N`、`<Picture N>`、`图N` 等其他模型的写法。

## 输入模式与素材上限

| 本镜传入素材组合 | Kling 4.0 模式（接口） | 正文写法 |
|---|---|---|
| 无参考素材（`无（文生视频）` 或 `无`） | 文生（`/text-to-video`） | 第一句交代主体、场景、动作与情绪，再补运镜、时序与声音 |
| 仅 1 张 `用途：起始帧` | 首帧（`/image-to-video`） | 写起手之后发生什么；画幅跟随首帧图 |
| `起始帧` + `结束帧` | 首尾帧（`/image-to-video`） | 写从首帧走到尾帧的过程，末句写「Ensure the final frame matches the last frame」 |
| 含 `主体` / `外貌` / `造型状态` / `空间布局` 图，或角色音色 | 全能参考（`/omni-video`） | 开头用 `[Asset Roles]` 逐一写明每个素材管什么、保持什么 |

- **首尾帧两张图用同一机位**：Kling 4.0 始终开着智能分镜。两张关键帧的机位或景别不同时，模型会在中途硬切一刀接上尾帧，不会用运镜过渡（小样本：两张图机位不同，3/3 在 2.25–2.75 秒硬切）。要一镜到底，就让分镜给出同机位的尾帧；确实要换机位，就把它当成两镜，写进多镜时间轴。
- **关键帧可以和参考图同时挂**：全能参考接口接受 `first_frame` / `last_frame` 与参考图、视频、音色同时传入（单独的首尾帧接口只收图片）。所以要锁开场时保留 `用途：起始帧`，不必像 H3、Wan 那样改标成 `构图`。只把开场关键帧当普通参考图挂入时，模型有时直接拿它作开场，有时会重新取景（小样本：6 次里 4 次开场与该图几乎一致，2 次重新取景），开场要锁死时不能靠这种挂法。
- **上限**：时长 **3–30 秒整数**，分辨率 720p / 1080p / 4K，输出 24 fps；最多 10 张图、5 段视频（单段 3–30 秒，合计 ≤30 秒，参考视频、待编辑视频与视频主体共用这一配额）、3 个音色、7 个主体，全部素材合计 ≤15 个。提示词上限 8000 token，约合 11000 个非英文字符；中英混写时按两者比例合算。超过 10 张图时按本镜景别与视觉焦点取舍（见 [模型与交付配置](model-and-delivery-profiles.md)）。
- **快速版 `kling-4.0-flash`**：时长 3–20 秒，只有 720p，不支持首尾帧与中间关键帧（图生只认首帧），不支持音色绑定；其余写法同上。
- **参数优先于正文**：接口 `settings` 里的 `duration`、`aspect_ratio` 优先于正文里写的时长与画幅；没传时模型才从正文里读。4K 与 HDR 只能在参数里开，正文写了也无效。

## 四段结构与素材点名

官方推荐的结构化写法，无参考素材时省去 `[Asset Roles]`：

```text
[Asset Roles] @Image1 is the opening frame of this shot; keep its framing and the two people's placement. @Image2 is the young woman: chin-length black bob, thin silver round glasses, dark green work jacket; keep her face and outfit consistent. @Image3 defines the shop; preserve its spatial layout: wooden glass counter, wall of clocks, brass lamp at the right end of the counter.
[Overall Settings] Vertical 9:16, one continuous 6-second shot, realistic cinematic drama, dusk, warm lamp light. Medium two-shot at eye level, static camera. No subtitles, no background music.
[Sequence of Events] 0–2 s: ... 2–4 s: ... 4 s–end: ...
[Audio] Who says what: ... Ambient sound: ... Sound effects: ...
```

- **每个素材都写明用途**：没写用途的素材，由模型自己猜它管什么。多个素材分管人物、动作、运镜或声音时，再写明哪些不要带过来（如「只参考 @Video1 的运镜节奏，不要带入其中的人物和场景」）。`@ImageN` 与 `- 输入参考图：` 的 `顺序` 一一对应，再次提到同一角色时用同一编号，台词引号里不放编号。小样本只有两个外貌差异很大的角色，写不写 `@ImageN` 在身份、站位与动作完成度上看不出差别；同性别、外形相近的多人戏未测，照官方写法逐个点名。
- **字幕与配乐默认会被加上**：模型可能自行加字幕和背景音乐，不要时在 `[Overall Settings]` 写 `No subtitles, no background music.`。排除项只写与本镜相关的几条，不堆长串负面词；接口没有 `negative_prompt` 与 `cfg` 参数，也没有可关的提示词扩写开关。
- **写可见的画面**：用看得见的细节代替「高级感」「电影感」这类抽象词；不想看到的东西换成正面说法（不写「打电话时别露脸」，写「侧脸打电话」）。短提示词会被模型自行补全剧情、站位和运镜，详细提示词会被照着执行。
- **非实拍画风**：在 `[Overall Settings]` 正面写清画风媒介，并针对性排除写实质感。

## 时间轴与多镜合生

- **单镜也要写明不切**：智能分镜始终开启，没有开关。单镜在 `[Overall Settings]` 写 `one continuous N-second shot`，事件段用 `0–2 s:`、`2–4 s:`、`4 s–end:` 铺满镜长。
- **多镜合生**：在 `[Overall Settings]` 写总时长、镜数与 `hard cuts at 3.0 and 6.0 seconds`，`[Sequence of Events]` 逐镜写 `SHOT 1 — 0.0–3.0s: <景别>，<画面与动作>`，各段首尾紧接，最后一段结束于总时长（小样本：9 秒三镜，3/3 切在 3.12 / 6.17 秒，台词 3/3 落在指定的第二镜内）。按实际切点精剪。
- **分镜板当参考时要求成片画面**：挂分镜宫格或分镜板时写明要输出成片画面，否则宫格线、标题栏或中文批注可能被画进视频。

## 对白、音色与视频编辑

- **对白写法**：画面与声音同轨生成并对口型。台词按原语种写在双引号里，前面写说话人、语种与声线：`she says in <口语语种，如 Mandarin> with a calm low voice: "逐字台词"`；同框不说话的人写 `listens silently with lips closed`。多人对白按说话顺序编号逐句列出，每句前写说话人的位置与动作，末尾写 `One speaker at a time; others listen silently.`。支持中文（含四川话、粤语，北京、东北、台湾口音）、英语、日语、韩语、西班牙语、葡萄牙语、德语、法语、印地语。发声窗口按 [台词时长估算](performance-action-timing.md#台词时长估算) 预算。
- **角色音色**：《视频提示词.md》的 `- 参考音频：`（`VID-27`）对应全能参考接口里的 `voice` 素材。正文在该角色的台词处写 `using @<音色 id>`，`id` 为提交时给这段音色素材起的名字（如 `voice_1`）。音色素材须是 5–30 秒、单人、干净的人声；背景音乐与音效不能上传，只能在 `[Audio]` 里描述。快速版不支持音色。
- **视频编辑**：依赖待编辑视频的改片走外部平台手动提交（`relay_external`，不写 `任务类型` 字段），正文写 `Edit @Video1. Change ... to .... Keep everything else unchanged.`。只写 `Reference` 不写 `Edit` 时，请求可能走参考生成，原片不会被改。向后延长官方标为即将上线，本卡不收。

依据（2026-11-30 核对）：
- [Kling 4.0 API 使用手册](https://kling.ai/document-api/api/usage-guide/kling-4-0.md)：输入模式与互斥、上限、参数优先级、对白语种、结构化写法、首尾帧与时间轴、负向控制。
- [全能参考 API](https://kling.ai/document-api/api/video/4-0/video-omni.md)：`contents` 素材类型、`@id` 点名、音色写法、`settings`。
- [图生视频 API](https://kling.ai/document-api/api/video/4-0/image-to-video.md)：首帧、尾帧与中间关键帧，画幅跟随首帧图。
- [Kling 4.0 视频提示词指南](https://kling.ai/document-api/api/usage-guide/kling-4-0-prompt-guide.md)：分镜时间码与硬切写法。
- [快速版全能参考 API](https://kling.ai/document-api/api/video/4-0-flash/video-omni.md)：快速版的时长、分辨率与能力差异。
