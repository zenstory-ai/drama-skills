# Agent Note: `short-drama-produce` 新增内置 `scenepond` 异步图片与 45 秒视频适配器

Status: implemented

## Problem

`v0.14.1` 在 `short-drama-video-prompts` 中新增了 HappyWan 视频提示词方言（支持最长 45 秒整场多镜合生），但 `short-drama-produce/scripts/provider_adapters.py` 既有的两个内置视频适配器（`seedance` 与 `minimax-h3`）均将 `duration` 上限固定为 `1..30` 秒，且各自只面向单一厂商接口协议：

1. **45 秒整场多镜任务缺少开箱即用的内置执行器**：创作者写出符合 HappyWan 方言的 31–45 秒 `MOTION-*` 或 `GROUP-*` 条目后，无法直接通过内置 `provider_adapters.py` 提交执行。
2. **多模态项目需同时维护多套供应商凭据与图床**：同时生成角色/场景设定图与多镜头有声视频时，创作者需要分别配置不同厂商的同步/异步接口；若本地参考图片超过内联体积或目标模型要求输入引用地址，还需额外准备外部对象存储。

## Decision

在 `skills/short-drama-produce/scripts/provider_adapters.py` 与 `production_tool.py` 中新增零第三方依赖（Python 3.9+ 标准库）的内置 `scenepond` 子命令，并在 `skills/short-drama-produce/references/builtin-providers.md`、`CHANGELOG.md` 与边界测试中登记：

1. **统一异步任务编译（`compile_scenepond_payload`）**：
   - 同时覆盖 `image`（单次 1–16 张输出）与 `video`（单次 1 个 `.mp4`，`duration` 允许 `1..45` 整数秒，兼容 HappyWan 45 秒整场多镜与 Seedance 2.5 音画同生）；
   - 不硬编码任何模型版本，模型解析优先级为 `parameters.model` > `SCENEPOND_VIDEO_MODEL` / `SCENEPOND_IMAGE_MODEL` > `SCENEPOND_MODEL`，缺失时在发出网络请求前安全失败（`submitted: false`，不核销确认码）。
2. **本地参考素材处理与断点恢复（`_upload_scenepond_image` / `_run_scenepond` / `_poll_scenepond`）**：
   - 本地图片参考先校验文件头签名与 30MB 上限，再通过 `POST /v1/media/images`（单字段 `file` multipart）上传为账户隔离的 `scenepond-input://` 引用；参考视频与参考音频沿用 `_inline_reference_urls` 内联编码；
   - `POST /v1/tasks` 拿到 `task_id` 后，在首次轮询前先通过 `_record_handle` 原子写入 `handle_path`，完整支持中断后用 `production_tool.py collect` 免重提扣费取回结果；
   - 轮询 `GET /v1/tasks/{task_id}` 到达 `succeeded` 后查询 `GET /v1/tasks/{task_id}/artifacts` 下载产物；对带 `?access=` 签名的下载链接不附带跨源 `Authorization` 头，防止重定向凭据泄漏。
3. **默认能力集对齐**：在 `production_tool.py` 的 `BUILTIN_AUDIO_CAPABLE_PROVIDERS` 与 `BUILTIN_PROVIDER_SUBCOMMANDS` 中登记 `scenepond`，使其与 `seedance` / `minimax-h3` 一致具备默认多模态参考角色与音频支持（仍可被配置文件显式 `reference_roles` / `audio_capable: false` 覆盖）。

## Alternatives considered

1. **不为统一异步网关新增内置子命令，要求创作者自行编写外置 `<ADAPTER_SCRIPT>` 脚本**。
   - 最强理由：保持 `provider_adapters.py` 子命令数量最少，与规划中的 v2.0 适配器外置方向一致。
   - 为何不用：当前仍处于 v1.x 内置开箱即用阶段，而 `v0.14.1` 已内置 HappyWan 45 秒提示词方言；若无对应的 45 秒内置执行器与安全 `handle_path` / `collect` 实现，创作者手写脚本极易遗漏扣费后落盘任务号、跨源重定向去鉴权头与文件头签名校验等财务/安全红线。
2. **将所有本地参考图一律转为 Base64 `data:` URI 塞进 `POST /v1/tasks` JSON 请求体，不调 `POST /v1/media/images`**。
   - 最强理由：省去一次上传请求，代码更短。
   - 为何不用：多参考图（如角色 A + 角色 B + 场景图 + 首帧）叠加高清 PNG 时 Base64 体积膨胀显著，容易触及网关 JSON 请求体上限；走原生 `/v1/media/images` 换取短引用 URI 更稳健，且上传阶段若失败尚未创建计费任务（`submitted: false`），确认回执仍可安全复用。

## Consequences

- **收益**：
  - 创作者只需配置一枚 `SCENEPOND_API_KEY` 与显式模型 ID，即可在现有 `prepare` / `confirm` / `run` / `collect` / `audit` 闭环内同时投产 1–16 张设定图与最长 45 秒的有声多镜视频，无需自建公网图床。
- **代价**：
  - `provider_adapters.py` 增加约 630 行标准库编译、上传、轮询与二阶段 `artifacts` 下载逻辑，以及 `tests/test_shipping_boundaries.py` 对 `https://open.scenepond.ai/v1` 端点的白名单维护。
