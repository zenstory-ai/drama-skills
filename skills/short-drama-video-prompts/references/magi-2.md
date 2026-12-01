# MAGI-2 提示词写法

在目标模型配置明确指定 `target_video_model: magi-2` 时使用。推荐配置：

```json
{
  "target_video_model": "magi-2",
  "video_prompt_dialect": "magi-2",
  "video_prompt_language": "en",
  "native_duration_seconds": {"min": 4, "max": 30},
  "supported_generation_modes": ["text", "first_frame", "first_last_frame", "reference"],
  "audio_generation": "same_pass"
}
```

MAGI-2 的画面描写用英文，台词与画内必读文字保留原语种写在引号里。官方没有规定正文里点名素材的符号，素材按提交顺序生效；正文用 `reference image 1`、`reference video 1`、`reference audio 1` 这类序数点名，序号对应本镜同类参考项的 `顺序`，不混用 `@图片N`、`<Picture N>`、`@ImageN` 等其他模型的写法。

## 输入模式与素材上限

| 本镜传入素材组合 | MAGI-2 模式（接口） | 正文写法 |
|---|---|---|
| 无参考素材（`无（文生视频）` 或 `无`） | 文生（原生接口） | 在 `global_caption` 写全人物、造型、场景、景别与光线 |
| 仅 1 张 `用途：起始帧` | 首帧（兼容接口 `first_frame`） | 首帧定开场，正文写起手之后的动作 |
| `起始帧` + `结束帧` | 首尾帧（兼容接口 `first_frame` + `last_frame`） | 写从首帧到尾帧的过程 |
| 含角色、场景、道具参考图，或参考视频、参考音频 | 参考（原生接口 `parts`） | 在 `reference_bank` 逐一写明每个素材管什么 |

- **首尾帧与参考素材互斥**：首帧、首尾帧只能走兼容接口，且这种请求里不能再挂参考图、参考视频或参考音频。原生接口不收首尾帧。所以开场关键帧要和角色、场景参考图一起挂时，只能把它当参考图传入，在 `输入参考图` 中将该槽位 `用途` 由 `起始帧` 改标为 `构图`（未由 `主体` / `造型状态` 参考图覆盖的生效 `LOCK-...` 锁定词按 `CON-07` 保留在正文），正文写 `reference image 1 is the opening frame of this shot`。这样挂时开场构图相近但不锁死（小样本：与关键帧的整帧相似度 0.68–0.87，人物站位与陈设一致）；要锁死开场，就走首帧模式，人物外观靠首帧本身承载。
- **上限**：分辨率只有 1080p，输出 25 fps；兼容接口时长 **4–30 秒整数**，画幅 21:9、16:9、4:3、1:1、3:4、9:16。原生接口最多 10 张参考图、5 段参考视频（单段 2–30 秒，合计 ≤30 秒）、5 段参考音频（合计 ≤30 秒），提示词 ≤15000 字符。超过 10 张图时按本镜景别与视觉焦点取舍（见 [模型与交付配置](model-and-delivery-profiles.md)）。
- **提示词增强开关**：原生接口的 `enhancePrompt`（兼容接口 `enhance_prompt`）不传时按模型默认，官方未写明默认开还是关。增强可能改动逐字台词、切点或「无配乐」要求，直连接口时显式传 `false`，或出片后逐项核听核看。接口没有 `negative_prompt` 与 `cfg` 参数。

## 分段结构

按以下四段写，段名照抄；`reference_bank` 只在挂参考素材时写：

```text
global_caption: A 6-second single continuous shot, realistic cinematic drama in vertical 9:16. <一两句交代事件>. Static camera at eye level, medium two-shot. <光线>. Audio: <环境底声与音效>; one line of dialogue; no background music; no subtitles.
reference_bank: Reference image 1 is the opening frame: keep its framing and the two people's placement. Reference image 2 is the young woman: chin-length black bob, thin silver round glasses, dark green work jacket. Reference image 3 is the watch-repair shop: wooden glass counter, wall of clocks, brass lamp at the right end of the counter.
shot_timeline: 00:00.0-00:02.0: ... 00:02.0-00:04.0: ... 00:04.0-00:06.0: ...
audio_event_timeline: 00:04.0-00:06.0 dialogue, speaker: the woman, <口语语种，如 Mandarin>, calm low voice: "逐字台词" Only the woman speaks.
```

- **`reference_bank` 写全外貌**：每个参考素材写明它是谁或是哪里，再写看得见的关键特征；后文提到同一角色时沿用同一称呼。小样本里，在 `reference_bank` 与正文中加不加素材编号符号（开源预览版代码使用的 `<Figure N>`），身份、站位与动作完成度看不出差别。
- **时间段**：`shot_timeline` 用 `00:00.0-00:02.0:` 这种首尾紧接的区间铺满镜长，台词的起止时刻写在 `audio_event_timeline`（小样本：台词写在 4.0 秒开始，6/6 在约 3.75 秒起音，逐字正确）。
- **多镜合生**：`global_caption` 写总时长、镜数和 `hard cuts at 3.0 and 6.0 seconds`，`shot_timeline` 每段写 `00:03.0-00:06.0 shot 2: <景别>，<画面与动作>`（小样本：9 秒三镜，3/3 切成三镜，切点 2.56–3.04 / 6.08–6.24 秒，台词 3/3 落在指定的第二镜内）。按实际切点精剪。
- **描写用正面说法**：开源预览版的提示词规范要求描述性内容不写否定句，只在 `global_caption` 的声音说明里写 `no background music; no subtitles` 这类排除项。

## 对白与声音

- **对白写法**：画面与声音同轨生成并对口型。台词写在 `audio_event_timeline` 里，标明时间段、说话人（沿用 `reference_bank` 的称呼）、语种与声线，台词原文放在双引号里；同框不说话的人在 `shot_timeline` 写 `listens with lips closed`，结尾写 `Only <说话人> speaks.`。官方没有列出支持的对白语种；中文对白在小样本里逐字正确，其他语种未测。发声窗口按 [台词时长估算](performance-action-timing.md#台词时长估算) 预算。
- **多人对白**：开源预览版默认的负向提示词里有「多个说话人」，正式版是否同样抑制多人对白未见说明，也未测。同一镜多人轮流说话时先试拍，或拆成单人说话镜。
- **参考音频**：原生接口收参考音频，但官方没写它管音色、配乐还是音效。《视频提示词.md》的 `- 参考音频：`（`VID-27`）挂给 MAGI-2 时，在 `reference_bank` 写明 `reference audio 1 is the woman's voice timbre`，出片后回听音色是否跟上。
- **已知弱项**：官方说明极高速运动偶尔会出现轨迹或连贯性问题，中远景二维动画的局部细微动作偏平滑，复杂声景的层次与物理真实感还不足。快速打斗按 [视频提示词写作指南](video-prompt-guide.md) 的打戏写法分时段描写，生成后逐帧检查轨迹。

依据（2026-11-30 核对）：
- [创建生成任务 API](https://platform.sand.ai/docs/create-generation/)：`parts` 素材类型与上限、按提交顺序生效、`duration`、仅 1080p、`enhancePrompt`、`generateAudio`。
- [兼容接口](https://platform.sand.ai/docs/ark-generations)：首帧、首尾帧与参考素材互斥，时长 4–30 秒，画幅。
- [MAGI-2 发布说明](https://sand.ai/blog/magi-2/)：30 秒 1080p 25 fps 音画同出、参考素材上限、已知弱项。
- [MAGI-2 开源预览版](https://github.com/SandAI-org/MAGI-2-preview)：分段结构、时间段写法、英文描述与原语种台词、描述不写否定句（预览版规范，正式版未单独发布提示词指南）。
