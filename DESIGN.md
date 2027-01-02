# Short Drama Creator Workspace Design

## Status

- **Status:** Active
- **Primary surface:** `short-drama dashboard` (invoked with your agent host prefix, e.g. `/short-drama dashboard` in Claude Code / Antigravity or `$short-drama dashboard` in Codex)
- **Audience:** writers, directors, and independent short-drama creators

## Product principle

Creators move between series and episode stage views inside one local workspace:

```text
#topbar   场 · 项目切换 · 分集切换（上一集 / EP001 / 下一集） · 全局搜索（⌘K） · 亮暗主题
#stagebar 概况 · 剧本 · 设定 · 分镜 · 提示词 · 成片
#view     当前阶段画布（分镜阶段右侧停靠 #inspector 单镜详情抽屉）
```

The series overview (`#/`) leads into episode stage views (`#/EP001` and
`#/EP001/{script,settings,board,prompts,film,review}`), while `#/files` serves as a secondary
all-files browser grouped by `全剧` and episode. Structured views are read-only; `编辑原文` opens
`#/edit?path=…&at=…` on the owning Markdown document and jumps to the relevant section. Runtime
records and integrity evidence stay outside product navigation.

## Goals

- Answer within ten seconds: which project, which episode, current stage, and where it stands.
- Organize work by series, episode, creative stage, scene, character, and shot instead of raw files.
- Let creators read and edit story content without understanding its storage format.
- Keep save semantics explicit: saving persists the current Markdown and does not launch production.
- Explain problems in terms of audience or production impact.
- Keep the work in front: a page shows openly only the faults of its own document; those of documents it borrows from fold into one line, and the rest go unsaid.
- Never show what is not known as a number. A length, share or strip nobody wrote is left out and named once.
- Copy finalized generation prompts directly, and hand off unwritten document drafting, read-issue fixes, blank prompt completion, and individual review-finding revisions with copyable assistant requests.

## Information architecture

```text
短剧创作台（Dashboard v2）
├── 顶栏 #topbar：品牌回首页（#/） · 项目面包屑/切换 · 分集菜单与前后集切换 · 搜索面板（#palette） · 主题切换
├── 阶段栏 #stagebar（分集内常驻横排 6 个标签）
│   └── 概况 · 剧本 · 设定 · 分镜 · 提示词 · 成片
├── 主画布 #view
│   ├── 项目首页（#/）：剧名与一行概要 · 分集（一集整块、几集卡片、多集表格） · 有内容才出现的人物、节奏目标、项目文件 · 全部文件入口
│   ├── 本集阶段视图（#/EP001/…）：概况（画面、时长、写了什么、分镜预览、场次脉络、设定缩略图）、纸面剧本、带设定图的视觉设定卡、分镜节奏条与卡片/表格、可复制提示词、成片播放器与剪辑时间线（竖屏片在左侧，横屏片在时间线上方）；写过审查的集另有分级审查卡，从概况的「审查」一行进入
│   ├── 对比页（从成片页、逐镜素材或镜头抽屉进入）：两条素材（#/EP001/film/compare?a=…&b=…） · 当前成片和上一版（#/EP001/film/versions）
│   └── 次级页面：全部文件目录（#/files） · 原文阅读（#/file?path=…） · 原文编辑（#/edit?path=…&at=…）
└── 镜头抽屉 #inspector：在分镜视图右侧查看这一镜用到的每段剪辑、参考图、台词、出场设定、提示词与关联审查意见
```

Episode navigation lives in the horizontal `#topbar` + `#stagebar` chrome rather than a permanent
left file tree, keeping full horizontal width for scripts, storyboards, timelines, and drawers.
Hash routes support browser history, deep links to a specific asset/shot/finding, and bookmarks.

### Creator-facing progress and standing

The project home answers which project, how far along it is, and where each episode stands, in that order, down one column with shared edges:

- Each fact is said once. There are no totals cards and no status badge; the header has the shape, the episodes, the
  target length and the films in one line of text: how many are out, and how many wait to be rendered again
  (`2 集已出成片，1 集待重新渲染`). `还没有成片` only when no episode has a film file. Older projects that keep lifecycle
  records also show what those say (`已采用`, `需要更新`…).
- There is no next-step card. Each episode says where it stands and opens with one press.
- Pictures lead. An episode is shown by its film, else by the first start frame that exists. One click on a film
  goes to the film page and plays it there.
  - One episode: one block with its picture, length and every stage in words, each a link. No picture yet: no frame for one.
  - Up to 12 episodes, at least one with a picture: cards in the project's shape, with a plain placeholder where
    there is none. A film is read only when its card comes near the screen.
  - More, or no picture at all: a table with one compact row each, marks per stage, and no pictures. A name takes two
    lines at most. Below 1000px the stage marks go, and a row is the number, the name on one line, the length and where
    it stands.
  - A film the browser fails to open is not offered to play: the start frame takes its place, the stage says so, and
    the episode reads as waiting to be rendered again. That holds on every page of the episode, wherever the film was first tried;
    the table tries its films out of sight, one at a time. A server that does not answer is not taken for a broken film.
- A review that passed without covering the film reads `已通过，没看成片` and has no check mark.
- An episode says where it stands (`写到分镜`、`已剪，待渲染`、`成片已过期`、`2 条必须改`、`可以导出`), not what to do.
- A length is the same everywhere: the film's own, unless it is only a trial of some cuts or will not open, else the
  cut list's, else the storyboard's. The one-episode block and the episode home name which.
- A stage is `on`, not finished (hollow: missing, titles without text, a review that skipped the film), `fault` in
  amber (written, but part of it cannot be read) or `warn` in red (must be put right). The home page, the stage bar
  and the episode's written list all take it from `stageState()` / `pageState()`.
- `人物`, `节奏目标` and `项目文件` appear only when there are some; the footer links to `#/files`.
- A background refresh rebuilds the page only when something on it changed, so pictures do not load again.

Episode progress is inferred directly from the five authoring documents and post-production outputs across **7 stages**
(plus review findings when an episode has been reviewed):

`剧本 · 设定 · 分镜 · 图片词 · 视频词 · 剪辑 · 成片`

`nextFor()` settles where an episode stands. It is not shown as an instruction; `standing()` turns it into the few
words on the home page:

- `N 条必须改`（有 `必须改` 审查项时最高优先）
- 缺创作文档时按写到哪一步说明；已有剪辑单或成片时，缺的上游文档不再影响现状，仍显示为没写，仍可点进去复制请求
- `已剪，待渲染` / `成片已过期`（渲染记录表明剪辑单或素材改过，或只是局部试剪、无字幕试看；浏览器打不开的成片也算）
- 已有审查但没通过时，按审查结论说明
- `可以导出`（完整的当前版成片；没有审查或没有渲染记录都不挡；旧版目录回退为 `旧版格式，按原文阅读`）

Pages without their document still provide a `复制给助手` button so creators confirm and execute the request in
conversation. A review is asked for in conversation too.

### Episode home

`#/EP001` answers three things, each once: what the episode looks like, how long it is, and what is written.
Storyboard frames, scenes and setting pictures follow. An episode that was reviewed also lists `审查` with its
verdict, linking to the findings; one that was not says nothing about it.

- The picture is the film in its own shape, played in place with one press. Without a film it is the first start
  frame, else a frame of bound footage, and says so. Without either there is no empty frame.
- The length comes from the film file, else from the cut list, else from the storyboard, and names its source.
- The written list carries what the stage bar does not: the parts of each document, the half of 提示词 that is not
  written, and its reading fault. What is missing takes one last line. Once a film exists, missing earlier documents are called optional.
- An episode without a title is called by its ID.
- Landscape: the picture leads, the rest beside it. Portrait: the picture keeps the width it has on the film page.
  At `<=1100px` (landscape) or `<=900px` (portrait) the title comes first and everything stacks.

### Pages without their document

One line on what the page will hold and why that helps, and one action. The button is primary while the document is
needed and plain once the film exists.

## Interaction rules

### Save

- Save persists the current edit (`Cmd/Ctrl+S` or button).
- The interface shows saved, saving, unsaved, and conflict states in plain language.
- Save does not confirm or launch external production.

### Revise or continue

- Structured stage views stay read-only; `编辑原文` opens the owning Markdown file at the matching heading or ID.
- Remaining assistant handoff buttons—unwritten document drafting, read-issue fixes, blank prompt completion, and individual review-finding revisions—copy a clear Chinese instruction to send in conversation; pacing target setup, rendering, full-episode review, and export are asked for directly in chat.

### Watch

- Background refresh never moves a player: while a video plays or is full screen the page waits, and an
  in-place refresh afterwards puts position, speed and volume back. Files that change nothing on the
  page, such as a render's working files, do not rebuild it.
- The opened list of other files stays open through a refresh, and the same film is not loaded again.
- Every media address carries the file's version, so a replaced film, clip or picture is the one shown.
- That holds for footage and pictures borrowed from another episode: a change anywhere in the project makes the
  open episode read its files again, and only a page that shows something different is rebuilt.
- The player has the film's own shape. The server reads it from the file, so the page is laid out once, before the
  player loads; a file that does not say uses the declared frame until the browser knows better.
  - Portrait: the player stays sticky on the left, the timeline and the cuts beside it; at `<=900px` they stack
    without pinning, scaling the frame to `100svh` minus the sticky bars (capped at `58svh` when no film exists yet so
    an empty frame does not crowd out the cut list).
  - Landscape: the picture leads, the cuts scroll in their own list beside it, and the timeline runs under both. The
    picture takes the height the timeline leaves, so both are on screen at 1440×900; following the cuts moves their
    list when side by side and auto-scrolls the page only while the picture or player is pinned. At `<=1100px` they
    stack: `721–1100px` single-column viewports do not pin the tall 16:9 frame over the cut list, while compact
    `<=720px` (`min-height: 700px`) pins the picture above the timeline and cuts.
  - The shot drawer shows a landscape clip whole, over the full width; thumbnails follow the declared frame.
- The film page says which film it is playing, from `制作成果/成片/渲染记录.json` that render writes; without
  one it says it cannot tell. These are notes, not locks.
- Footage no `来源` line uses is listed as such and never attached to a shot by its file name. Footage named
  by a cut that cannot be read is not called unused. When an episode has more videos than are listed, the page says so.
- Seam previews older than the film are only said to be older; which film they show is not known.
- Whether an episode's file exists is asked of its folder, never of the all-files list, which stops at a limit.

### Compare

- Comparison is its own page behind one button (`对比两条素材` / `和上一版对比`), so the film page keeps one
  dominant player. Both players share one play/pause, seek bar and speed; `Space` toggles play, also right after
  choosing a cut, a side or a speed.
- One side is heard at a time. The switch sits on the side it controls and reads `正在听` / `听这边`.
- Both start from second 0. The shorter file stops on its last frame, says so, and the longer one goes on.
- Any two videos of the episode can be picked, by picture. Each says which cuts and shots use it by the cut
  list alone; footage no cut uses is `未对应到镜头`, whatever its file name says. What render writes is not footage.
- `上一版成片.mp4` is the film the latest render replaced. When both `渲染记录.json` and `上一版渲染记录.json` list
  their `cuts`, choosing a cut takes each film to that cut's own start, and the page says which cuts were added,
  removed or changed length. A cut only one film has points the other at the join where it would be. A trial's
  missing cuts are `这次没渲染`, not removed. Without both lists the page says so and compares by the second.

### Timeline

- `原声` is the clips' own sound under the picture: muted, gain, the parts that start before or run past their
  picture (neighbours sit on two levels so an overlap shows), and the ending fade. A clip without a sound track and
  a missing file are drawn as empty frames. A file that does not say whether it has sound is called unchecked.
- `停顿` marks stretches without dialogue and their seconds, from the times the subtitles state, across cut
  boundaries. A cut where they cannot tell is hatched and named with the reason (no time written, written wrong, or a
  recording without a subtitle); a pause beside it reads as at least that long (`2s+`).
  Clicking a mark plays from one second before it.
- These are measurements. No verdict, target or score goes beside them. Pauses under one second are left out
  only because they are too narrow to draw and click, and the page says so.
- `画面文字`, `音效` and `配音` appear only when the cut list has some.
- A label that does not fit its bar is dropped, not cut off; the tip and the cut table carry the same words.

### Problems

A document part that cannot be read is named in a notice instead of silently left out. For `剪辑单.md` that
is anything the edit tool would refuse while reading it. `reading_notices()` words them: faults with one cause are
one notice, in plain words, with two ways to act: `复制给助手` carries the exact wording and the entries concerned, and
`去改这一处` opens the source at the place; entries without a name are named by number, or counted when many. The episode home puts a fault on its document's own row instead.

### Storyboard and prompts

- A shot shows its start frame, else a frame of the footage the cut list gives it (marked `素材`, read only when it
  comes near the screen), else a diagram of its shot size. Fields the storyboard does not fill are not drawn. When
  no shot says what happens in it, the pictures take the room of the text.
- The rhythm strip draws only the shots that state a length, and one line under it says what its colours and the
  top dash mean. The settings page says once what the blocks of its 出现在 strips mean; without any 出场设定 in the
  storyboard there is no strip and no count.
- A shot without a `时长` shows the seconds cut for it alone, marked `剪出`; a group's footage has no length per shot.
  Averages are taken over the shots that state a length, and the rhythm strip needs at least one.
- The stage bar counts the prompts the page lists. Entries with a title but no text are listed as such and are never
  part of the copy queue. A tab whose document cannot be read says `读不出`, not 0, and shows it as written.
- A document whose structure cannot be read is shown on the same narrow sheet as a screenplay; a link to a scene
  scrolls to its heading. When it is the cut list, the film still plays, with the document beside or below it.
- A review always says whether it was independent or a self-check, then its scope.

Review finding cards (`必须改` / `建议改` / `可以更好`) present:

1. where it happens (`在哪`, linked to the scene, asset, or shot);
2. what is visible and why it hurts audience or production continuity (`看到了什么` / `为什么要改`);
3. the concrete target change (`改成什么样`);
4. a direct action (`复制修改请求`, alongside stage-level `编辑原文`).

Do not display internal severity tokens, reviewer identities, storage paths, hashes, or protocol states.

## Visual language

- Use the shared ZenStory tokens (`tokens.css`): neutral light gray-white canvas and white surfaces (`#f9fafb` /
  `#ffffff`) with slate-charcoal ink (`#222630`) in light mode, dark surfaces (`#14161b` / `#1b1e25`) with pale ink
  (`#eaecef`) in dark mode, and primary blue (`#2664d9` / `#0a56d0` in light mode, `#8bbdff` in dark mode) for primary
  actions, focus rings, and active stage/selection states.
- Use the amber signal (`#c66810` / `#924a08` text in light mode, `hsl(38 85% 58%)` in dark mode) for shot/scene/prompt
  labels, rhythm targets, continuity locks, and timeline audio/pause markers, and danger red (`#b81e1e` /
  `hsl(0 91% 71%)` in dark mode) for `必须改` items and conflict alerts; keep success, warning, and danger colors paired
  with words and icons.
- System sans-serif for controls, a readable local serif stack for screenplay paper, monospace for
  episode/scene/shot IDs, and `tabular-nums` for durations and counts.
- Use the sticky stage header, paper-like screenplay sheet, framing thumbnails, and rhythm/timeline
  strips as the defining visual motifs.
- Avoid metric-card walls, decorative gradients, and code-editor styling.

## Accessibility and responsive behavior

- Native buttons, labels, headings, ARIA tab/dialog semantics, and live status regions.
- Visible keyboard focus plus `Cmd/Ctrl+S` save, `⌘K` / `/` search palette, `←/→` or `j/k` shot
  drawer stepping, and `Esc` dismissal.
- No state depends on color alone: stage dots, progress pips, rhythm checks, and review severities
  pair icons and text labels with color; timeline marks differ by pattern and text.
- Desktop uses the sticky `#topbar` + `#stagebar` header above a full-width `#view` canvas, with
  contextual rails where helpful (scene/speaker rails in `剧本`, sticky right `#inspector` drawer
  in `分镜`, sticky portrait player beside the timeline, or a landscape one above it, in `成片`).
- Narrow viewports (`<=1280px` / `<=1100px` / `<1000px` / `<=900px` / `<=760px` / `<=720px`) progressively stack
  multi-column views (`<=1280px` script right rail and metric grids; `<=1100px` landscape film without pinning at
  `721–1100px` and sticky only at compact `<=720px`; `<=900px` portrait film unpinned and scaled to `100svh` minus
  sticky bars with a `58svh` empty-frame cap), drop the stage columns of the episode table (below 1000px) and lay
  episode cards out as rows, convert `#inspector` into a full-width overlay sheet, restore `#topbar`'s truncated
  `max-width: 30vw` project selector at `<=760px`, keep two compared videos side by side with their controls in view,
  keep `#stagebar` horizontally scrollable (`44px` tab bar height at `<=760px`),
  and size controls compactly (`28px` `.btn.sm` / `.step-btn` / `.seg` items, `32px` `.btn`, `34px` `.icon-btn`).
- Honor `prefers-reduced-motion`.

## Creator-visible files

The core authoring handoff is:

```text
项目/
├── 输入/
├── 剧集/
│   └── EP001/
│       ├── 剧本.md
│       ├── 视觉设定.md
│       ├── 分镜.md
│       ├── 图片提示词.md
│       ├── 视频提示词.md
│       └── 剪辑单.md
├── 审查/
│   └── EP001-审查.md
└── 交付/
```

Each episode stage view parses its owning Markdown document (`剧本.md`, `视觉设定.md`, `分镜.md`,
`图片提示词.md` + `视频提示词.md`, `剪辑单.md`, and `审查/EP001-审查.md`) alongside generated
keyframes, clips, audio, and rendered film media, while `#/files` lists all creator-visible project
and episode files by purpose without creating a second source of truth.

## Implementation constraints

- Python standard-library server and vanilla HTML/CSS/JS; no new dependency.
- Loopback-only session, Host/Origin validation, path containment, symlink refusal,
  atomic save, and concurrent-edit protection remain mandatory.
- Never inject project HTML into the DOM.
- The browser submits creator actions and content identifiers; it does not submit hashes,
  manifests, or arbitrary output paths.
- Every server action needs unit and HTTP coverage.
- Every visual change needs desktop and narrow-layout inspection.

## Maintaining the workspace

Routes and stage views are defined in `skills/short-drama/assets/dashboard/app.js`; read-only
document parsing lives in that skill's `scripts/creator_views.py` and `scripts/dashboard_server.py`. Keep structured views aligned with
the owning document parsers and save through the existing version-checked Markdown path.
See the [stage-view decision](.agents/notes/implemented/feature/2026-09-27-dashboard-v2-stage-views.md)
for the accepted architecture and tradeoffs.
