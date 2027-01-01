"use strict";
/*
 * Short-drama creator desk.
 *
 * The server parses every document (GET /api/series, /api/episode,
 * /api/search); this file only lays the structures out. Markdown is the one
 * source of truth: structured views are read-only, 编辑原文 opens the raw
 * Markdown, and a save goes through PUT /api/file with the version it was
 * opened at. Nothing here generates, renders or submits production; actions
 * become a sentence copied for the assistant.
 *
 * Every piece of project text is escaped before it reaches innerHTML, and
 * geometry is applied through the CSSOM (data-css), so the page runs under a
 * Content-Security-Policy without inline styles.
 */

const hasDocument = typeof document !== "undefined";
const $ = (selector, root) => (typeof document !== "undefined" ? (root || document).querySelector(selector) : null);
const $$ = (selector, root) => (typeof document !== "undefined" ? Array.from((root || document).querySelectorAll(selector)) : []);
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const local = {
  get(key, fallback) { try { const value = localStorage.getItem(`desk.${key}`); return value == null ? fallback : JSON.parse(value); } catch (_error) { return fallback; } },
  set(key, value) { try { localStorage.setItem(`desk.${key}`, JSON.stringify(value)); } catch (_error) { /* private window */ } },
};

/* ================================================================ vocabulary */

const ROOT_ROLES = {
  inputs: "sources", "输入": "sources",
  development: "project", "项目开发": "project",
  bible: "bible", "设定集": "bible",
  episodes: "episodes", "剧集": "episodes",
};

const HIDDEN_ROOTS = new Set([
  ".short-drama", "creator-decisions", "创作者决策", "reviews", "审查",
  "delivery", "交付", "transactions", "事务",
]);

const HIDDEN_FILES = new Set([
  "short-drama.json", "manifest.json", "coverage.json", "delivery-containers.jsonl",
  "screenplay-index.jsonl", "渲染记录.json", "上一版渲染记录.json",
]);

// Reading order inside one group of files: what the creator wrote, then what was built from it.
const SECTION_ORDER = ["story", "project", "sources", "analysis", "cast", "visual", "storyboard", "prompts", "production", "review", "other"];

const CONTENT_META = {
  sources: { label: "原始资料" },
  analysis: { label: "原著分析" },
  project: { label: "项目设定" },
  cast: { label: "人物场景" },
  story: { label: "故事与剧本" },
  prompts: { label: "生成文案" },
  visual: { label: "画面设计" },
  storyboard: { label: "分镜画面" },
  production: { label: "制作成果" },
  review: { label: "审查意见" },
  other: { label: "其他内容" },
};

// Which stage owns a file travels with /api/status. Path rules stay in charge;
// this map only places what they do not recognise.
const OWNER_SECTIONS = {
  "short-drama": "project",
  "short-drama-novel-analyze": "analysis",
  "short-drama-develop": "project",
  "short-drama-write": "story",
  "short-drama-assets": "cast",
  "short-drama-image-prompts": "prompts",
  "short-drama-storyboard": "storyboard",
  "short-drama-video-prompts": "prompts",
  "short-drama-produce": "production",
  "short-drama-edit": "production",
  "short-drama-breakdown": "project",
};

// Mirrors project_tool.py's EPISODE_ID_RE.
const EPISODE_ID = /^EP(?:[0-9]{3}|[1-9][0-9]{3,})$/;

// The seven things an episode can have, in the order the work runs.
const STAGES = [
  { key: "script", label: "剧本", doc: "剧本.md", name: "剧本" },
  { key: "settings", label: "设定", doc: "视觉设定.md", name: "视觉设定" },
  { key: "board", label: "分镜", doc: "分镜.md", name: "分镜" },
  { key: "imgp", label: "图片词", doc: "图片提示词.md", name: "图片提示词" },
  { key: "vidp", label: "视频词", doc: "视频提示词.md", name: "视频提示词" },
  { key: "cut", label: "剪辑", doc: "剪辑单.md", name: "剪辑单" },
  { key: "film", label: "成片", doc: "", name: "成片" },
];
const DOCUMENT_STAGES = STAGES.slice(0, 5);

// The episode workspace's views, in the stage bar's order.
const VIEWS = [
  { key: "", label: "概况" }, { key: "script", label: "剧本" }, { key: "settings", label: "设定" },
  { key: "board", label: "分镜" }, { key: "prompts", label: "提示词" }, { key: "film", label: "成片" },
];
const VIEW_DOCS = { script: "剧本.md", settings: "视觉设定.md", board: "分镜.md", film: "剪辑单.md", review: "review" };

// Ordered far to close. 中近景 is its own rung; the rhythm profile's 近景类
// is 近景、特写、大特写、细节 (the server marks each shot's `close`).
const SCALE_RUNG = { "远景": 1, "全景": 1, "中景": 2, "中近景": 3, "近景": 4, "特写": 5, "细节": 5, "大特写": 6 };

const SEVERITY_LABEL = { must: "必须改", should: "建议改", could: "可以更好" };

const RHYTHM_FORM_LABELS = {
  motion_comic: "二维动态漫",
  anime_2d: "国漫二次元",
  live_action: "实拍",
  stylized_3d: "风格化三维",
  ink_wash: "水墨笔触",
  chibi: "Q版表达",
};

function formatRhythmForm(form) {
  const raw = String(form ?? "").trim();
  if (!raw) return "";
  return RHYTHM_FORM_LABELS[raw.toLowerCase()] || raw;
}

function isEpisodeEmpty(row) {
  if (!row) return true;
  if (row.legacy) return false;
  const has = row.has || {};
  return !DOCUMENT_STAGES.some((stage) => has[stage.key]) && !has.cut && !has.film && !has.review;
}

function episodeDisplayTitle(row) {
  if (!row) return "未开始";
  if (row.title) return row.title;
  if (row.legacy) return "旧版格式";
  return isEpisodeEmpty(row) ? "未开始" : "未命名";
}

function abbreviateSearchWhere(hit) {
  const raw = String(hit?.w ?? "").trim();
  if (!raw) return "";
  let m;
  if ((m = /^MOTION-(?:EP\d+-)?(\d+)$/i.exec(raw))) return `M${m[1]}`;
  if ((m = /^SHOT-(?:EP\d+-)?(\d+)$/i.exec(raw))) return `镜 ${m[1]}`;
  if ((m = /^IMG-(?:EP\d+-)?(\d+)$/i.exec(raw))) return `图 ${m[1]}`;
  if ((m = /^MUSIC-(?:EP\d+-)?(\d+)$/i.exec(raw))) return `配乐 ${m[1]}`;
  if ((m = /^GROUP-(?:EP\d+-)?(\d+)$/i.exec(raw))) return `组 ${m[1]}`;
  if (hit?.g === "镜头" && (m = /^(\d+)\b/.exec(raw))) return `镜 ${m[1]}`;
  return raw;
}

const COPYABLE_PROMPT_HEADINGS = new Set(["可复制提示词", "首帧提示词", "尾帧提示词"]);
const IMAGE_SUFFIXES = new Set(["png", "jpg", "jpeg", "webp", "gif"]);
const VIDEO_SUFFIXES = new Set(["mp4", "webm", "mov"]);
const AUDIO_SUFFIXES = new Set(["wav", "mp3", "m4a", "aac", "flac", "opus"]);

const INTERNAL_KEY_PARTS = [
  "hash", "sha", "path", "ref", "src", "sources", "owner", "schema", "artifact",
  "authority", "lifecycle", "manifest", "checksum", "evidence", "transaction",
  "snapshot", "candidate", "reviewer", "verdict",
];
const INTERNAL_INLINE_VALUE_PATTERNS = [
  /\b[a-f0-9]{20,128}\b/gi,
  /\bshort-drama-[a-z0-9-]+\b/gi,
  /\b(?:[a-z][a-z0-9+.-]*:\/\/|file:)[^\s，。；、）》\]]*/gi,
  /(?:\.short-drama|剧集|设定集|项目开发|输入|创作者决策|审查|交付|事务|episodes|bible|development|inputs|creator-decisions|reviews|delivery|transactions)[\\/][^\s，。；、）》\]]*/gi,
  /(?:^|[\s(（])(?:[/\\~]|\.\.?[/\\]|[a-z]:[/\\])[^\s，。；、）》\]]*/gi,
];
const INTERNAL_WHOLE_VALUE_PATTERNS = [
  /^(?:[^\\/]+[\\/])+(?:[^\\/]+\.(?:md|txt|jsonl?|ya?ml|mp4|mov|webm|png|jpe?g|webp))$/i,
  /^(?:[^\s\\/]+\\){2,}[^\s\\/]+$/,
];
const INTERNAL_VALUE_TOKENS = new Set([
  "absent", "in_progress", "materialized", "not_run", "pass_with_warnings",
  "not_requested", "provisional", "approve_with_notes", "not_evaluated",
  "delivered", "blocked", "candidate", "artifact", "snapshot", "transaction",
  "accepted", "rejected", "reject", "approve", "ready", "pending", "revise", "stale",
  "failed", "fail", "pass",
]);
const INTERNAL_EXACT_KEYS = new Set([
  "build_state", "validation_state", "creator_acceptance", "independent_review",
  "delivery_gate", "active_transaction", "last_action", "project_root", "project_id",
]);

const FILE_LABELS = {
  "readme.md": "项目说明", "creative-brief.md": "创作简报", "story-engine.md": "核心设定",
  "director-brief.md": "导演阐述", "adaptation-map.jsonl": "改编要点", "series-arc.json": "全剧走向",
  "episode-map.jsonl": "分集安排", "characters.jsonl": "人物设定", "looks.jsonl": "造型设定",
  "locations.jsonl": "场景设定", "location-views.jsonl": "场景视角", "props.jsonl": "关键道具",
  "prop-states.jsonl": "道具变化", "episode-card.json": "本集提要", "beats.jsonl": "剧情节拍",
  "screenplay.md": "剧本", "剧本.md": "剧本", "视觉设定.md": "视觉设定", "分镜.md": "分镜",
  "图片提示词.md": "图片提示词", "视频提示词.md": "视频提示词", "剪辑单.md": "剪辑单",
  "screenplay-index.jsonl": "场次索引", "voice-record-sheet.jsonl": "配音稿",
  "occurrences.jsonl": "出场安排", "decisions.jsonl": "画面选择", "continuity.jsonl": "连续性",
  "image-prompt-specs.jsonl": "图片生成方案", "image-prompts.md": "图片生成文案",
  "shots.jsonl": "镜头表", "keyframes.jsonl": "关键帧", "keyframe-prompts.md": "关键帧生成文案",
  "motion-specs.jsonl": "镜头运动", "video-prompts.md": "视频生成文案",
};

// The server speaks a fixed English protocol; each known message becomes a
// sentence that also says what to do next.
const FAILURE_COPY = {
  "file changed since it was opened": "这份内容在别处已经更新，请重新打开后再修改。",
  "text file cannot be opened safely": "这份内容暂时无法打开，请刷新后重试。",
  "text file cannot be replaced safely": "这份内容暂时无法保存，请刷新后重试。",
  "file is locked or not writable": "这份文件被其他程序占用或不可写；关掉正在用它的程序，或检查文件权限。",
  "file is protected and read-only": "这份文件受保护，只能阅读。",
  "media file cannot be opened safely": "这段画面暂时无法打开，请刷新后重试。",
  "file type is not editable text": "这种内容不能在创作台里直接修改。",
  "content exceeds file limit": "内容太长，无法保存。",
  "file exceeds preview limit": "内容太长，无法在这里展示。",
  "media exceeds preview limit": "这段画面太大，无法在这里预览。",
  "path is not a file": "找不到这份内容，可能已被移动。",
  "media path is not a file": "找不到这段画面，可能已被移动。",
  "project not found": "找不到这个项目。",
  "episode not found": "找不到这一集，可能已被移动或改名。",
  "unknown episode": "集号写法不对，应当像 EP001 这样。",
  "search query is too long": "搜索词太长，请缩短一些。",
  "project path changed during the save": "项目位置在保存过程中发生变化，请重新打开。",
  "unsupported preview media": "这种画面格式无法在这里预览。",
  "request body is too large": "内容太长，无法提交。",
  "internal dashboard error": "创作台遇到问题，请刷新后重试。",
  "invalid dashboard response": "创作台收到无效数据，请刷新后重试。",
};

/* ================================================================ pure helpers */

function friendlyFailure(message) {
  return FAILURE_COPY[String(message || "").trim()] || String(message || "");
}

function creatorTitle(title) {
  return typeof title === "string" && title.trim() ? title.trim() : "未命名短剧";
}

function pathSegments(path) {
  return String(path || "").split("/").filter(Boolean);
}

function ownerSection(path, ownership) {
  const owner = ownership?.[path];
  return owner ? OWNER_SECTIONS[owner] || null : null;
}

function creatorSection(path, ownership = null) {
  const parts = pathSegments(path);
  const first = parts[0] || "";
  const lowerFirst = first.toLowerCase();
  const filename = (parts.at(-1) || "").toLowerCase();
  if (["reviews", "审查"].includes(lowerFirst) && filename.endsWith("-审查.md")) return "review";
  if (!parts.length || HIDDEN_ROOTS.has(first) || HIDDEN_ROOTS.has(lowerFirst)) return null;
  if (HIDDEN_FILES.has(filename)) return null;
  if (parts.length === 1) {
    if (filename === "readme.md") return "project";
    return ownerSection(path, ownership) || "other";
  }
  const root = ROOT_ROLES[first] || ROOT_ROLES[lowerFirst];
  if (parts[1] === "source-analysis") return "analysis";
  if (root === "sources" || root === "project") return root;
  if (root === "bible") return "cast";
  if (root !== "episodes") return ownerSection(path, ownership) || "other";
  const area = (parts[2] || "").toLowerCase();
  if (["production", "制作成果"].includes(area)) return "production";
  if (filename === "视觉设定.md") return "cast";
  if (filename === "分镜.md") return "storyboard";
  if (["图片提示词.md", "视频提示词.md"].includes(filename)) return "prompts";
  if (filename === "剧本.md") return "story";
  if (filename === "剪辑单.md") return "production";
  if (/prompts?\.(?:md|jsonl?)$/i.test(filename) || filename.includes("prompt")) return "prompts";
  if (["assets", "资产"].includes(area)) return "visual";
  if (["storyboard", "分镜"].includes(area)) return "storyboard";
  return "story";
}

function creatorProjection(value) {
  if (typeof value === "string") {
    const normalized = value.trim().toLowerCase();
    if (INTERNAL_VALUE_TOKENS.has(normalized) || INTERNAL_WHOLE_VALUE_PATTERNS.some((pattern) => pattern.test(value.trim()))) return undefined;
    let cleaned = value;
    for (const pattern of INTERNAL_INLINE_VALUE_PATTERNS) cleaned = cleaned.replace(pattern, "");
    cleaned = cleaned.replace(/\s{2,}/g, " ").replace(/\s+([，。；、])/g, "$1").trim();
    return cleaned || undefined;
  }
  if (value === null || typeof value !== "object") return value;
  if (Array.isArray(value)) return value.map(creatorProjection).filter((item) => item !== undefined);
  const projected = {};
  for (const [key, raw] of Object.entries(value)) {
    const normalized = String(key)
      .replace(/([a-z0-9])([A-Z])/g, "$1_$2")
      .toLowerCase()
      .replace(/[^a-z0-9一-鿿]+/g, "_")
      .replace(/^_+|_+$/g, "");
    const keyParts = normalized.split("_").filter(Boolean);
    if (INTERNAL_EXACT_KEYS.has(normalized) || INTERNAL_KEY_PARTS.some((part) => keyParts.includes(part))) continue;
    const child = creatorProjection(raw);
    if (child !== undefined) projected[key] = child;
  }
  return projected;
}

function valueIs(axis, wanted) {
  if (typeof axis === "string") return axis === wanted;
  return Boolean(axis && typeof axis === "object" && Number(axis[wanted]) > 0);
}

function axisOnly(axis, allowed) {
  if (typeof axis === "string") return allowed.includes(axis);
  if (!axis || typeof axis !== "object") return false;
  const active = Object.entries(axis).filter(([, count]) => Number(count) > 0).map(([value]) => value);
  return active.length > 0 && active.every((value) => allowed.includes(value));
}

function hasTrackedArtifactState(axis) {
  if (typeof axis === "string") return Boolean(axis.trim());
  return Boolean(axis && typeof axis === "object" && Object.values(axis).some((count) => Number(count) > 0));
}

/** What an older project's own records say of it; 创作中 when it keeps none. */
function creatorStatus(lifecycle, recovery = null) {
  if (lifecycle && typeof lifecycle === "object") {
    const simple = lifecycle.artifact_state;
    if (hasTrackedArtifactState(simple)) {
      if (valueIs(simple, "revise")) return ["需要修改", "danger"];
      if (valueIs(simple, "update_needed")) return ["需要更新", "warning"];
      if (valueIs(simple, "needs_confirmation")) return ["待你确认", "warning"];
      if (axisOnly(simple, ["approved"])) return ["可以导出", "success"];
      if (valueIs(simple, "accepted") || valueIs(simple, "approved")) return ["已采用", "success"];
      return ["创作中", "neutral"];
    }
    const hasLegacyAxes = [
      "build_state", "validation_state", "creator_acceptance", "independent_review", "delivery_gate",
    ].some((key) => lifecycle[key] !== undefined);
    if (hasLegacyAxes || recovery?.needed) {
      if (
        valueIs(lifecycle.build_state, "failed") || valueIs(lifecycle.build_state, "fail") ||
        valueIs(lifecycle.validation_state, "failed") || valueIs(lifecycle.validation_state, "fail") ||
        valueIs(lifecycle.creator_acceptance, "rejected") || valueIs(lifecycle.independent_review, "rejected") ||
        valueIs(lifecycle.independent_review, "reject") || valueIs(lifecycle.independent_review, "revise")
      ) return ["需要修改", "danger"];
      if (recovery?.needed) return ["需要更新", "warning"];
      if (valueIs(lifecycle.build_state, "stale")) return ["需要更新", "warning"];
      if (valueIs(lifecycle.creator_acceptance, "pending")) return ["待你确认", "warning"];
      const accepted = axisOnly(lifecycle.creator_acceptance, ["accepted"]);
      const reviewed = axisOnly(lifecycle.independent_review, ["approve", "approve_with_notes", "pass"]);
      const ready = axisOnly(lifecycle.delivery_gate, ["ready", "delivered"]);
      const built = lifecycle.build_state === undefined || axisOnly(lifecycle.build_state, ["materialized"]);
      const valid = lifecycle.validation_state === undefined || axisOnly(lifecycle.validation_state, ["pass", "pass_with_warnings"]);
      if (accepted && reviewed && ready && built && valid) return ["可以导出", "success"];
      const unfinished =
        valueIs(lifecycle.build_state, "absent") || valueIs(lifecycle.build_state, "in_progress") ||
        valueIs(lifecycle.validation_state, "not_run") || valueIs(lifecycle.independent_review, "not_requested") ||
        valueIs(lifecycle.independent_review, "provisional") || valueIs(lifecycle.delivery_gate, "not_evaluated") ||
        valueIs(lifecycle.delivery_gate, "blocked");
      if (accepted && unfinished) return ["已采用", "neutral"];
      if (accepted) return ["已采用", "success"];
      return ["创作中", "neutral"];
    }
  }
  return ["创作中", "neutral"];
}

function mediaKind(fileOrPath) {
  const path = typeof fileOrPath === "string" ? fileOrPath : fileOrPath?.path;
  const suffix = String(path || "").split(".").at(-1).toLowerCase();
  if (IMAGE_SUFFIXES.has(suffix)) return "image";
  if (VIDEO_SUFFIXES.has(suffix)) return "video";
  if (AUDIO_SUFFIXES.has(suffix)) return "audio";
  return "media";
}

function formatBytes(value) {
  const bytes = Number(value) || 0;
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes < 10 * 1024 ? 1 : 0)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(bytes < 10 * 1024 * 1024 ? 1 : 0)} MB`;
}

function savedContentIsCurrent(submitted, current) {
  return submitted === current;
}

function usesCrlf(text) {
  return text.includes("\r\n") && !/[\r\n]/.test(text.replaceAll("\r\n", ""));
}

// IDs such as SHOT-EP001-001 are how the documents cite one another, so an
// unmapped name is shown as written: same case, same hyphens.
function fileLabel(path) {
  const name = pathSegments(path).at(-1) || "内容";
  return FILE_LABELS[name.toLowerCase()] || name.replace(/\.(md|jsonl?|txt)$/i, "");
}

function episodeName(path) {
  const parts = pathSegments(path);
  const root = ROOT_ROLES[parts[0]] || ROOT_ROLES[(parts[0] || "").toLowerCase()];
  if (root === "episodes") return parts[1] || "";
  if (creatorSection(path) !== "review") return "";
  const subject = /^(.+)-审查\.md$/i.exec(parts.at(-1))?.[1] || "";
  return EPISODE_ID.test(subject) ? subject : "";
}

function creatorEditable(file) {
  // Mirrors the server's TEXT_EXTENSIONS; the server rejects invalid JSON on save.
  return Boolean(file?.writable && /\.(md|txt|srt|ass|json|jsonl)$/i.test(file.path));
}

const fmt = (seconds) => {
  const total = Math.round(Number(seconds) || 0);
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
};
const pct = (share) => `${Math.round((Number(share) || 0) * 100)}%`;
/** Tenths matter when two films are put side by side. */
const clock = (seconds) => {
  const tenths = Math.max(0, Math.round((Number(seconds) || 0) * 10));
  return `${Math.floor(tenths / 600)}:${String(Math.floor((tenths % 600) / 10)).padStart(2, "0")}.${tenths % 10}`;
};
const num = (value) => String(+Number(value || 0).toFixed(2));
const sceneShort = (id) => String(id || "").replace(/^.*-/, "");

/** Parse `#/EP001/board/SHOT-EP001-011?scene=…` into what to show. */
function parseRoute(hash) {
  const raw = String(hash || "").replace(/^#\/?/, "");
  const [path, query] = raw.split("?");
  const parts = path.split("/").filter(Boolean).map((part) => { try { return decodeURIComponent(part); } catch (_error) { return part; } });
  const q = new URLSearchParams(query || "");
  if (parts[0] && EPISODE_ID.test(parts[0])) return { page: "episode", ep: parts[0], view: parts[1] || "", arg: parts[2] || null, q };
  if (["files", "file", "edit"].includes(parts[0])) return { page: parts[0], ep: null, view: "", arg: null, q };
  return { page: "overview", ep: null, view: "", arg: null, q };
}

/** Where a structured view of a document lives, for 返回 from its editor. */
function viewForPath(path) {
  const parts = pathSegments(path);
  const name = parts.at(-1) || "";
  const episode = episodeName(path);
  if (!episode) return "#/";
  if (/-审查\.md$/.test(name)) return `#/${episode}/review`;
  const view = { "剧本.md": "script", "视觉设定.md": "settings", "分镜.md": "board", "图片提示词.md": "prompts/image", "视频提示词.md": "prompts/video", "剪辑单.md": "film" }[name];
  return view ? `#/${episode}/${view}` : `#/${episode}`;
}

/* A fence opens with up to three spaces of indent (CommonMark), the same rule
   the checker uses; four spaces is an indented code line, not a fence. */
const FENCE_OPEN = /^[ \t]{0,3}(`{3,}|~{3,})/;
const fenceClose = (marker) => new RegExp(`^[ \\t]{0,3}${marker[0]}{${marker.length},}[ \\t]*$`);

function reviewPassed(row, review = null) {
  if (!row?.has?.review) return false;
  if (Number(row?.review?.must) > 0) return false;
  if (review && Array.isArray(review.findings) && review.findings.some((item) => item.sev === "must")) return false;
  const tone = review?.verdictTone ?? row?.reviewTone;
  if (tone !== undefined && tone !== null) return tone === "ok";
  return true;
}

function reviewNeedsAttention(row, review = null) {
  return Boolean(row?.has?.review) && !reviewPassed(row, review);
}

/** What the rendered film is, by the record render leaves; no record says so instead of guessing. */
function filmIs(row) {
  return row?.film || { match: "unknown", partial: false, subtitles: true };
}

/** The browser tried this very file and could not play it. */
const filmBroken = (row) => S.unplayable.size > 0 && Boolean(row?.picture) && S.unplayable.has(mediaUrl(row.picture.path));

/** Why the film is not the finished one, one phrase per reason; empty when it is, or when nobody can tell. */
function filmGaps(row) {
  const film = filmIs(row);
  return [
    filmBroken(row) ? "打不开，文件可能不完整" : "",
    { cut: "剪辑单改过，还没重新渲染", source: "素材换过，还没重新渲染" }[film.match],
    film.partial ? "局部试剪，不是整集" : "",
    film.subtitles ? "" : "无字幕试看",
  ].filter(Boolean);
}

const filmSettled = (row) => filmIs(row).match === "current" && !filmGaps(row).length;

// How a review names the rendered film. 剪辑单 is a document: reading it is not watching the film.
const FILM_WORDS = "成片|全片|整片|剪辑(?!清?单)";
const FILM_SEEN = new RegExp(`${FILM_WORDS}|(?:全集|整集)(?!的?(?:剧本|大纲|视觉|设定|分镜|图片|视频|提示词|剪辑单|文|书面))|^\\s*(?:EP\\d+\\s*)?全部\\s*$`, "i");
// 「未看成片」「除成片外」 before the word; 「成片还没审」「成片（未看）」 after it. 「成片（未核对字幕）」 is a film that was watched.
const FILM_UNSEEN = new RegExp(`[不未没除][^、，,；;。：:（）()]*[：:]?(?:${FILM_WORDS}|看片)`
  + `|(?:${FILM_WORDS})[（(：:，, ]?(?:部分)?(?:以外|之外|待|另|[还尚暂]*[未没不][^、，,；;。（）()]{0,2}(?:看|审|查|含|包括|覆盖|渲染|出|有|做)[过完到]?(?=$|[、，,；;。（）()\\s]))`);

/** A review that says what it covered, and the film was not in it. */
function reviewSkipsFilm(row) {
  // A drama's own title may hold any of these words.
  const scope = String(row?.reviewScope || "").replace(/《([^》]*)》/g, (_whole, name) => (/^(?:成片|剪辑单|剧本|视觉设定|分镜|(?:图片|视频)提示词)(?:\.\w+)?$/.test(name) ? name : "")).trim();
  return Boolean(scope) && (FILM_UNSEEN.test(scope) || !scope.split(/[、，,；;。：:（）()]/).some((part) => FILM_SEEN.test(part)));
}

/** There is a film, and the review did not cover it. */
const reviewMissedFilm = (row) => Boolean(row.has.review && row.has.film) && reviewSkipsFilm(row);

/** The next thing an episode needs, as a sentence to hand to the assistant. */
function nextFor(row) {
  const id = row.id;
  if (row.legacy) return { kind: "legacy", rank: 6, text: "旧版格式，按原文阅读", detail: "这一集没有五份创作文档，创作台只列出原文件", ask: "", href: `#/${id}` };
  const must = row.must || [];
  if (must.length) {
    const ids = must.map((item) => item.id).join("、");
    return {
      kind: "fix", rank: 0, text: `处理 ${must.length} 条必须改的审查意见`, detail: must[0].title,
      ask: `请按 ${id} 的审查意见，先改必须改的 ${must.length} 条（${ids}）。`, href: `#/${id}/review`,
    };
  }
  if (row.has.review && row.reviewTone === "bad") {
    const redo = row.reviewKind === "redo";
    return {
      kind: "fix", rank: 0,
      text: redo ? "按审查结论重做这一集" : "按审查意见修改这一集",
      detail: row.reviewLabel || (redo ? "需要重做" : "需要修改"),
      ask: redo ? `请按 ${id} 的审查结论重做这一集。` : `请按 ${id} 的审查意见修改这一集。`,
      href: `#/${id}/review`,
    };
  }
  // Footage has been cut: a document skipped on the way there would hold nothing up, so it is not asked for.
  const cutting = Boolean(row.has.cut || row.has.film);
  const started = DOCUMENT_STAGES.some((stage) => row.has[stage.key]);
  const missing = cutting ? null : DOCUMENT_STAGES.find((stage) => !row.has[stage.key] && !(stage.key === "imgp" && row.has.vidp));
  if (missing) {
    return {
      kind: started ? "write" : "start", rank: started ? 1 : 5, text: `写${missing.name}`,
      ask: `请为 ${id} 写${missing.doc}。`, href: `#/${id}`,
    };
  }
  if (!cutting) return { kind: "cut", rank: 2, text: "出片后写剪辑单", ask: `请为 ${id} 写剪辑单.md。`, href: `#/${id}/film` };
  if (!row.has.film) return { kind: "render", rank: 3, text: "按剪辑单渲染成片", ask: `请按 ${id} 的剪辑单.md 渲染成片。`, href: `#/${id}/film` };
  const gaps = filmGaps(row);
  if (filmBroken(row)) {
    return {
      kind: "render", rank: 3, text: "重新渲染成片", detail: `现在的成片：${gaps.join("；")}`,
      ask: `${id} 的成片打不开，请检查文件，再${row.has.cut ? "按剪辑单.md " : ""}重新渲染整集成片。`, href: `#/${id}/film`,
    };
  }
  if (gaps.length) {
    return {
      kind: "render", rank: 3, text: filmIs(row).match === "current" ? "渲染整集成片" : "重新渲染成片",
      detail: `现在的成片：${gaps.join("；")}`, ask: `请按 ${id} 的剪辑单.md 渲染整集成片。`, href: `#/${id}/film`,
    };
  }
  if (row.has.review) {
    if (!reviewPassed(row)) {
      const provisional = row.reviewKind === "recheck";
      return {
        kind: "review", rank: 4,
        text: provisional ? "补齐材料后复核审查" : "确认审查结论",
        detail: row.reviewLabel || "审查结论待确认",
        ask: provisional ? `请补齐 ${id} 待核对的材料后重新审查。` : `请核对 ${id} 的审查结论。`,
        href: `#/${id}/review`,
      };
    }
    if (reviewSkipsFilm(row)) {
      return {
        kind: "review", rank: 4, text: "成片还没审", detail: `上次审查的范围：${row.reviewScope}`,
        ask: `请审查 ${id} 的成片。`, href: `#/${id}/film`,
      };
    }
  }
  return { kind: "done", rank: 8, text: "导出这一集", ask: `请导出 ${id} 的完整制作资料。`, href: `#/${id}` };
}

/** Where an episode stands, in a few words: what is there, not what to do about it. */
function standing(row) {
  if (row.legacy) return { text: "旧版格式", tone: "" };
  if (isEpisodeEmpty(row)) return { text: "未开始", tone: "" };
  const next = nextFor(row);
  if (next.kind === "fix") return { text: row.must?.length ? `${row.must.length} 条必须改` : row.reviewLabel || "需要修改", tone: "bad" };
  if (next.kind === "done") return { text: "可以导出", tone: "ok" };
  if (row.has.film) {
    const film = filmIs(row);
    if (filmBroken(row)) return { text: "成片打不开", tone: "warn" };
    if (film.match === "cut" || film.match === "source") return { text: "成片已过期", tone: "warn" };
    if (film.partial) return { text: "只有局部试剪", tone: "warn" };
    if (!film.subtitles) return { text: "只有无字幕试看", tone: "warn" };
    if (row.has.review && !reviewPassed(row)) return { text: row.reviewLabel || "待你确认", tone: "warn" };
    if (row.has.cut && film.match === "unknown") return { text: "已出成片", tone: "ok" };
    return { text: "可以导出", tone: "ok" };
  }
  if (row.has.cut) return { text: "已剪，待渲染", tone: "" };
  const last = DOCUMENT_STAGES.filter((stage) => row.has[stage.key]).at(-1);
  return { text: last ? `写到${last.label}` : "未开始", tone: "" };
}

/** Up to three next steps across the series: must-fix, then the first missing document, then editing. */
function seriesTodos(rows, limit = 3) {
  return rows
    .map((row, order) => ({ row, order, next: nextFor(row) }))
    .filter((item) => item.next.kind !== "done")
    .sort((a, b) => a.next.rank - b.next.rank || a.order - b.order)
    .slice(0, limit);
}

/** A gauge: is the measured value inside what the accepted profile allows? */
function rhythmChecks(metrics, profile, target) {
  const checks = [];
  if (target != null && metrics?.shots && metrics.seconds != null && !metrics.untimed) {
    checks.push({ key: "seconds", label: "分镜总时长", value: metrics.seconds, unit: " 秒", rule: "目标", goal: target, ok: null });
  }
  if (profile?.target_avg_shot_seconds != null && metrics?.avg != null) {
    checks.push({ key: "avg", label: "平均镜长", value: metrics.avg, unit: " 秒", rule: "目标", goal: profile.target_avg_shot_seconds, ok: null });
  }
  if (profile?.close_shot_share_min != null && metrics?.close != null) {
    checks.push({ key: "close", label: "近景类占比", value: metrics.close, share: true, rule: "不少于", goal: profile.close_shot_share_min, ok: metrics.close >= profile.close_shot_share_min });
  }
  if (profile?.vo_share_max != null && metrics?.vo != null) {
    checks.push({ key: "vo", label: "旁白占台词", value: metrics.vo, share: true, rule: "不超过", goal: profile.vo_share_max, ok: metrics.vo <= profile.vo_share_max });
  }
  return checks;
}

function rhythmProfileRows(profile) {
  if (!profile) return [];
  const rows = [];
  if (profile.form != null && profile.form !== "") rows.push(["制作形态", formatRhythmForm(profile.form)]);
  if (profile.first_hook_seconds != null) rows.push(["第一个钩子最迟", `${num(profile.first_hook_seconds)} 秒`]);
  if (profile.target_avg_shot_seconds != null) rows.push(["目标平均镜长", `${num(profile.target_avg_shot_seconds)} 秒`]);
  if (profile.close_shot_share_min != null) rows.push(["近景类镜头不少于", pct(profile.close_shot_share_min)]);
  if (profile.vo_share_max != null) rows.push(["旁白占台词不超过", pct(profile.vo_share_max)]);
  if (profile.beat_interval_seconds_max != null) rows.push(["情绪触点最长间隔", `${num(profile.beat_interval_seconds_max)} 秒`]);
  if (profile.opposed_reversals_per_episode_min != null) rows.push(["每集至少反转", `${profile.opposed_reversals_per_episode_min} 次`]);
  if (profile.end_on_peak != null) rows.push(["集尾停在峰值", profile.end_on_peak ? "是" : "否"]);
  if (profile.reprise_previous_last_beat != null) rows.push(["承接上集尾钩", profile.reprise_previous_last_beat ? "是" : "否"]);
  if (profile.first_major_payoff_by_episode != null) rows.push(["第一个大爽点不晚于", `第 ${profile.first_major_payoff_by_episode} 集`]);
  return rows;
}

/** The later cut a subtitle is spoken in: a J-cut line is written on the cut still
    on screen when it starts, inside the next cut's 「提前」 window. */
function leadCut(cuts, index, sub) {
  if (sub.s == null) return null;
  const start = cuts[index].at + sub.s;
  return cuts.slice(index + 1).find((cut) => cut.sound?.lead > 0 && start >= cut.at - cut.sound.lead - 0.1) || null;
}

/** Subtitles the cut list quotes verbatim: the only line-to-shot link trusted. */
function lineShots(cuts) {
  const map = new Map();
  for (const [index, cut] of (cuts || []).entries()) {
    for (const sub of cut.subs) {
      const { shot } = leadCut(cuts, index, sub) || cut;
      if (shot && !map.has(squash(sub.text))) map.set(squash(sub.text), shot);
    }
    if (!cut.shot) continue;
    for (const text of cut.texts) for (const item of text.items) if (!map.has(squash(item))) map.set(squash(item), cut.shot);
  }
  return map;
}
const squash = (text) => String(text || "").replace(/\s/g, "");
function lineShot(map, text) {
  const key = squash(text);
  if (map.has(key)) return map.get(key);
  for (const [line, shot] of map) if (line && key.includes(line)) return shot;
  return null;
}

/* ================================================================ Markdown */

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function button(text, className, action) {
  const node = element("button", className, text);
  node.onclick = action;
  return node;
}

function appendInlineText(node, text) {
  const tokens = text.split(/(`[^`]+`|\*\*[^*]+\*\*)/g).filter(Boolean);
  for (const token of tokens) {
    if (token.startsWith("`") && token.endsWith("`")) node.append(element("code", "", token.slice(1, -1)));
    else if (token.startsWith("**") && token.endsWith("**")) node.append(element("strong", "", token.slice(2, -2)));
    else node.append(document.createTextNode(token));
  }
}

// What a copy button copies is the block's source text -- quote markers
// removed, lines joined by newlines -- not the rendering.
function copyablePrompt(block) {
  const wrapper = element("div", "copy-block");
  const control = button("复制", "copy-button", () => copyPrompt(control, block));
  control.type = "button";
  control.dataset.copyText = "";
  wrapper.append(block, control);
  return { wrapper, control };
}

async function writeClipboard(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (_error) {
    const scratch = element("textarea", "clipboard-scratch");
    scratch.value = text;
    scratch.setAttribute("readonly", "");
    document.body.append(scratch);
    scratch.select();
    let copied = false;
    try { copied = document.execCommand("copy"); } catch (_ignored) { copied = false; }
    scratch.remove();
    return copied;
  }
}

async function copyPrompt(control, block) {
  const copied = await writeClipboard(control.dataset.copyText);
  control.focus({ preventScroll: true });
  if (copied) {
    control.textContent = "已复制";
    control.dataset.state = "copied";
    setTimeout(() => { control.textContent = "复制"; delete control.dataset.state; }, 1600);
    return;
  }
  const range = document.createRange();
  range.selectNodeContents(block);
  getSelection().removeAllRanges();
  getSelection().addRange(range);
  toast("无法直接写入剪贴板，已选中这段提示词，请按 ⌘/Ctrl + C 复制。");
}

function renderMarkdown(content) {
  const normalized = String(content || "").replace(/^\ufeff/, "").replace(/\r\n?/g, "\n");
  const fragment = document.createDocumentFragment();
  let list = null;
  let listKind = null;
  let fence = null;
  // Consecutive `>` lines are one blockquote: a copyable prompt is written that way on purpose.
  let quoteNode = null;
  let copyable = false;
  let quoteCopy = null;
  // Markdown comments hold creator notes; closed ones are dropped, an
  // unterminated one is rendered verbatim rather than eating the document.
  let comment = null;
  const closeList = () => { list = null; listKind = null; };
  const closeQuote = () => { quoteNode = null; quoteCopy = null; };
  const paragraph = (text) => {
    const node = element("p");
    appendInlineText(node, text);
    fragment.append(node);
  };
  const appendQuoteLine = (text) => {
    if (quoteNode) quoteNode.append(element("br"));
    else {
      quoteNode = element("blockquote");
      if (copyable) {
        const { wrapper, control } = copyablePrompt(quoteNode);
        quoteCopy = { control, lines: [] };
        fragment.append(wrapper);
      } else {
        fragment.append(quoteNode);
      }
    }
    appendInlineText(quoteNode, text);
    if (quoteCopy) {
      quoteCopy.lines.push(text);
      quoteCopy.control.dataset.copyText = quoteCopy.lines.join("\n");
    }
  };
  const codeBlock = (lines) => {
    const pre = element("pre", "code-block");
    pre.append(element("code", "", lines.join("\n")));
    if (!copyable) { fragment.append(pre); return; }
    const { wrapper, control } = copyablePrompt(pre);
    control.dataset.copyText = lines.join("\n");
    fragment.append(wrapper);
  };
  for (let line of normalized.split("\n")) {
    if (fence !== null) {
      if (fence.closeRe.test(line)) { codeBlock(fence.lines); fence = null; } else fence.lines.push(line);
      continue;
    }
    if (comment !== null) {
      const closeAt = line.indexOf("-->");
      if (closeAt === -1) { comment.push(line); continue; }
      comment = null;
      line = line.slice(closeAt + 3);
      if (!line.trim()) { closeQuote(); continue; }
    }
    const fenceOpen = FENCE_OPEN.exec(line);
    if (fenceOpen) {
      closeList();
      closeQuote();
      fence = { closeRe: fenceClose(fenceOpen[1]), lines: [] };
      continue;
    }
    if (copyable) {
      const copyQuote = /^>\s?(.*)$/.exec(line);
      if (copyQuote) {
        closeList();
        appendQuoteLine(copyQuote[1]);
        continue;
      }
    }
    let stripped = line;
    for (let previous = null; previous !== stripped;) {
      previous = stripped;
      stripped = stripped.replace(/<!--[\s\S]*?-->/g, "");
    }
    const openAt = stripped.indexOf("<!--");
    if (openAt !== -1) {
      closeList();
      closeQuote();
      const before = stripped.slice(0, openAt);
      if (before.trim()) paragraph(before);
      comment = [stripped.slice(openAt)];
      continue;
    }
    if (stripped !== line) {
      if (!stripped.trim()) { if (!quoteCopy) closeQuote(); continue; }
      line = stripped;
    }
    const heading = /^(#{1,6})\s+(.+)$/.exec(line);
    if (heading) {
      closeList();
      closeQuote();
      const node = element(`h${heading[1].length}`);
      appendInlineText(node, heading[2]);
      fragment.append(node);
      copyable = COPYABLE_PROMPT_HEADINGS.has(heading[2].trim());
      continue;
    }
    const bullet = /^[-*]\s+(.+)$/.exec(line);
    const ordered = /^\d+[.)]\s+(.+)$/.exec(line);
    if (bullet || ordered) {
      closeQuote();
      const kind = bullet ? "ul" : "ol";
      if (!list || listKind !== kind) { list = element(kind); listKind = kind; fragment.append(list); }
      const node = element("li");
      appendInlineText(node, (bullet || ordered)[1]);
      list.append(node);
      continue;
    }
    closeList();
    if (!line.trim()) { if (!quoteCopy) closeQuote(); continue; }
    const quote = /^>\s?(.*)$/.exec(line);
    if (quote) {
      appendQuoteLine(quote[1]);
      continue;
    }
    closeQuote();
    paragraph(line);
  }
  if (comment !== null) for (const line of comment) paragraph(line);
  if (fence !== null && fence.lines.length) codeBlock(fence.lines);
  return fragment;
}

// A half-written file must still preview: one truncated record from an
// interrupted agent run should not hide every valid record around it.
function readJsonLines(content) {
  return String(content || "").replace(/^\ufeff/, "").replace(/\r\n?/g, "\n").split("\n").map((line, index) => ({ line: index + 1, text: line.trim() })).filter((row) => row.text).map((row) => {
    try { return { line: row.line, record: JSON.parse(row.text) }; }
    catch (error) { return { line: row.line, error: error.message, text: row.text }; }
  });
}

function friendlyKey(key) {
  const labels = {
    id: "编号", name: "名称", title: "标题", description: "说明", summary: "概要",
    character: "人物", character_id: "人物编号", location: "场景", location_id: "场景编号",
    dialogue: "台词", action: "动作", prompt: "生成文案", role: "作用", type: "类型",
    episode_id: "剧集", scene_id: "场次", shot_id: "镜头", beat_id: "剧情节拍",
    objective: "目标", conflict: "冲突", turn: "转折", emotion: "情绪", relationship: "关系",
    costume: "服装", prop: "道具", props: "道具", lighting: "光线", camera: "摄影",
    composition: "构图", duration: "时长", start_boundary: "开始画面", end_boundary: "结束画面",
    boundary_role: "画面位置", continuity_state: "连续性", notes: "备注", value: "内容",
  };
  const normalized = String(key).toLowerCase().replace(/-/g, "_");
  if (labels[normalized]) return labels[normalized];
  if (/[一-鿿]/.test(String(key))) return String(key).replace(/[_-]/g, " ");
  return String(key).replace(/([a-z0-9])([A-Z])/g, "$1 $2").replace(/[_-]+/g, " ").trim() || "补充信息";
}

function appendStructuredValue(node, value) {
  if (Array.isArray(value)) {
    if (!value.length) { node.textContent = "—"; return; }
    const list = element("ul");
    for (const item of value) { const row = element("li"); appendStructuredValue(row, item); list.append(row); }
    node.append(list);
    return;
  }
  if (value && typeof value === "object") {
    const entries = Object.entries(value);
    if (!entries.length) { node.textContent = "—"; return; }
    const list = element("dl");
    for (const [key, child] of entries) {
      const detail = element("dd");
      appendStructuredValue(detail, child);
      list.append(element("dt", "", friendlyKey(key)), detail);
    }
    node.append(list);
    return;
  }
  node.textContent = value === null || value === "" ? "—" : String(value);
}

function structuredCard(value, index) {
  const card = element("article", "structured-card");
  const projected = creatorProjection(value);
  if (projected === undefined || projected === null || typeof projected !== "object") {
    card.append(element("p", "", projected === undefined ? "暂无可展示内容" : String(projected)));
    return card;
  }
  if (index !== null) card.append(element("span", "record-number", `第 ${index + 1} 项`));
  const list = element("dl");
  for (const [key, raw] of Object.entries(projected)) {
    const isComplex = Array.isArray(raw) || (raw && typeof raw === "object") || String(raw ?? "").length > 48;
    const item = element("div", isComplex ? "sc-item wide" : "sc-item");
    const detail = element("dd");
    appendStructuredValue(detail, raw);
    item.append(element("dt", "", friendlyKey(key)), detail);
    list.append(item);
  }
  if (!list.childNodes.length) {
    const item = element("div", "sc-item wide");
    item.append(element("dt", "", "内容"), element("dd", "", "暂无可展示内容"));
    list.append(item);
  }
  card.append(list);
  return card;
}

function renderDocument(path, content) {
  const host = element("div", "doc");
  try {
    if (/\.md$/i.test(path)) host.append(renderMarkdown(content));
    else if (/\.json$/i.test(path)) host.append(structuredCard(JSON.parse(content), null));
    else if (/\.jsonl$/i.test(path)) {
      readJsonLines(content)
        .filter((row) => !(row.record && typeof row.record === "object" && row.record.record_type === "sources"))
        .forEach((row, index) => host.append(row.error
          ? element("p", "preview-warning", `第 ${row.line} 项内容还不完整，暂时无法展示。`)
          : structuredCard(row.record, index)));
    } else host.append(element("pre", "", content));
  } catch (_error) {
    host.replaceChildren(element("p", "preview-warning", "这份内容还不完整，暂时无法展示。"));
  }
  return host;
}

/* ================================================================ icons */

const IC = {
  search: '<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/>',
  left: '<path d="m14.5 6-6 6 6 6"/>', right: '<path d="m9.5 6 6 6-6 6"/>', down: '<path d="m6 9.5 6 6 6-6"/>',
  close: '<path d="M6 6l12 12M18 6 6 18"/>', check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
  copy: '<rect x="8.5" y="8.5" width="11" height="11" rx="2"/><path d="M15.5 8.5V6a1.5 1.5 0 0 0-1.5-1.5H6A1.5 1.5 0 0 0 4.5 6v8A1.5 1.5 0 0 0 6 15.5h2.5"/>',
  edit: '<path d="M4.5 19.5h4l10-10a2.1 2.1 0 0 0-4-4l-10 10v4Z"/><path d="m13.5 6.5 4 4"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M4.2 4.2l1.4 1.4M18.4 18.4l1.4 1.4M2.5 12h2M19.5 12h2M4.2 19.8l1.4-1.4M18.4 5.6l1.4-1.4"/>',
  moon: '<path d="M19.5 14.5A8 8 0 0 1 9.5 4.5a8 8 0 1 0 10 10Z"/>',
  play: '<path d="M8 5.5v13l10.5-6.5L8 5.5Z"/>',
  pause: '<path d="M8 5.5h3v13H8zM13.5 5.5h3v13h-3z"/>',
  sound: '<path d="M4.5 9.5v5H8l4.5 4v-13L8 9.5H4.5Z"/><path d="M16 9a4.2 4.2 0 0 1 0 6M18.5 6.5a7.8 7.8 0 0 1 0 11"/>',
  sides: '<rect x="3.5" y="5" width="7.5" height="14" rx="1.5"/><rect x="13" y="5" width="7.5" height="14" rx="1.5"/>',
  voice: '<path d="M12 4.5a3 3 0 0 0-3 3v4a3 3 0 0 0 6 0v-4a3 3 0 0 0-3-3Z"/><path d="M6 11.5a6 6 0 0 0 12 0M12 17.5v2.5"/>',
  sfx: '<path d="M5 13v-2M9 16V8M13 19V5M17 16V8M21 13v-2"/>',
  text: '<rect x="3.5" y="5.5" width="17" height="13" rx="2"/><path d="M8 10h8M8 14h5"/>',
  lock: '<rect x="5.5" y="10.5" width="13" height="9" rx="2"/><path d="M8.5 10.5V8a3.5 3.5 0 0 1 7 0v2.5"/>',
  alert: '<path d="M12 4 2.8 19.5h18.4L12 4Z"/><path d="M12 10v4.5M12 17.2v.3"/>',
  film: '<rect x="4.5" y="3.5" width="15" height="17" rx="2"/><path d="M4.5 8h15M4.5 16h15M9 3.5v4.5M15 3.5v4.5M9 16v4.5M15 16v4.5"/>',
  place: '<path d="M12 20.5s-6-5.2-6-10a6 6 0 0 1 12 0c0 4.8-6 10-6 10Z"/><circle cx="12" cy="10.5" r="2.2"/>',
  prop: '<path d="M7 7.5h10l-1 12H8l-1-12Z"/><path d="M9.5 7.5V5.5h5v2"/>',
  person: '<circle cx="12" cy="8.5" r="3.5"/><path d="M5 19.5c1.2-3.4 3.9-5 7-5s5.8 1.6 7 5"/>',
  list: '<path d="M9 6.5h11M9 12h11M9 17.5h11M4.5 6.5h.01M4.5 12h.01M4.5 17.5h.01"/>',
  grid: '<rect x="4" y="4" width="7" height="7" rx="1.5"/><rect x="13" y="4" width="7" height="7" rx="1.5"/><rect x="4" y="13" width="7" height="7" rx="1.5"/><rect x="13" y="13" width="7" height="7" rx="1.5"/>',
  doc: '<path d="M7 3.5h7l4 4v13H7z"/><path d="M14 3.5v4h4M9.5 12h6M9.5 15.5h6"/>',
  media: '<rect x="3.5" y="5.5" width="17" height="13" rx="2"/><path d="m10 9.5 4.5 2.5-4.5 2.5z"/>',
};
const icon = (name, cls = "i") => `<svg class="${cls}" viewBox="0 0 24 24" aria-hidden="true">${IC[name] || ""}</svg>`;
const fillIcon = (name) => icon(name, "i fill");
const ZENSTORY_MARK_SVG = '<svg class="zs-logo-mark" viewBox="0 0 32 32" width="26" height="26" fill="none" aria-hidden="true"><g fill="currentColor"><path d="M4.5 8.4c4.6-.9 8.5.4 11.8 4.2-4.4-.3-8.2 1.2-11.7 4.4l-.1-8.6Z"/><path d="M16.3 12.6c3.7-1.8 7.6-2.5 11.2-2.5v13.8c-3.7-.7-7.8.2-11.7 3.2 1.6-5.8 1.7-10.6.5-14.5Z"/><path d="M16.3 12.6c-3.5 2.7-6.5 6.2-8.2 11.3 2.7-2.2 5.5-3.3 8.5-3.2 1.8.1 3.4.7 4.9 1.8-1.5-3.7-3.1-7-5.2-9.9Z"/></g><path class="zs-logo-star" d="M24.5 2.7c.7 2.7 1.8 3.8 4.5 4.5-2.7.7-3.8 1.8-4.5 4.5-.7-2.7-1.8-3.8-4.5-4.5 2.7-.7 3.8-1.8 4.5-4.5Z"/></svg>';
const STAGE_VIEW = {
  script: "script",
  settings: "settings",
  board: "board",
  imgp: "prompts/image",
  vidp: "prompts/video",
  cut: "film",
  film: "film",
  review: "review",
};

/* ================================================================ state */

const S = {
  apiBase: "",
  projects: [],
  project: null,
  series: null,
  tree: null,
  status: null,
  episodes: new Map(),
  revision: null,
  pollTimer: null,
  refreshInFlight: false,
  syncHintTimer: null,
  blockingOpen: false,
  insCut: null,
  compare: null,
  shapes: new Map(),
  unplayable: new Set(),
  theme: local.get("theme", "auto"),
  layout: local.get("layout", "cards"),
  reviewFilter: "all",
  copied: new Set(),
  edit: null,
  lastHash: "",
  homeHtml: "",
  topHtml: "",
  triedFilms: new Set(),
  tryingFilms: false,
  playNext: "",
  projectSequence: 0,
  renderSequence: 0,
  playedFilm: null,
  pendingLine: null,
  palette: { sel: 0, items: [], scope: "ep", timer: null, sequence: 0 },
};

async function api(path, options) {
  const requestPath = S.apiBase && path.startsWith("/api/") ? `${S.apiBase}${path}` : path;
  const response = await fetch(requestPath, options);
  let data;
  try { data = await response.json(); } catch (_error) { throw new Error("invalid dashboard response"); }
  if (!response.ok) {
    const error = new Error((data && data.error) || `HTTP ${response.status}`);
    error.status = response.status;
    error.data = data;
    throw error;
  }
  return data;
}

async function establishSession() {
  const raw = location.hash.startsWith("#") ? location.hash.slice(1) : "";
  const token = raw && !raw.startsWith("/") ? raw : "";
  const storageKey = "shortDramaApiBase";
  if (!token) {
    try { S.apiBase = sessionStorage.getItem(storageKey) || ""; } catch (_error) { S.apiBase = ""; }
    return;
  }
  const response = await fetch("/api/session", { method: "POST", headers: { "X-Short-Drama-Token": token } });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  if (typeof data.apiBase !== "string" || !data.apiBase.startsWith("/_short_drama/")) throw new Error("本机会话响应无效");
  S.apiBase = data.apiBase;
  try { sessionStorage.setItem(storageKey, S.apiBase); } catch (_error) { /* private window */ }
  history.replaceState(null, "", `${location.pathname}${location.search}#/`);
}

const query = (params) => new URLSearchParams(params).toString();
/** A media address names the version on disk: a browser keeps playing the old film under an address it has loaded. */
function mediaUrl(path) {
  const v = [...S.episodes.values()].map((E) => E.media?.stamps?.[path]).find(Boolean)
    || S.series?.episodes?.flatMap((row) => [row.picture, row.picture?.still]).find((picture) => picture?.path === path)?.stamp
    || S.series?.cast?.find((person) => person.image?.path === path)?.image?.stamp;
  return `${S.apiBase}/api/media/content?${query({ project: S.project, path, ...(v ? { v } : {}) })}`;
}

function flatten(nodes, out = []) {
  for (const node of nodes || []) {
    if (node.type === "directory") flatten(node.children, out);
    else out.push(node);
  }
  return out;
}

async function loadProject(id) {
  const sequence = ++S.projectSequence;
  const [series, tree] = await Promise.all([
    api(`/api/series?${query({ project: id })}`),
    api(`/api/tree?${query({ project: id })}`),
  ]);
  if (sequence !== S.projectSequence) return false;
  S.project = id;
  S.series = series;
  S.tree = tree;
  S.files = flatten(tree.tree);
  S.episodes = new Map();
  S.revision = null;
  S.status = null;
  S.copied = new Set(local.get(`copied.${id}`, []));
  local.set("project", id);
  if (hasTrackedArtifactState(series?.lifecycle?.artifact_state)) {
    const status = await api(`/api/status?${query({ project: id })}`).catch(() => null);
    if (sequence !== S.projectSequence || S.project !== id) return false;
    S.status = status;
  }
  return true;
}

async function loadEpisode(ep) {
  if (S.episodes.has(ep)) return S.episodes.get(ep);
  const projectId = S.project;
  const episodesMap = S.episodes;
  // A save or project switch may swap S.episodes / S.project while this request is in flight;
  // never populate a newer cache with stale data.
  const data = await api(`/api/episode?${query({ project: projectId, ep })}`);
  if (S.project === projectId && S.episodes === episodesMap) {
    episodesMap.set(ep, data);
  }
  return data;
}

async function refreshProject() {
  const projectId = S.project;
  const sequence = S.projectSequence;
  if (!projectId) return false;
  const [series, tree] = await Promise.all([
    api(`/api/series?${query({ project: projectId })}`),
    api(`/api/tree?${query({ project: projectId })}`),
  ]);
  if (S.project !== projectId || sequence !== S.projectSequence) return false;
  S.series = series;
  S.tree = tree;
  S.files = flatten(tree.tree);
  S.episodes = new Map();
  return true;
}

async function fetchRevision(filePath = null) {
  if (!S.project) return null;
  const params = { project: S.project };
  if (filePath) params.path = filePath;
  return api(`/api/revision?${query(params)}`);
}

async function seedRevision() {
  const projectId = S.project;
  if (!projectId) return;
  try {
    const route = parseRoute(location.hash);
    const rev = await fetchRevision(route.page === "edit" && S.edit?.path ? S.edit.path : null);
    if (S.project === projectId && rev) S.revision = rev;
  } catch (_error) { /* ignore transient revision errors */ }
}

function showSyncHint(label = "已同步") {
  const hint = $("#syncHint");
  if (!hint) return;
  hint.textContent = label;
  hint.classList.add("show");
  clearTimeout(S.syncHintTimer);
  S.syncHintTimer = setTimeout(() => {
    const node = $("#syncHint");
    if (node) node.classList.remove("show");
  }, 1500);
}

/* ================================================================ chrome */

const rowById = (id) => S.series?.episodes.find((row) => row.id === id) || null;
const target = () => S.series?.format?.target_seconds_per_episode || null;
const isDark = () => S.theme === "dark" || (S.theme === "auto" && typeof matchMedia === "function" && matchMedia("(prefers-color-scheme: dark)").matches);

function applyTheme() {
  if (S.theme === "auto") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.dataset.theme = S.theme;
}

function renderTop(route, silent = false) {
  const rows = S.series?.episodes || [];
  // A raw document or its editor still sits inside its episode.
  const crumbEp = route.ep || episodeName(route.q.get("path") || "");
  const row = crumbEp ? rowById(crumbEp) : null;
  const index = row ? rows.indexOf(row) : -1;
  const title = creatorTitle(S.series?.title);
  const project = S.projects.length > 1
    ? `<select id="projectSelect" aria-label="选择短剧项目">${S.projects.map((item) => `<option value="${esc(item.id)}" ${item.id === S.project ? "selected" : ""}>《${esc(creatorTitle(item.title))}》</option>`).join("")}</select>`
    : `<span class="t">《${esc(title)}》</span>`;
  const viewKey = route.page === "episode" ? route.view : "";
  const html = `
    <a class="zs-brand" href="#/" aria-label="回到全剧">${ZENSTORY_MARK_SVG}</a>
    <nav class="crumbs" aria-label="位置">
      ${S.projects.length > 1 ? `<span class="crumb proj">${project}</span>` : `<a class="crumb proj" href="#/">${project}</a>`}
      ${row ? `<span class="crumb-sep hide-s">/</span>
        <button class="crumb" id="epMenuBtn" type="button" aria-haspopup="true"><span class="t mono">${esc(row.id)}</span>${row.title || row.legacy || isEpisodeEmpty(row) ? `<span class="s">${esc(episodeDisplayTitle(row))}</span>` : ""}${icon("down")}</button>
        <button class="step-btn" type="button" data-go="#/${esc(rows[index - 1]?.id || "")}/${esc(viewKey)}" ${index > 0 ? "" : "disabled"} aria-label="上一集">${icon("left")}</button>
        <button class="step-btn" type="button" data-go="#/${esc(rows[index + 1]?.id || "")}/${esc(viewKey)}" ${index >= 0 && index < rows.length - 1 ? "" : "disabled"} aria-label="下一集">${icon("right")}</button>` : ""}
    </nav>
    <span class="spacer"></span>
    <div class="topbar-right">
      <span class="sync-hint" id="syncHint" role="status" aria-live="polite">已同步</span>
      <button class="search-trigger" type="button" data-act="search" aria-label="搜索">${icon("search")}<span>搜索…</span><kbd>⌘K</kbd></button>
      <button class="icon-btn theme-btn" type="button" data-act="theme" aria-label="${isDark() ? "切换到浅色" : "切换到深色"}">${icon(isDark() ? "sun" : "moon")}</button>
    </div>`;
  // A refresh in the background must not take away the button being pressed or the list being read.
  if (!silent || html !== S.topHtml) $("#topbar").innerHTML = html;
  S.topHtml = html;
  const bar = $("#stagebar");
  bar.hidden = !(route.page === "episode" && row) || Boolean(row?.legacy);
  document.body.classList.toggle("has-stagebar", !bar.hidden);
  if (bar.hidden) { bar.innerHTML = ""; return; }
  const E = S.episodes.get(row.id);
  const meta = stageMeta(row, E);
  const dot = (key) => {
    if (!key) return "";
    const state = pageState(row, key);
    return `<i class="dot ${state}" aria-hidden="true"></i>`;
  };
  const isOffMeta = (val) => ["未写", "未剪"].includes(val);
  bar.innerHTML = VIEWS.map((view) => `<a class="tab" data-stage="${view.key || "home"}" href="#/${esc(row.id)}${view.key ? `/${view.key}` : ""}" ${route.view === view.key ? 'aria-current="page"' : ""}>${dot(view.key)}<span class="lbl">${view.label}</span>${meta[view.key] ? `<span class="meta${isOffMeta(meta[view.key]) ? " off" : ""}">${esc(meta[view.key])}</span>` : ""}</a>`).join("");
  const current = $(".tab[aria-current]", bar);
  if (current) bar.scrollLeft = Math.max(0, current.offsetLeft - bar.clientWidth / 2 + current.clientWidth / 2);
}

const unreadIn = (row, doc) => (row.unread || []).filter((name) => name === doc).length;
const titlesOnly = (row, doc) => (row.titlesOnly || []).includes(doc);

/** How far a stage is: "on" done, "warn" must be put right, "fault" written but not all of it could be read, "" not finished. */
function stageState(row, key) {
  // A review that passed without the film is not wrong, only not finished.
  if (key === "review") return !row.has.review ? "" : !reviewPassed(row) ? "warn" : reviewMissedFilm(row) ? "" : "on";
  if (key === "film") return !row.has.film ? "" : filmGaps(row).length ? "warn" : "on";
  if (key === "prompts") return stageState(row, "imgp") === "fault" ? "fault" : stageState(row, "vidp");
  const { doc } = STAGES.find((stage) => stage.key === key);
  if (!row.has[key] || titlesOnly(row, doc)) return "";
  return unreadIn(row, doc) ? "fault" : "on";
}

/** The same for a page of the episode; 成片 is also where the cut list is read. */
function pageState(row, key) {
  const state = stageState(row, key);
  return key === "film" && state !== "warn" && stageState(row, "cut") === "fault" ? "fault" : state;
}

function stageMeta(row, E) {
  const findings = row.review.must + row.review.should + row.review.could;
  const prompts = E ? Object.values(promptSets(row, E)).flat() : null;
  const length = episodeLength(row);
  return {
    "": "",
    script: row.has.script ? (E?.script ? `${E.script.scenes.length} 场` : "已写") : "未写",
    settings: row.has.settings ? (E?.settings ? `${E.settings.items.length} 项` : "已写") : "未写",
    board: row.has.board ? (row.shots ? `${row.shots} 镜` : "已写") : "未写",
    prompts: prompts?.length ? `${prompts.length} 条${prompts.some((item) => item.text) ? "" : "没正文"}` : row.has.imgp || row.has.vidp ? "已写" : "未写",
    film: row.has.film ? (filmBroken(row) ? "打不开" : filmIs(row).partial ? "局部试剪" : length?.from === "成片" ? fmt(length.sec) : "已渲染") : row.has.cut ? "未渲染" : "未剪",
    review: row.has.review ? (findings ? `${findings} 条` : "已审") : "未审",
  };
}

function episodeMenu(anchor) {
  closeMenus();
  const route = parseRoute(location.hash);
  const menu = document.createElement("div");
  menu.className = "menu";
  menu.id = "epMenu";
  menu.innerHTML = (S.series?.episodes || []).map((row) => `<a href="#/${esc(row.id)}/${esc(route.view)}" ${row.id === route.ep ? 'aria-current="true"' : ""}><span class="menu-id">${esc(row.id)}</span><span class="menu-t">${esc(episodeDisplayTitle(row))}</span>${pips(row)}</a>`).join("");
  const box = anchor.getBoundingClientRect();
  menu.dataset.css = `left:${Math.max(8, Math.min(box.left, innerWidth - 300))}px;top:${box.bottom + 6}px`;
  document.body.append(menu);
  applyCss(menu.parentNode);
}
const closeMenus = () => $$(".menu").forEach((menu) => menu.remove());

function pips(row) {
  return `<span class="pips" aria-hidden="true">${STAGES.map((stage) => `<i class="${stageState(row, stage.key)}"></i>`).join("")}</span>`;
}

/* ================================================================ shared bits */

function copyButton(text, key, label = "复制") {
  const done = key && S.copied.has(key);
  return `<button class="btn sm ${done ? "done" : ""}" type="button" data-copy="${esc(text)}" ${key ? `data-key="${esc(key)}"` : ""}>${icon(done ? "check" : "copy")}${done ? "已复制" : label}</button>`;
}
function askButton(ask, primary = true, label = "复制给助手") {
  if (!ask) return "";
  return `<button class="btn sm ${primary ? "primary" : ""}" type="button" data-copy="${esc(ask)}" data-copy-label="已复制，去对话里发送">${icon("copy")}${label}</button>`;
}
/** Distance from a target value, stated without judging it: the profile gives the target, not a tolerance. */
function gapText(value, goal) {
  const d = Math.round((value - goal) * 10) / 10;
  return d === 0 ? "与目标相同" : `${d > 0 ? "多" : "少"} ${num(Math.abs(d))} 秒`;
}
const gap = (value, goal) => `<span class="status">${esc(gapText(value, goal))}</span>`;
function statusMark(ok, words = ["符合", "偏离"]) {
  return `<span class="status ${ok ? "ok" : "warn"}">${icon(ok ? "check" : "alert")}${ok ? words[0] : words[1]}</span>`;
}
const DOC_LABELS = { ...Object.fromEntries(STAGES.filter((stage) => stage.doc).map((stage) => [stage.doc, stage.name])), review: "审查" };
/** One thing that could not be read, with the two ways to put it right. */
function noticeLine(E, notice) {
  return `<div class="notice" role="note">${icon("alert")}<span>${esc([notice.text, notice.shown].filter(Boolean).join("，"))}</span><span class="actions">${askButton(notice.ask, false)}${editButton(E.docs?.[notice.open], notice.at, "去改这一处", "btn sm ghost")}</span></div>`;
}
/** A page shows openly what is wrong with its own documents. The ones it borrows from take one folded line; the rest go unsaid. */
function pageNotices(E, own, borrowed) {
  const others = (E.notices || []).filter((notice) => !own.includes(notice.doc) && (!borrowed || borrowed.includes(notice.doc)));
  const names = [...new Set(others.map((notice) => DOC_LABELS[notice.doc] || notice.doc))].join("、");
  return `${(E.notices || []).filter((notice) => own.includes(notice.doc)).map((notice) => noticeLine(E, notice)).join("")}${others.length ? `<details class="notice-more" id="otherNotices"><summary>${icon("alert")}<span>${esc(names)}有 ${others.length} 处没读懂</span>${icon("right")}</summary>${others.map((notice) => noticeLine(E, notice)).join("")}</details>` : ""}`;
}
const filmNotices = (E) => pageNotices(E, ["剪辑单.md"]);
function editButton(path, at = "", label = "编辑原文", cls = "btn") {
  if (!path) return "";
  const back = (typeof location !== "undefined" && location.hash) || "#/";
  return `<a class="${cls}" href="#/edit?${esc(query({ path, ...(at ? { at } : {}), back }))}">${icon("edit")}${label}</a>`;
}
/** What a page will hold once its document is there, and why that helps. */
const MISSING = {
  script: { name: "剧本", holds: "这里读整集剧本：每场戏、每句台词。剪好以后，台词会标出它用在哪一镜。" },
  settings: { name: "视觉设定", holds: "这里放人物、造型、地点和道具的样子。写好以后，每一镜才对得上同一张脸、同一件衣服。" },
  board: { name: "分镜", holds: "这里把剧本拆成一个个镜头：拍什么、多近、多长。节奏快慢和缺哪些画面，在这里一眼看清。" },
  prompts: { name: "提示词", holds: "这里放可以直接复制去生成图片和视频的提示词，一镜一条，复制过的会做上记号。", docs: "图片提示词.md 和视频提示词.md" },
  film: { name: "剪辑与成片", holds: "这里看成片，也看它是怎么剪的：时间线、每一段用的素材、字幕和声音。", docs: "剪辑单.md" },
  review: { name: "审查意见", holds: "这里列出要改的地方，每条指到具体的镜头或场次，说清问题和改法。" },
};
const OPTIONAL_NOTE = "成片已经有了，不补也不影响这一集；要补拍或接着做下一集时再写。";
function missingView(row, what, more = "") {
  const { name, holds, docs = `${name}.md` } = MISSING[what];
  const ask = what === "review" ? `请审查 ${row.id}。` : `请为 ${row.id} 写${docs}。`;
  const optional = Boolean(row.has.film) && what !== "review" && what !== "film";
  return `<div class="wrap" data-view="${what}"><section class="to-come"><h2>${name}</h2><p>${holds}${optional ? `<br>${OPTIONAL_NOTE}` : ""}</p><div class="acts">${askButton(ask, !optional)}${more}<span class="muted small">${esc(ask)}</span></div></section></div>`;
}
/** A document whose structure cannot be read, on the same sheet a screenplay is read on. */
function rawFallback(E, doc, heading) {
  return `<div class="wrap"><div class="reading">${pageNotices(E, [doc], [])}<article class="page${doc === "剧本.md" ? " prose" : ""}" aria-label="${esc(heading)}"><div class="page-bar"><span class="actions">${editButton(E.docs[doc], "", "编辑原文", "btn sm ghost")}</span></div><div data-raw="${esc(E.docs[doc])}"><div class="loading">正在读取原文…</div></div></article></div></div>`;
}

function placeholderSVG(shot, wide = false) {
  // A framing diagram: how much of a person this shot size shows.
  const sizes = { "远景": [0.22, 0.62], "全景": [0.42, 0.52], "中景": [0.9, 0.62], "中近景": [1.35, 0.72], "近景": [1.9, 0.82], "特写": [3.2, 1.02], "大特写": [5.4, 1.35] };
  const size = sizes[shot.scale];
  let figure;
  if (!size) {
    figure = shot.scale === "细节"
      ? '<rect class="ph-fig" x="27" y="62" width="36" height="36" rx="6" stroke-width="1.5"/><circle class="ph-dot" cx="45" cy="80" r="6"/>'
      : "";
  } else {
    const [zoom, y] = size;
    figure = `<g class="ph-fig" transform="translate(45 ${(160 * y * 0.5 + 18).toFixed(1)}) scale(${zoom})" stroke-width="${(1.4 / zoom).toFixed(3)}"><circle cx="0" cy="-26" r="11"/><path d="M-24 22c0-17 10-30 24-30s24 13 24 30v60h-48z"/></g>`;
  }
  return `<svg class="ph" viewBox="${wide ? "-97 0 284 160" : "0 0 90 160"}" preserveAspectRatio="xMidYMid slice" aria-hidden="true"><rect class="ph-bg" x="-100" width="290" height="160"/>${figure}<text x="45" text-anchor="middle" ${size || figure ? 'class="lab" y="150" font-size="9"' : `y="86" font-size="${wide ? 26 : 14}"`}>${esc(shot.scale || "还没有画面")}</text></svg>`;
}

/* ================================================================ picture shape */

/** Width over height of [1920, 1080] or "16:9"; 0 when it says nothing. */
function ratioOf(shape) {
  const [width, height] = (Array.isArray(shape) ? shape : String(shape || "").split(/[:：/]/)).map(Number);
  return width > 0 && height > 0 ? width / height : 0;
}
const isWide = (ratio) => ratio > 0.8;
const declaredRatio = (E) => ratioOf(E?.cutlist?.frame) || ratioOf(S.series?.format?.aspect_ratio) || 9 / 16;
/** The file's own shape, known before the player loads it; what the project declares when the file does not say. */
const videoRatio = (E, path) => (path && (S.shapes.get(mediaUrl(path)) || ratioOf(E.media?.shapes?.[path]))) || declaredRatio(E);

/** A player whose file could not be read beforehand takes its shape once the browser knows it. */
function bindShapes(root) {
  for (const host of $$("[data-shape]", root)) {
    const video = $("video", host);
    video?.addEventListener("loadedmetadata", () => {
      const ratio = ratioOf([video.videoWidth, video.videoHeight]);
      if (!ratio) return;
      S.shapes.set(mediaUrl(host.dataset.shape), ratio);
      if (Math.abs(ratio / Number(host.style.getPropertyValue("--ratio")) - 1) < 0.02) return;
      host.style.setProperty("--ratio", ratio);
      host.classList.toggle("wide", isWide(ratio));
      fitLabels();
    });
  }
}

/* ================================================================ episode context */

/** A still's 「运镜」 as the cut list writes it: 固定, or 推近 6%. */
const moveLabel = (cut) => (!cut.move || cut.move.kind === "固定" ? "固定" : cut.move.rate != null ? `${cut.move.kind} ${cut.move.rate}%/秒` : `${cut.move.kind} ${cut.move.amount}%`);

/** A shot without a 时长 is read as 0 seconds, which is not a length. */
const isTimed = (shot) => shot.secDeclared !== false && shot.sec != null;

function context(E) {
  const shots = E.board?.shots || [];
  const cuts = E.cutlist?.cuts || [];
  const clipByShot = {};
  for (const cut of cuts) {
    if (!E.media.clips[cut.id]) continue;
    const targets = Array.isArray(cut.group_shots) && cut.group_shots.length ? cut.group_shots : cut.shot ? [cut.shot] : [];
    for (const shotId of targets) if (!clipByShot[shotId]) clipByShot[shotId] = { path: E.media.clips[cut.id], cut };
  }
  const leads = new Map(cuts.flatMap((cut, i) => cut.subs.map((sub) => [sub, leadCut(cuts, i, sub)])).filter(([, speaker]) => speaker));
  const promptByShot = Object.fromEntries((E.videoPrompts || []).map((prompt) => [prompt.shot, prompt]));
  return {
    E,
    shots,
    shot: Object.fromEntries(shots.map((shot) => [shot.id, shot])),
    // The length the storyboard states; null while no shot states one.
    total: shots.some(isTimed) ? shots.filter(isTimed).reduce((sum, shot) => sum + shot.sec, 0) : null,
    untimed: shots.filter((shot) => !isTimed(shot)).length,
    sized: shots.some((shot) => shot.scale),
    acted: shots.some((shot) => shot.start || shot.action || shot.end),
    // Whether the storyboard says who and what is in its shots; until it does, "0 shots" is not known.
    peopled: shots.some((shot) => shot.basis?.length),
    wide: isWide(declaredRatio(E)),
    cuts,
    cutTotal: E.cutlist?.seconds || 0,
    scenes: E.script?.scenes || [],
    findings: E.review?.findings || [],
    profile: S.series?.rhythm || null,
    target: target(),
    clipByShot,
    promptByShot,
    lines: lineShots(cuts),
    leads,
    // Lines heard before their own picture arrives.
    early: new Set([...leads.keys()].map((sub) => squash(sub.text))),
    frame: (shot) => E.media?.frames?.[shot.id] || null,
    keyframe: (shot) => E.media?.keyframes?.[shot.id] || E.media?.frames?.[shot.id] || null,
  };
}
/** Every cut a shot is used in, in film order. */
const cutsFor = (C, id) => C.cuts.filter((cut) => cut.shot === id || (cut.group_shots || []).includes(id));
/** How long a shot is, as words: its own 时长, else what was cut for it alone; "" when nobody says. */
function shotSeconds(C, shot) {
  if (isTimed(shot)) return `${num(shot.sec)}s`;
  const cuts = cutsFor(C, shot.id);
  if (!cuts.length || cuts.some((cut) => (cut.group_shots || []).length > 1)) return "";
  return `剪出 ${num(cuts.reduce((sum, cut) => sum + cut.sec, 0).toFixed(1))}s`;
}
/** What no shot of the storyboard says, so that a page can leave it out and name it once. */
function boardGaps(C) {
  const gaps = [C.total == null ? "时长" : "", C.sized ? "" : "景别", C.acted ? "" : "动作"].filter(Boolean);
  return gaps.length ? `没写${gaps.length > 1 ? `${gaps.slice(0, -1).join("、")}和${gaps.at(-1)}` : gaps[0]}` : "";
}
/** The lines of one cut: its own, plus the ones that start early over the cut before. */
function cutLines(C, cut) {
  const lines = [];
  C.cuts.forEach((item) => item.subs.forEach((sub) => {
    const speaker = C.leads.get(sub);
    if (speaker === cut) lines.push({ sub, note: "声音先进" });
    else if (item === cut) lines.push({ sub, note: speaker?.shot ? `镜 ${sceneShort(speaker.shot)} 的声音先进` : "" });
  }));
  return lines;
}
/** A 「环境声」 line: what starts looping here, or how the one before it stops. */
function bedNote(bed) {
  if (!bed) return "";
  if (!bed.path) {
    const at = bed.s < 0 ? `提前 ${num(-bed.s)} 秒` : bed.s > 0 ? `第 ${num(bed.s)} 秒` : "";
    return `环境声 ${at}停${bed.fade_out === 0 ? " · 直接断" : bed.fade_out != null ? ` · 淡出 ${num(bed.fade_out)} 秒` : ""}`;
  }
  return [
    `环境声 ${bed.path.split("/").at(-1)}`,
    bed.s < 0 ? `提前 ${num(-bed.s)} 秒` : bed.s > 0 ? `第 ${num(bed.s)} 秒起` : "",
    bed.gain ? `${bed.gain > 0 ? "+" : ""}${num(bed.gain)} dB` : "",
    // 0.3 秒 is what every bed gets when nothing is written.
    bed.fade_in != null && bed.fade_in !== 0.3 ? `淡入 ${num(bed.fade_in)} 秒` : "",
    bed.fade_out != null ? `淡出 ${num(bed.fade_out)} 秒` : "",
  ].filter(Boolean).join(" · ");
}
/** What the cut list does to a cut beyond a straight splice, as the creator wrote it. */
function cutNotes(cut) {
  const sound = cut.sound || {};
  const heard = [
    sound.muted ? "静音" : "",
    sound.gain ? `${sound.gain > 0 ? "+" : ""}${num(sound.gain)} dB` : "",
    sound.lead ? `提前 ${num(sound.lead)} 秒` : "",
    sound.tail ? `延后 ${num(sound.tail)} 秒` : "",
  ].filter(Boolean).join(" / ");
  const picture = cut.picture === "不校" ? "不校"
    : Object.entries({ brightness: "亮度", saturation: "饱和", warmth: "色温" })
      .filter(([key]) => cut.picture?.[key] != null).map(([key, label]) => `${label} ${num(cut.picture[key])}`).join(" / ");
  const soundNote = String(cut.soundNote || "").trim();
  return {
    sound: heard ? `原声 ${heard}` : "",
    soundNote,
    bed: bedNote(cut.bed),
    picture: picture ? `画面 ${picture}` : "",
    replay: cut.replay ? `重放 ${cut.replay}` : "",
  };
}
const findingsFor = (C, id) => C.findings.filter((finding) => finding.targets.includes(id));
const placeOf = (C, sceneId) => C.scenes.find((scene) => scene.id === sceneId)?.place || "";

function startFrameState(C, shot) {
  const frame = C.frame(shot);
  const slot = (shot.refs || []).find((item) => item.kind === "REF" && item.use === "起始帧") || null;
  if (frame) return { state: "bound_ok", frame, slot, missingPath: "" };
  if (slot) return { state: "bound_missing", frame: null, slot, missingPath: slot.path || "" };
  return { state: "unbound", frame: null, slot: null, missingPath: "" };
}

/** A frame of the footage the cut list gives a shot that has no start frame. The file is read once it comes near the screen. */
function footageFrame(clip, title) {
  return clip.cut.still
    ? `<img src="${esc(mediaUrl(clip.path))}" alt="${esc(title)} 素材" loading="lazy">`
    : `<video data-lazy="${esc(mediaUrl(clip.path))}#t=${num(clip.cut.in)}" preload="metadata" muted playsinline tabindex="-1" aria-hidden="true"></video>`;
}
function bindFootage(root) {
  const load = (video) => { video.src = video.dataset.lazy; };
  const videos = $$("video[data-lazy]", root);
  if (typeof IntersectionObserver !== "function") { videos.forEach(load); return; }
  const near = new IntersectionObserver((entries) => {
    for (const entry of entries) if (entry.isIntersecting) { load(entry.target); near.unobserve(entry.target); }
  }, { rootMargin: "200px" });
  videos.forEach((video) => near.observe(video));
}

/** A shot's picture: its keyframe / start frame, else a frame of its footage, else a diagram of the shot size. */
function shotPicture(C, shot) {
  const kf = C.keyframe(shot);
  const clip = C.clipByShot[shot.id];
  if (kf) return `<img src="${esc(mediaUrl(kf))}" alt="${esc(shot.title)} 首帧图" loading="lazy">`;
  return clip ? footageFrame(clip, shot.title) : placeholderSVG(shot, C.wide);
}
function thumb(C, shot, withSeconds = true) {
  const sf = startFrameState(C, shot);
  const kf = C.keyframe(shot);
  const clip = C.clipByShot[shot.id];
  const missing = sf.state === "bound_missing";
  const seconds = withSeconds ? shotSeconds(C, shot) : "";
  const mark = !clip ? "" : kf ? `<span class="clip" title="已有素材">${fillIcon("play")}</span>` : `<span class="from">${(clip.cut.group_shots || []).length > 1 ? "整组素材" : "素材"}</span>`;
  return `<div class="thumb${C.wide ? " wide" : ""}${missing ? " thumb-missing" : ""}">${shotPicture(C, shot)}${missing ? `<span class="missing-badge" title="${esc(`起始帧文件缺失：${sf.missingPath}`)}">${icon("alert")}缺图</span>` : ""}${mark}${seconds ? `<span class="sec"${isTimed(shot) ? "" : ' title="分镜没写时长，这是剪进片子的长度"'}>${esc(seconds)}</span>` : ""}</div>`;
}

/* ================================================================ overview */

function aspectLabel(ratio) {
  const r = String(ratio || "").trim();
  if (!r) return "";
  const match = /^(\d+(?:\.\d+)?)\s*[:：/]\s*(\d+(?:\.\d+)?)$/.exec(r);
  if (!match) return `画幅 ${r}`;
  const w = Number(match[1]);
  const h = Number(match[2]);
  if (!(w > 0 && h > 0)) return `画幅 ${r}`;
  if (w < h) return `竖屏 ${r}`;
  if (w > h) return `横屏 ${r}`;
  return `方画幅 ${r}`;
}

/** The most episodes whose pictures are shown: past it the list is for scanning, and that many films would load at once. */
const PICTURED_EPISODES = 12;

/** What shows an episode: its film, or a start frame when there is no film that plays. */
const pictureOf = (row) => (filmBroken(row) ? row.picture.still : row.picture);

/** An episode's picture. A film plays with one click; a start frame only shows. */
function poster(row, ratio) {
  const picture = pictureOf(row);
  const film = picture && mediaKind(picture.path) === "video";
  const shape = `data-css="--ratio:${ratio}"`;
  if (!picture) return `<span class="still none" ${shape}>${icon("film")}</span>`;
  const url = esc(mediaUrl(picture.path));
  if (!film) return `<span class="still" ${shape}><img src="${url}" alt="${esc(row.id)} 起始帧" loading="lazy"></span>`;
  return `<a class="still" data-play href="#/${esc(row.id)}/film" aria-label="播放 ${esc(row.id)} 成片" ${shape}><video data-src="${url}#t=0.5" preload="metadata" muted playsinline tabindex="-1" aria-hidden="true"></video><span class="play-mark">${fillIcon("play")}</span></a>`;
}

/** A film that will not open is no finished film: the page `shown` is on is told again without it. */
async function filmFailed(video, shown = () => video.isConnected) {
  const url = video.getAttribute("src").split("#")[0];
  if (S.unplayable.has(url)) return;
  // No answer from the server says nothing about the file.
  const there = await fetch(url, { headers: { Range: "bytes=0-0" } }).then((response) => response.ok, () => false);
  if (!there) return;
  S.unplayable.add(url);
  if (shown()) await render({ silent: true });
}

/** The table has no pictures, so its films are opened out of sight, one at a time: one that will not open is not called finished. */
async function tryFilms() {
  if (S.tryingFilms) return;
  S.tryingFilms = true;
  const shown = () => Boolean($("#view .matrix"));
  const film = (row) => (row.has.film && mediaKind(row.picture?.path) === "video" ? mediaUrl(row.picture.path) : "");
  try {
    for (let url; shown() && (url = S.series.episodes.map(film).find((item) => item && !S.triedFilms.has(item)));) {
      S.triedFilms.add(url);
      const video = document.createElement("video");
      const opened = await new Promise((resolve) => {
        video.addEventListener("loadedmetadata", () => resolve(true), { once: true });
        video.addEventListener("error", () => resolve(false), { once: true });
        video.muted = true;
        video.preload = "metadata";
        video.src = url;
      });
      if (!opened) await filmFailed(video, shown);
      video.removeAttribute("src");
      video.load();
    }
  } finally { S.tryingFilms = false; }
}

/** A film's first picture is read only when it comes near the screen. */
function bindPosters(root) {
  const load = (video) => {
    video.addEventListener("error", () => { filmFailed(video); }, { once: true });
    video.src = video.dataset.src;
  };
  $$("#epFilm, #film", root).forEach((video) => video.addEventListener("error", () => { filmFailed(video); }, { once: true }));
  if ($(".matrix", root)) tryFilms();
  const videos = $$("video[data-src]", root);
  if (typeof IntersectionObserver !== "function") { videos.forEach(load); return; }
  const seen = new IntersectionObserver((entries) => {
    for (const entry of entries) if (entry.isIntersecting) { load(entry.target); seen.unobserve(entry.target); }
  }, { rootMargin: "200px" });
  videos.forEach((video) => seen.observe(video));
}

/** One stage of an episode in words. */
function stageWords(row, stage) {
  if (!row.has[stage.key]) return { cut: "还没剪", film: "还没渲染", review: "还没审" }[stage.key] || "没写";
  if (stage.key === "film") return filmGaps(row).join("；") || "已渲染";
  if (stage.key !== "review") {
    const faults = unreadIn(row, stage.doc);
    return titlesOnly(row, stage.doc) ? "只有标题，没有正文" : faults ? `已写，${faults} 处没读懂` : "已写";
  }
  return row.review.must ? `${row.review.must} 条必须改` : !reviewPassed(row) ? row.reviewLabel || "待你确认" : reviewMissedFilm(row) ? "已通过，没看成片" : "已通过";
}

function stageMark(row, stage) {
  const state = stageState(row, stage.key);
  return { state, mark: ["warn", "fault"].includes(state) ? icon("alert") : state ? icon("check") : "" };
}

/** How long an episode is and who says so: its film if that is all of it and opens, else the cut list, else the storyboard. */
function episodeLength(row) {
  const whole = row.has.film && !filmIs(row).partial && !filmBroken(row);
  // The current film is as long as its cut list when the file itself does not say.
  const film = whole ? row.picture?.seconds || (filmSettled(row) && row.cutSeconds) : 0;
  if (film) return { from: "成片", sec: film };
  if (row.cutSeconds) return { from: "剪辑单", sec: row.cutSeconds };
  return row.seconds ? { from: "分镜", sec: row.seconds } : null;
}
const runtime = (row) => { const length = episodeLength(row); return length ? fmt(length.sec) : ""; };

/** Every episode there is has been finished: the next one planned, or the whole series out. */
function seriesDone(rows) {
  const planned = S.series.format.episode_count || 1;
  if (rows.length < planned) {
    const episodeId = (number) => `EP${String(number).padStart(3, "0")}`;
    let number = 1;
    while (rows.some((row) => row.id === episodeId(number))) number++;
    const id = episodeId(number);
    return { text: number === 1 ? "写第一集" : `写第 ${number} 集`, ask: `请为这部剧建立 ${id}，先写剧本.md。` };
  }
  return rows.length === 1
    ? nextFor(rows[0])
    : { text: "每一集都做完了，导出全剧", ask: "请导出全剧的完整制作资料。" };
}

/** The next step across the project, the one thing the page leads with, and at most two after it. */
function nextStepsCard(rows) {
  const todos = seriesTodos(rows);
  const alone = rows.length === 1;
  const lead = todos.length ? todos[0].next : seriesDone(rows);
  const id = (row) => (alone ? "" : `<span class="mono">${esc(row.id)}</span> `);
  const row = todos[0]?.row;
  // The only episode has its own way in just below.
  const open = row && !(alone && lead.ask && lead.href === `#/${row.id}`) ? `<a class="btn ${lead.ask ? "ghost" : "primary"}" href="${esc(lead.href)}">打开</a>` : "";
  return `<section class="card next${lead.kind === "fix" ? " has-must" : ""}" id="nextSteps" aria-label="下一步">
    <div class="todo lead" ${row ? `data-ep="${esc(row.id)}"` : ""}><div><div class="eyebrow">下一步</div><h2>${row ? id(row) : ""}${esc(lead.text)}</h2><div class="d">${esc(lead.detail || (lead.ask ? `发给助手的话：${lead.ask}` : ""))}</div></div>
      <div class="acts">${open}${askButton(lead.ask)}</div></div>
    ${todos.slice(1).map((item) => `<div class="todo" data-ep="${esc(item.row.id)}"><a class="t" href="${esc(item.next.href)}">${id(item.row)}${esc(item.next.text)}</a>
      <div class="acts">${askButton(item.next.ask, false)}</div></div>`).join("")}
  </section>`;
}

/** The only episode of a project, as one block: its film, and its stages in words. */
function soloEpisode(row) {
  const ratio = ratioOf(row.picture?.shape) || declaredRatio();
  const length = episodeLength(row);
  const facts = [length ? `${length.from} ${fmt(length.sec)}` : "", row.shots ? `${row.shots} 镜` : ""].filter(Boolean).join(" · ");
  const pictured = Boolean(pictureOf(row));
  return `<section class="solo${pictured ? isWide(ratio) ? " wide" : " tall" : ""}" data-episode="${esc(row.id)}" data-css="--ratio:${ratio}">
    ${pictured ? poster(row, ratio) : ""}
    <div class="solo-t"><div><h2><a href="#/${esc(row.id)}">${esc(row.title || row.id)}</a></h2><div class="d">${esc([row.title ? row.id : "", facts].filter(Boolean).join(" · "))}</div></div><a class="btn" href="#/${esc(row.id)}">打开这一集</a></div>
    <ul class="stages">${STAGES.map((stage) => { const { state, mark } = stageMark(row, stage);
      return `<li><a class="stage ${state || "off"}" data-stage="${stage.key}" href="#/${esc(row.id)}/${STAGE_VIEW[stage.key]}"><span class="mk">${mark}</span><span class="nm">${stage.name}</span><span class="wd">${esc(stageWords(row, stage))}</span>${icon("right")}</a></li>`; }).join("")}</ul>
  </section>`;
}

/** A few episodes, each with its picture. */
function episodeCards(rows) {
  const ratio = ratioOf(S.series.format.aspect_ratio) || ratioOf(rows.find((row) => row.picture?.shape)?.picture.shape) || declaredRatio();
  return `<ul class="ep-cards ${isWide(ratio) ? "wide" : "tall"}">${rows.map((row) => {
    const now = standing(row);
    return `<li class="card ep-card${isEpisodeEmpty(row) ? " dim" : ""}" data-go="#/${esc(row.id)}" data-episode="${esc(row.id)}">${poster(row, ratio)}<div class="ep-t"><div class="d"><span class="mono">${esc(row.id)}</span><span>${runtime(row)}</span></div><a class="ttl" href="#/${esc(row.id)}">${esc(episodeDisplayTitle(row))}</a>${isEpisodeEmpty(row) ? "" : `<div class="now ${now.tone}">${esc(now.text)}</div>`}</div></li>`;
  }).join("")}</ul>`;
}

/** Many episodes, or none with a picture yet: one line each, to be scanned. */
function episodeTable(rows) {
  return `<div class="card matrix-wrap"><table class="matrix">
    <thead><tr><th>集</th><th>集名</th><th class="r">时长</th>${STAGES.map((stage) => `<th class="c">${stage.label}</th>`).join("")}<th>现状</th></tr></thead>
    <tbody>${rows.map((row) => {
      const now = standing(row);
      return `<tr data-go="#/${esc(row.id)}" data-episode="${esc(row.id)}" class="${isEpisodeEmpty(row) ? "dim" : ""}"><td class="ep"><a href="#/${esc(row.id)}">${esc(row.id)}</a></td><td class="ttl">${isEpisodeEmpty(row) ? "" : `<span title="${esc(episodeDisplayTitle(row))}">${esc(episodeDisplayTitle(row))}</span>`}</td><td class="len">${runtime(row)}</td>
      ${STAGES.map((stage) => { const { state, mark } = stageMark(row, stage);
        const words = `${stage.label}：${row.legacy ? "旧版格式" : stageWords(row, stage)}`;
        const inner = `${mark}<span class="sr-only">${esc(words)}</span>`;
        const attributes = `title="${esc(words)}" data-stage="${stage.key}" data-on="${row.has[stage.key] ? 1 : 0}"`;
        return `<td class="cell">${row.has[stage.key] ? `<a class="pip ${state}" ${attributes} href="#/${esc(row.id)}/${STAGE_VIEW[stage.key]}">${inner}</a>` : `<span class="pip" ${attributes}>${inner}</span>`}</td>`; }).join("")}
      <td class="now ${now.tone}">${esc(now.text)}</td></tr>`; }).join("")}</tbody>
  </table></div>`;
}

function episodesBlock(rows) {
  if (!rows.length) return `<div class="card empty">还没有分集</div>`;
  if (rows.length === 1 && !rows[0].legacy) return soloEpisode(rows[0]);
  const pictured = rows.length <= PICTURED_EPISODES && rows.some((row) => row.picture);
  return `<div class="section-t"><h3>分集</h3></div>\n  ${pictured ? episodeCards(rows) : episodeTable(rows)}`;
}

/** How many episodes have their film, for the line under the title. */
function filmFacts(rows, count) {
  const filmed = rows.filter((row) => row.has.film);
  const behind = filmed.filter((row) => filmGaps(row).length).length;
  const ready = filmed.length - behind;
  if (!filmed.length) return "还没有成片";
  if (count === 1) return behind ? "成片待重新渲染" : "已出成片";
  return [ready ? `${ready} 集已出成片` : "", behind ? `${behind} 集${ready ? "" : "成片"}待重新渲染` : ""].filter(Boolean).join("，");
}

function viewOverview() {
  const series = S.series;
  const rows = series.episodes;
  const count = Math.max(series.format.episode_count || 0, rows.length);
  const [status] = creatorStatus(series.lifecycle);
  const facts = [
    aspectLabel(series.format.aspect_ratio),
    count ? `${count} 集${rows.length && rows.length < count ? `，已建 ${rows.length} 集` : ""}` : "",
    target() ? `${count === 1 ? "" : "每集"}目标 ${fmt(target())}` : "",
    rows.length ? filmFacts(rows, count) : "",
    // Said only when the project keeps records of it; otherwise the next step says it.
    status === "创作中" ? "" : status,
  ].filter(Boolean);
  const profile = rhythmProfileRows(series.rhythm);
  const projectFiles = (S.files || []).filter((file) => !episodeName(file.path) && creatorSection(file.path, S.status?.ownership));
  return `<div class="wrap home" data-view="overview">
  <header class="hero"><h1>《${esc(creatorTitle(series.title))}》</h1><p class="facts">${facts.map((item) => `<span>${esc(item)}</span>`).join("")}</p></header>
  ${episodesBlock(rows)}
  ${series.cast.length ? `<div class="section-t"><h3>人物</h3></div>
  <div class="card cast">${series.cast.map((person) => `<a class="person" href="#/${esc(person.ep)}/settings/${encodeURIComponent(settingKey("人物", person.name))}">${person.image?.path ? `<span class="tile tile-photo"><img src="${esc(mediaUrl(person.image.path))}" alt="${esc(person.name)}" loading="lazy"></span>` : `<span class="tile" aria-hidden="true">${esc(person.name[0] || "?")}</span>`}<div><div class="pn">${esc(person.name)}</div><div class="pd">${esc(person.desc)}</div><div class="pd">${esc(person.ep)}${person.shots == null ? "" : ` · ${person.shots} 镜`}</div></div></a>`).join("")}</div>` : ""}
  ${profile.length ? `<div class="section-t"><h3>节奏目标</h3></div>
  <dl class="card profile">${profile.map(([key, value]) => `<div class="row"><dt class="k">${key}</dt><dd class="v">${esc(value)}</dd></div>`).join("")}</dl>` : ""}
  ${projectFiles.length ? `<div class="section-t"><h3>项目文件</h3></div>
  <div class="card files-list">${projectFiles.slice(0, 8).map(fileRow).join("")}</div>` : ""}
  <footer class="home-foot"><a class="quiet" href="#/files">全部文件</a></footer>
</div>`;
}

function todoDetail(row, next) {
  if (next.kind === "fix" || next.kind === "legacy" || (next.kind === "review" && next.detail)) return next.detail || "";
  const done = DOCUMENT_STAGES.filter((stage) => row.has[stage.key]).map((stage) => stage.label);
  return done.length ? `已有：${done.join("、")}` : "还没有任何文档";
}

function fileRow(file) {
  const kind = file.type === "media" ? "media" : "doc";
  const section = CONTENT_META[creatorSection(file.path, S.status?.ownership)]?.label || "";
  return `<a class="file-row" href="#/file?${esc(query({ path: file.path }))}">${icon(kind)}<span><div class="fn">${esc(fileLabel(file.path))}</div><div class="fk">${esc([episodeName(file.path), section].filter(Boolean).join(" · "))}</div></span><span class="muted small">${file.type === "media" ? esc(formatBytes(file.size)) : ""}</span></a>`;
}

/* ================================================================ episode home */

function settingSummary(settings) {
  if (!settings) return "";
  const items = settings.items || [];
  const counts = ["人物", "造型", "地点", "道具"]
    .map((cat) => {
      const n = items.filter((item) => item.cat === cat).length;
      return n ? `${cat} ${n}` : "";
    })
    .filter(Boolean);
  return [`${items.length} 项`, ...counts].filter(Boolean).join(" · ");
}

function viewEpisode(row, E) {
  const C = context(E);
  const { film } = E.media;
  const plays = film && !filmBroken(row);
  const spoken = C.scenes.flatMap((scene) => scene.blocks).filter((block) => block.k === "line").length;
  const sets = promptSets(row, E);
  const prompts = Object.values(sets).flat();
  const words = (...parts) => parts.filter(Boolean).join(" · ");
  const worded = prompts.some((item) => item.text);
  const listed = (label, items) => (items.length ? `${label} ${items.length} 条${worded && !items.some((item) => item.text) ? "只有标题" : ""}` : "");
  const pages = [
    { key: "script", name: "剧本", docs: ["剧本.md"], has: row.has.script, fact: () => E.script && words(`${C.scenes.length} 场`, spoken ? `${spoken} 句台词` : "没有台词", E.metrics?.vo != null ? `旁白 ${pct(E.metrics.vo)}` : "") },
    { key: "settings", name: "视觉设定", docs: ["视觉设定.md"], has: row.has.settings, fact: () => E.settings && settingSummary(E.settings) },
    { key: "board", name: "分镜", docs: ["分镜.md"], has: row.has.board, fact: () => E.board && words(`${C.shots.length} 镜`, C.total != null ? `${num(C.total)} 秒` : "", E.metrics?.avg != null ? `平均 ${num(E.metrics.avg)} 秒` : "", C.total != null && C.untimed ? `${C.untimed} 镜没写时长` : "", boardGaps(C)) },
    { key: "prompts", name: "提示词", docs: ["图片提示词.md", "视频提示词.md"], has: row.has.imgp || row.has.vidp || prompts.length > 0,
      fact: () => prompts.length && words(row.has.imgp ? listed("图片", sets.image) : "图片没写", listed("关键帧", sets.keyframe), row.has.vidp ? listed("视频", sets.video) : "视频没写", listed("配乐", sets.music), worded ? "" : "只有标题，没有正文") },
    { key: "film", name: "剪辑与成片", docs: ["剪辑单.md"], has: row.has.cut || row.has.film,
      fact: () => words(E.cutlist ? `${C.cuts.length} 段` : "", E.cutlist ? `剪辑单 ${fmt(C.cutTotal)}` : row.has.cut ? "" : "没有剪辑单", film ? filmGaps(row).join(" · ") || "已渲染成片" : "还没渲染") },
    // An episode nobody reviewed says nothing about it; one that was leads to what was found.
    ...(row.has.review ? [{ key: "review", name: "审查", docs: ["review"], has: true,
      fact: () => E.review && words(E.review.verdict || "已写", row.review.must ? `${row.review.must} 条必须改` : "") }] : []),
  ];
  const line = (page) => {
    const faults = (E.notices || []).filter((notice) => page.docs.includes(notice.doc) && !titlesOnly(row, notice.doc));
    const said = words(page.fact() || (faults.length ? "" : "按原文阅读"));
    const state = pageState(row, page.key);
    const warn = state === "warn" || state === "fault";
    return `<a class="pl-row" href="#/${esc(row.id)}/${page.key}"><span class="mark${warn ? " warn" : state ? "" : " part"}">${icon(warn ? "alert" : "check")}</span><span class="nm">${page.name}</span><span class="fx">${esc(said)}${faults.length ? `<span class="fault">${esc(faults[0].text)}${faults.length > 1 ? `，另有 ${faults.length - 1} 处` : ""}</span>` : ""}</span><span class="go">${icon("right")}</span></a>`;
  };
  const written = pages.filter((page) => page.has);
  const absent = pages.filter((page) => !page.has);
  const spare = film && absent.length > 0;
  const checks = rhythmChecks(E.metrics, C.profile, C.target);
  const others = (S.files || []).filter((file) => episodeName(file.path) === row.id && creatorSection(file.path) && !isStageDocument(file.path));
  const pictured = plays ? null : C.shots.find((shot) => C.keyframe(shot)) || C.shots.find((shot) => C.clipByShot[shot.id]);
  const ratio = plays ? videoRatio(E, film) : declaredRatio(E);
  const played = plays && S.playedFilm === mediaUrl(film);
  const length = episodeLength(row);
  const off = length && C.target != null ? Math.round(length.sec - C.target) : 0;
  const facts = [length ? `${length.from} ${fmt(length.sec)}` : "", C.target != null ? `目标 ${fmt(C.target)}` : "", off ? gapText(Math.round(length.sec), C.target) : ""].filter(Boolean).join(" · ");
  const picture = plays
    ? `<div class="ep-picture" data-shape="${esc(film)}" data-css="--ratio:${ratio}"><video id="epFilm" src="${esc(mediaUrl(film))}#t=0.5"${played ? " controls" : ""} playsinline preload="metadata" aria-label="成片"></video>${played ? "" : `<button class="ep-play" type="button" data-act="play-episode" aria-label="${esc(`播放成片${length?.from === "成片" ? ` ${fmt(length.sec)}` : ""}`)}">${fillIcon("play")}</button>`}</div>`
    : pictured ? `<a class="ep-picture" href="#/${esc(row.id)}/board/${esc(pictured.id)}" data-css="--ratio:${ratio}">${shotPicture(C, pictured)}<span class="note">${film ? "成片打不开" : "还没有成片"} · 镜 ${esc(pictured.n)} 的${C.keyframe(pictured) ? "首帧图" : "素材"}</span></a>` : "";
  return `<div class="wrap" data-view="episode"><div class="ephome ${picture ? (isWide(ratio) ? "wide" : "tall") : "unseen"}">
    <header class="ep-head">${row.title ? `<div class="eyebrow">${esc(row.id)}</div>` : ""}<h2>${esc(row.title || row.id)}</h2>${facts ? `<p class="sub">${esc(facts)}</p>` : ""}</header>
    ${picture}
    ${written.length ? `<section class="card pipeline" aria-label="这一集写了什么">${written.map(line).join("")}
      ${absent.length ? `<div class="pl-absent"><span class="nm">还没有</span><span>${absent.map((page) => `<a href="#/${esc(row.id)}/${page.key}">${page.name}</a>`).join("")}${spare ? '<span class="muted small">成片已经有了，前面缺的可以不补</span>' : ""}</span></div>` : ""}</section>` : ""}
    <div class="ep-more">${episodeOverviewMore(row, E, C)}${checks.length > 1 ? `<div class="section-t"><h3>对照节奏目标</h3></div><div class="gauges">${checks.map((check) => gauge(check, C)).join("")}</div>` : ""}
      ${others.length ? `<details class="ep-files" id="episodeFiles"><summary>本集其他文件 <span class="muted">${others.length} 份</span>${icon("right")}</summary><div class="card files-list">${others.map(fileRow).join("")}</div></details>` : ""}</div>
  </div></div>`;
}

/** Visual highlights below the episode hero: sampled storyboard frames, scene beats, and setting photos. */
function episodeOverviewMore(row, E, C) {
  const kfShots = C.shots.filter((shot) => Boolean(C.keyframe(shot)));
  let sampled = kfShots;
  if (kfShots.length > 6) {
    sampled = Array.from({ length: 6 }, (_, i) => kfShots[Math.round((i * (kfShots.length - 1)) / 5)]);
  }
  const shotRatio = C.wide ? 16 / 9 : 9 / 16;
  const shotsBlock = sampled.length
    ? `<div class="ep-sec"><div class="section-t"><h3>分镜预览</h3><span class="n">${C.shots.length} 镜</span><a class="ep-all" href="#/${esc(row.id)}/board">查看全部 ${icon("right")}</a></div>
      <div class="ep-shots">${sampled.map((shot) => `<a class="card ep-shot" href="#/${esc(row.id)}/board/${esc(shot.id)}">
        <div class="ep-shot-pic" data-css="--ratio:${shotRatio}"><img src="${esc(mediaUrl(C.keyframe(shot)))}" alt="${esc(shot.title)}" loading="lazy"><span class="ep-shot-n">${esc(shot.n)}</span>${isTimed(shot) ? `<span class="ep-shot-s">${num(shot.sec)}s</span>` : ""}</div>
        <div class="ep-shot-t" title="${esc(shot.title)}">${esc(shot.title)}</div></a>`).join("")}</div></div>`
    : "";

  const scenesBlock = C.scenes.length
    ? `<div class="ep-sec"><div class="section-t"><h3>场次脉络</h3><span class="n">${C.scenes.length} 场</span><a class="ep-all" href="#/${esc(row.id)}/script">看剧本 ${icon("right")}</a></div>
      <div class="card ep-scenes">${C.scenes.map((scene) => {
        const scShots = C.shots.filter((shot) => shot.scene === scene.id).length;
        const scLines = (scene.blocks || []).filter((block) => block.k === "line").length;
        const meta = [scene.space, scene.time, scShots ? `${scShots} 镜` : "", scLines ? `${scLines} 句台词` : ""].filter(Boolean).join(" · ");
        return `<a class="ep-scene" href="#/${esc(row.id)}/script/${esc(scene.id)}"><span class="ep-sc-id">${esc(sceneShort(scene.id))}</span><span class="ep-sc-main"><span class="ep-sc-pl">${esc(scene.place || scene.id)}</span>${meta ? `<span class="ep-sc-m">${esc(meta)}</span>` : ""}</span>${icon("right")}</a>`;
      }).join("")}</div></div>`
    : "";

  const allItems = E.settings?.items || [];
  const withPhoto = [];
  for (const cat of ["人物", "地点", "道具", "造型"]) {
    for (const item of allItems) {
      if (item.cat !== cat) continue;
      const key = settingKey(item.cat, item.name);
      const photo = (E.media?.settings?.[key] || []).find((p) => p?.path);
      if (photo) withPhoto.push({ item, key, photo });
    }
  }
  const assetsBlock = withPhoto.length
    ? `<div class="ep-sec"><div class="section-t"><h3>视觉设定</h3><span class="n">${allItems.length} 项</span><a class="ep-all" href="#/${esc(row.id)}/settings">查看全部 ${icon("right")}</a></div>
      <div class="ep-assets">${withPhoto.slice(0, 6).map(({ item, key, photo }) => `<a class="card ep-asset" href="#/${esc(row.id)}/settings/${encodeURIComponent(key)}">
        <div class="ep-asset-pic"><img src="${esc(mediaUrl(photo.path))}" alt="${esc(item.name)}" loading="lazy"></div>
        <div class="ep-asset-meta"><div class="ep-asset-nm" title="${esc(item.name)}">${esc(item.name)}</div><div class="ep-asset-cat">${esc(item.cat)}</div></div></a>`).join("")}</div></div>`
    : "";

  const splitBlock = scenesBlock || assetsBlock
    ? `<div class="ep-split${scenesBlock && assetsBlock ? " two" : ""}">${scenesBlock}${assetsBlock}</div>`
    : "";

  return `${shotsBlock}${splitBlock}`;
}

/** The film starts where it is shown. Until then it is a picture with one button; the picture is not the film's beginning, so playing goes back to that. */
function playEpisode(button) {
  const video = $("#epFilm");
  S.playedFilm = video.getAttribute("src").split("#")[0];
  video.controls = true;
  video.currentTime = 0;
  button.remove();
  video.focus();
  video.play().catch(() => {});
}

function isStageDocument(path) {
  const parts = pathSegments(path);
  return parts.length === 3 && ["剧本.md", "视觉设定.md", "分镜.md", "图片提示词.md", "视频提示词.md", "剪辑单.md"].includes(parts[2]);
}

function viewLegacyEpisode(row) {
  const files = (S.files || []).filter((file) => episodeName(file.path) === row.id && creatorSection(file.path));
  return `<div class="wrap" data-view="episode"><div class="head"><div><div class="eyebrow">${esc(row.id)}</div><h2 class="serif">${esc(row.title || row.id)}</h2><div class="sub">这一集是旧版格式，按原文阅读</div></div></div>
    <div class="card files-list">${files.map(fileRow).join("") || '<p class="muted small">没有可读的文件。</p>'}</div></div>`;
}

function gauge(check, C) {
  const share = Boolean(check.share);
  const value = share ? pct(check.value) : num(check.value);
  const goal = share ? pct(check.goal) : `${num(check.goal)} 秒`;
  let max, fill, zone, tick, foot = "";
  if (check.key === "seconds") {
    max = check.goal * 1.3; fill = check.value / max; zone = [check.goal * 0.9 / max, check.goal * 1.1 / max]; tick = check.goal / max;
  } else if (check.key === "avg") {
    max = Math.max(check.goal * 2, check.value * 1.2); fill = check.value / max; zone = [(check.goal - 0.5) / max, (check.goal + 0.5) / max]; tick = check.goal / max;
  } else if (check.key === "close") {
    fill = check.value; zone = [check.goal, 1]; tick = check.goal;
    foot = `${C.E.metrics.closeCount || 0}/${C.shots.length} 镜${C.E.metrics.unsized > 0 ? ` · ${C.E.metrics.unsized} 镜无景别` : ""}`;
  } else {
    fill = check.value; zone = [0, check.goal]; tick = check.goal;
  }
  const clamp = (x) => Math.max(0, Math.min(100, x * 100));
  return `<div class="card gauge" data-gauge="${check.key}" ${check.ok == null ? "" : ` data-ok="${check.ok ? 1 : 0}"`}><div class="k"><span>${check.label}</span>${check.ok == null ? gap(check.value, check.goal) : statusMark(check.ok)}</div>
    <div class="v">${value}<small>${share ? "" : "秒 · "}${check.rule} ${goal}</small></div>
    <div class="bullet" role="img" aria-label="${esc(`${check.label} ${value}，${check.rule} ${goal}`)}"><span class="zone" data-css="left:${clamp(zone[0])}%;width:${clamp(zone[1]) - clamp(zone[0])}%"></span><span class="fill" data-css="width:${clamp(fill)}%"></span><span class="tick" data-css="left:${clamp(tick)}%"></span></div>
    ${foot ? `<div class="foot">${esc(foot)}</div>` : ""}</div>`;
}

/* ================================================================ script */

function viewScript(row, E, arg) {
  if (!row.has.script) return missingView(row, "script");
  if (!E.script) return rawFallback(E, "剧本.md", "剧本");
  const C = context(E);
  const speakers = {};
  for (const block of C.scenes.flatMap((scene) => scene.blocks)) if (block.k === "line") speakers[block.who] = (speakers[block.who] || 0) + 1;
  const most = Math.max(1, ...Object.values(speakers));
  const shotsIn = (id) => C.shots.filter((shot) => shot.scene === id);
  const mark = (text) => {
    const shot = lineShot(C.lines, text);
    const early = C.early.has(squash(text)) ? "（声音先进）" : "";
    return shot ? `<a class="shotref" href="#/${esc(row.id)}/board/${esc(shot)}" title="在第 ${esc(sceneShort(shot))} 镜${early}">${icon("film")}${esc(sceneShort(shot))}${early}</a>` : "";
  };
  const block = (b) => {
    if (b.k === "action") return `<p class="blk action">${esc(b.text)}</p>`;
    if (b.k === "line") return `<div class="dlg ${b.tag === "VO" ? "vo" : ""}" data-line="${esc(b.text)}"><div class="who">${esc(b.who)}${b.tag ? `<span class="tag ${b.tag.toLowerCase()}">${b.tag === "VO" ? "旁白" : "画外"}</span>` : ""}${mark(b.text)}</div>${b.paren ? `<div class="paren">（${esc(b.paren)}）</div>` : ""}<div class="said">${esc(b.text)}</div></div>`;
    if (b.tag === "画面文字") return `<div class="onscreen" data-line="${esc(b.text)}"><span class="lab">画面文字</span>${esc(b.text)}${mark(b.text)}</div>`;
    return `<div class="sfx" data-line="${esc(b.text)}"><span class="tag">${esc(b.tag === "SFX" ? "音效" : b.tag)}</span><span>${esc(b.text)}</span></div>`;
  };
  const sceneFindings = C.findings.filter((finding) => finding.targets.some((id) => /SC\d+$/.test(id)));
  return `<div class="wrap" data-view="script">${pageNotices(E, ["剧本.md"], ["分镜.md"])}<div class="script">
    <aside class="rail left"><div><h4>场次</h4>${C.scenes.map((scene) => { const shots = shotsIn(scene.id);
      return `<a class="scene-link" href="#/${esc(row.id)}/script/${esc(scene.id)}" ${arg === scene.id ? 'aria-current="true"' : ""}><div class="id">${esc(sceneShort(scene.id))}</div><div class="pl">${esc(scene.place)}</div><div class="m">${esc(scene.space)} · ${esc(scene.time)}${shots.length ? ` · ${shots.length} 镜${shots.every(isTimed) ? ` · ${num(shots.reduce((sum, shot) => sum + shot.sec, 0))} 秒` : ""}` : ""}</div></a>`; }).join("")}</div>
    </aside>
    <article class="page" aria-label="剧本">
      <div class="page-bar"><span class="actions">${editButton(E.docs["剧本.md"], "", "编辑原文", "btn sm ghost")}</span></div>
      <h1>${esc(E.script.title || row.title || row.id)}</h1>
      ${C.scenes.map((scene) => `<div class="slug" id="${esc(scene.id)}"><span class="id">${esc(sceneShort(scene.id))}</span><span class="pl">${esc(scene.space)} · ${esc(scene.place)} · ${esc(scene.time)}</span>${shotsIn(scene.id).length ? `<a class="go btn sm ghost" href="#/${esc(row.id)}/board?scene=${esc(scene.id)}">${shotsIn(scene.id).length} 镜 ${icon("right")}</a>` : ""}</div>${scene.blocks.map(block).join("")}`).join("")}
    </article>
    <aside class="rail right">
      <div><h4>台词</h4><div class="card speakers">${Object.entries(speakers).sort((a, b) => b[1] - a[1]).map(([who, n]) => `<div class="spk"><span>${esc(who)}</span><span class="bar"><i data-css="width:${(n / most) * 100}%"></i></span><span class="c">${n}</span></div>`).join("") || '<span class="muted small">没有台词</span>'}</div></div>
      ${C.profile?.vo_share_max != null && E.metrics.vo != null ? `<div><h4>旁白占比</h4>${gauge(rhythmChecks(E.metrics, C.profile, null).find((check) => check.key === "vo"), C)}</div>` : ""}
      ${sceneFindings.length ? `<div><h4>审查意见</h4>${sceneFindings.map((finding) => `<a class="card rail-card" href="#/${esc(row.id)}/review/${esc(finding.id)}"><span class="tag ${finding.sev}">${SEVERITY_LABEL[finding.sev]}</span><div class="t">${esc(finding.title)}</div></a>`).join("")}</div>` : ""}
    </aside></div></div>`;
}

/* ================================================================ storyboard */

/** The shots that state a length, each as wide as it is long; one without would look like a very short one. */
function stripHTML(C, row, selected, keep) {
  const shots = C.shots.filter(isTimed);
  const bars = shots.map((shot) => {
    const rung = SCALE_RUNG[shot.scale];
    const on = !keep || keep(shot);
    const tip = [shot.title, `${num(shot.sec)}s`, shot.scale || "未写景别"].filter(Boolean).join(" · ");
    return `<button class="sb ${rung ? `s${rung}` : "unsized"} ${selected === shot.id ? "sel" : ""} ${on ? "" : "dim"}" type="button" data-css="flex-grow:${Math.max(0.2, shot.sec)}" data-shot="${esc(shot.id)}" data-tip-b="${esc(shot.n)}" data-tip="${esc(tip)}" aria-label="${esc(`${shot.n} ${tip}`)}">${shot.close ? '<span class="cl"></span>' : ""}${esc(String(Number(shot.n) || shot.n))}</button>`;
  }).join("");
  const total = C.total || 1;
  const scenes = [];
  let acc = 0;
  let last = null;
  for (const shot of shots) { if (shot.scene !== last) { scenes.push([shot.scene, acc]); last = shot.scene; } acc += shot.sec; }
  const ticks = [];
  const step = total > 120 ? 20 : 10;
  for (let x = 0; x <= total + 0.001; x += step) ticks.push(`<span data-css="left:${(x / total) * 100}%">${x}s</span>`);
  const goal = C.target;
  const sizes = Object.keys(SCALE_RUNG).filter((size) => shots.some((shot) => shot.scale === size));
  const rungs = [...new Set(sizes.map((size) => SCALE_RUNG[size]))];
  const key = [
    ...rungs.map((rung) => `<i class="s${rung}"></i>${sizes.filter((size) => SCALE_RUNG[size] === rung).join("、")}`),
    shots.some((shot) => !SCALE_RUNG[shot.scale]) ? '<i class="unsized"></i>未写景别' : "",
    shots.some((shot) => shot.close) ? '<i class="close"></i>近景类' : "",
  ].filter(Boolean);
  return `<div class="strip"><div class="strip-scenes">${scenes.map(([id, x], i) => `<span data-css="left:${(x / total) * 100}%;width:${(((scenes[i + 1]?.[1] ?? total) - x) / total) * 100}%">${esc(sceneShort(id) || "未写场次")}<em> ${esc(placeOf(C, id))}</em></span>`).join("")}</div>
    <div class="strip-bars">${bars}</div>
    ${goal && goal <= total ? `<div class="strip-target" data-css="left:${(goal / total) * 100}%"><b>目标 ${goal}s</b></div>` : ""}
    <div class="strip-axis">${ticks.join("")}</div></div>
    <div class="strip-key">${key.map((item) => `<span>${item}</span>`).join("")}</div>`;
}

function soundFlags(C, shot) {
  const cuts = cutsFor(C, shot.id);
  const flags = [];
  if (cuts.some((cut) => cutLines(C, cut).length)) flags.push(`<span class="flag" title="有台词">${icon("voice")}台词</span>`);
  if (shot.hasScreenText || cuts.some((cut) => cut.texts.length)) flags.push(`<span class="flag" title="有画面文字">${icon("text")}画面文字</span>`);
  if (cuts.some((cut) => cut.sfx.length)) flags.push(`<span class="flag" title="有音效">${icon("sfx")}音效</span>`);
  return flags.join("");
}

/** 场景站位: the staging a scene's shots inherit, shown as written. */
function blockingRows(block) {
  return `<dl class="blocking-dl">${block.rows.map(([key, value]) => `<dt>${esc(key)}</dt><dd>${esc(value)}</dd>`).join("")}</dl>`;
}

function blockingHTML(blocks) {
  if (!blocks.length) return "";
  const summaryItems = blocks.map((block) => `${sceneShort(block.scene)}${block.place ? ` ${block.place}` : ""}`).join(" / ");
  return `<details class="blocking-disclosure card" id="boardBlockingDetails"${S.blockingOpen ? " open" : ""}>
    <summary class="blocking-summary">
      <span class="blocking-title">场景站位</span>
      <span class="blocking-meta">${blocks.length} 场 · ${esc(summaryItems)}</span>
      <span class="blocking-chevron" aria-hidden="true">${icon("right")}</span>
    </summary>
    <div class="blocking" id="boardBlocking">${blocks.map((block) => `<section class="card blocking-card" data-scene="${esc(block.scene)}"><h3>场景站位 · ${esc(sceneShort(block.scene))}${block.place ? ` ${esc(block.place)}` : ""}</h3>${blockingRows(block)}</section>`).join("")}</div>
  </details>`;
}

function viewBoard(row, E, arg, q) {
  if (!row.has.board) return missingView(row, "board");
  if (!E.board) return rawFallback(E, "分镜.md", "分镜");
  const C = context(E);
  const sceneFilter = q.get("scene") || null;
  const entityFilter = q.get("entity") || null;
  const parsedEntity = parseSettingKey(entityFilter);
  const keep = (shot) => (!sceneFilter || shot.scene === sceneFilter) && (!entityFilter || shot.basis.some((entry) => entry.name === parsedEntity.name && (!parsedEntity.cat || entry.cat === parsedEntity.cat)));
  const list = C.shots.filter(keep);
  const note = sceneFilter ? `场次 ${sceneShort(sceneFilter)}` : entityFilter ? `出现「${parsedEntity.cat ? `${parsedEntity.cat} · ${parsedEntity.name}` : parsedEntity.name}」` : "";
  const M = E.metrics;
  const P = C.profile;
  const metric = (label, value, rule = "", ok = null) => `<div class="gauge"><div class="k"><span>${label}</span>${ok === null ? "" : statusMark(ok, ["符合", "留意"])}</div><div class="v">${value}</div><div class="rule">${esc(rule)}</div></div>`;
  const total = C.total ?? 0;
  // Only what the storyboard says; a number nobody wrote is left out, not shown as 0.
  const metrics = [
    C.total != null ? metric("总时长", `${num(total)}<small> 秒</small>`, C.untimed ? `${C.untimed} 镜没写时长，没算进来` : C.target != null ? `目标 ${C.target} 秒 · ${gapText(total, C.target)}` : "") : "",
    M.avg != null ? metric("平均镜长", `${num(M.avg)}<small> 秒</small>`, P?.target_avg_shot_seconds != null ? `目标 ${num(P.target_avg_shot_seconds)} 秒 · ${gapText(M.avg, P.target_avg_shot_seconds)}` : "") : "",
    C.sized && M.close != null ? metric("近景类", pct(M.close), P?.close_shot_share_min != null ? `不少于 ${pct(P.close_shot_share_min)}` : "", P?.close_shot_share_min != null ? M.close >= P.close_shot_share_min : null) : "",
    C.sized ? metric("没写景别", `${M.unsized}<small> 镜</small>`, M.unsized > 0 ? "不计入近景" : "", M.unsized === 0) : "",
  ].join("");
  const chain = (shot) => [["起", shot.start], ["动", shot.action], ["终", shot.end]].filter(([, said]) => said).map(([key, said]) => `<div data-step="${key}"><b>${key}</b><span>${esc(said)}</span></div>`).join("");
  const moved = C.shots.some((shot) => shot.moveKind);
  const titled = C.shots.some((shot) => shot.title);
  const qs = location.hash.includes("?") ? `?${location.hash.split("?")[1]}` : "";
  const cards = list.map((shot) => { const found = findingsFor(C, shot.id);
    return `<article class="card shot ${arg === shot.id ? "sel" : ""}" data-shot="${esc(shot.id)}" id="c-${esc(shot.id)}" tabindex="0" aria-label="${esc(`${shot.n} ${shot.title}`)}">
      ${thumb(C, shot)}
      <div><div class="hd"><span class="no">${esc(shot.n)}</span>${shot.title ? `<span class="tt">${esc(shot.title)}</span>` : ""}</div>
        ${C.sized || shot.moveKind ? `<div class="pills">${C.sized ? `<span class="pill">${esc(shot.scale || "未写景别")}</span>` : ""}${shot.moveKind ? `<span class="pill move-pill" title="${esc(shot.moveKind)}">${esc(shot.moveKind)}</span>` : ""}</div>` : ""}
        ${chain(shot) ? `<div class="chain">${chain(shot)}</div>` : ""}
        <div class="sndrow">${soundFlags(C, shot)}</div></div>
      ${found.length ? `<span class="rev"><span class="revdot ${found[0].sev === "must" ? "" : found[0].sev}">${icon("alert")}${found.length}</span></span>` : ""}
    </article>`; }).join("");
  const rows = list.map((shot) => {
    const sf = startFrameState(C, shot);
    const missing = sf.state === "bound_missing";
    const flags = soundFlags(C, shot);
    return `<tr data-shot="${esc(shot.id)}" class="${arg === shot.id ? "sel" : ""}"><td><div class="mini${C.wide ? " wide" : ""}${missing ? " thumb-missing" : ""}"${missing ? ` title="${esc(`起始帧文件缺失：${sf.missingPath}`)}"` : ""}>${shotPicture(C, shot)}</div></td><td class="mono">${esc(shot.n)}</td>${titled ? `<td><b>${esc(shot.title)}</b></td>` : ""}<td class="mono col-sec">${esc(shotSeconds(C, shot))}</td>${C.sized ? `<td class="col-scale">${esc(shot.scale || "—")}</td>` : ""}${moved ? `<td class="hide-m col-move" title="${esc(shot.moveKind)}">${esc(shot.moveKind)}</td>` : ""}${C.acted ? `<td class="hide-m"><div class="clamp2">${esc([shot.start, shot.end].filter(Boolean).join(" → "))}</div></td>` : ""}<td class="hide-m col-sound">${flags ? `<div class="snd-flags">${flags}</div>` : ""}</td></tr>`;
  }).join("");
  return `<div class="wrap" data-view="board">
  <div class="head"><div><h2>分镜</h2><div class="sub">${esc([`${C.shots.length} 镜`, C.total != null ? `${num(C.total)} 秒` : E.cutlist ? `剪出来 ${fmt(C.cutTotal)}` : "", C.scenes.length ? `${C.scenes.length} 场` : "", boardGaps(C)].filter(Boolean).join(" · "))}</div></div>
    <div class="actions"><div class="seg" role="group" aria-label="布局"><button type="button" data-layout="cards" aria-pressed="${S.layout === "cards"}">${icon("grid")} 卡片</button><button type="button" data-layout="list" aria-pressed="${S.layout === "list"}">${icon("list")} 列表</button></div>
    ${editButton(E.docs["分镜.md"], "", "编辑原文", "btn ghost")}</div></div>
  ${pageNotices(E, ["分镜.md"], ["剧本.md", "剪辑单.md"])}
  ${E.board.note ? `<p class="board-note" id="boardNote" title="${esc(E.board.note)}">${esc(E.board.note)}</p>` : ""}
  ${blockingHTML((E.board.blocking || []).filter((block) => !sceneFilter || block.scene === sceneFilter))}
  ${metrics ? `<div class="metrics" id="boardMetrics">${metrics}</div>` : ""}
  ${C.total != null ? `<section class="card strip-card"><div class="strip-head"><h3>节奏条</h3></div>${stripHTML(C, row, arg, sceneFilter || entityFilter ? keep : null)}</section>` : ""}
  <div class="board-tools"><div class="pills">${!C.scenes.length ? "" : [null, ...C.scenes.map((scene) => scene.id)].map((id) => `<a class="pill ${sceneFilter === id && !entityFilter ? "on" : ""}" href="#/${esc(row.id)}/board${id ? `?scene=${esc(id)}` : ""}">${id ? `${esc(sceneShort(id))} ${esc(placeOf(C, id))}` : "全部"}</a>`).join("")}</div>
    ${note ? `<span class="filter-note">筛选：${esc(note)} · ${list.length} 镜 <a class="pill" href="#/${esc(row.id)}/board">${icon("close")}清除</a></span>` : ""}</div>
  ${list.length ? (S.layout === "cards" ? `<div class="shots${C.acted ? "" : ` pictures${C.wide ? " wide" : ""}`}">${cards}</div>` : `<div class="scroll-fade"><div class="card table-card" data-scroll-fade><table class="shot-table"><thead><tr><th></th><th>#</th>${titled ? "<th>标题</th>" : ""}<th>时长</th>${C.sized ? "<th>景别</th>" : ""}${moved ? '<th class="hide-m">运镜</th>' : ""}${C.acted ? '<th class="hide-m">起点 → 终点</th>' : ""}<th class="hide-m">声音</th></tr></thead><tbody>${rows}</tbody></table></div></div>`) : '<div class="empty"><p>没有符合筛选的镜头。</p></div>'}
  <span hidden data-query="${esc(qs)}"></span>
  </div>`;
}

function imageShapeClass(ratio) {
  if (!(ratio > 0)) return "";
  if (ratio > 1.2) return " ref-wide";
  if (ratio >= 0.85) return " ref-square";
  return "";
}

/** Adapt reference / setting containers to loaded images when server shape metadata wasn't present. */
function bindImageShapes(root) {
  for (const img of $$("img[data-adapt-ref]", root)) {
    const apply = () => {
      const ratio = ratioOf([img.naturalWidth, img.naturalHeight]);
      if (!ratio) return;
      const card = img.closest(".ref");
      const thumbBox = img.closest(".thumb");
      if (card) {
        card.classList.toggle("ref-wide", ratio > 1.2);
        card.classList.toggle("ref-square", ratio >= 0.85 && ratio <= 1.2);
      }
      if (thumbBox) thumbBox.style.aspectRatio = String(Number(ratio.toFixed(3)));
    };
    if (img.complete && img.naturalWidth > 0) apply();
    else img.addEventListener("load", apply, { once: true });
  }
}

/** The pictures a shot is generated from, next to its clip: faces, clothes and props are compared by eye. */
function refStrip(shot, media) {
  const slots = shot.refs.filter((slot) => slot.path);
  return slots.length ? `<div class="refs">${slots.map((slot) => {
    const label = esc([...new Set([slot.name, slot.use].filter(Boolean))].join(" · "));
    if (!media.stamps?.[slot.path]) return `<div class="ref"><div class="thumb thumb-missing"><span class="missing-badge">${icon("alert")}缺图</span></div><span class="slot">${label}<br><span class="mono">${esc(slot.path)}</span></span></div>`;
    const isImage = mediaKind(slot.path) === "image";
    const ratio = isImage ? ratioOf(media.imageShapes?.[slot.path]) : 0;
    const shapeCls = isImage ? imageShapeClass(ratio) : "";
    const thumbCss = ratio > 0 ? ` data-css="aspect-ratio:${ratio.toFixed(3)}"` : "";
    const picture = isImage ? `<img src="${esc(mediaUrl(slot.path))}" alt="${label}" loading="lazy"${ratio > 0 ? "" : ' data-adapt-ref="1"'}>` : icon("media");
    return `<a class="ref${shapeCls}" href="#/file?${esc(query({ path: slot.path }))}" title="${esc(slot.path)}"><div class="thumb"${thumbCss}>${picture}</div><span class="slot">${label}</span></a>`;
  }).join("")}</div>` : "";
}

function renderInspector(row, E, id) {
  const host = $("#inspector");
  const C = E ? context(E) : null;
  const shot = C?.shot[id];
  if (!shot) {
    host.hidden = true;
    host.innerHTML = "";
    $("#scrim").hidden = true;
    document.body.classList.remove("with-inspector");
    return;
  }
  const index = C.shots.indexOf(shot);
  const prompt = C.promptByShot[shot.id];
  const found = findingsFor(C, shot.id);
  const cuts = cutsFor(C, shot.id);
  const shown = cuts.find((cut) => cut.id === S.insCut && E.media.clips[cut.id]);
  const clip = shown ? { path: E.media.clips[shown.id], cut: shown } : C.clipByShot[shot.id];
  const sf = startFrameState(C, shot);
  const frame = sf.frame;
  const posterPath = frame || C.keyframe(shot);
  const before = C.shots.slice(0, index);
  const startAt = before.every(isTimed) ? ` · 第 ${fmt(before.reduce((sum, item) => sum + item.sec, 0))} 起` : "";
  const cutFor = isTimed(shot) ? "" : shotSeconds(C, shot).replace(/^剪出 (.+)s$/, "剪出来 $1 秒");
  const fact = (key, value) => (value ? `<div class="fact"><div class="k">${key}</div><div class="v">${value}</div></div>` : "");
  const steps = [["起点", shot.start, ""], ["本镜动作", shot.action, "mid"], ["终点", shot.end, ""]].filter(([, said]) => said);
  const qs = location.hash.includes("?") ? `?${location.hash.split("?")[1]}` : "";
  let refClass = shot.refState;
  let refLabel = shot.refLabel;
  if (sf.state === "bound_missing") { refClass = "missing"; refLabel = "起始帧文件缺失"; }
  else if (sf.state === "bound_ok") { refClass = "bound"; refLabel = "已有起始帧"; }
  const mediaCaption = clip
    ? `<div class="muted small ins-media-note">${clip.cut.still ? `静帧 · ${esc(moveLabel(clip.cut))}` : "素材"} · ${esc(clip.cut.id)}</div>`
    : sf.state === "bound_ok"
      ? '<div class="muted small ins-media-note">已有起始帧</div>'
      : sf.state === "bound_missing"
        ? '<div class="small ins-media-note missing">起始帧文件缺失</div>'
        : posterPath
          ? '<div class="muted small ins-media-note">已有首帧图</div>'
          : `<div class="muted small ins-media-note">${shot.refState === "t2v" ? "文生视频" : "还没有画面"}</div>`;
  const ratio = clip && !clip.cut.still ? videoRatio(E, clip.path) : declaredRatio(E);
  const quickPrompt = prompt?.prompt
    ? { text: prompt.prompt, key: prompt.id }
    : shot.keyframe
      ? { text: shot.keyframe, key: `kf-${shot.id}` }
      : null;
  host.hidden = false;
  document.body.classList.add("with-inspector");
  $("#scrim").hidden = !(typeof matchMedia === "function" && matchMedia("(max-width: 760px)").matches);
  host.innerHTML = `<div class="ins-head"><button class="icon-btn" type="button" data-act="close-ins" aria-label="关闭">${icon("close")}</button><div><div class="id">${esc(shot.id)}</div><div class="t">${esc(shot.title)}</div></div>
    <div class="nav"><button class="icon-btn" type="button" data-shot-nav="${esc(C.shots[index - 1]?.id || "")}" ${index ? "" : "disabled"} aria-label="上一镜">${icon("left")}</button><button class="icon-btn" type="button" data-shot-nav="${esc(C.shots[index + 1]?.id || "")}" ${index < C.shots.length - 1 ? "" : "disabled"} aria-label="下一镜">${icon("right")}</button></div></div>
  <div class="ins-body">
    ${found.map((finding) => `<a class="refstate ${finding.sev === "must" ? "must" : "pending"}" href="#/${esc(row.id)}/review/${esc(finding.id)}"><span class="tag ${finding.sev}">${SEVERITY_LABEL[finding.sev]}</span><span><b>${esc(finding.title)}</b><br><span class="muted">${esc(finding.fix)}</span></span></a>`).join("")}
    <div class="ins-media${isWide(ratio) ? " wide" : ""}" ${clip && !clip.cut.still ? `data-shape="${esc(clip.path)}"` : ""} data-css="--ratio:${ratio}">
      <div>${clip?.cut.still ? `<div class="thumb"><img src="${esc(mediaUrl(clip.path))}" alt="${esc(shot.title)} 关键帧"></div>` : clip ? `<div class="thumb"><video src="${esc(mediaUrl(clip.path))}#t=${num(clip.cut.in)},${num(clip.cut.out)}" ${posterPath ? `poster="${esc(mediaUrl(posterPath))}"` : ""} controls playsinline preload="metadata"></video></div>` : thumb(C, shot, false)}
        ${mediaCaption}</div>
      <div class="facts">
        ${fact("时长", isTimed(shot) ? `${esc(num(shot.sec))} 秒${startAt}` : esc(cutFor))}
        ${fact("场次", shot.scene ? `<a href="#/${esc(row.id)}/script/${esc(shot.scene)}">${esc(sceneShort(shot.scene))} ${esc(placeOf(C, shot.scene))}</a>` : "")}
        ${fact("景别 / 机位", esc(shot.framing))}
        ${fact("运镜", esc(shot.move))}
      </div>
    </div>
    ${clip && refClass === "none" && !shot.imgs.length ? "" : `<div class="ins-sec"><h4>参考图</h4>${refStrip(shot, E.media)}<div class="refstate ${refClass}">${icon(refClass === "bound" ? "check" : refClass === "pending" || refClass === "missing" ? "alert" : "text")}<div><b>${esc(refLabel)}</b>${sf.state === "bound_missing" && sf.missingPath ? `<div class="slot">缺失文件：<span class="mono">${esc(sf.missingPath)}</span></div>` : ""}${shot.refs.filter((slot) => !slot.path).map((slot) => `<div class="slot">${slot.order}. ${esc(slot.name)}${slot.use ? ` · ${esc(slot.use)}` : ""} · <span class="mono">${esc(slot.target)}</span></div>`).join("")}</div></div>
      ${shot.imgs.length ? `<div class="pills">${shot.imgs.map((img) => `<a class="pill id" href="#/${esc(row.id)}/prompts/image?id=${esc(img.id)}" title="${esc(`${img.name} · 控制：${img.ctl}`)}">${esc(img.id)}</a>`).join("")}</div>` : ""}</div>`}
    <div class="ins-quick">${editButton(E.docs["分镜.md"], shot.id, "在分镜.md 里编辑这一镜", "btn sm")}${quickPrompt ? copyButton(quickPrompt.text, quickPrompt.key, "复制提示词") : ""}${(E.media.takes || []).length > 1 ? compareLink(row, { a: clip && !clip.cut.still ? clip.path : "", shot: shot.id }, clip && !clip.cut.still ? "和另一条素材对比" : "对比素材", "btn sm") : ""}</div>
    ${cuts.length ? `<div class="ins-sec" id="insCuts"><h4>剪辑 · ${cuts.length} 段</h4>${cuts.map((cut) => { const notes = cutNotes(cut); const has = Boolean(E.media.clips[cut.id]);
      return `<div class="ins-cut"><button class="pill id${clip?.cut.id === cut.id ? " on" : ""}" type="button" data-ins-cut="${esc(cut.id)}" aria-pressed="${clip?.cut.id === cut.id}" ${has ? "" : "disabled"}>${esc(cut.n)}</button><div><span class="mono">${cut.in.toFixed(2)}–${cut.out.toFixed(2)}</span>${has ? "" : ' <span class="muted">缺素材文件</span>'}${[notes.sound || notes.soundNote, notes.bed, notes.picture, notes.replay].filter(Boolean).map((note) => ` <span class="pill note">${esc(note)}</span>`).join("")}${cutLines(C, cut).map(({ sub, note }) => `<span class="subline">「${esc(sub.text)}」${note ? `<span class="muted small">${esc(note)}</span>` : ""}</span>`).join("")}</div></div>`; }).join("")}</div>` : ""}
    ${shot.purpose ? `<div class="ins-sec"><h4>目的</h4><p class="purpose">${esc(shot.purpose)}</p></div>` : ""}
    ${(() => { const block = (E.board?.blocking || []).find((item) => item.scene === shot.scene); return block ? `<div class="ins-sec" id="insBlocking"><h4>场景站位</h4>${blockingRows(block)}</div>` : ""; })()}
    ${steps.length ? `<div class="ins-sec"><h4>动作</h4><div class="timeline3">${steps.map(([key, said, cls]) => `<div class="${cls}"><b>${key}</b>${esc(said)}</div>`).join("")}</div></div>` : ""}
    ${shot.sound ? `<div class="ins-sec"><h4>声音</h4><p>${esc(shot.sound)}</p></div>` : ""}
    ${shot.screenText || cuts.some((cut) => cut.texts.length) ? `<div class="ins-sec"><h4>画面文字</h4>${shot.screenText ? `<p>${esc(shot.screenText)}</p>` : ""}${cuts.flatMap((cut) => cut.texts).map((text) => `<div><span class="stxt">${esc(text.style)}｜${esc(text.items.join("｜"))}</span></div>`).join("")}</div>` : ""}
    ${shot.basis.length ? `<div class="ins-sec"><h4>画面里有</h4><div class="pills">${shot.basis.map((entry) => `<a class="pill" href="#/${esc(row.id)}/settings/${encodeURIComponent(settingKey(entry.cat, entry.name))}" title="${esc(`控制：${entry.ctl}`)}">${icon(entry.cat === "人物" || entry.cat === "造型" ? "person" : entry.cat === "地点" ? "place" : "prop")}${esc(entry.name)}</a>`).join("")}</div></div>` : ""}
    ${shot.keyframe ? `<div class="ins-sec"><h4>首帧提示词<span class="act">${copyButton(shot.keyframe, `kf-${shot.id}`)}</span></h4><div class="prompt clamp" data-act="expand">${esc(shot.keyframe)}</div></div>` : ""}
    ${shot.closing_keyframe ? `<div class="ins-sec"><h4>尾帧提示词<span class="act">${copyButton(shot.closing_keyframe, `ckf-${shot.id}`)}</span></h4><div class="prompt clamp" data-act="expand">${esc(shot.closing_keyframe)}</div></div>` : ""}
    ${prompt?.prompt ? `<div class="ins-sec"><h4>视频提示词${prompt.mode ? ` · ${esc(prompt.mode)}` : ""}<span class="act">${copyButton(prompt.prompt, prompt.id)}</span></h4><div class="prompt clamp" data-act="expand">${esc(prompt.prompt)}</div></div>` : ""}
  </div>`;
  host.dataset.back = `#/${row.id}/board${qs}`;
  applyCss(host);
  bindShapes(host);
  bindImageShapes(host);
}

/* ================================================================ settings */

const SETTING_CATEGORIES = new Set(["人物", "造型", "地点", "道具"]);

function settingKey(cat, name) {
  return cat ? `${cat}·${name}` : String(name ?? "");
}

function parseSettingKey(raw) {
  if (!raw) return { cat: null, name: "" };
  const sep = raw.indexOf("·");
  if (sep > 0) {
    const cat = raw.slice(0, sep);
    if (SETTING_CATEGORIES.has(cat)) return { cat, name: raw.slice(sep + 1) };
  }
  return { cat: null, name: raw };
}

function presence(C, item) {
  return C.shots
    .filter((shot) => shot.basis.some((entry) => entry.cat === item.cat && entry.name === item.name))
    .map((shot) => shot.id);
}

function entryLocks(item) {
  if (Array.isArray(item?.locks)) return item.locks.filter(Boolean);
  return item?.lock ? [item.lock] : [];
}

function settingPhotosHTML(photos, item, media) {
  if (!photos.length) return "";
  const multi = photos.length > 1;
  return `<div class="asset-media${multi ? " multi" : ""}">${photos.map((photo) => {
    const ratio = ratioOf(photo.shape || media?.imageShapes?.[photo.path]);
    const shapeCls = ratio > 1.2 ? " landscape" : ratio >= 0.85 ? " square" : " portrait";
    const label = photo.title || item.name;
    const url = mediaUrl(photo.path);
    return `<a class="asset-photo${shapeCls}" href="#/file?${esc(query({ path: photo.path }))}" data-lightbox-src="${esc(url)}" data-lightbox-title="${esc(label)}" data-lightbox-id="${esc(photo.id || "")}" data-lightbox-path="${esc(photo.path)}" title="${esc(`点击预览：${label}`)}"><img src="${esc(url)}" alt="${esc(label)}" loading="lazy">${photo.id ? `<span class="asset-photo-id">${esc(photo.id)}</span>` : ""}</a>`;
  }).join("")}</div>`;
}

function viewSettings(row, E) {
  if (!row.has.settings) return missingView(row, "settings");
  if (!E.settings) return rawFallback(E, "视觉设定.md", "视觉设定");
  const C = context(E);
  const settings = E.settings;
  const card = (item) => {
    const seen = new Set(presence(C, item));
    const itemLocks = entryLocks(item);
    const locked = new Set(itemLocks.flatMap((lock) => lock.shots || []));
    const anchor = item.fields["外观特征"];
    const rest = Object.entries(item.fields).filter(([key]) => key !== "外观特征");
    const key = settingKey(item.cat, item.name);
    const photos = (E.media?.settings?.[key] || []).filter((photo) => photo?.path);
    return `<article class="card asset${photos.length ? " has-photo" : ""}" id="a-${esc(key)}" data-entry="${esc(item.name)}" data-cat="${esc(item.cat)}">
      ${settingPhotosHTML(photos, item, E.media)}
      <div class="asset-h">${photos.length ? "" : `<span class="tile">${item.cat === "人物" ? esc(item.name[0]) : icon(item.cat === "地点" ? "place" : item.cat === "造型" ? "person" : "prop")}</span>`}<div><div class="nm">${esc(item.name)}</div><div class="cat">${esc(item.cat)}${item.designators.length ? ` · 提示词名称 <span class="mono">${esc(item.designators.join("、"))}</span>` : ""}</div></div></div>
      ${item.overlay ? '<span class="overlay-note">后期叠加</span>' : ""}
      ${item.desc.map((line) => `<p class="desc">${esc(line)}</p>`).join("")}
      ${anchor ? `<div class="anchor"><b>外观特征</b>${esc(anchor)}</div>` : ""}
      ${rest.map(([k, value]) => `<div class="field"><span class="muted">${esc(k)}：</span>${esc(value)}</div>`).join("")}
      ${itemLocks.map((lock) => `<div class="lock"><div class="ln">${icon("lock")}连戏锁《${esc(lock.name)}》</div><span class="surface">${esc(lock.surface)}</span><div class="muted small">${lockReach(C, lock)}</div></div>`).join("")}
      ${C.peopled ? `<div class="presence"><div class="pk"><span>出现在 ${seen.size} 镜</span>${seen.size ? `<a href="#/${esc(row.id)}/board?entity=${encodeURIComponent(key)}">在分镜里筛出 ${icon("right")}</a>` : ""}</div>
        <div class="pstrip" aria-hidden="true">${C.shots.map((shot) => `<i data-css="flex-grow:${C.untimed ? 1 : Math.max(0.2, shot.sec)}" class="${seen.has(shot.id) ? (locked.has(shot.id) || locked.has("全集") ? "lk" : "on") : ""}" title="${esc(shot.n)}"></i>`).join("")}</div></div>` : ""}
    </article>`;
  };
  // What the strip on every card says, once, over the first of them.
  const key = !C.peopled ? "" : `<div class="strip-key"><span>每格一镜</span><span><i class="on"></i>出场</span>${settings.items.some((item) => entryLocks(item).some((lock) => lock.shots?.length)) ? '<span><i class="lk"></i>出场，连戏锁生效</span>' : ""}</div>`;
  const hasFacets = settings.era.facets.length > 0;
  return `<div class="wrap" data-view="settings">
    <div class="head"><div><h2>视觉设定</h2><div class="sub">${esc(settings.form)}</div></div><div class="actions">${editButton(E.docs["视觉设定.md"], "", "编辑原文", "btn ghost")}</div></div>
    ${pageNotices(E, ["视觉设定.md"], ["分镜.md"])}
    ${settings.era.period || hasFacets ? `<section class="era${hasFacets ? "" : " era-solo"}"><div class="era-l"><div class="eyebrow">时代背景</div><div class="p">${esc(settings.era.period)}</div></div>${hasFacets ? `<div class="era-r">${settings.era.facets.map((facet) => `<div><div class="k">${esc(facet.k)}</div><div class="v">${esc(facet.v)}</div></div>`).join("")}</div>` : ""}</section>` : ""}
    ${["人物", "造型", "地点", "道具"].filter((category) => settings.items.some((item) => item.cat === category)).map((category, at) => { const items = settings.items.filter((item) => item.cat === category);
      return `<div class="section-t"><h3>${category}</h3><span class="n">${items.length}</span>${at ? "" : key}</div><div class="assets">${items.map(card).join("")}</div>`; }).join("")}
  </div>`;
}

/** How far a continuity lock reaches, in the words its scope was written in. */
function lockReach(C, lock) {
  if (lock.shots.includes("全集")) return `锁定全集 ${C.shots.length} 镜`;
  if (lock.scope === "入画") return C.peopled ? `入画 · 锁定 ${lock.shots.length} 镜` : "入画 · 分镜写完后在出场镜头生效";
  return `锁定 ${lock.shots.length} 镜`;
}

/* ================================================================ prompts */

/** One copy unit per generation: a delivery group stands in for its members, in sequence. */
function videoCopyUnits(row, E) {
  const groups = E.videoGroups || [];
  const groupOf = new Map(groups.flatMap((group) => group.members.map((member) => [member, group])));
  const shortId = (id) => id.replace(/^MOTION-(EP\d+-)?/, "");
  const units = [];
  const placed = new Set();
  for (const prompt of E.videoPrompts || []) {
    const group = groupOf.get(prompt.id);
    if (group && placed.has(group.id)) continue;
    if (group) {
      placed.add(group.id);
      units.push({ key: group.id, id: group.id, title: group.title, meta: [`${group.sec ? `${num(group.sec)} 秒 · ` : ""}多镜 ${group.members.length} 镜`, `成员 ${group.members.map((member) => esc(shortId(member))).join("、")}`], text: group.prompt });
      continue;
    }
    units.push({ key: prompt.id, id: prompt.id, title: prompt.title, meta: [[prompt.sec ? `${num(prompt.sec)} 秒` : "", esc(prompt.mode)].filter(Boolean).join(" · "), prompt.shot ? `分镜 <a href="#/${esc(row.id)}/board/${esc(prompt.shot)}">${esc(sceneShort(prompt.shot))}</a>` : ""], text: prompt.prompt });
  }
  return units;
}

function keyframeCopyUnits(shots) {
  const units = [];
  for (const shot of shots || []) {
    if (shot.keyframe) {
      units.push({ key: `kf-${shot.id}`, id: shot.id, title: shot.title, meta: [[esc(shot.scale || "未写景别"), isTimed(shot) ? `${num(shot.sec)} 秒` : ""].filter(Boolean).join(" · "), "首帧"], text: shot.keyframe });
    }
    if (shot.closing_keyframe) {
      units.push({ key: `ckf-${shot.id}`, id: `${shot.id}-closing`, title: shot.title, meta: [[esc(shot.scale || "未写景别"), isTimed(shot) ? `${num(shot.sec)} 秒` : ""].filter(Boolean).join(" · "), "尾帧"], text: shot.closing_keyframe });
    }
  }
  return units;
}

function musicCopyUnits(E) {
  return (E.musicPrompts || []).map((music) => {
    const meta = [
      music.sec ? `${esc(num(music.sec))} 秒` : "",
      music.range ? `区间：${esc(music.range)}` : "",
      music.use ? `用途：${esc(music.use)}` : "",
      music.mood ? `${music.instruments ? "情绪" : "情绪与乐器"}：${esc(music.mood)}` : "",
      music.style ? `风格：${esc(music.style)}` : "",
      music.instruments ? `乐器：${esc(music.instruments)}` : "",
      music.tempo ? `节奏：${esc(music.tempo)}` : "",
      music.avoid ? `禁用：${esc(music.avoid)}` : "",
      music.notes ? `备注：${esc(music.notes)}` : "",
    ].filter(Boolean);
    return { key: music.id, id: music.id, title: music.title, meta, text: music.prompt };
  });
}

/** Every prompt entry the page lists, by tab; the stage bar counts the same ones. */
function promptSets(row, E) {
  const shots = E.board?.shots || [];
  return {
    video: videoCopyUnits(row, E),
    keyframe: keyframeCopyUnits(shots),
    image: (E.imagePrompts || []).map((prompt) => ({ key: prompt.id, id: prompt.id, title: prompt.title, meta: [esc(prompt.use), !shots.some((shot) => shot.imgs?.length) ? "" : `被 ${shots.filter((shot) => (shot.imgs || []).some((img) => img.id === prompt.id)).length} 镜引用`], text: prompt.prompt })),
    music: musicCopyUnits(E),
  };
}

function renderPromptCard(item, open) {
  const hasText = Boolean(item.text);
  return `<article class="card pcard ${S.copied.has(item.key) ? "copied" : ""}" id="p-${esc(item.id)}" data-key="${esc(item.key)}" data-prompt-id="${esc(item.id)}">
    <div><div class="pid">${esc(item.id)}</div><div class="pt">${esc(item.title)}</div><div class="pm">${item.meta.filter(Boolean).map((line) => `<span>${line}</span>`).join("")}</div></div>
    ${hasText ? `<div class="ptext ${open === item.id ? "" : "clamp"}" data-act="expand">${esc(item.text)}</div>` : '<div class="ptext muted">尚未编写可复制提示词</div>'}
    <div class="pact">${hasText ? copyButton(item.text, item.key) : ""}</div></article>`;
}

function viewPrompts(row, E, arg, q) {
  const sets = promptSets(row, E);
  if (!row.has.imgp && !row.has.vidp && !Object.values(sets).flat().length) return missingView(row, "prompts");
  const musicAll = sets.music;
  const unread = { video: row.has.vidp && !E.videoPrompts && !musicAll.length, keyframe: row.has.board && !E.board, image: row.has.imgp && !sets.image.length };
  const tab = ["video", "keyframe", "image"].includes(arg) ? arg : sets.video.length || musicAll.length || unread.video ? "video" : sets.keyframe.length ? "keyframe" : "image";
  const list = sets[tab];
  const musicUnits = tab === "video" ? musicAll : [];
  const copyable = [...list, ...musicUnits].filter((item) => item.text);
  const done = copyable.filter((item) => S.copied.has(item.key)).length;
  const nextItem = copyable.find((item) => !S.copied.has(item.key));
  const nextLabel = nextItem ? nextItem.id.replace(/^(MOTION|SHOT|IMG|GROUP)-(EP\d+-)?/, "").replace(/^MUSIC-(EP\d+-)?/, "配乐 ") : "";
  const open = q.get("id");
  const docFor = { video: E.docs["视频提示词.md"], keyframe: E.docs["分镜.md"], image: E.docs["图片提示词.md"] }[tab];
  const count = (key, label) => `${label} ${unread[key] ? "读不出" : sets[key].length}`;
  const videoTabLabel = `${count("video", "视频")}${musicAll.length ? ` · 配乐 ${musicAll.length}` : ""}`;
  const doc = { video: "视频提示词.md", keyframe: "分镜.md", image: "图片提示词.md" }[tab];
  const bare = [...list, ...musicUnits].filter((item) => !item.text);
  const titlesOnly = bare.length > 0 && !copyable.length;
  const settled = row.has.film ? OPTIONAL_NOTE : "";
  const fill = `请为 ${row.id} 的${doc}补上可复制的提示词正文：${bare.map((item) => item.id).join("、")}。`;
  return `<div class="wrap" data-view="prompts">
    <div class="head"><div><h2>提示词</h2></div>
      <div class="actions"><div class="seg" role="tablist">${[["video", videoTabLabel], ["keyframe", count("keyframe", "关键帧")], ["image", count("image", "图片")]].map(([key, label]) => `<a role="tab" href="#/${esc(row.id)}/prompts/${key}" ${tab === key ? 'aria-current="page"' : ""}>${label}</a>`).join("")}</div>${editButton(docFor, "", "编辑原文", "btn ghost")}</div></div>
    ${pageNotices(titlesOnly ? { ...E, notices: (E.notices || []).filter((notice) => !notice.ids) } : E, [doc], tab === "video" ? [] : ["分镜.md"])}
    ${unread[tab] ? `${tab === "image" && E.imagePrompts ? '<p class="reading muted small">没有找到图片提示词的条目，按原文显示。</p>' : ""}<div class="reading" data-raw="${esc(docFor)}"><div class="loading">正在读取原文…</div></div>` : titlesOnly ? `<section class="to-come"><p>这 ${bare.length} 条只有标题，还没有可以复制的正文。${settled ? `<br>${settled}` : ""}</p><div class="acts">${askButton(fill, !settled)}</div></section>
    <div class="card plain-prompts">${bare.map((item) => `<div data-prompt-id="${esc(item.id)}"><span class="pid">${esc(item.id)}</span><b>${esc(item.title)}</b><span class="pm">${item.meta.filter(Boolean).join(" · ")}</span></div>`).join("")}</div>`
    : list.length || musicUnits.length ? `${copyable.length ? `<div class="card copybar"><span class="bar"><i data-css="width:${(done / copyable.length) * 100}%"></i></span><span class="muted" id="copyProgress">${done} / ${copyable.length}</span>
      ${nextItem ? `<button class="btn sm primary" type="button" data-copy="${esc(nextItem.text)}" data-key="${esc(nextItem.key)}" data-next="1">${icon("copy")}复制下一条 · <span class="mono">${esc(nextLabel)}</span></button>` : `<span class="status ok">${icon("check")}全部复制过</span>`}
      <button class="btn sm ghost" type="button" data-act="clear-copied" data-tab="${tab}">清除标记</button></div>` : ""}
    ${list.length ? `<div class="plist">${list.map((item) => renderPromptCard(item, open)).join("")}</div>` : ""}
    ${musicUnits.length ? `<div class="section-t" id="musicPromptsSection"><h3>成片配乐</h3><span class="n">${musicUnits.length} 条</span></div><div class="plist" data-prompt-group="music">${musicUnits.map((item) => renderPromptCard(item, open)).join("")}</div>` : ""}`
      : `<section class="to-come"><p>${tab === "keyframe" ? "分镜里还没有首帧或尾帧提示词。写好以后，先出一张定住构图的图，再让它动起来。" : tab === "image" ? "还没有图片提示词。它用来出人物、场景和道具的设定图。" : "还没有视频提示词。它用来生成每一镜的画面。"}${settled ? `<br>${settled}` : ""}</p><div class="acts">${askButton(tab === "keyframe" ? `请为 ${row.id} 的分镜.md 补首帧提示词。` : `请为 ${row.id} 写${doc}。`, false)}</div></section>`}
  </div>`;
}

/* ================================================================ film */

function highlight(text, keys) {
  const raw = String(text ?? "");
  const clean = [...new Set((keys || []).map((key) => String(key ?? "")).filter(Boolean))]
    .sort((a, b) => b.length - a.length);
  if (!clean.length) return esc(raw);
  const re = new RegExp(clean.map((key) => key.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|"), "g");
  let out = "";
  let last = 0;
  for (const match of raw.matchAll(re)) {
    out += esc(raw.slice(last, match.index)) + `<mark>${esc(match[0])}</mark>`;
    last = match.index + match[0].length;
  }
  return out + esc(raw.slice(last));
}

/** What the file behind a cut can sound like: "" has a sound track, "silent" has none, "missing" is no file,
 *  "unchecked" is a file that does not say. The cut list alone cannot tell these apart. */
function footageSound(C, cut) {
  const path = C.E.media?.clips?.[cut.id];
  if (!path) return "missing";
  const has = C.E.media.sound?.[path];
  return has === false ? "silent" : has ? "" : "unchecked";
}

/** The clips' own sound under the picture, neighbours on two levels so that sound crossing a cut shows. */
function ownSoundRow(C, X) {
  if (!C.cuts.some((cut) => !cut.still)) return "";
  const bars = C.cuts.map((cut, i) => {
    if (cut.still) return "";
    const { muted, gain, lead, tail } = cut.sound || {};
    const end = cut.at + cut.sec;
    const footage = footageSound(C, cut);
    const heard = footage !== "missing" && footage !== "silent";
    const early = heard ? Math.min(lead || 0, cut.in, cut.at) : 0;
    const late = heard ? Math.min(tail || 0, C.cutTotal - end) : 0;
    const notes = cutNotes(cut);
    const written = notes.sound || notes.soundNote;
    const said = footage === "missing" ? "缺素材文件"
      : footage === "silent" ? `素材没有声音${written ? ` · 剪辑单写了${written}` : ""}`
        : written || (footage ? "剪辑单没有改动原声，素材有没有声音没检查" : "原声跟着画面");
    const tip = `data-tip-b="${esc(cut.n)}" data-tip="${esc(said)}"`;
    const bar = (kind, from, seconds, text = "") => `<span class="tl-own${i % 2 ? " b" : ""}${kind}" data-css="left:${X(from)};width:${X(seconds)}" ${tip}>${text}</span>`;
    if (!heard) return bar(` off ${footage}`, cut.at, cut.sec, footage === "missing" ? "缺素材" : "没有声音");
    return (early > 0 ? bar(" over lead", cut.at - early, early) : "")
      + bar(muted ? " off" : "", cut.at, cut.sec, muted ? "静音" : gain ? `${gain > 0 ? "+" : ""}${num(gain)} dB` : "")
      + (late > 0 ? bar(" over tail", end, late) : "");
  }).join("");
  const fade = Math.min(C.E.cutlist.end_fade || 0, C.cutTotal);
  return `<div class="tl-row" id="ownSound"><span class="tl-lab">原声</span><div class="tl-track">${bars}${fade ? `<span class="tl-fade" data-css="left:${X(C.cutTotal - fade)};width:${X(fade)}" data-tip="片尾淡出 ${num(fade)} 秒，画面和声音一起"></span>` : ""}</div></div>`;
}

const UNKNOWN_LINES = { untimed: "台词没写起止时间", unread: "字幕或配音的写法不对", voice: "配音没有配字幕，看不出说到哪里" };

/** Stretches without dialogue, as measured. Whether one is too long or too short is the creator's call. */
function pauseRow(C, X, playable) {
  const pauses = C.E.cutlist.pauses;
  if (!pauses) return "";
  const cutNo = (id) => sceneShort(id);
  return `<div class="tl-row" id="pauses"><span class="tl-lab">停顿</span><div class="tl-track">${pauses.unknown.map((item) => `<span class="tl-unknown" data-css="left:${X(item.s)};width:${X(item.e - item.s)}" data-tip-b="${esc(cutNo(item.id))}" data-tip="${esc(`${UNKNOWN_LINES[item.why] || UNKNOWN_LINES.unread}，算不出停顿`)}"></span>`).join("")}${pauses.marks.map((mark) => {
    const said = `${mark.atLeast ? "至少 " : ""}${num(mark.e - mark.s)} 秒没有台词`;
    return `<button class="tl-pause" type="button" data-pause="${mark.s}" data-css="left:${X(mark.s)};width:calc(${X(mark.e - mark.s)} - 1px)" data-tip="${esc(said)}" aria-label="${esc(`${clock(mark.s)} 起，${said}，${playable ? "从前面一点开始播放" : "定位到这里"}`)}">${num(mark.e - mark.s)}s${mark.atLeast ? "+" : ""}</button>`;
  }).join("")}</div></div>`;
}

/** What the marks on the timeline mean, only for the marks that are there. */
function timelineKey(C) {
  const clips = C.cuts.filter((cut) => !cut.still).map((cut) => ({ ...cut.sound, footage: footageSound(C, cut) }));
  const sounds = clips.filter((clip) => clip.footage !== "missing" && clip.footage !== "silent");
  const pauses = C.E.cutlist.pauses;
  const unknown = Object.entries(UNKNOWN_LINES).map(([why, said]) => {
    const ids = [...new Set((pauses?.unknown || []).filter((item) => item.why === why).map((item) => sceneShort(item.id)))];
    return ids.length ? `剪辑 ${ids.join("、")} ${said}` : "";
  }).filter(Boolean);
  const items = [
    sounds.some((sound) => sound.lead || sound.tail) ? '<span><i class="k-over"></i>声音比画面早进或晚走</span>' : "",
    sounds.some((sound) => sound.muted) ? '<span><i class="k-off"></i>原声静音</span>' : "",
    clips.some((clip) => clip.footage === "silent") ? '<span><i class="k-off silent"></i>素材没有声音</span>' : "",
    clips.some((clip) => clip.footage === "missing") ? '<span><i class="k-off missing"></i>缺素材文件</span>' : "",
    pauses ? `<span><i class="k-pause"></i>没有台词的地方，按字幕时间算；不到 ${num(pauses.shortest)} 秒的太窄，没有标</span>` : "",
    unknown.length ? `<span id="pauseUnknown"><i class="k-unknown"></i>${esc(unknown.join("；"))}。停在哪里算不出来</span>` : "",
  ].filter(Boolean);
  return items.length ? `<div class="tl-key">${items.join("")}</div>` : "";
}

function viewFilm(row, E, arg, q) {
  if (arg === "compare") return viewTakes(row, E, q);
  if (arg === "versions") return viewVersions(row, E);
  const clipsTab = arg === "clips";
  const loose = E.media?.loose || [];
  const more = E.media?.moreTakes ? ` · 本集视频太多，只列出前 ${E.media.takes.length} 条` : "";
  if (!row.has.cut && !row.has.film && !clipsTab) {
    return missingView(row, "film", loose.length ? ` <a class="btn" href="#/${esc(row.id)}/film/clips">看已有的${more ? "" : ` ${loose.length} 条`}素材 ${icon("right")}</a>` : "");
  }
  const C = context(E);
  const CL = E.cutlist;
  const header = `<div class="head"><div><h2>剪辑与成片</h2><div class="sub">${CL ? `${C.cuts.length} 段 · ${fmt(C.cutTotal)}` : row.has.cut ? "剪辑单读不出" : "暂无剪辑单"}</div></div>
      <div class="actions"><div class="seg"><a href="#/${esc(row.id)}/film" ${clipsTab ? "" : 'aria-current="page"'}>成片</a><a href="#/${esc(row.id)}/film/clips" ${clipsTab ? 'aria-current="page"' : ""}>逐镜素材</a></div>${clipsTab && (E.media?.takes || []).length > 1 ? compareLink(row, {}, "对比两条素材") : ""}${editButton(E.docs["剪辑单.md"], "", "编辑剪辑单", "btn ghost")}</div></div>`;
  if (clipsTab) return `<div class="wrap" data-view="film">${header}${filmNotices(E)}${clipsView(C, row, loose, more)}</div>`;
  const written = row.has.cut && !CL ? `<div data-raw="${esc(E.docs["剪辑单.md"])}"><div class="loading">正在读取原文…</div></div>` : "";
  if (written && !E.media.film) return `<div class="wrap" data-view="film">${header}${filmNotices(E)}${written}</div>`;
  const total = C.cutTotal || 1;
  const X = (t) => `${(t / total) * 100}%`;
  const ticks = [];
  for (let t = 0; t <= total + 0.001; t += total > 90 ? 10 : 5) ticks.push(`<span data-css="left:${X(t)}">${t}</span>`);
  const kindOf = (text) => { for (const scene of C.scenes) for (const block of scene.blocks) if (block.k === "line" && squash(block.text) === squash(text)) return block.tag === "VO" ? "vo" : ""; return ""; };
  // A track with nothing in it says nothing. 停顿 stays: a film without a pause mark is worth seeing.
  const track = (label, bars) => (bars ? `<div class="tl-row"><span class="tl-lab">${label}</span><div class="tl-track">${bars}</div></div>` : "");
  const files = (cut, list, cls, tip) => list.map((item) => { const name = item.path.split("/").at(-1); return `<span class="tl-sfx${cls}" data-css="left:${X(cut.at + item.s)}" data-tip="${esc(tip(name, item))}"></span><span class="sfx-l" data-css="left:calc(${X(cut.at + item.s)} + 10px)">${esc(name.replace(/\.\w+$/, ""))}</span>`; }).join("");
  const timeline = CL ? `<div class="tl-inner" id="tl">
    <div class="tl-row"><span></span><div class="tl-ruler">${ticks.join("")}</div></div>
    <div class="tl-row"><span class="tl-lab">画面</span><div class="tl-track">${C.cuts.map((cut, i) => `<button class="tl-cut ${i % 2 ? "b" : ""}${cut.still ? " still" : ""}" type="button" data-cut="${esc(cut.id)}" data-css="left:${X(cut.at)};width:calc(${X(cut.sec)} - 2px)" data-tip-b="${esc(cut.n)}" data-tip="${esc(`${cut.title} · ${num(cut.sec)}s${cut.still ? ` · 静帧 ${moveLabel(cut)}` : ""}${Object.values(cutNotes(cut)).filter(Boolean).map((note) => ` · ${note}`).join("")}`)}">${esc(cut.n.slice(-2))}</button>`).join("")}</div></div>
    ${ownSoundRow(C, X)}
    <div class="tl-row"><span class="tl-lab">字幕</span><div class="tl-track">${C.cuts.flatMap((cut) => cut.subs.map((sub) => { const s = sub.s ?? 0; const e = sub.e ?? cut.sec; const dur = Math.max(0.1, e - s); return `<span class="tl-sub ${kindOf(sub.text)}${dur / total < 0.028 ? " tight" : ""}" data-css="left:${X(cut.at + s)};width:calc(${X(dur)} - 2px)" data-tip="${esc(sub.text)}">${esc(sub.text)}</span>`; })).join("")}</div></div>
    ${pauseRow(C, X, Boolean(E.media.film))}
    ${track("画面文字", C.cuts.flatMap((cut) => cut.texts.map((text) => { const dur = Math.max(0.1, text.e - text.s); return `<span class="tl-txt${dur / total < 0.036 ? " tight" : ""}" data-css="left:${X(cut.at + text.s)};width:calc(${X(dur)} - 2px)" data-tip-b="${esc(text.style)}" data-tip="${esc(text.items.join(" ｜ "))}">${esc(text.style)}</span>`; })).join(""))}
    ${track("音效", C.cuts.map((cut) => files(cut, cut.sfx, "", (name, sfx) => `${name} · ${num(sfx.gain)} dB`)).join(""))}
    ${track("配音", C.cuts.map((cut) => files(cut, cut.voices, " tl-voice", (name, voice) => `${name}${voice.gain ? ` · ${num(voice.gain)} dB` : ""}`)).join(""))}
    <div class="tl-head" id="playhead" data-css="left:64px"></div><div class="tl-hit" id="tlhit" aria-label="点击跳转"></div></div>` : "";
  const rows = C.cuts.map((cut) => { const notes = cutNotes(cut); return `<tr data-cut="${esc(cut.id)}" id="r-${esc(cut.id)}"><td class="mono">${esc(cut.n)}</td><td><b>${esc(cut.title)}</b><div class="muted small">${cut.still ? `<span class="pill">静帧 · ${esc(moveLabel(cut))}</span> ` : ""}${[notes.picture, notes.replay].filter(Boolean).map((note) => `<span class="pill note">${esc(note)}</span> `).join("")}${C.shot[cut.shot] ? `<a href="#/${esc(row.id)}/board/${esc(cut.shot)}">镜 ${esc(sceneShort(cut.shot))}</a> · ` : ""}<span class="mono">${fmt(cut.at)}</span><span class="mono in-out">${cut.in.toFixed(2)}–${cut.out.toFixed(2)}</span></div></td>
    <td class="mono hide-m">${cut.in.toFixed(2)}–${cut.out.toFixed(2)}</td><td class="mono">${esc(num(cut.sec))}s</td>
    <td>${cut.subs.map((sub) => `<span class="subline">${highlight(sub.text, sub.keys)}</span>`).join("") || '<span class="muted">—</span>'}${cut.texts.map((text) => `<div><span class="stxt">${esc(text.style)}｜${esc(text.items.join("｜"))}</span></div>`).join("")}</td>
    <td class="hide-m">${(() => {
      const parts = [
        notes.sound ? `<span class="pill note">${esc(notes.sound)}</span>` : "",
        notes.soundNote && notes.soundNote !== notes.sound ? `<span class="pill note" title="${esc(notes.soundNote)}">${esc(notes.soundNote)}</span>` : "",
        notes.bed ? `<span class="pill note"${cut.bed.path ? ` title="${esc(cut.bed.path)}"` : ""}>${esc(notes.bed)}</span>` : "",
        ...cut.voices.map((voice) => `<span class="pill id">${icon("voice")}${esc(voice.path.split("/").at(-1))}</span>`),
        ...cut.sfx.map((sfx) => `<span class="pill id">${icon("sfx")}${esc(sfx.path.split("/").at(-1))}</span>`),
      ].filter(Boolean);
      return parts.length ? `<div class="pills">${parts.join("")}</div>` : '<span class="muted">—</span>';
    })()}</td></tr>`; }).join("");
  const film = E.media.film;
  const gaps = film ? filmGaps(row) : [];
  const settled = film && filmSettled(row);
  const showState = Boolean(film && (settled || gaps.length));
  const stand = !film || !(CL || gaps.length) ? "" : `${showState ? `<div class="pills" id="filmState">${settled ? statusMark(true, ["当前版"])
    : gaps.map((gap) => `<span class="status warn">${icon("alert")}${esc(gap)}</span>`).join("")}</div>` : ""}<div class="notice" id="filmLength" role="note" hidden></div>`;
  const ratio = videoRatio(E, film);
  const tracks = (timeline.match(/class="tl-lab"/g) || []).length;
  return `<div class="wrap" data-view="film">${header}${filmNotices(E)}<div class="film${isWide(ratio) ? (film ? " wide" : " wide-to-come") : ""}" ${film ? `data-shape="${esc(film)}"` : ""} data-css="--ratio:${ratio};--tracks:${tracks}">
      <div class="player"><div class="frame">${film ? `<video id="film" src="${esc(mediaUrl(film))}" controls playsinline preload="metadata"></video>` : `<span class="ph-note">暂无成片</span>`}</div>
        ${CL ? `<div class="now"><span id="nowCut">${C.cuts[0] ? `CUT ${esc(C.cuts[0].n)} · ${esc(C.cuts[0].title)}` : ""}</span><span id="nowTime">0:00 / ${fmt(C.cutTotal)}</span></div>` : ""}
        ${stand}${film && E.media.previous ? `<a class="btn" id="compareFilms" href="#/${esc(row.id)}/film/versions">${icon("sides")}和上一版对比</a>` : ""}</div>
      <div class="film-body">
        ${CL ? `<div class="deliv">${[CL.target != null ? `目标 ${num(CL.target)} 秒` : "", CL.frame ? `${S.series.format.aspect_ratio ? `${S.series.format.aspect_ratio} · ` : ""}${CL.frame.join("×")}${CL.fps ? ` · ${num(CL.fps)}fps` : ""}` : "", CL.lufs != null ? `响度 ${num(CL.lufs)} LUFS` : "", CL.burn ? "硬字幕" : "不烧字幕", CL.grain != null ? `颗粒 ${num(CL.grain)}` : "", CL.shot_match ? "接镜匹配" : CL.shot_match === false ? "接镜匹配 关" : "接镜匹配 读不出", CL.end_fade ? `片尾淡出 ${num(CL.end_fade)} 秒` : ""].filter(Boolean).map((item) => `<span class="pill">${esc(item)}</span>`).join("")}</div>
        <section class="card tl">${timeline}</section>${timelineKey(C)}
        <div class="scroll-fade"><div class="card table-card" data-scroll-fade><table class="cuts"><thead><tr><th>段</th><th>镜头</th><th class="hide-m">入–出</th><th>时长</th><th>字幕与画面文字</th><th class="hide-m">声音</th></tr></thead><tbody>${rows}</tbody></table></div></div>
        ${CL.unused.length ? `<p class="muted small">未采用：${esc(CL.unused.join("；"))}</p>` : ""}${seamSheets(E.media, row)}` : written || '<div class="empty"><p>暂无剪辑单</p></div>'}
      </div></div></div>`;
}

/** 切点预览 sheets of `verify`: the frames around every cut, where stray frames and flashes show. */
function seamSheets(media, row) {
  if (!media.seams?.length) return "";
  return `<div class="section-t"><h3>切点预览</h3><span class="n">每行一个切点，左边切前，右边切后</span>${media.seamsStale ? `<span class="status warn">${icon("alert")}比当前成片旧，切点可能对不上</span>` : ""}</div>
    <div class="seams">${media.seams.map((path) => `<a href="#/file?${esc(query({ path }))}"><img src="${esc(mediaUrl(path))}" alt="${esc(fileLabel(path))}" loading="lazy"></a>`).join("")}</div>`;
}

/** `loose` is footage on disk that no 来源 line uses. Which shot it belongs to is not guessed from its name. */
function clipsView(C, row, loose, more) {
  const grid = `clips${C.wide ? " wide" : ""}`;
  const box = `thumb${C.wide ? " wide" : ""}`;
  const others = loose.length ? `<div class="section-t"><h3>本集其他素材</h3><span class="n">${loose.length} 条 · 未对应到镜头${more}</span></div>
    <div class="${grid}" id="looseClips">${loose.map((path) => { const name = esc(pathSegments(path).at(-1)); return `<a class="cliptile" href="#/file?${esc(query({ path }))}"><div class="${box}"><video data-lazy="${esc(mediaUrl(path))}#t=0.5" preload="metadata" muted playsinline></video></div><span class="m" title="${name}">${name}</span></a>`; }).join("")}</div>` : "";
  if (!C.shots.length) return `<div class="empty"><p>${row.has.board ? "分镜读不出" : "暂无分镜"}</p></div>${others}`;
  const unread = (shot) => (C.E.cutlist?.skipped || []).some((cut) => cut.shot === shot.id || cut.group_shots.includes(shot.id));
  const waiting = (shot) => (unread(shot) ? "剪辑单这一段读不出" : cutsFor(C, shot.id).length ? "缺素材文件" : C.E.cutlist ? "剪辑单未采用" : row.has.cut ? "剪辑单读不出" : "还没进剪辑单");
  const seconds = (shot) => { const said = shotSeconds(C, shot); return said ? `<span class="sec">${esc(said)}</span>` : ""; };
  return `<div class="${grid}">${C.shots.map((shot) => {
    const clip = C.clipByShot[shot.id];
    const kf = C.keyframe(shot);
    const media = kf
      ? `<img src="${esc(mediaUrl(kf))}" alt="${esc(shot.title)} 首帧图" loading="lazy">`
      : clip
        ? (clip.cut.still ? `<img src="${esc(mediaUrl(clip.path))}" alt="${esc(shot.title)} 关键帧" loading="lazy">` : `<video data-lazy="${esc(mediaUrl(clip.path))}#t=${num(clip.cut.in)}" preload="metadata" muted playsinline></video>`)
        : placeholderSVG(shot, C.wide);
    return `<a class="cliptile" href="#/${esc(row.id)}/board/${esc(shot.id)}" data-shot-tile="${esc(shot.id)}" data-has-clip="${clip ? 1 : 0}"><div class="${box}">${media}${seconds(shot)}</div><span class="m"><b>${esc(shot.n)}</b>${clip ? esc(shot.title) : waiting(shot)}</span></a>`;
  }).join("")}</div>${others}`;
}

function bindFilm(C) {
  const video = $("#film");
  const tl = $("#tl");
  if (!tl) return;
  const hit = $("#tlhit");
  const head = $("#playhead");
  const total = C.cutTotal || 1;
  // The rendered film can differ from the declared total by a few frames; scale to what plays.
  // Further apart, it is not the film of this cut list: keep real seconds and say so.
  const length = () => (video && Number.isFinite(video.duration) ? video.duration : 0);
  const apart = () => !C.settled && length() > 0 && Math.abs(length() - total) > 0.5;
  const scale = () => (length() > 0 && !apart() ? length() / total : 1);
  let last = null;
  /** A player laid out with `display: contents` has no box to pin, though it still computes as sticky. */
  const picturePinned = () => [$(".film .player .frame"), $(".film .player")].some((node) => {
    const style = node && getComputedStyle(node);
    return style && style.display !== "contents" && ["sticky", "fixed"].includes(style.position);
  });
  /** Beside a wide picture the cuts scroll in their own box: the page, and the picture with it, stays put. */
  const follow = (cut, block) => {
    const line = document.getElementById(`r-${cut.id}`);
    const box = line?.closest(".table-card");
    if (!box || (getComputedStyle(box).position !== "absolute" && box.scrollHeight <= box.clientHeight + 1)) {
      if (!line || !picturePinned()) return;
      line.scrollIntoView({ block });
      // On a narrow screen the picture stays on top; the line goes under it, not behind it.
      const picture = $(".film.wide .player .frame");
      if (!picture || getComputedStyle(picture).position !== "sticky") return;
      const behind = picture.getBoundingClientRect().bottom + 12 - line.getBoundingClientRect().top;
      if (behind > 0) scrollBy(0, -behind);
      return;
    }
    const [row, view] = [line.getBoundingClientRect(), box.getBoundingClientRect()];
    const above = view.top + $("thead", box).offsetHeight - row.top;
    const below = row.bottom - (view.top + box.clientHeight);
    if (above > 0) box.scrollTop -= above;
    else if (below > 0) box.scrollTop += below;
  };
  const place = (t) => {
    head.style.left = `calc(64px + (100% - 64px) * ${Math.min(total, t) / total})`;
    const cut = C.cuts.find((item) => t >= item.at && t < item.at + item.sec) || C.cuts.at(-1);
    const now = $("#nowTime");
    if (now) now.textContent = `${fmt(t)} / ${fmt(total)}`;
    if (cut && cut.id !== last) {
      last = cut.id;
      const label = $("#nowCut");
      if (label) label.textContent = `CUT ${cut.n} · ${cut.title}`;
      $$(".cuts tr.on, .tl-cut.on").forEach((node) => node.classList.remove("on"));
      document.getElementById(`r-${cut.id}`)?.classList.add("on");
      $(`.tl-cut[data-cut="${CSS.escape(cut.id)}"]`)?.classList.add("on");
      if (video && !video.paused) follow(cut, "nearest");
    }
  };
  const sync = () => place(video ? video.currentTime / scale() : 0);
  const seek = (t) => { if (video) { video.currentTime = t * scale(); } place(t); };
  if (video) ["timeupdate", "seeked", "loadedmetadata"].forEach((name) => video.addEventListener(name, sync));
  video?.addEventListener("loadedmetadata", () => {
    const note = $("#filmLength");
    if (!note) return;
    note.hidden = !apart();
    note.textContent = `成片 ${length().toFixed(1)} 秒，剪辑单 ${total.toFixed(1)} 秒，${C.partial ? "只渲染了其中几段，和时间线对不上" : "不是同一版，需要重新渲染"}`;
  });
  hit.addEventListener("click", (event) => {
    const box = hit.getBoundingClientRect();
    if (!(box.width > 0)) return;
    const t = Math.max(0, Math.min(total, ((event.clientX - box.left) / box.width) * total));
    seek(t);
  });
  $$(".cuts tr[data-cut], .tl-cut").forEach((node) => node.addEventListener("click", (event) => {
    if (event.target.closest("a")) return;
    const cut = C.cuts.find((item) => item.id === node.dataset.cut);
    if (cut) seek(cut.at + 0.01);
  }));
  $$("[data-pause]").forEach((mark) => mark.addEventListener("click", () => {
    seek(Math.max(0, Number(mark.dataset.pause) - 1));
    video?.closest(".frame").scrollIntoView({ block: "nearest" });
    video?.play().catch(() => {});
  }));
  fitLabels();
  const focus = parseRoute(location.hash).q.get("cut");
  const wanted = C.cuts.find((item) => item.id === focus);
  if (wanted) { seek(wanted.at + 0.01); follow(wanted, "center"); }
  else sync();
}

/** A label that does not fit its bar would be cut mid-word; the tip and the table still say it. */
function fitLabels() {
  for (const bar of $$(".tl-own, .tl-pause")) {
    bar.classList.remove("tight");
    bar.classList.toggle("tight", bar.scrollWidth > bar.clientWidth);
  }
}

/* ================================================================ side by side */

const RATES = [0.5, 1, 1.5, 2];
/** Within this of a file's end its last frame is up. */
const LAST_FRAME = 0.04;

function compareLink(row, params, label, cls = "btn") {
  const known = Object.fromEntries(Object.entries(params).filter(([, value]) => value));
  return `<a class="${cls}" data-compare href="#/${esc(row.id)}/film/compare${Object.keys(known).length ? `?${esc(query(known))}` : ""}">${icon("sides")}${label}</a>`;
}

/** Portrait films sit next to each other with room beside them; wide ones need the full width. */
function frameShape(E, paths) {
  const shown = paths.filter(Boolean);
  return (shown.length ? shown : [""]).some((path) => isWide(videoRatio(E, path))) ? "wide" : "tall";
}

function compareSide(index, { who, detail = "", path, below = "" }) {
  return `<section class="cmp-side" data-side="${index}" aria-label="${esc(who)}">
    <div class="cmp-h"><b>${esc(who)}</b><button class="btn sm" type="button" data-hear="${index}" aria-pressed="false"></button></div>
    <div class="frame"><video src="${esc(mediaUrl(path))}" playsinline preload="auto" muted></video><span class="cmp-end" hidden></span></div>
    <div class="cmp-t"><span class="mono" data-own aria-live="off">0:00.0</span>${below}</div>${detail}</section>`;
}

function compareBar() {
  return `<div class="cmp-bar card"><button class="btn primary" type="button" id="cmpPlay" disabled></button>
    <input type="range" id="cmpSeek" min="0" max="0" step="0.04" value="0" aria-label="播放位置" disabled>
    <div class="seg" role="group" aria-label="速度">${RATES.map((rate) => `<button type="button" data-rate="${rate}" aria-pressed="false">${rate}×</button>`).join("")}</div></div>
    <p class="cmp-note muted small" id="cmpNote" role="status"></p>`;
}

/** The cuts a file is used in, by the cut list. One no cut uses stays unmatched, whatever its name says. */
function takeUse(C, take) {
  const cuts = take.cuts.map((id) => C.cuts.find((cut) => cut.id === id)).filter(Boolean);
  if (!cuts.length) return { cuts, text: take.cuts.length ? "剪辑单这一段读不出" : "未对应到镜头" };
  const shots = [...new Set(cuts.flatMap((cut) => (cut.group_shots?.length ? cut.group_shots : [cut.shot])).filter((id) => C.shot[id]))];
  return { cuts, text: `剪辑 ${cuts.map((cut) => cut.n).join("、")}${shots.length ? ` · 镜 ${shots.map(sceneShort).join("、")}` : ""}` };
}

function viewTakes(row, E, q) {
  const C = context(E);
  const takes = E.media?.takes || [];
  const picked = ["a", "b"].map((key) => takes.find((take) => take.path === q.get(key)) || null);
  const shot = C.shot[q.get("shot")] || null;
  const link = (index, path) => {
    const next = { a: picked[0]?.path, b: picked[1]?.path, shot: shot?.id, [index ? "b" : "a"]: path };
    return `#/${row.id}/film/compare?${query(Object.fromEntries(Object.entries(next).filter(([, value]) => value)))}`;
  };
  const side = (take, index) => {
    const who = index ? "右边" : "左边";
    if (take) {
      const use = takeUse(C, take);
      return compareSide(index, {
        who, path: take.path,
        detail: `<div class="cmp-d"><b>${esc(use.text)}</b><span class="cmp-name">${esc(pathSegments(take.path).at(-1))}</span>${use.cuts.length ? `<span class="muted">剪进去的是 ${esc(use.cuts.map((cut) => `${num(cut.in)}–${num(cut.out)}`).join("、"))} 秒</span>` : ""}</div>`,
        below: `<a class="btn sm" href="${esc(link(index, ""))}">换一条</a>`,
      });
    }
    const gone = q.get(index ? "b" : "a");
    const others = takes.filter((item) => item !== picked[1 - index]);
    return `<section class="cmp-side pick" aria-label="${who}"><div class="cmp-h"><b>${who}</b><span class="muted small">${gone ? "原来那条找不到了，重新选一条" : "选一条素材"}</span></div>
      <div class="cmp-pick${C.wide ? " wide" : ""}">${others.map((item) => { const name = pathSegments(item.path).at(-1); const use = takeUse(C, item);
        return `<a class="cliptile" href="${esc(link(index, item.path))}" data-take="${esc(item.path)}"><div class="thumb${C.wide ? " wide" : ""}"><video src="${esc(mediaUrl(item.path))}#t=0.5" preload="metadata" muted playsinline tabindex="-1"></video></div><span class="m" title="${esc(use.text)}">${esc(use.text)}</span><span class="m muted" title="${esc(name)}">${esc(name)}</span></a>`; }).join("") || '<p class="muted small">没有别的素材了</p>'}</div></section>`;
  };
  const back = shot ? [`#/${row.id}/board/${shot.id}`, `回到镜 ${shot.n}`] : [`#/${row.id}/film/clips`, "回到逐镜素材"];
  return `<div class="wrap" data-view="film"><div class="head"><div><h2>对比两条素材</h2>${E.media?.moreTakes ? `<div class="sub">本集视频太多，只列出前 ${takes.length} 条</div>` : ""}</div><div class="actions"><a class="btn ghost" href="${esc(back[0])}">${icon("left")}${esc(back[1])}</a></div></div>
    ${takes.length > 1 ? `<div class="cmp ${frameShape(E, picked.map((take) => take?.path))}" id="compare"><div class="cmp-main"><div class="cmp-sides">${picked.map(side).join("")}</div>${picked.some(Boolean) ? compareBar() : ""}</div></div>`
      : '<div class="empty"><p>本集的视频素材不到两条，还不能对比</p></div>'}</div>`;
}

const FILM_SIDES = ["当前成片", "上一版"];

/** What became of one cut between the two films, in words. A trial leaves cuts out without removing them. */
function cutChange(cutRow, versions) {
  const seconds = (cut) => `${num(cut.duration)} 秒`;
  const { now, before } = cutRow;
  switch (cutRow.change) {
    case "added": return versions.partial ? { word: "上一版没渲染这段", from: seconds(now), kind: "off" } : { word: "新加的", from: seconds(now), kind: "ok" };
    case "removed": return versions.nowPartial ? { word: "这次没渲染", from: seconds(before), kind: "off" } : { word: "删掉了", from: seconds(before), kind: "bad" };
    case "longer": return { word: `长了 ${num(now.duration - before.duration)} 秒`, from: `${num(before.duration)} → ${seconds(now)}`, kind: "warn" };
    case "shorter": return { word: `短了 ${num(before.duration - now.duration)} 秒`, from: `${num(before.duration)} → ${seconds(now)}`, kind: "warn" };
    default: return { word: "长度没变", from: seconds(now), kind: "same" };
  }
}

function versionCuts(row, E) {
  const versions = E.media.previous;
  if (!versions.cuts) {
    const who = versions.unlisted?.length === 2 ? "两版都" : versions.unlisted?.[0] === "now" ? "当前成片" : "上一版";
    return `<div class="notice" id="cmpBySecond">${icon("alert")}<span>${who}没有记下每段剪辑的位置，只能按秒数对照。前面有哪段改了长短，后面的画面就会错开。</span></div>`;
  }
  const { rows, reordered } = versions.cuts;
  const count = (...kinds) => rows.filter((item) => kinds.includes(item.change)).length;
  const [added, removed, resized, same] = [count("added"), count("removed"), count("longer", "shorter"), count("same")];
  const summary = [
    added ? (versions.partial ? `${added} 段上一版没渲染` : `加了 ${added} 段`) : "",
    removed ? (versions.nowPartial ? `${removed} 段这次没渲染` : `删了 ${removed} 段`) : "",
    resized ? `${resized} 段改了长度` : "", reordered ? "有几段换了先后" : "",
  ].filter(Boolean);
  // Titles come from the cut list; once it has moved on, its numbers may stand for other cuts.
  const titles = filmIs(row).match === "cut" ? {} : Object.fromEntries((E.cutlist?.cuts || []).map((cut) => [cut.id, cut.title]));
  return `<div class="cmp-cuts card"><div class="cmp-sum" id="cmpSummary"><b>${summary.length ? esc(summary.join("，")) : "段落、先后和长度都一样"}</b>${summary.length && same ? `<span class="muted">其余 ${same} 段长度没变</span>` : ""}</div>
    <ol><li><button type="button" data-cmp-cut="" aria-pressed="true"><span class="mono">0:00</span><span>两版都从头放</span></button></li>${rows.map((item) => { const change = cutChange(item, versions);
      return `<li><button type="button" class="${change.kind}" data-cmp-cut="${esc(item.id)}" data-change="${esc(item.change)}" aria-pressed="false"><span class="mono">${esc(sceneShort(item.id))}</span><span class="t">${esc(titles[item.id] || "")}</span><span class="d">${esc(change.from)}</span><span class="status ${change.kind === "same" ? "off" : change.kind}">${esc(change.word)}</span></button></li>`; }).join("")}</ol>
    <p class="muted small">按剪辑编号对应。长度没变的，也可能换了素材或入点。</p></div>`;
}

function viewVersions(row, E) {
  const { film, previous } = E.media || {};
  const head = `<div class="head"><div><h2>当前成片和上一版</h2></div><div class="actions"><a class="btn ghost" href="#/${esc(row.id)}/film">${icon("left")}回到成片</a></div></div>`;
  if (!film || !previous) return `<div class="wrap" data-view="film">${head}<div class="empty"><p>${film ? "还没有上一版。重新渲染整集成片后，被换下来的那一版会留在这里" : "暂无成片"}</p></div></div>`;
  const flags = [filmGaps(row), [previous.partial ? "局部试剪，不是整集" : "", previous.subtitles ? "" : "无字幕试看"].filter(Boolean)];
  const side = (path, index) => compareSide(index, { who: FILM_SIDES[index], path, detail: flags[index].map((flag) => `<span class="status warn">${icon("alert")}${esc(flag)}</span>`).join("") });
  return `<div class="wrap" data-view="film">${head}<div class="cmp ${frameShape(E, [film, previous.path])} with-cuts" id="compare"><div class="cmp-main"><div class="cmp-sides">${[film, previous.path].map(side).join("")}</div>${compareBar()}</div>${versionCuts(row, E)}</div></div>`;
}

/** Two players on one clock. A file's own time is the clock plus its shift; outside the file it holds its first or last frame. */
function bindCompare(key, rows = []) {
  const root = $("#compare");
  const sides = $$("[data-side]", root).map((node) => ({ node, video: $("video", node), index: Number(node.dataset.side), shift: 0, broken: false }));
  if (!sides.length) return;
  // A refresh in place comes back to the same spot; another pair starts over at the same speed.
  if (S.compare?.key !== key) S.compare = { key, t: 0, cut: "", rate: S.compare?.rate || 1, heard: S.compare?.heard || 0 };
  const at = S.compare;
  const [play, slider, note] = [$("#cmpPlay"), $("#cmpSeek"), $("#cmpNote")];
  const name = (side) => $("b", side.node).textContent;
  const length = (side) => (!side.broken && Number.isFinite(side.video.duration) ? side.video.duration : 0);
  const from = () => Math.min(...sides.map((side) => -side.shift));
  const to = () => Math.max(...sides.map((side) => length(side) - side.shift));
  const own = (side) => Math.max(0, Math.min(length(side), at.t + side.shift));
  const over = (side) => at.t + side.shift >= length(side) - LAST_FRAME;
  const running = (side) => at.t + side.shift >= 0 && !over(side);
  const loaded = () => sides.every((side) => side.broken || side.video.readyState >= 1);
  let playing = false;

  const paint = () => {
    slider.min = from();
    slider.max = to();
    slider.value = at.t;
    slider.setAttribute("aria-valuetext", sides.map((side) => `${name(side)} ${clock(own(side))}`).join("，"));
    for (const side of sides) {
      $("[data-own]", side.node).textContent = `${clock(own(side))} / ${clock(length(side))}`;
      const chip = $(".cmp-end", side.node);
      const early = over(side) && to() - (length(side) - side.shift) > LAST_FRAME;
      chip.hidden = !(side.broken || early || at.t + side.shift < 0);
      chip.textContent = side.broken ? "这条放不出来" : early ? "放完了，停在最后一帧" : "还没开始";
    }
  };
  const label = () => {
    root.toggleAttribute("data-playing", playing);
    play.innerHTML = playing ? `${fillIcon("pause")}暂停` : `${fillIcon("play")}${sides.length > 1 ? "一起播放" : "播放"}`;
  };
  const stop = () => {
    playing = false;
    sides.forEach((side) => side.video.pause());
    label();
    paint();
  };
  const seek = (t) => {
    at.t = Math.max(from(), Math.min(to(), t));
    for (const side of sides) if (!side.broken) side.video.currentTime = own(side);
    paint();
  };
  const step = () => {
    if (!playing || !root.isConnected) return;
    // The side being listened to keeps time, so its sound is never pulled about.
    const lead = sides.find((side) => side.index === at.heard && running(side)) || sides.find(running);
    if (!lead) { at.t = to(); stop(); return; }
    if (!lead.video.seeking) at.t = lead.video.currentTime - lead.shift;
    const loading = sides.filter((side) => running(side) && side.video.readyState < 3);
    for (const side of sides) {
      const { video } = side;
      const apart = own(side) - video.currentTime;
      if (!running(side) || (loading.length && !loading.includes(side))) {
        if (!video.paused) video.pause();
        if (!running(side) && !side.broken && !video.seeking && Math.abs(apart) > LAST_FRAME) video.currentTime = own(side);
        continue;
      }
      if (side !== lead && !video.seeking && Math.abs(apart) > 0.3) video.currentTime = own(side);
      // Small drifts are walked off by speed: a jump would show as a stutter.
      const rate = side === lead || Math.abs(apart) < 0.02 ? at.rate : +(at.rate * (1 + Math.max(-0.1, Math.min(0.1, apart * 2)))).toFixed(2);
      if (video.playbackRate !== rate) video.playbackRate = rate;
      if (video.paused) video.play().catch((error) => { if (error.name === "NotAllowedError") stop(); });
    }
    paint();
    requestAnimationFrame(step);
  };
  const start = () => {
    if (!sides.some(running)) seek(from());
    playing = true;
    label();
    step();
  };
  const hear = (index) => {
    at.heard = sides.some((side) => side.index === index) ? index : sides[0].index;
    for (const side of sides) {
      const on = side.index === at.heard;
      side.video.muted = !on;
      const control = $("[data-hear]", side.node);
      control.setAttribute("aria-pressed", String(on));
      control.innerHTML = on ? `${icon("sound")}正在听` : "听这边";
      side.node.classList.toggle("heard", on);
    }
  };
  const pace = (rate) => {
    at.rate = rate;
    sides.forEach((side) => { side.video.playbackRate = rate; });
    $$("[data-rate]", root).forEach((control) => control.setAttribute("aria-pressed", String(Number(control.dataset.rate) === rate)));
  };
  /** Each film goes to its own start of the cut; one without it goes to the join where it would be. */
  const align = (id) => {
    const cut = rows.find((item) => item.id === id);
    at.cut = cut ? id : "";
    if (sides[1]) sides[1].shift = cut ? cut.beforeAt - cut.nowAt : 0;
    $$("[data-cmp-cut]", root).forEach((control) => control.setAttribute("aria-pressed", String(control.dataset.cmpCut === at.cut)));
    if (cut) {
      const missing = !cut.now ? 0 : !cut.before ? 1 : -1;
      note.textContent = missing < 0 ? `两版都从剪辑 ${sceneShort(id)} 的开头对齐。` : `${name(sides[missing])}里没有剪辑 ${sceneShort(id)}，停在它本来该接的地方。`;
    } else if (sides.length > 1 && sides.every((side) => length(side))) {
      const [longer, shorter] = [...sides].sort((x, y) => length(y) - length(x));
      const gap = length(longer) - length(shorter);
      note.textContent = gap > LAST_FRAME ? `${name(shorter)}短 ${gap.toFixed(1)} 秒，先放完，停在最后一帧等${name(longer)}。` : "两边一样长。";
    }
    return cut;
  };
  const ready = () => {
    if (!loaded() || !root.isConnected) return;
    play.disabled = slider.disabled = !sides.some(length);
    align(at.cut);
    seek(at.t);
  };

  for (const side of sides) {
    side.video.addEventListener("loadedmetadata", ready);
    side.video.addEventListener("error", () => { side.broken = true; ready(); });
    side.video.addEventListener("click", () => { if (!play.disabled) play.click(); });
  }
  play.addEventListener("click", () => (playing ? stop() : start()));
  slider.addEventListener("input", () => seek(Number(slider.value)));
  $$("[data-hear]", root).forEach((control) => control.addEventListener("click", () => hear(Number(control.dataset.hear))));
  $$("[data-rate]", root).forEach((control) => control.addEventListener("click", () => pace(Number(control.dataset.rate))));
  // A hair past the start, so that rounding never shows the frame before the cut.
  $$("[data-cmp-cut]", root).forEach((control) => control.addEventListener("click", () => { const cut = align(control.dataset.cmpCut); seek(cut ? cut.nowAt + 0.01 : 0); }));
  hear(at.heard);
  pace(at.rate);
  label();
  ready();
}

/* ================================================================ review */

function viewReview(row, E, arg) {
  if (!row.has.review) return `<div class="wrap" data-view="review"><div class="empty"><h3>没有审查意见文件</h3><p>本集没有旧版审查意见文档。</p><a class="btn" href="#/${esc(row.id)}">回到本集概况</a></div></div>`;
  const review = E.review;
  const hooks = review?.deleted_hooks || [];
  if (!review || (!review.findings.length && !hooks.length && !review.verdict)) {
    return rawFallback(E, "review", "审查意见");
  }
  const C = context(E);
  const counts = { must: 0, should: 0, could: 0 };
  review.findings.forEach((finding) => counts[finding.sev]++);
  if (arg && S.reviewFilter !== "all" && review.findings.some((finding) => finding.id === arg && finding.sev !== S.reviewFilter)) {
    S.reviewFilter = "all";
  }
  const list = review.findings.filter((finding) => S.reviewFilter === "all" || finding.sev === S.reviewFilter);
  const where = (id) => {
    if (id.startsWith("SHOT-")) return `<a class="pill id" href="#/${esc(row.id)}/board/${esc(id)}">${icon("film")}镜 ${esc(sceneShort(id))} ${esc(C.shot[id]?.title || "")}</a>`;
    if (id.startsWith("CUT-")) return `<a class="pill id" href="#/${esc(row.id)}/film?cut=${esc(id)}">${icon("sfx")}剪辑 ${esc(sceneShort(id))}</a>`;
    return `<a class="pill id" href="#/${esc(row.id)}/script/${esc(id)}">${icon("text")}剧本 ${esc(sceneShort(id))}</a>`;
  };
  const tone = review.verdictTone || "warn";
  const scopeText = `${review.independent ? "独立审查" : "自检"}${review.scope ? ` · 范围：${review.scope}` : ""}`;
  const hooksHtml = hooks.length ? `<article class="card finding should" id="f-deleted-hooks"><div class="fb">
    <div class="fh"><span class="tag should">亮点保护</span><span class="t">被删的强钩子</span></div>
    <div>${hooks.map((hook) => `<p>${esc(hook)}</p>`).join("")}</div>
  </div></article>` : "";
  return `<div class="wrap" data-view="review">
    <div class="head"><div><h2>审查意见</h2><div class="sub"></div></div><div class="actions">${editButton(E.docs.review, "", "编辑原文", "btn ghost")}</div></div>
    ${pageNotices(E, ["review"], [])}
    <section class="verdict"><span class="vv ${esc(tone)}">${icon(tone === "ok" ? "check" : "alert")}${esc(review.verdict || "已审查")}</span><span class="vm">${esc(scopeText)}</span>
      ${review.findings.length ? `<div class="seg">${[["all", `全部 ${review.findings.length}`], ["must", `必须改 ${counts.must}`], ["should", `建议改 ${counts.should}`], ["could", `可以更好 ${counts.could}`]].map(([key, label]) => `<button type="button" data-rf="${key}" aria-pressed="${S.reviewFilter === key}">${label}</button>`).join("")}</div>` : ""}</section>
    ${list.map((finding) => { const shots = finding.targets.filter((id) => C.shot[id]);
      return `<article class="card finding ${finding.sev}" id="f-${esc(finding.id)}"><div class="fb">
      <div class="fh"><span class="tag ${finding.sev}">${SEVERITY_LABEL[finding.sev]}</span><span class="t">${esc(finding.title)}</span><span class="rid">${esc(finding.id)}</span></div>
      <div class="fgrid"><span class="k">位置</span><div class="pills">${finding.targets.map(where).join("") || esc(finding.where || "—")}</div>
        <span class="k">问题</span><div>${esc(finding.evidence || "—")}</div>
        <span class="k">影响</span><div>${esc(finding.impact || "—")}</div>
        <span class="k">改法</span><div class="fix">${esc(finding.fix || "—")}</div></div>
      <div class="ff"><button class="btn sm ${finding.sev === "must" ? "primary" : ""}" type="button" data-copy="${esc(`请按 ${row.id} 审查意见 ${finding.id}（${finding.title}）修改：${finding.fix}`)}" data-copy-label="已复制，去对话里发送">${icon("copy")}复制修改请求</button>
        ${shots.length ? `<span class="mini-thumbs">${shots.map((id) => `<a href="#/${esc(row.id)}/board/${esc(id)}" title="${esc(id)}">${thumb(C, C.shot[id], false)}</a>`).join("")}</span>` : ""}</div>
    </div></article>`; }).join("")}
    ${hooksHtml}
  </div>`;
}

/* ================================================================ files and editor */

function viewFiles() {
  const visible = (S.files || []).filter((file) => creatorSection(file.path, S.status?.ownership));
  const groups = new Map();
  for (const file of visible) {
    const key = episodeName(file.path) || "全剧";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(file);
  }
  const order = [...groups.keys()].sort((a, b) => (a === "全剧" ? -1 : b === "全剧" ? 1 : a.localeCompare(b, "zh-CN", { numeric: true })));
  const rank = (file) => SECTION_ORDER.indexOf(creatorSection(file.path, S.status?.ownership));
  return `<div class="wrap" data-view="files"><div class="head"><div><h2>全部文件</h2><div class="sub">${visible.length} 份</div></div></div>
    ${(S.tree?.warnings || []).length ? '<div class="notice">部分内容暂时无法读取，已列出其余文件。</div>' : ""}
    ${order.map((key) => `<div class="file-group"><h4>${esc(key)}</h4><div class="card files-list">${groups.get(key).sort((a, b) => rank(a) - rank(b) || fileLabel(a.path).localeCompare(fileLabel(b.path), "zh-Hans-CN")).map(fileRow).join("")}</div></div>`).join("") || '<div class="empty"><p>暂无文件</p></div>'}
  </div>`;
}

function viewFile(q) {
  const path = q.get("path") || "";
  const file = (S.files || []).find((item) => item.path === path);
  const back = episodeName(path) ? `#/${episodeName(path)}` : "#/files";
  return `<div class="wrap" data-view="file"><div class="head"><div><div class="eyebrow">${esc([episodeName(path) || "全剧", CONTENT_META[creatorSection(path)]?.label].filter(Boolean).join(" · "))}</div><h2>${esc(fileLabel(path))}</h2><div class="sub mono">${esc(pathSegments(path).at(-1) || "")}</div></div>
    <div class="actions"><a class="btn ghost" href="${esc(back)}">${icon("left")}返回</a>${file && creatorEditable(file) ? editButton(path) : ""}</div></div>
    <div data-raw="${esc(path)}" data-kind="${(file ? file.type === "media" : mediaKind(path) !== "media") ? "media" : "text"}"><div class="loading">正在读取…</div></div></div>`;
}

async function fillRaw(sequence) {
  for (const host of $$("[data-raw]")) {
    const path = host.dataset.raw;
    if (!path) { host.innerHTML = '<p class="muted">找不到这份文件。</p>'; continue; }
    try {
      if (host.dataset.kind === "media") {
        const info = await api(`/api/media?${query({ project: S.project, path })}`);
        if (sequence !== S.renderSequence) return;
        const box = element("div", "media-view");
        const node = document.createElement(info.kind === "video" ? "video" : info.kind === "audio" ? "audio" : "img");
        node.src = info.contentUrl;
        if (info.kind === "image") node.alt = fileLabel(path);
        else { node.controls = true; node.preload = "metadata"; if (info.kind === "video") node.playsInline = true; }
        box.append(node, element("span", "muted small", formatBytes(info.size)));
        host.replaceChildren(box);
      } else {
        const data = await api(`/api/file?${query({ project: S.project, path })}`);
        if (sequence !== S.renderSequence) return;
        host.replaceChildren(renderDocument(path, data.content));
      }
    } catch (error) {
      if (sequence !== S.renderSequence) return;
      host.innerHTML = `<div class="notice danger">${icon("alert")}<span>${esc(friendlyFailure(error.message))}</span></div>`;
    }
  }
}

function viewEdit(q) {
  const path = q.get("path") || "";
  return `<div class="wrap" data-view="edit"><div id="editNotice"></div><div class="edit-shell"><div class="editbar" id="editbar">${icon("edit")}<b class="mono">${esc(pathSegments(path).at(-1) || "")}</b>
      <span class="actions"><span class="state" id="editState">正在读取…</span><a class="btn sm ghost" href="${esc(q.get("back") || viewForPath(path))}">返回</a><button class="btn sm primary" type="button" id="saveButton" data-act="save" disabled>保存 <kbd>⌘S</kbd></button></span></div>
    <div id="editExternalBanner"></div>
    <label class="sr-only" for="editor">原文</label><textarea class="editor" id="editor" spellcheck="false" disabled></textarea></div></div>`;
}

function findHeadingOffset(content, at) {
  const target = String(at || "").trim();
  if (!target) return -1;
  const text = String(content || "");
  const escaped = target.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const headingRe = new RegExp(`^##[ \\t\\u3000]+${escaped}(?=[ \\t\\u3000·\\r\\n]|$)`);
  let fence = null;
  let inComment = false;
  let offset = 0;
  for (const rawLine of text.split("\n")) {
    const lineStart = offset;
    offset += rawLine.length + 1;
    const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
    if (fence !== null) {
      if (fence.test(line)) fence = null;
      continue;
    }
    let scan = line;
    if (inComment) {
      const closeAt = scan.indexOf("-->");
      if (closeAt === -1) continue;
      inComment = false;
      scan = scan.slice(closeAt + 3);
    }
    const fenceOpen = FENCE_OPEN.exec(scan);
    if (fenceOpen) {
      fence = fenceClose(fenceOpen[1]);
      continue;
    }
    let stripped = scan;
    for (let prev = null; prev !== stripped;) {
      prev = stripped;
      stripped = stripped.replace(/<!--[\s\S]*?-->/g, "");
    }
    const openAt = stripped.indexOf("<!--");
    if (openAt !== -1) {
      inComment = true;
      stripped = stripped.slice(0, openAt);
    }
    if (headingRe.test(stripped) && line.trimStart().startsWith("##")) {
      return lineStart + line.indexOf("##");
    }
  }
  return -1;
}

async function openEditor(q, sequence) {
  const path = q.get("path") || "";
  const at = q.get("at") || "";
  try {
    const data = await api(`/api/file?${query({ project: S.project, path })}`);
    if (sequence !== S.renderSequence) return;
    const editable = Boolean(data.writable);
    const editor = $("#editor");
    editor.value = data.content;
    S.edit = {
      path,
      version: data.version,
      original: editor.value,
      crlf: usesCrlf(data.content),
      dirty: false,
      saving: false,
      writable: editable,
      externalVersion: null,
      dismissedVersion: null,
    };
    editor.disabled = !editable;
    editor.addEventListener("input", () => setDirty(editor.value !== S.edit.original));
    setDirty(false);
    $("#editState").textContent = editable ? "已载入" : "只读";
    if (at) {
      const fullText = editor.value;
      const index = findHeadingOffset(fullText, at);
      if (index >= 0) {
        // Measure the wrapped height of everything above the heading, so the
        // shot lands at the top however long its preceding lines wrap.
        editor.value = fullText.slice(0, index);
        const above = editor.scrollHeight;
        editor.value = fullText;
        editor.focus({ preventScroll: true });
        editor.setSelectionRange(index, index);
        editor.scrollTop = Math.max(0, above - 40);
      }
    } else if (editable) editor.focus({ preventScroll: true });
  } catch (error) {
    if (sequence !== S.renderSequence) return;
    $("#editState").textContent = "";
    $("#editNotice").innerHTML = `<div class="notice danger">${icon("alert")}<span>${esc(friendlyFailure(error.message))}</span></div>`;
  }
}

function setDirty(dirty) {
  if (!S.edit) return;
  // Keep edits protected until an in-flight save establishes the new baseline.
  dirty = dirty || S.edit.saving;
  S.edit.dirty = dirty;
  const save = $("#saveButton");
  if (save) save.disabled = !S.edit.writable || S.edit.saving || !dirty;
  const state = $("#editState");
  if (state && !S.edit.saving) state.textContent = dirty ? "有未保存的修改" : state.textContent === "有未保存的修改" ? "已保存" : state.textContent;
  document.title = `${dirty ? "● " : ""}${document.title.replace(/^● /, "")}`;
}

function showExternalUpdateBanner(diskVersion, dirty) {
  const host = $("#editExternalBanner");
  if (!host || !S.edit) return;
  if ($('#saveError[data-conflict="1"]')) return;
  S.edit.externalVersion = diskVersion;
  const text = dirty
    ? "磁盘文件已在外部更新，你的未保存草稿已保留"
    : "磁盘文件已更新";
  const loadLabel = dirty ? "载入磁盘版本" : "载入新版";
  host.innerHTML = `<div class="external-update-banner" id="externalUpdateBanner" role="status">${icon("alert")}<span>${esc(text)}</span>
    <span class="actions"><button class="btn sm" type="button" data-act="apply-external">${esc(loadLabel)}</button><button class="btn sm ghost" type="button" data-act="dismiss-external">忽略</button></span></div>`;
}

function hideExternalUpdateBanner() {
  const host = $("#editExternalBanner");
  if (host) host.innerHTML = "";
}

async function reloadEditorFromDisk({ preserveScroll = true, silentLabel = "", background = false } = {}) {
  const edit = S.edit;
  const editor = $("#editor");
  if (!edit || !editor || edit.saving) return false;
  const versionBeforeRead = edit.version;
  const valueBeforeRead = editor.value;
  const savedScrollTop = preserveScroll ? editor.scrollTop : 0;
  try {
    const data = await api(`/api/file?${query({ project: S.project, path: edit.path })}`);
    if (S.edit !== edit || edit.saving || edit.version !== versionBeforeRead) return false;
    if (editor.value !== valueBeforeRead || (background && (edit.dirty || document.activeElement === editor))) {
      showExternalUpdateBanner(data.version, edit.dirty);
      return false;
    }
    edit.version = data.version;
    edit.externalVersion = null;
    edit.dismissedVersion = null;
    edit.writable = Boolean(data.writable);
    editor.value = data.content;
    edit.original = editor.value;
    edit.crlf = usesCrlf(data.content);
    editor.disabled = !edit.writable;
    if (preserveScroll) editor.scrollTop = savedScrollTop;
    setDirty(false);
    hideExternalUpdateBanner();
    const notice = $("#editNotice");
    if (notice) notice.innerHTML = "";
    const state = $("#editState");
    if (state) state.textContent = silentLabel || (edit.writable ? "已载入" : "只读");
    return true;
  } catch (error) {
    if (S.edit === edit) toast(friendlyFailure(error.message));
    return false;
  }
}

async function save({ force = false } = {}) {
  const edit = S.edit;
  if (!edit || (!edit.dirty && !force) || edit.saving || !edit.writable) return;
  const editor = $("#editor");
  const content = editor.value;
  edit.saving = true;
  setDirty(true);
  $("#editState").textContent = "正在保存…";
  try {
    const diskContent = edit.crlf ? content.replaceAll("\n", "\r\n") : content;
    const body = force
      ? { content: diskContent, expectedVersion: edit.version, force: true }
      : { content: diskContent, expectedVersion: edit.version };
    const result = await api(`/api/file?${query({ project: S.project, path: edit.path })}`, {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (S.edit !== edit) return;
    // Structured views must never show the text from before this save.
    S.episodes = new Map();
    edit.version = result.version;
    edit.original = content;
    edit.externalVersion = null;
    edit.dismissedVersion = null;
    edit.saving = false;
    $("#editNotice").innerHTML = "";
    hideExternalUpdateBanner();
    $("#editState").textContent = `已保存 · ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
    setDirty(!savedContentIsCurrent(content, editor.value));
    toast(force ? "已覆盖保存，页面内容已同步更新。" : "已保存，页面内容已同步更新。");
    try { await refreshProject(); await seedRevision(); } catch (_error) { toast("内容已保存，但刷新失败，请稍后重试"); }
  } catch (error) {
    if (S.edit !== edit) return;
    edit.saving = false;
    const conflict = error.status === 409;
    setDirty(true);
    $("#editState").textContent = "没有保存";
    if (conflict) {
      hideExternalUpdateBanner();
      const lines = error.data?.lines;
      const diskInfo = typeof lines === "number" ? `（磁盘 ${lines} 行）` : "";
      $("#editNotice").innerHTML = `<div class="conflict-card" id="saveError" data-conflict="1" role="alert">
        <div class="conflict-title">${icon("alert")}<span>磁盘上的文稿比当前版本更新</span></div>
        <div class="conflict-body">文件已在外部更新${esc(diskInfo)}，当前草稿已保留。</div>
        <div class="conflict-actions">
          <button class="btn sm ghost" type="button" data-act="copy-draft">${icon("copy")}复制我的修改</button>
          <span class="conflict-spacer"></span>
          <button class="btn sm" type="button" data-act="reload-latest">载入磁盘版本</button>
          <button class="btn sm danger" type="button" data-act="force-save">以我的修改覆盖保存</button>
        </div>
      </div>`;
    } else {
      $("#editNotice").innerHTML = `<div class="notice danger" id="saveError" data-conflict="0">${icon("alert")}<span>${esc(friendlyFailure(error.message))}</span></div>`;
    }
  }
}

/* ================================================================ search */

function openPalette(initial = "") {
  const host = $("#palette");
  const route = parseRoute(location.hash);
  S.palette.scope = route.ep ? "ep" : "series";
  S.palette.ep = route.ep;
  host.hidden = false;
  host.innerHTML = `<div class="pal"><div class="pal-in">${icon("search")}<input id="palq" placeholder="搜索台词、镜头、设定、提示词…" autocomplete="off" aria-label="搜索"><kbd>esc</kbd></div>
    <div class="pal-scope">${route.ep ? `<button class="pill ${S.palette.scope === "ep" ? "on" : ""}" type="button" data-scope="ep">本集 ${esc(route.ep)}</button>` : ""}<button class="pill ${S.palette.scope === "series" ? "on" : ""}" type="button" data-scope="series">全剧</button></div>
    <div class="pal-res" id="palres" role="listbox"></div></div>`;
  const input = $("#palq");
  input.value = initial;
  input.focus();
  input.addEventListener("input", () => { S.palette.sel = 0; scheduleSearch(); });
  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      S.palette.sel = Math.max(0, Math.min(S.palette.items.length - 1, S.palette.sel + (event.key === "ArrowDown" ? 1 : -1)));
      paintResults(input.value, true);
    }
    if (event.key === "Enter" && S.palette.items[S.palette.sel]) pick(S.palette.items[S.palette.sel]);
  });
  scheduleSearch(0);
}

function scheduleSearch(delay = 140) {
  clearTimeout(S.palette.timer);
  S.palette.timer = setTimeout(runSearch, delay);
}

async function runSearch() {
  const input = $("#palq");
  if (!input) return;
  const text = input.value.trim();
  const sequence = ++S.palette.sequence;
  if (!text) { S.palette.items = []; paintResults(""); return; }
  try {
    const params = { project: S.project, q: text, scope: S.palette.scope };
    if (S.palette.scope === "ep" && S.palette.ep) params.ep = S.palette.ep;
    const data = await api(`/api/search?${query(params)}`);
    if (sequence !== S.palette.sequence) return;
    S.palette.items = data.hits;
    paintResults(text);
  } catch (error) {
    if (sequence !== S.palette.sequence) return;
    $("#palres").innerHTML = `<div class="pal-empty">${esc(friendlyFailure(error.message))}</div>`;
  }
}

function snippet(hit) {
  const text = hit.snippet;
  const at = hit.at;
  if (at < 0) return esc(text);
  return `${hit.clipped ? "…" : ""}${esc(text.slice(0, at))}<mark>${esc(text.slice(at, at + hit.len))}</mark>${esc(text.slice(at + hit.len))}`;
}

function paintResults(text, keepScroll = false) {
  const host = $("#palres");
  if (!host) return;
  if (!text) {
    host.innerHTML = '<div class="pal-hint">搜台词、镜号、人物或提示词</div>';
    return;
  }
  const hits = S.palette.items;
  if (!hits.length) { host.innerHTML = `<div class="pal-empty">没有找到「${esc(text)}」</div>`; return; }
  const groups = [...new Set(hits.map((hit) => hit.g))];
  host.innerHTML = groups.map((group) => `<div class="pal-g">${esc(group)}</div>${hits.map((hit, index) => ({ hit, index })).filter((item) => item.hit.g === group).map(({ hit, index }) => {
    const inTitle = hit.field !== "x";
    const whereHtml = hit.field === "w" ? snippet(hit) : esc(abbreviateSearchWhere(hit));
    return `<div class="pal-item" role="option" data-i="${index}" aria-selected="${index === S.palette.sel}"><span class="w" title="${esc(hit.w)}">${S.palette.scope === "series" ? `${esc(hit.ep)} · ` : ""}${whereHtml}</span><span class="x">${hit.field === "t" ? snippet(hit) : esc(hit.t)}${inTitle ? "" : `<span class="sn">${snippet(hit)}</span>`}</span></div>`;
  }).join("")}`).join("");
  $$(".pal-item", host).forEach((node) => node.addEventListener("click", () => pick(S.palette.items[Number(node.dataset.i)])));
  const selected = $('.pal-item[aria-selected="true"]', host);
  if (keepScroll && selected) selected.scrollIntoView({ block: "nearest" });
}

function hitHref(hit) {
  const base = `#/${hit.ep}`;
  if (hit.view === "board") return `${base}/board/${hit.arg}`;
  if (hit.view === "script") return `${base}/script/${hit.arg}`;
  if (hit.view === "settings") return `${base}/settings/${encodeURIComponent(settingKey(hit.w, hit.arg))}`;
  if (hit.view === "prompts") return `${base}/prompts/${hit.arg}?id=${encodeURIComponent(hit.id)}`;
  if (hit.view === "review") return `${base}/review/${hit.arg}`;
  if (hit.view === "film") return `${base}/film?cut=${encodeURIComponent(hit.cut || "")}`;
  return base;
}

function pick(hit) {
  closePalette();
  S.pendingLine = hit.line || null;
  go(hitHref(hit));
}
const closePalette = () => { const host = $("#palette"); host.hidden = true; host.innerHTML = ""; };

/* ================================================================ render */

function applyCss(root) {
  // Geometry goes through the CSSOM, which the page's CSP allows; inline style attributes it does not.
  for (const node of $$("[data-css]", root)) {
    node.style.cssText = node.dataset.css;
    node.removeAttribute("data-css");
  }
}

function updateScrollFades() {
  if (!hasDocument) return;
  for (const scroller of $$("[data-scroll-fade]")) {
    const shell = scroller.closest(".scroll-fade");
    if (!shell) continue;
    const more = scroller.scrollWidth > scroller.clientWidth + 2
      && scroller.scrollLeft + scroller.clientWidth < scroller.scrollWidth - 2;
    shell.classList.toggle("has-scroll-right", more);
  }
}

function bindScrollFades(root) {
  if (!hasDocument) return;
  for (const scroller of $$("[data-scroll-fade]", root)) {
    scroller.addEventListener("scroll", updateScrollFades, { passive: true });
  }
  updateScrollFades();
}

function captureViewFocus() {
  if (!hasDocument) return null;
  const active = document.activeElement;
  if (!active || active === document.body || active === document.documentElement) return null;
  const palette = $("#palette");
  if (palette && !palette.hidden && palette.contains(active)) return null;
  const inView = $("#view")?.contains(active);
  const inInspector = $("#inspector")?.contains(active);
  if (!inView && !inInspector) return null;
  const rootSel = inInspector ? "#inspector" : "#view";
  if (active.id) return { rootSel, selector: `#${CSS.escape(active.id)}` };
  if (active.dataset?.shot) return { rootSel, selector: `[data-shot="${CSS.escape(active.dataset.shot)}"]` };
  if (active.dataset?.key) return { rootSel, selector: `[data-key="${CSS.escape(active.dataset.key)}"]` };
  if (active.dataset?.act) return { rootSel, selector: `[data-act="${CSS.escape(active.dataset.act)}"]` };
  if (active.dataset?.rf) return { rootSel, selector: `[data-rf="${CSS.escape(active.dataset.rf)}"]` };
  if (active.dataset?.layout) return { rootSel, selector: `[data-layout="${CSS.escape(active.dataset.layout)}"]` };
  const href = active.getAttribute?.("href");
  if (href) {
    const cls = active.classList?.contains("scene-link") ? "a.scene-link" : "a";
    const selector = `${cls}[href="${CSS.escape(href)}"]`;
    return { rootSel, selector, nth: $$(selector, $(rootSel)).indexOf(active) };
  }
  return null;
}

function restoreViewFocus(saved) {
  if (!saved || !hasDocument) return;
  const palette = $("#palette");
  if (palette && !palette.hidden && palette.contains(document.activeElement)) return;
  const root = $(saved.rootSel);
  if (!root) return;
  const target = $$(saved.selector, root)[saved.nth || 0];
  if (target && typeof target.focus === "function") target.focus({ preventScroll: true });
}

function bindBoardBlocking() {
  const details = $("#boardBlockingDetails");
  if (!details) return;
  details.addEventListener("toggle", () => { S.blockingOpen = details.open; });
}

function go(hash) {
  if (location.hash === hash) render();
  else location.hash = hash;
}

function showError(message) {
  $("#view").innerHTML = `<div class="wrap"><div class="notice danger" id="notices">${icon("alert")}<span>${esc(message)}</span></div></div>`;
  $("#view").dataset.state = "error";
}

/** Where each player is, by file, so an in-place refresh can put it back; a new version of the film keeps the place. */
const playerKey = (video) => video.src.replace(/&v=[^&#]*/, "");
function capturePlayback() {
  return new Map($$("#view video[controls], #inspector video[controls]").map((video) => [playerKey(video), {
    at: video.currentTime, rate: video.playbackRate, muted: video.muted, volume: video.volume, playing: !video.paused && !video.ended,
  }]));
}

function restorePlayback(saved) {
  for (const video of $$("#view video[controls], #inspector video[controls]")) {
    const was = saved.get(playerKey(video));
    if (!was) continue;
    // 0 before it loads: leave the start its address names.
    if (was.at) video.currentTime = was.at;
    video.playbackRate = was.rate;
    video.muted = was.muted;
    video.volume = was.volume;
    if (was.playing) video.play().catch(() => {});
  }
}

async function render({ silent = false } = {}) {
  const sequence = ++S.renderSequence;
  const route = parseRoute(location.hash);
  if (!silent) { closeMenus(); S.playedFilm = null; }
  if (!S.series) return;
  const view = $("#view");
  if (route.page !== "edit") S.edit = null;
  const savedScrollX = silent ? window.scrollX : 0;
  const savedScrollY = silent ? window.scrollY : 0;
  const savedInsScrollTop = silent ? ($("#inspector .ins-body")?.scrollTop ?? null) : null;
  const savedCutsTop = silent ? $(".film .table-card")?.scrollTop : 0;
  const savedFocus = silent ? captureViewFocus() : null;
  const blockingDetails = $("#boardBlockingDetails");
  if (silent && blockingDetails) S.blockingOpen = blockingDetails.open;
  const filesOpen = silent && $("#episodeFiles")?.open;
  const shownFilm = silent ? $("#epFilm") : null;
  if (!silent) view.dataset.state = "loading";
  let E = null;
  const row = route.ep ? rowById(route.ep) : null;
  if (route.page === "episode" && row) {
    if (!S.episodes.has(row.id)) {
      if (!silent) {
        renderTop(route);
        view.innerHTML = '<div class="loading">正在读取这一集…</div>';
      }
    }
    try { E = await loadEpisode(row.id); }
    catch (error) { if (sequence === S.renderSequence && !silent) showError(friendlyFailure(error.message)); return; }
    if (sequence !== S.renderSequence) return;
  }
  renderTop(route, silent);
  let html;
  if (route.page === "files") html = viewFiles();
  else if (route.page === "file") html = viewFile(route.q);
  else if (route.page === "edit") html = viewEdit(route.q);
  else if (route.page === "episode" && !row) html = `<div class="wrap"><div class="empty"><h3>没有 ${esc(route.ep)} 这一集</h3><p>它可能已被移动或改名。</p><a class="btn" href="#/">回到全剧</a></div></div>`;
  else if (route.page === "episode" && row.legacy) html = viewLegacyEpisode(row);
  else if (route.page === "episode") {
    const args = [row, E, route.arg, route.q];
    switch (route.view) {
      case "script": html = viewScript(...args); break;
      case "settings": html = viewSettings(...args); break;
      case "board": html = viewBoard(...args); break;
      case "prompts": html = viewPrompts(...args); break;
      case "film": html = viewFilm(...args); break;
      case "review": html = viewReview(...args); break;
      default: html = viewEpisode(...args);
    }
  } else html = viewOverview();
  const playback = silent ? capturePlayback() : null;
  view.innerHTML = html;
  if (filesOpen && $("#episodeFiles")) $("#episodeFiles").open = true;
  // The same film stays the same element, so it does not load again.
  const film = $("#epFilm");
  if (shownFilm && film?.getAttribute("src") === shownFilm.getAttribute("src")) film.replaceWith(shownFilm);
  applyCss(view);
  bindShapes(view);
  applyCss($("#topbar"));
  bindBoardBlocking();
  bindScrollFades(view);
  bindFootage(view);
  bindPosters(view);
  S.homeHtml = route.page === "overview" || (route.page === "episode" && !route.view) ? html : "";
  const viewLabel = VIEWS.find((item) => item.key === route.view)?.label || "";
  document.title = `${route.ep ? `${route.ep} ${viewLabel} · ` : ""}《${creatorTitle(S.series.title)}》· 短剧创作台`;
  renderInspector(row, E, route.page === "episode" && route.view === "board" ? route.arg : null);
  if ($("#compare", view)) {
    const versions = route.arg === "versions";
    bindCompare([S.project, row.id, ...(versions ? ["versions"] : [route.q.get("a"), route.q.get("b")])].join("|"), versions ? E.media.previous.cuts?.rows : []);
  } else if (route.page === "episode" && route.view === "film" && E) bindFilm({ ...context(E), partial: filmIs(row).partial, settled: filmSettled(row) });
  if (playback) restorePlayback(playback);
  if (route.page === "edit") await openEditor(route.q, sequence);
  if (sequence !== S.renderSequence) return;
  view.dataset.route = location.hash || "#/";
  view.dataset.state = "ready";
  if (silent) {
    window.scrollTo(savedScrollX, savedScrollY);
    if (savedInsScrollTop !== null) {
      const insBody = $("#inspector .ins-body");
      if (insBody) insBody.scrollTop = savedInsScrollTop;
    }
    if (savedCutsTop && $(".film .table-card")) $(".film .table-card").scrollTop = savedCutsTop;
    restoreViewFocus(savedFocus);
  } else {
    afterRender(route);
  }
  await fillRaw(sequence);
  // A document shown as written has no anchors: its own heading is the place.
  if (!silent && route.arg && sequence === S.renderSequence) {
    $$("#view [data-raw] .doc :is(h1, h2, h3, h4)").find((node) => node.textContent.trim().split(/[\s·：:]/)[0] === route.arg)?.scrollIntoView({ block: "start" });
  }
}

function afterRender(route) {
  let node = null;
  if (S.playNext && S.playNext === location.hash) $("#film")?.play().catch(() => {});
  S.playNext = "";
  if (route.view === "script" && route.arg) node = document.getElementById(route.arg);
  if (route.view === "board" && route.arg) node = document.getElementById(`c-${route.arg}`);
  if (route.view === "settings" && route.arg) {
    node = document.getElementById(`a-${route.arg}`) || $(`.asset[data-entry="${CSS.escape(route.arg)}"]`);
  }
  if (route.view === "review" && route.arg) node = document.getElementById(`f-${route.arg}`);
  if (route.view === "prompts" && route.q.get("id")) node = document.getElementById(`p-${route.q.get("id")}`);
  if (S.pendingLine) {
    const line = $$("[data-line]").find((item) => item.dataset.line === S.pendingLine);
    if (line) { node = line; line.classList.add("hl"); }
    S.pendingLine = null;
  }
  if (node) {
    const target = node;
    requestAnimationFrame(() => {
      target.scrollIntoView({ block: route.view === "board" ? "nearest" : "start" });
      if (!target.classList.contains("hl")) { target.classList.add("flash"); setTimeout(() => target.classList.remove("flash"), 1300); }
    });
  } else if (!(route.view === "board" && route.arg) && route.page !== "edit") scrollTo(0, 0);
}

function toast(message) {
  const host = $("#toast");
  host.textContent = message;
  host.classList.add("show");
  clearTimeout(host.hideTimer);
  host.hideTimer = setTimeout(() => host.classList.remove("show"), 2400);
}

/* ================================================================ events */

function openLightbox({ src, title, id, path }) {
  closeLightbox();
  const dialog = document.createElement("dialog");
  dialog.className = "lightbox";
  dialog.id = "lightbox";
  dialog.setAttribute("aria-label", title || "图片预览");
  dialog.innerHTML = `<div class="lightbox-card">
    <div class="lightbox-head">
      <div class="lightbox-meta">${id ? `<span class="pill id">${esc(id)}</span>` : ""}<b>${esc(title || fileLabel(path))}</b></div>
      <div class="lightbox-acts">${path ? `<a class="btn sm ghost" href="#/file?${esc(query({ path }))}" data-act="close-lightbox">查看文件</a>` : ""}<button class="icon-btn" type="button" data-act="close-lightbox" aria-label="关闭" autofocus>${icon("close")}</button></div>
    </div>
    <div class="lightbox-stage"><img src="${esc(src)}" alt="${esc(title || "")}"></div>
  </div>`;
  dialog.addEventListener("cancel", (event) => { event.preventDefault(); closeLightbox(); });
  document.body.append(dialog);
  dialog.showModal();
}

function closeLightbox() {
  const dialog = $("#lightbox");
  if (!dialog) return;
  dialog.close();
  dialog.remove();
}

async function onClick(event) {
  const node = event.target;
  if (node.id === "lightbox" || node.closest('[data-act="close-lightbox"]')) {
    const link = node.closest("a[href]");
    closeLightbox();
    if (!link) return;
  }
  const preview = node.closest("a[data-lightbox-src]");
  if (preview && !event.metaKey && !event.ctrlKey && !event.shiftKey && event.button === 0) {
    event.preventDefault();
    openLightbox({
      src: preview.dataset.lightboxSrc,
      title: preview.dataset.lightboxTitle,
      id: preview.dataset.lightboxId,
      path: preview.dataset.lightboxPath,
    });
    return;
  }
  if (!node.closest("#epMenu") && !node.closest("#epMenuBtn")) closeMenus();
  if (node.closest("#epMenuBtn")) { episodeMenu(node.closest("#epMenuBtn")); return; }
  if (node.id === "palette") { closePalette(); return; }
  if (node.id === "scrim") { go($("#inspector").dataset.back || location.hash.split("/SHOT-")[0]); return; }
  const scope = node.closest("[data-scope]");
  if (scope) { S.palette.scope = scope.dataset.scope; $$(".pal-scope .pill").forEach((pill) => pill.classList.toggle("on", pill === scope)); S.palette.sel = 0; scheduleSearch(0); return; }
  const copy = node.closest("[data-copy]");
  if (copy) {
    const copied = await writeClipboard(copy.dataset.copy);
    if (copy.dataset.key) {
      S.copied.add(copy.dataset.key);
      local.set(`copied.${S.project}`, [...S.copied]);
    }
    toast(copied ? (copy.dataset.copyLabel || `已复制 · ${copy.dataset.copy.length} 字符`) : "浏览器拒绝了剪贴板，请手动选中复制");
    if (copy.dataset.key) {
      const route = parseRoute(location.hash);
      const next = copy.dataset.next ? copy.dataset.key : null;
      await render();
      if (next) {
        const domId = next.startsWith("ckf-") ? `${next.slice(4)}-closing` : next.replace(/^kf-/, "");
        document.getElementById(`p-${domId}`)?.scrollIntoView({ block: "center" });
      }
      if (route.view !== "prompts") $(`#inspector [data-key="${CSS.escape(copy.dataset.key)}"]`)?.focus();
    }
    return;
  }
  // The film page has the player: going there from a picture's play button also starts it.
  const play = node.closest("a[data-play]");
  if (play && !event.metaKey && !event.ctrlKey && !event.shiftKey) S.playNext = play.getAttribute("href");
  const jump = node.closest("[data-go]");
  if (jump && jump.dataset.go && !jump.disabled && !node.closest("a")) { go(jump.dataset.go); return; }
  const nav = node.closest("[data-shot-nav]");
  if (nav && nav.dataset.shotNav) { go(shotHref(nav.dataset.shotNav)); return; }
  const action = node.closest("[data-act]")?.dataset.act;
  if (action === "search") { openPalette(); return; }
  if (action === "theme") { S.theme = isDark() ? "light" : "dark"; local.set("theme", S.theme); applyTheme(); renderTop(parseRoute(location.hash)); return; }
  if (action === "save") { save(); return; }
  if (action === "force-save") { save({ force: true }); return; }
  if (action === "close-ins") { go($("#inspector").dataset.back); return; }
  if (action === "copy-draft") { const ok = await writeClipboard($("#editor").value); toast(ok ? "已复制你的修改" : "浏览器拒绝了剪贴板，请手动选中复制"); return; }
  if (action === "reload-latest") {
    if (!confirm("载入磁盘版本会丢掉编辑框里还没保存的修改。确定吗？")) return;
    await reloadEditorFromDisk({ preserveScroll: true });
    return;
  }
  if (action === "apply-external") {
    if (S.edit?.dirty && !confirm("载入磁盘版本会丢掉编辑框里还没保存的修改。确定吗？")) return;
    const ok = await reloadEditorFromDisk({ preserveScroll: true, silentLabel: "已载入磁盘最新版" });
    if (ok) showSyncHint("已同步");
    return;
  }
  if (action === "dismiss-external") {
    if (S.edit) S.edit.dismissedVersion = S.edit.externalVersion;
    hideExternalUpdateBanner();
    return;
  }
  if (action === "clear-copied") {
    const tab = node.closest("[data-act]").dataset.tab;
    const keys = new Set($$(".pcard").map((card) => card.dataset.key));
    for (const key of [...S.copied]) if (keys.has(key)) S.copied.delete(key);
    local.set(`copied.${S.project}`, [...S.copied]);
    if (tab) render();
    return;
  }
  if (action === "play-episode") { playEpisode(node.closest("[data-act]")); return; }
  if (action === "expand") { node.closest("[data-act]").classList.toggle("clamp"); return; }
  const segment = node.closest("[data-ins-cut]");
  if (segment) {
    S.insCut = segment.dataset.insCut;
    const route = parseRoute(location.hash);
    const scrolled = $("#inspector .ins-body")?.scrollTop || 0;
    renderInspector(rowById(route.ep), S.episodes.get(route.ep), route.arg);
    $("#inspector .ins-body").scrollTop = scrolled;
    $(`#inspector [data-ins-cut="${CSS.escape(S.insCut)}"]`)?.focus({ preventScroll: true });
    return;
  }
  const layout = node.closest("[data-layout]");
  if (layout) { S.layout = layout.dataset.layout; local.set("layout", S.layout); render(); return; }
  const filter = node.closest("[data-rf]");
  if (filter) {
    S.reviewFilter = filter.dataset.rf;
    const route = parseRoute(location.hash);
    if (route.view === "review" && route.arg && typeof history !== "undefined" && typeof history.replaceState === "function") {
      history.replaceState(null, "", `#/${route.ep}/review`);
      S.lastHash = location.hash;
    }
    render();
    return;
  }
  const shot = node.closest("[data-shot]");
  if (shot && shot.dataset.shot && !node.closest("a") && !node.closest("video")) go(shotHref(shot.dataset.shot));
}

function shotHref(id) {
  const route = parseRoute(location.hash);
  const qs = location.hash.includes("?") ? `?${location.hash.split("?")[1]}` : "";
  return `#/${route.ep}/board/${id}${qs}`;
}

/** Space plays both sides, also right after choosing a cut, a side or a speed; Enter still presses that button. */
function playsCompare(node) {
  if (!$("#cmpPlay") || !$("#palette").hidden) return false;
  return Boolean(node.closest("[data-cmp-cut], [data-hear], [data-rate]")) || !node.closest("button, a, input:not([type=range]), select");
}

function onKey(event) {
  if ($("#lightbox")) return;
  const typing = /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || "");
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") { event.preventDefault(); openPalette(); return; }
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "s") { if (S.edit) { event.preventDefault(); save(); } return; }
  if (event.key === "Escape") {
    if (!$("#palette").hidden) { closePalette(); return; }
    if (!$("#inspector").hidden) { go($("#inspector").dataset.back); return; }
  }
  if (event.key === " " && playsCompare(event.target)) {
    event.preventDefault();
    if (!event.repeat && !$("#cmpPlay").disabled) $("#cmpPlay").click();
    return;
  }
  if (event.key === "/" && !typing && $("#palette").hidden) { event.preventDefault(); openPalette(); return; }
  const route = parseRoute(location.hash);
  if (!typing && !event.metaKey && !event.ctrlKey && !event.altKey && $("#palette").hidden && (event.key === "[" || event.key === "]")) {
    const rows = S.series?.episodes || [];
    const ep = route.ep || episodeName(route.q.get("path") || "");
    const idx = ep ? rows.findIndex((item) => item.id === ep) : -1;
    if (idx >= 0) {
      const nextRow = rows[idx + (event.key === "]" ? 1 : -1)];
      if (nextRow) {
        event.preventDefault();
        const viewSuffix = route.page === "episode" && route.view ? `/${route.view}` : "";
        go(`#/${nextRow.id}${viewSuffix}`);
        return;
      }
    }
  }
  if (route.view === "board" && route.arg && !typing && $("#palette").hidden && ["ArrowRight", "ArrowLeft", "j", "k"].includes(event.key)) {
    const E = S.episodes.get(route.ep);
    const shots = E?.board?.shots || [];
    const index = shots.findIndex((shot) => shot.id === route.arg);
    const next = shots[index + (event.key === "ArrowRight" || event.key === "j" ? 1 : -1)];
    if (next) go(shotHref(next.id));
  }
  if (event.key === "Enter" && event.target.classList?.contains("shot")) event.target.click();
}

function onDblClick(event) {
  const page = event.target.closest?.('[data-view="script"] .page');
  if (!page) return;
  if (event.target.closest("a, button, input, textarea, .page-bar")) return;
  const sel = typeof getSelection === "function" ? String(getSelection() || "").trim() : "";
  if (sel.length > 30) return;
  const route = parseRoute(location.hash);
  if (route.page !== "episode" || route.view !== "script" || !route.ep) return;
  const E = S.episodes.get(route.ep);
  const path = E?.docs?.["剧本.md"];
  if (!path) return;
  let at = "";
  let cursor = event.target.closest(".slug, .blk, .dlg, .onscreen, .sfx");
  while (cursor && cursor.parentElement === page) {
    if (cursor.classList.contains("slug") && cursor.id) { at = cursor.id; break; }
    cursor = cursor.previousElementSibling;
  }
  const back = location.hash || `#/${route.ep}/script`;
  go(`#/edit?${query({ path, ...(at ? { at } : {}), back })}`);
}

function onHover(event) {
  // The timeline's click layer lies over its marks: look through it.
  const node = event.target.id === "tlhit"
    ? document.elementsFromPoint(event.clientX, event.clientY).map((under) => under.closest("[data-tip]")).find(Boolean)
    : event.target.closest?.("[data-tip]");
  const tip = $("#tip");
  if (!node) { tip.hidden = true; return; }
  tip.replaceChildren();
  if (node.dataset.tipB) tip.append(element("b", "", node.dataset.tipB));
  tip.append(document.createTextNode(node.dataset.tip));
  tip.hidden = false;
  const box = node.getBoundingClientRect();
  tip.style.left = `${Math.min(innerWidth - tip.offsetWidth - 8, Math.max(8, box.left + box.width / 2 - tip.offsetWidth / 2))}px`;
  tip.style.top = `${Math.max(8, box.top - tip.offsetHeight - 8)}px`;
}

function onHashChange() {
  if (S.edit?.dirty && !confirm("当前修改还没有保存，确认离开吗？")) {
    history.replaceState(null, "", S.lastHash);
    return;
  }
  S.lastHash = location.hash;
  closeLightbox();
  render();
}

async function selectProject(id) {
  if (S.edit?.dirty && !confirm("当前修改还没有保存，确认离开吗？")) { renderTop(parseRoute(location.hash)); return; }
  S.edit = null;
  $("#view").dataset.state = "loading";
  try {
    const loaded = await loadProject(id);
    if (!loaded) return;
    await seedRevision();
    if (location.hash !== "#/") { S.lastHash = "#/"; history.replaceState(null, "", "#/"); }
    render();
  } catch (error) {
    showError(friendlyFailure(error.message));
  }
}

async function boot() {
  applyTheme();
  try {
    await establishSession();
    const data = await api("/api/projects");
    if (!data || !Array.isArray(data.projects)) throw new Error("invalid dashboard response");
    S.projects = data.projects;
    if (!S.projects.length) { $("#topbar").innerHTML = `<a class="zs-brand" href="#/" aria-label="短剧创作台">${ZENSTORY_MARK_SVG}</a>`; showError("还没有发现可打开的短剧项目。"); return; }
    const remembered = local.get("project", null);
    const id = S.projects.some((project) => project.id === remembered) ? remembered : S.projects[0].id;
    const loaded = await loadProject(id);
    if (!loaded) return;
    await seedRevision();
    S.lastHash = location.hash;
    await render();
    startPolling();
  } catch (error) {
    showError(friendlyFailure(error.message));
  }
}

function startPolling() {
  if (!hasDocument || S.pollTimer) return;
  if (document.visibilityState === "hidden") return;
  S.pollTimer = setInterval(() => {
    if (document.visibilityState === "visible") refreshOnReturn();
  }, 3000);
}

function stopPolling() {
  if (!S.pollTimer) return;
  clearInterval(S.pollTimer);
  S.pollTimer = null;
}

function diffChangedEpisodes(prevEps, nextEps) {
  const changed = new Set();
  const keys = new Set([...Object.keys(prevEps || {}), ...Object.keys(nextEps || {})]);
  for (const key of keys) {
    if ((prevEps || {})[key] !== (nextEps || {})[key]) changed.add(key);
  }
  return changed;
}

/** Documents are written in the conversation, not here: poll lightweight revision fingerprints and update silently in place. */
async function refreshOnReturn() {
  if (!S.project || S.refreshInFlight) return;
  if (hasDocument && document.visibilityState === "hidden") return;
  // Never rebuild the page under someone watching; the next poll after they pause picks it up.
  if (hasDocument && (document.fullscreenElement || $("#compare[data-playing]") || $$("#view video, #inspector video").some((video) => !video.paused && !video.ended))) return;
  const projectId = S.project;
  const sequence = S.projectSequence;
  const route = parseRoute(location.hash);
  const edit = route.page === "edit" ? S.edit : null;
  const editPath = edit?.path;
  S.refreshInFlight = true;
  try {
    const rev = await fetchRevision(editPath);
    if (!rev || S.project !== projectId || sequence !== S.projectSequence) return;
    if (!S.revision) {
      S.revision = rev;
      return;
    }
    const prev = S.revision;
    const projectSame = prev.projectRevision === rev.projectRevision && prev.filesRevision === rev.filesRevision;
    const editFileChanged = Boolean(edit && S.edit === edit && rev.fileVersion && rev.fileVersion !== edit.version);
    if (projectSame && !editFileChanged) return;

    const ownChanges = diffChangedEpisodes(prev.episodes, rev.episodes);
    const changedEps = new Set(ownChanges);
    // A picture or clip can be bound by any episode, wherever it is kept: outside them, or in another one.
    if (ownChanges.size || prev.sharedRevision !== rev.sharedRevision) for (const ep of S.episodes.keys()) changedEps.add(ep);
    S.revision = rev;

    // Editor 4-state sync: never drop focus, move caret, or overwrite unsaved drafts.
    if (route.page === "edit") {
      if (editFileChanged && S.edit && rev.fileVersion !== S.edit.dismissedVersion) {
        const editor = $("#editor");
        const focused = Boolean(editor && document.activeElement === editor);
        if (!S.edit.dirty && !focused) {
          const reloaded = await reloadEditorFromDisk({ preserveScroll: true, silentLabel: "已同步磁盘最新版", background: true });
          if (reloaded) showSyncHint("已同步磁盘最新版");
        } else if (!$('#saveError[data-conflict="1"]')) {
          showExternalUpdateBanner(rev.fileVersion, Boolean(S.edit.dirty));
        }
      }
      // Keep background series/tree metadata fresh without touching editor DOM.
      if (!projectSame) {
        try {
          const [series, tree] = await Promise.all([
            api(`/api/series?${query({ project: projectId })}`),
            api(`/api/tree?${query({ project: projectId })}`),
          ]);
          if (S.project === projectId && sequence === S.projectSequence) {
            S.series = series;
            S.tree = tree;
            S.files = flatten(tree.tree);
            for (const ep of changedEps) S.episodes.delete(ep);
          }
        } catch (_error) { /* non-fatal background metadata sync */ }
      }
      return;
    }

    const prevSeries = S.series;
    const currentEp = route.page === "episode" ? route.ep : null;
    const currentEpChanged = Boolean(currentEp && changedEps.has(currentEp));
    const shownBefore = JSON.stringify(currentEp ? S.episodes.get(currentEp) : null);
    const currentRowBefore = currentEp ? rowById(currentEp) : null;
    const prevMetaJson = JSON.stringify({
      title: prevSeries?.title,
      format: prevSeries?.format,
      rhythm: prevSeries?.rhythm,
    });

    // Background fetch everything needed BEFORE touching any DOM.
    const fetches = [
      api(`/api/series?${query({ project: projectId })}`),
      api(`/api/tree?${query({ project: projectId })}`),
    ];
    if (currentEp && currentEpChanged) {
      fetches.push(api(`/api/episode?${query({ project: projectId, ep: currentEp })}`).catch(() => null));
    }
    const [series, tree, freshEp] = await Promise.all(fetches);
    if (S.project !== projectId || sequence !== S.projectSequence) return;
    // If the user navigated while requests were in flight, let the new route render cleanly.
    const activeRoute = parseRoute(location.hash);
    if (activeRoute.page !== route.page || activeRoute.ep !== route.ep || activeRoute.view !== route.view) {
      S.series = series;
      S.tree = tree;
      S.files = flatten(tree.tree);
      for (const ep of changedEps) S.episodes.delete(ep);
      if (currentEp && freshEp) S.episodes.set(currentEp, freshEp);
      return;
    }

    S.series = series;
    S.tree = tree;
    S.files = flatten(tree.tree);
    for (const ep of changedEps) S.episodes.delete(ep);
    if (currentEp && freshEp) S.episodes.set(currentEp, freshEp);

    if (route.page === "episode" && currentEp) {
      const currentRowAfter = rowById(currentEp);
      const nextMetaJson = JSON.stringify({
        title: series?.title,
        format: series?.format,
        rhythm: series?.rhythm,
      });
      const rowChanged = JSON.stringify(currentRowBefore) !== JSON.stringify(currentRowAfter);
      // A render drops working files into the folder for minutes: only 概况 lists files, and only
      // a document shown as written can change without its parsed form changing.
      const shownSame = currentEpChanged && Boolean(freshEp) && !(route.view === "" && viewEpisode(currentRowAfter, freshEp) !== S.homeHtml) && !$("#view [data-raw]")
        && JSON.stringify(freshEp) === shownBefore;
      if ((!currentEpChanged || shownSame) && !rowChanged && prevMetaJson === nextMetaJson) {
        // Nothing on this page changed: zero DOM mutation on the active episode view.
        showSyncHint("已同步");
        return;
      }
      await render({ silent: true });
      showSyncHint("已同步");
      return;
    }

    if (route.page === "file") {
      const filePath = route.q.get("path") || "";
      const host = $("[data-raw]");
      if (filePath && host?.dataset.kind === "media") {
        const info = await api(`/api/media?${query({ project: projectId, path: filePath })}`);
        if (S.project !== projectId || sequence !== S.projectSequence || !host.isConnected) return;
        if ($("[src]", host)?.getAttribute("src") !== info.contentUrl) await fillRaw(S.renderSequence);
      } else if (filePath && host) {
        try {
          const savedScrollX = window.scrollX;
          const savedScrollY = window.scrollY;
          const data = await api(`/api/file?${query({ project: projectId, path: filePath })}`);
          if (S.project !== projectId || sequence !== S.projectSequence) return;
          host.replaceChildren(renderDocument(filePath, data.content));
          window.scrollTo(savedScrollX, savedScrollY);
          showSyncHint("已同步");
        } catch (_error) { /* ignore transient file read error */ }
      }
      return;
    }

    // Overview or files view. Rebuilding would load every picture again, so only when something shown is different.
    if (route.page !== "overview" || viewOverview() !== S.homeHtml) await render({ silent: true });
    showSyncHint("已同步");
  } catch (_error) {
    /* keep existing view intact on transient network failure */
  } finally {
    S.refreshInFlight = false;
  }
}

function start() {
  document.addEventListener("click", (event) => { onClick(event); });
  document.addEventListener("dblclick", onDblClick);
  document.addEventListener("keydown", onKey);
  // Some browsers press a focused button when Space comes up, whatever keydown did.
  document.addEventListener("keyup", (event) => { if (event.key === " " && playsCompare(event.target)) event.preventDefault(); });
  document.addEventListener("mouseover", onHover);
  document.addEventListener("mousemove", (event) => { if (event.target.id === "tlhit") onHover(event); });
  document.addEventListener("change", (event) => { if (event.target.id === "projectSelect") selectProject(event.target.value); });
  addEventListener("hashchange", onHashChange);
  addEventListener("resize", () => { updateScrollFades(); fitLabels(); });
  addEventListener("focus", () => { if (document.visibilityState === "visible") refreshOnReturn(); });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      startPolling();
      refreshOnReturn();
    } else {
      stopPolling();
    }
  });
  addEventListener("beforeunload", (event) => { if (S.edit?.dirty) { event.preventDefault(); event.returnValue = ""; } });
  if (typeof matchMedia === "function") matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => { if (S.theme === "auto") renderTop(parseRoute(location.hash)); });
  boot();
}

if (hasDocument && typeof window !== "undefined" && !window.__DESK_NO_START__) start();
if (typeof module !== "undefined" && module.exports) {
  module.exports = {
    S,
    abbreviateSearchWhere,
    aspectLabel,
    clock,
    context,
    creatorEditable,
    creatorProjection,
    creatorSection,
    creatorStatus,
    creatorTitle,
    diffChangedEpisodes,
    entryLocks,
    episodeDisplayTitle,
    episodeLength,
    episodeName,
    fileLabel,
    filmFacts,
    findHeadingOffset,
    formatBytes,
    formatRhythmForm,
    friendlyFailure,
    friendlyKey,
    highlight,
    hitHref,
    isEpisodeEmpty,
    keyframeCopyUnits,
    lineShot,
    lineShots,
    loadEpisode,
    loadProject,
    mediaKind,
    musicCopyUnits,
    nextFor,
    pageState,
    parseRoute,
    parseSettingKey,
    pips,
    presence,
    readJsonLines,
    refreshOnReturn,
    refreshProject,
    renderMarkdown,
    reviewNeedsAttention,
    reviewPassed,
    rhythmChecks,
    rhythmProfileRows,
    savedContentIsCurrent,
    seriesTodos,
    settingKey,
    shotSeconds,
    stageMeta,
    stageState,
    standing,
    startFrameState,
    viewBoard,
    viewEdit,
    viewEpisode,
    viewFilm,
    viewForPath,
    viewOverview,
    viewPrompts,
    viewReview,
    viewSettings,
    bindFilm,
    OWNER_SECTIONS,
    SECTION_ORDER,
  };
}
