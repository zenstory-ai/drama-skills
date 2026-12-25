#!/usr/bin/env python3
"""Read an episode's creator documents into the structures the dashboard shows.

The dashboard never parses Markdown in the browser. Everything here reads the
same documents the checker reads, with the checker's own patterns wherever one
exists, so the dashboard and ``creator_markdown_check.py`` cannot disagree
about what a shot, a reference slot or a continuity lock is.

Two documents belong to other stages: the screenplay grammar is owned by the
write stage's index builder and the cut list by the edit tool. Skills install
one at a time, so this module does not import them; it keeps a minimal reader
of each and ``tests/test_dashboard_server.py`` holds both to the canonical
parser on the same inputs.

Every reader is tolerant: a section it cannot read comes back as ``None`` with
one sentence the creator can act on, and the view falls back to the raw text.
Nothing here reads files; the server hands in text it read safely.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any, Callable, Optional


MINIMUM_PYTHON = (3, 9)
if sys.version_info < MINIMUM_PYTHON:
    raise SystemExit(
        "short-drama needs Python {}.{} or newer; this interpreter is {}.{}".format(
            *MINIMUM_PYTHON, sys.version_info.major, sys.version_info.minor
        )
    )


def _load_checker() -> ModuleType:
    path = Path(__file__).resolve().with_name("creator_markdown_check.py")
    spec = importlib.util.spec_from_file_location("creator_views_checker", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load the creator document checker: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = _load_checker()

SCREENPLAY = "剧本.md"
SETTINGS = "视觉设定.md"
STORYBOARD = "分镜.md"
IMAGE_PROMPTS = "图片提示词.md"
VIDEO_PROMPTS = "视频提示词.md"
CUT_LIST = "剪辑单.md"
CREATOR_DOCUMENTS = (SCREENPLAY, SETTINGS, STORYBOARD, IMAGE_PROMPTS, VIDEO_PROMPTS)
# Where the edit stage writes the finished film, relative to the episode.
FILM = "制作成果/成片/成片.mp4"
# Written by the edit tool's render beside the film: which cut list, which
# sources, and whether it was a partial or subtitle-free render.
RENDER_RECORD = "制作成果/成片/渲染记录.json"
# The film the latest render replaced, with the record it had; either may be absent.
PREVIOUS_FILM = "制作成果/成片/上一版成片.mp4"
PREVIOUS_RECORD = "制作成果/成片/上一版渲染记录.json"

# ------------------------------------------------------------------ shot size

# The rhythm profile's close_shot_share_min counts 近景、特写、大特写与细节镜头
# (develop's episode-architecture reference). Standalone 中近景 is its own rung,
# while compound/transition framings (e.g. 中景缓推至近景, 双人中近景缓推至近景,
# medium shot push to close-up) count as close when any rung in the shot reaches
# CLOSE_SCALES.
CLOSE_SCALES = frozenset({"近景", "特写", "大特写", "细节"})
_ZH_SCALE_RE = re.compile(
    r"大特写|近特写|细节特写|细节镜头|中近景|中全景|远景|全景|中景|近景|特写|细节"
)
_EN_SCALE_RE = re.compile(
    r"\b(?:"
    r"extreme\s+close[- ]?ups?|ecu"
    r"|medium\s+close[- ]?ups?|mcu"
    r"|close[- ]?ups?|close\s+shots?"
    r"|detail\s+shots?|insert\s+shots?"
    r"|extreme\s+wide(?:\s+shots?)?|long\s+shots?|wide\s+shots?|full\s+shots?"
    r"|medium\s+(?:wide|full)(?:\s+shots?)?|medium\s+shots?|mid\s+shots?"
    r")\b",
    re.IGNORECASE,
)
_TRANSITION_BEFORE_DETAIL_RE = re.compile(
    r"(?:推至|推进至|推到|推进到|收至|收紧至|切至|落至|落定至|拉至|移至|摇至|转至|至|到|→|->)\s*[^，。；,;]{0,12}$"
)


def _canonical_scale(token: str) -> str:
    if token in {"大特写", "中近景", "远景", "全景", "中景", "近景", "特写", "细节"}:
        return token
    if token in {"近特写", "细节特写"}:
        return "特写"
    if token == "细节镜头":
        return "细节"
    if token == "中全景":
        return "全景"
    lowered = re.sub(r"[\s-]+", " ", token.strip().casefold())
    if lowered in {"extreme close up", "extreme close ups", "extreme closeup", "extreme closeups", "ecu"}:
        return "大特写"
    if lowered in {"medium close up", "medium close ups", "medium closeup", "medium closeups", "mcu"}:
        return "中近景"
    if lowered in {"close up", "close ups", "closeup", "closeups"}:
        return "特写"
    if lowered in {"close shot", "close shots"}:
        return "近景"
    if lowered in {"detail shot", "detail shots", "insert shot", "insert shots"}:
        return "细节"
    if lowered.startswith(("medium wide", "medium full", "wide", "full")):
        return "全景"
    if lowered.startswith(("extreme wide", "long")):
        return "远景"
    if lowered.startswith(("medium", "mid")):
        return "中景"
    return ""


def shot_scales(framing: str) -> list[str]:
    """Every canonical shot-size rung named in a 景别/机位 value, in order.

    Longer words are tried first at each position, so 中近景 and 大特写 are read
    whole instead of as the 近景 or 特写 inside them, and compound transitions
    such as 中景缓推至近景 or medium shot push to close-up expose every rung
    they pass through.
    """

    text = framing or ""
    raw_matches: list[tuple[int, int, str]] = []
    for pattern in (_ZH_SCALE_RE, _EN_SCALE_RE):
        for match in pattern.finditer(text):
            raw_matches.append((match.start(), match.end(), match.group(0)))
    raw_matches.sort(key=lambda item: (item[0], -(item[1] - item[0])))

    scales: list[str] = []
    cursor = 0
    for start, end, token in raw_matches:
        if start < cursor:
            continue
        cursor = end
        if token == "细节" and scales and not _TRANSITION_BEFORE_DETAIL_RE.search(text[:start]):
            continue
        canonical = _canonical_scale(token)
        if canonical:
            scales.append(canonical)
    return scales


def shot_scale(framing: str) -> str:
    """The first canonical shot-size rung in a 景别/机位 value, or "" when none is named."""

    scales = shot_scales(framing)
    return scales[0] if scales else ""


def is_close_framing(framing: str) -> bool:
    """Whether a 景别/机位 value starts in or transitions into a CLOSE_SCALES rung."""

    return any(scale in CLOSE_SCALES for scale in shot_scales(framing))


# ------------------------------------------------------------------ screenplay

# The write stage's grammar (duration_estimate.py and the shared dialogue grammar
# the checker vendors): one scene heading per scene, one paragraph per block,
# production tags in half-width brackets.
_EPISODE = r"EP(?:[0-9]{3}|[1-9][0-9]{3,})"
# The same spelling project_tool.py's EPISODE_ID_RE enforces on 剧集/<EP>/.
EPISODE_ID_RE = re.compile(_EPISODE)
TITLE_RE = re.compile(
    r"^#[ \t\u3000]+"
    r"(?:" + _EPISODE + r"(?=$|[ \t\u3000·：:－—-]))?"
    r"(?:[ \t\u3000]*(?:分集)?剧本(?=$|[ \t\u3000·：:－—-]))?"
    r"[ \t\u3000]*(?:[·：:－—-][ \t\u3000]*)?(.*?)\r?$"
)
# Same heading grammar as the writing stage's index, season prefix included
# (`S01-EP001-SC001`), so a screenplay the index accepts never drops scenes here.
SCENE_RE = check.FULL_SCENE_HEADING_RE
TAG_RE = re.compile(r"^\[(?P<tag>VO|OS|SFX|画面文字|连续性|转场)\][ \t\u3000]*(?P<body>\S[\s\S]*)$")
VOICED_TAGS = check.VOICED_TAGS
# Field keys that look like a clock (`07:30`) are not emphasised field names.
_NOT_CLOCK_PREFIX = check._NOT_CLOCK_PREFIX


def _normalize_text(text: str) -> str:
    return str(check._normalize_text(text))


def _slice_until_h2(text: str, start: int) -> str:
    next_h2 = check.ANY_SECTION_RE.search(text, start)
    return text[start : next_h2.start() if next_h2 else len(text)]


def _speaker_cue(match: re.Match[str]) -> str:
    return match.group("cue_fw") or match.group("cue_hw") or ""


def spoken_characters(line: str) -> int:
    """The estimate's `dialogue_characters` for one line (shared dialogue grammar)."""

    return int(check.spoken_characters(line))


def _paragraphs(text: str) -> list[str]:
    """Blank-line separated blocks, headings and cast lines on their own, comments and fences dropped."""

    text = check._strip_html_comments(_normalize_text(text))
    blocks: list[str] = []
    current: list[str] = []
    seen_first_scene = False
    at_scene_head = False
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        raw = lines[index]
        index += 1
        line = raw.strip()
        if not line:
            if current:
                blocks.append("\n".join(current))
                current = []
            continue
        fence = check.fence_open(raw)
        if fence is not None:
            # A fenced example is not screenplay; the checker and the estimate skip it too.
            if current:
                blocks.append("\n".join(current))
                current = []
            while index < len(lines) and not check.fence_close(lines[index], *fence):
                index += 1
            index += 1
            continue
        if line.startswith("#"):
            if current:
                blocks.append("\n".join(current))
                current = []
            blocks.append(line)
            if re.match(r"^##(?![#])", line):
                seen_first_scene = True
                at_scene_head = True
            elif seen_first_scene:
                at_scene_head = False
            continue
        if (not seen_first_scene or at_scene_head) and check.CAST_LINE_RE.match(raw):
            if current:
                blocks.append("\n".join(current))
                current = []
            blocks.append(line)
            continue
        if seen_first_scene:
            at_scene_head = False
        current.append(line)
    if current:
        blocks.append("\n".join(current))
    return blocks


def parse_screenplay(text: str) -> dict[str, Any]:
    """Scenes with their action, dialogue and production-tag blocks, in order."""

    text = _normalize_text(text)
    # Who may speak with a plain colon is settled over the whole screenplay first:
    # the declared cast, or the names that recur (the write skill's rule).
    speakers = check.screenplay_speakers(*check.screenplay_paragraphs(text))
    title = ""
    scenes: list[dict[str, Any]] = []
    current: Optional[dict[str, Any]] = None
    at_scene_head = False
    for paragraph in _paragraphs(text):
        if paragraph.startswith("##") and not paragraph.startswith("###"):
            match = SCENE_RE.fullmatch(paragraph)
            location = match.group("location").strip() if match else ""
            time_of_day = match.group("time").strip() if match else ""
            if not match or not location or not time_of_day:
                raise ValueError(
                    f"场次标题格式不对（应为 `## EP001-SC001 内|外|内外 · 地点 · 时间`）：{paragraph}"
                )
            current = {
                "id": match.group("scene"),
                "space": match.group("space"),
                "place": location,
                "time": time_of_day,
                "blocks": [],
            }
            scenes.append(current)
            at_scene_head = True
            continue
        if re.match(r"^#[ \t\u3000]+", paragraph):
            found = TITLE_RE.match(paragraph)
            title = (found.group(1) if found else re.sub(r"^#[ \t\u3000]+", "", paragraph)).strip()
            continue
        if paragraph.startswith("#") or current is None:
            at_scene_head = False
            continue
        if at_scene_head and check.CAST_LINE_RE.match(paragraph):
            continue
        at_scene_head = False
        spoken = check.spoken_line(paragraph, speakers)
        if spoken is not None:
            voice_tag, line = spoken
            current["blocks"].append({
                "k": "line", "tag": voice_tag, "who": line.group("speaker"),
                "paren": _speaker_cue(line), "text": line.group("text").strip(),
            })
            continue
        tag = TAG_RE.fullmatch(paragraph)
        if tag:
            current["blocks"].append({"k": "tag", "tag": tag.group("tag"), "text": tag.group("body").strip()})
            continue
        current["blocks"].append({"k": "action", "text": paragraph})
    if not scenes:
        raise ValueError("没有找到 `## EP001-SC001 内 · 地点 · 时间` 这样的场次标题")
    return {"title": title, "scenes": scenes}


def voice_share(script: dict[str, Any]) -> dict[str, int]:
    """Spoken characters overall and in [VO]; [OS] is dialogue, not voice-over."""

    spoken = voiced = 0
    for scene in script["scenes"]:
        for block in scene["blocks"]:
            if block["k"] != "line":
                continue
            count = spoken_characters(block["text"])
            spoken += count
            if block["tag"] == "VO":
                voiced += count
    return {"spoken": spoken, "vo": voiced}


# ------------------------------------------------------------------ visual settings

_FIELD_KEY_HEAD = (
    rf"(?:"
    rf"\*\*\*{_NOT_CLOCK_PREFIX}{check._STAR_KEY_CHARS}[ \t\u3000]*[：:][ \t\u3000]*\*\*\*"
    rf"|___{_NOT_CLOCK_PREFIX}{check._UNDER_KEY_CHARS}[ \t\u3000]*[：:][ \t\u3000]*___"
    rf"|\*\*{_NOT_CLOCK_PREFIX}{check._STAR_KEY_CHARS}[ \t\u3000]*[：:][ \t\u3000]*\*\*"
    rf"|__{_NOT_CLOCK_PREFIX}{check._UNDER_KEY_CHARS}[ \t\u3000]*[：:][ \t\u3000]*__"
    rf"|\*{_NOT_CLOCK_PREFIX}{check._STAR_KEY_CHARS}[ \t\u3000]*[：:][ \t\u3000]*\*"
    rf"|_{_NOT_CLOCK_PREFIX}{check._UNDER_KEY_CHARS}[ \t\u3000]*[：:][ \t\u3000]*_"
    rf"|{check._NOT_EMPH_CLOCK_PREFIX}{check._PLAIN_KEY_CHARS}[ \t\u3000]*[：:]"
    rf")"
)
FIELD_RE = check.FIELD_LINE_RE
EMPTY_FIELD_STUB_RE = re.compile(
    r"^[ \t\u3000]*[-*+][ \t\u3000]+[^：:\r\n]{1,32}[：:][ \t\u3000]*$"
)
LOOSE_BULLET_RE = re.compile(r"^[ \t\u3000]*[-*+][ \t\u3000]+(.+)$")
LOCK_HEAD_RE = re.compile(
    rf"^[ \t\u3000]*[-*+][ \t\u3000]+{check._emph_field_head('连戏锁')}[ \t\u3000]*"
    r"(LOCK-[A-Z0-9-]+)《([^》\n]+)》",
    re.MULTILINE,
)
OVERLAY_ONLY = "只在后期叠加"


def _strip_emphasis(key: str) -> str:
    return str(check._strip_key_emphasis(key))


def parse_settings(text: str) -> dict[str, Any]:
    text = check._strip_html_comments(_normalize_text(text))
    errors: list[str] = []
    entries = {(entry.category, entry.name): entry for entry in check._visual_entries(text, errors)}
    locks = {lock.lock_id: lock for lock in check._continuity_locks(text, errors)}
    heads = list(check.VISUAL_SETTING_HEADING_RE.finditer(text))
    preamble = _slice_until_h2(text, 0)
    meta = {_strip_emphasis(key): value.strip() for key, value in FIELD_RE.findall(preamble)}
    era_parts = [part.strip() for part in meta.get("时代背景", "").split("；") if part.strip()]
    facets: list[dict[str, str]] = []
    for part in era_parts[1:]:
        key, sep, value = part.partition("：")
        if not sep:
            key, _, value = part.partition(":")
        facets.append({"k": _strip_emphasis(key), "v": value.strip().rstrip("。")})
    era = {"period": era_parts[0] if era_parts else "", "facets": facets}
    items = []
    for head in heads:
        body = _slice_until_h2(text, head.end())
        category, name = head.group(1), head.group(2).strip()
        entry = entries.get((category, name))
        fields = {_strip_emphasis(key): value.strip() for key, value in FIELD_RE.findall(body)}
        loose: list[str] = []
        for line in body.splitlines():
            bullet = LOOSE_BULLET_RE.match(line)
            if (
                bullet
                and not FIELD_RE.match(line)
                and not EMPTY_FIELD_STUB_RE.match(line)
                and not check.LOCK_LINE_RE.match(line)
                and not check.SCREEN_NAME_LINE_RE.match(line)
                and not check.ROLE_VOICE_LINE_RE.match(line)
            ):
                loose.append(bullet.group(1).strip())
        entry_locks: list[dict[str, Any]] = []
        for named in LOCK_HEAD_RE.finditer(body):
            if named.group(1) in locks:
                found = locks[named.group(1)]
                entry_locks.append({
                    "id": found.lock_id,
                    "name": named.group(2),
                    "surface": found.surface,
                    "shots": list(found.shots),
                    "images": list(found.images),
                })
        lock = entry_locks[0] if entry_locks else None
        designators = list(entry.designators) if entry else []
        items.append({
            "cat": category,
            "name": name,
            "designators": [item for item in designators if item != name],
            "desc": loose,
            "fields": {k: v for k, v in fields.items() if k not in ("连戏锁", "提示词名称")},
            "lock": lock,
            "locks": entry_locks,
            "overlay": OVERLAY_ONLY in body,
        })
    if not items:
        raise ValueError("没有找到 `## 人物 · 名称` 这样的设定条目")
    return {"form": meta.get("制作形态", "").rstrip("。"), "era": era, "items": items}


parse_visual_settings = parse_settings


# ------------------------------------------------------------------ storyboard

SHOT_TITLE_RE = re.compile(r"^##[ \t\u3000]+\S+[ \t\u3000]*·[ \t\u3000]*([^\r\n]+)\r?$", re.MULTILINE)
NOTE_RE = re.compile(r"^> ([^\r\n]+)\r?$", re.MULTILINE)
BLOCKING_HEADING_RE = re.compile(
    r"^场景站位[ \t\u3000]*·[ \t\u3000]*(\S+?)(?:[ \t\u3000]*·[ \t\u3000]*(.+))?$"
)
BULLET_FIELD_RE = FIELD_RE
REF_STATES = {
    "t2v": "文生视频（不用参考图）",
    "pending": "待补参考图",
    "bound": "已写参考图",
    "none": "未写参考图",
}


def _number(identifier: str) -> str:
    found = re.search(r"(\d+)$", identifier)
    return found.group(1) if found else identifier


def _slots(value: str) -> list[dict[str, Any]]:
    # The checker's own slot punctuation reading, so a declaration it accepts
    # in halfwidth form is shown as bound, not as "no reference written".
    value = check.canonical_slot_punctuation(value)
    slots: list[dict[str, Any]] = []
    for match in check.REF_RE.finditer(value):
        slots.append({
            "kind": "REF", "id": match.group(1), "order": int(match.group(2)),
            "path": match.group(3), "name": match.group(4), "use": (match.group(5) or "").strip(),
        })
    for match in check.PLAN_RE.finditer(value):
        slots.append({
            "kind": "PLAN", "id": match.group(1), "order": int(match.group(2)),
            "target": match.group(3), "name": match.group(4), "use": (match.group(5) or "").strip(),
        })
    return sorted(slots, key=lambda slot: slot["order"])


def _ref_state(value: str, slots: list[dict[str, Any]]) -> str:
    if check._has_pending_references(value):
        return "pending"
    if check._is_explicit_text_to_video(value) or check._is_none(value):
        return "t2v"
    return "bound" if slots else "none"


def parse_storyboard(text: str) -> dict[str, Any]:
    text = check._strip_html_comments(_normalize_text(text), preserve_copyable=True)
    head = _slice_until_h2(text, 0)
    note = NOTE_RE.search(head)
    shots = []
    for shot_id, section in check._sections(text, "SHOT").items():
        fields = check._fields(section, owner=shot_id, errors=[])
        title = SHOT_TITLE_RE.search(section)
        framing = fields.get("景别/机位", "")
        move = fields.get("运镜", "")
        scales = shot_scales(framing)
        scale = scales[0] if scales else ""
        reference = fields.get("输入参考图", "")
        slots = _slots(reference)
        source_scenes = check.leading_source_scenes(check._plain(fields.get("来源", "")))
        basis_text = fields.get("出场设定", "").split(check.OFFSCREEN_PREFIX)[0]
        seconds = check._declared_seconds(fields.get("时长", ""))
        shots.append({
            "id": shot_id,
            "n": _number(shot_id),
            "title": title.group(1).strip() if title else "",
            "scene": source_scenes[0] if source_scenes else "",
            "sec": seconds if seconds is not None else 0,
            "secDeclared": seconds is not None,
            "purpose": fields.get("目的", ""),
            "framing": framing,
            "scale": scale,
            "close": any(item in CLOSE_SCALES for item in scales),
            "move": move,
            "moveKind": re.split(r"[；;，,]", move)[0].strip(),
            "start": fields.get("起点", ""),
            "action": fields.get("动作", ""),
            "end": fields.get("终点", ""),
            "sound": fields.get("声音", ""),
            "screenText": fields.get("画面文字", ""),
            # `无` / `无（…）` read by the checker's none rule, not by a 「starts
            # with 无」 test that would also drop 「无人机掠过楼顶」.
            "hasScreenText": bool(fields.get("画面文字", "").strip())
            and not check._is_none(fields.get("画面文字", "")),
            "imgs": [
                {"id": ident, "name": name, "ctl": control}
                for ident, name, control in check.IMG_RE.findall(fields.get("图片提示词项", ""))
            ],
            "refs": slots,
            "refState": _ref_state(reference, slots),
            "refLabel": REF_STATES[_ref_state(reference, slots)],
            "basis": [
                {"cat": category, "name": name, "ctl": control}
                for category, name, control in check.VISUAL_BASIS_ENTRY_RE.findall(basis_text)
            ],
            "keyframe": check._copyable_prompt(section, "首帧提示词") or "",
            "closing_keyframe": check._copyable_prompt(section, "尾帧提示词") or "",
        })
    if not shots:
        raise ValueError("没有找到 `## SHOT-EP001-001 · 标题` 这样的镜头")
    return {
        "note": note.group(1).strip() if note else "",
        "blocking": parse_scene_blocking(text),
        "shots": shots,
    }


def parse_scene_blocking(text: str) -> list[dict[str, Any]]:
    """`## 场景站位 · <scene> · <place>` blocks: the staging every shot of a scene inherits."""

    text = check._strip_html_comments(_normalize_text(text), preserve_copyable=True)
    blocks = []
    for section in re.split(r"(?m)^##[ \t\u3000]+", text)[1:]:
        heading, _, body = section.partition("\n")
        match = BLOCKING_HEADING_RE.fullmatch(heading.strip())
        if not match:
            continue
        blocks.append({
            "scene": match.group(1),
            "place": (match.group(2) or "").strip(),
            "rows": [
                [_strip_emphasis(key), value.strip()]
                for key, value in BULLET_FIELD_RE.findall(body)
            ],
        })
    return blocks


def start_frame(shot: dict[str, Any]) -> Optional[str]:
    """The one picture a shot binds as its first frame, if any."""

    for slot in shot["refs"]:
        if slot["kind"] == "REF" and slot["use"] == "起始帧":
            return str(slot["path"])
    return None


# ------------------------------------------------------------------ prompts

IMG_HEADING_RE = re.compile(
    r"^##[ \t\u3000]+(IMG-[A-Z0-9-]+)" + check.TITLE_SEPARATOR + r"([^\n]+?)[ \t\u3000]*$",
    re.MULTILINE,
)


def parse_image_prompts(text: str) -> list[dict[str, Any]]:
    text = check._strip_html_comments(_normalize_text(text), preserve_copyable=True)
    parts = list(IMG_HEADING_RE.finditer(text))
    prompts = []
    for match in parts:
        section = match.group(0) + _slice_until_h2(text, match.end())
        fields = check._fields(section, owner=match.group(1), errors=[])
        prompts.append({
            "id": match.group(1), "title": match.group(2).strip(),
            "use": fields.get("用途", ""), "ref": fields.get("参考", ""),
            "prompt": check._copyable_prompt(section) or "",
        })
    if not prompts:
        if re.search(r"^#{2,4}[ \t\u3000]*IMG(?:-|\b)", text, re.MULTILINE):
            raise ValueError("没有找到 `## IMG-… · 标题` 这样的图片提示词条目")
        return []
    return prompts


def parse_video_prompts(text: str) -> list[dict[str, Any]]:
    text = check._strip_html_comments(_normalize_text(text), preserve_copyable=True)
    prompts = []
    for motion_id, section in check._sections(text, "MOTION").items():
        fields = check._fields(section, owner=motion_id, errors=[])
        title = SHOT_TITLE_RE.search(section)
        shot = re.search(r"SHOT-[A-Z0-9-]+", fields.get("分镜", ""))
        prompts.append({
            "id": motion_id,
            "n": _number(motion_id),
            "title": title.group(1).strip() if title else "",
            "shot": shot.group(0) if shot else "",
            "sec": check._declared_seconds(fields.get("时长", "")) or 0,
            "mode": fields.get("生成方式", ""),
            "chain": fields.get("动作过程", ""),
            "refs": _slots(fields.get("输入参考图", "")),
            "prompt": check._copyable_prompt(section) or "",
        })
    if not prompts:
        raise ValueError("没有找到 `## MOTION-… · 标题` 这样的视频提示词条目")
    return prompts


def parse_video_groups(text: str) -> list[dict[str, Any]]:
    """`GROUP-...` delivery groups: one submitted body standing for several MOTIONs."""

    text = check._strip_html_comments(_normalize_text(text), preserve_copyable=True)
    groups = []
    for group_id, section in check._sections(text, "GROUP").items():
        fields = check._fields(section, owner=group_id, errors=[])
        title = SHOT_TITLE_RE.search(section)
        group: dict[str, Any] = {
            "id": group_id,
            "n": _number(group_id),
            "title": title.group(1).strip() if title else "",
            "members": check._group_members(fields.get("成员", "")),
            "sec": check._declared_seconds(fields.get("时长", "")) or 0,
            "prompt": check._copyable_prompt(section) or "",
        }
        slots = _slots(fields.get("输入参考图", ""))
        if slots:
            group["refs"] = slots
        groups.append(group)
    return groups


def parse_music_prompts(text: str) -> list[dict[str, Any]]:
    """`MUSIC-...` music / BGM prompt entries in 视频提示词.md, if any."""

    text = check._strip_html_comments(_normalize_text(text), preserve_copyable=True)
    entries = []
    for music_id, section in check._sections(text, "MUSIC").items():
        fields = check._fields(section, owner=music_id, errors=[])
        title = SHOT_TITLE_RE.search(section)
        entries.append({
            "id": music_id,
            "n": _number(music_id),
            "title": title.group(1).strip() if title else "",
            "use": fields.get("用途", "") or fields.get("剧情作用", ""),
            "range": fields.get("区间", "") or fields.get("铺乐区间", "") or fields.get("适用范围", ""),
            "mood": fields.get("情绪与乐器", "") or fields.get("情绪", "") or fields.get("情绪起伏", ""),
            "style": fields.get("风格", ""),
            "instruments": fields.get("乐器", ""),
            "tempo": fields.get("节奏", ""),
            "avoid": fields.get("禁用", ""),
            "notes": fields.get("备注", ""),
            "sec": check._declared_seconds(fields.get("时长", "")) or 0,
            "prompt": check._copyable_prompt(section) or "",
        })
    return entries


def usable_groups(
    text: Optional[str], problems: list[str], documents: Optional[dict[str, Optional[str]]] = None
) -> list[dict[str, Any]]:
    """The groups the copy queue may fold their members into.

    The checker runs over the documents in hand; a group stands in for its
    members only when it reports nothing about the group, its member MOTIONs or
    their shots. Anything else keeps the members as separate cards with a
    notice, so a malformed group never hides, reorders or misstates a prompt.
    """
    if not text:
        return []
    text = _normalize_text(text)
    clean_text = check._strip_html_comments(text, preserve_copyable=True)
    normalized_docs = {
        name: _normalize_text(val) if val is not None else None
        for name, val in (documents or {}).items()
    }
    documents = {**normalized_docs, VIDEO_PROMPTS: text}
    findings = check.validate_documents(
        {name: documents.get(name) for name in check.REQUIRED_DOCUMENTS}, None, partial=True
    )
    motions = check._sections(clean_text, "MOTION")
    shot_of = {
        motion_id: check._plain(check._fields(body, owner=motion_id, errors=[]).get("分镜", ""))
        for motion_id, body in motions.items()
    }
    # Every checker finding opens with its owner -- an entry id or a document
    # name -- and names the other entries it touches by id. A finding owned by
    # the storyboard or the video prompts as a whole that names no entry
    # (unpaired shots, repeated headings) can be about any group's members.
    subjects = [check.finding_subjects(finding) for finding in findings]
    whole = [
        finding
        for finding, about_ids in zip(findings, subjects)
        if check.finding_owner(finding) in check.WHOLE_DOCUMENT_OWNERS
        and about_ids == {check.finding_owner(finding)}
    ]
    board = documents.get(STORYBOARD)
    shots = (
        set(check._sections(check._strip_html_comments(board, preserve_copyable=True), "SHOT"))
        if board
        else None
    )
    ids = check._titled_headings(clean_text, "GROUP")[0]
    usable = []
    for group in parse_video_groups(clean_text):
        if whole:
            problems.append(f"{VIDEO_PROMPTS}：{group['id']} 未并入复制队列（{whole[0]}），按逐镜显示")
            continue
        # The copy queue follows the MOTION order of this document; a group can
        # take its members' place only if they sit there consecutively, in order,
        # whether or not a storyboard is around to say the same.
        order = list(motions)
        places = [order.index(m) for m in group["members"] if m in order]
        if places and len(places) == len(group["members"]) and places != list(
            range(places[0], places[0] + len(places))
        ):
            problems.append(
                f"{VIDEO_PROMPTS}：{group['id']} 的成员在视频提示词里不相邻或顺序不对，按逐镜显示"
            )
            continue
        unshot = [m for m in group["members"] if shots is not None and shot_of.get(m) not in shots]
        if unshot:
            problems.append(
                f"{VIDEO_PROMPTS}：{group['id']} 的成员 {'、'.join(unshot)} 在分镜里没有对应镜头，按逐镜显示"
            )
            continue
        if ids.count(group["id"]) > 1:
            problems.append(f"{VIDEO_PROMPTS}：{group['id']} 标题重复，按逐镜显示")
            continue
        # The partial check above allows 待补参考图 while documents are still
        # being written, but a group still waiting for pictures is not a body
        # anyone can submit, so its members stay as separate cards.
        group_fields = check._fields(
            check._sections(clean_text, "GROUP").get(group["id"], ""), owner=group["id"], errors=[]
        )
        if check._has_pending_references(group_fields.get("输入参考图", "")):
            problems.append(f"{VIDEO_PROMPTS}：{group['id']} 仍有待补参考图，按逐镜显示")
            continue
        names = {group["id"], *group["members"], *(shot_of.get(m, "") for m in group["members"])} - {""}
        about = [finding for finding, about_ids in zip(findings, subjects) if about_ids & names]
        if about or not group["members"]:
            detail = about[0] if about else "没有成员"
            problems.append(f"{VIDEO_PROMPTS}：{group['id']} 未并入复制队列（{detail}），按逐镜显示")
            continue
        usable.append(group)
    return usable


# ------------------------------------------------------------------ cut list

# The edit stage's grammar (short-drama-edit/scripts/edit_tool.py). Only reading:
# the edit tool is the one that refuses a malformed cut list.
CUT_HEADING_RE = re.compile(r"^##[ \t\u3000]+(CUT-[^\s·]+)[ \t\u3000]*(?:·[ \t\u3000]*(.*))?\r?$")
CUT_FIELD_RE = re.compile(
    rf"^[ \t\u3000]*[-*+][ \t\u3000]+({_FIELD_KEY_HEAD})[ \t\u3000]*(.*)$"
)
PICTURE_KEYS = {"亮度": "brightness", "饱和": "saturation", "色温": "warmth"}
PICTURE_TERM_RE = re.compile(r"(亮度|饱和|色温)\s*([+-]?[0-9]*\.?[0-9]+)")
PICTURE_RANGES = {"brightness": (-0.25, 0.25), "saturation": (0.0, 2.0), "warmth": (-30.0, 30.0)}
STILL_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
SOURCE_RE = re.compile(r"^((?:GROUP|MOTION|SHOT|IMG)-\S+)\s*·\s*(.+?)\s*$")
MOVE_RE = re.compile(r"^(推近|拉远|左移|右移|上移|下移)\s*([0-9]+)\s*[%％]$")
MOVE_RATE_RE = re.compile(r"^(推近|拉远|左移|右移|上移|下移)\s*([0-9]+(?:\.[0-9]+)?)\s*[%％]\s*[/／]\s*秒$")
MOVE_RANGE_PERCENT = (1, 30)
MOVE_RANGE_RATE = (0.1, 10.0)
BED_RE = re.compile(r"^\s*(?:(-?[0-9]+(?:\.[0-9]+)?)\s+)?(.+?)\s*$")
VOICE_RE = re.compile(r"^\s*(-?[0-9]+(?:\.[0-9]+)?)\s+(.+?)\s*$")
CLIP_SOUND_RE = re.compile(r"^(增益|提前|延后)\s*[：:]?\s*([+-]?[0-9]+(?:\.[0-9]+)?)\s*(dB|秒|s)?$", re.I)
CLIP_GAIN_RANGE_DB = (-40.0, 6.0)
BED_FADE = 0.3
# BEGIN SHARED: time_range
# A time range in 剪辑单.md: any dash an input method produces (`-–—－−~～`)
# separates the two seconds, and each side is one plain decimal -- `2`, `0.5`
# or `.5` -- so `1..5` is refused instead of crashing float().
RANGE_DASH = r"[-–—－−~～]"
SECONDS = r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
_INLINE_CUE_RE = re.compile(rf"^\s*({SECONDS})\s*{RANGE_DASH}\s*({SECONDS})\s+(.+?)\s*$")


def inline_subtitle_timing(value: str) -> tuple[float, float, str] | None:
    """`0.20-1.40 台词` on an unnumbered `字幕：` line -> (start, end, text).

    Both ends must be written as decimals: a line of dialogue that opens with a
    range -- `3-5 天内交货`, `3.5-5 折` -- is dialogue, not timing.
    """
    found = _INLINE_CUE_RE.match(value)
    if found is None or "." not in found.group(1) or "." not in found.group(2):
        return None
    return float(found.group(1)), float(found.group(2)), found.group(3)
# END SHARED: time_range
# The edit tool's own time-range grammar (same shared region), so a time the
# edit tool accepts is shown and one it refuses (`0.5.1`, `1..5`) is not read.
_SECONDS = rf"({SECONDS})"
WINDOW_RE = re.compile(rf"^\s*{_SECONDS}\s*{RANGE_DASH}\s*{_SECONDS}\s*$")
CUE_RE = re.compile(rf"^\s*{_SECONDS}\s*{RANGE_DASH}\s*{_SECONDS}\s+(.+?)\s*$")
KEYWORDS_RE = re.compile(r"[（(]重点[：:]\s*(.+?)\s*[）)]\s*$")
SCREEN_TEXT_STYLES = ("卡片", "系统面板", "任务面板", "角标", "字卡", "字卡左", "字卡右")
SCREEN_TEXT_RE = re.compile(
    rf"^\s*{_SECONDS}\s*{RANGE_DASH}\s*{_SECONDS}\s+(" + "|".join(SCREEN_TEXT_STYLES) + r")\s+(.+?)\s*$"
)
COUNTDOWN_RE = re.compile(r"[（(]倒计时[：:]\s*([0-9]+(?:\.[0-9]+)?|接续)\s*[）)]\s*$")
RARITY_RE = re.compile(r"[（(](传说|史诗|稀有)[）)]$")
COUNTDOWN_STYLES = ("任务面板", "角标")
RARITY_STYLES = ("系统面板", "任务面板")
CUE_OVERLAP = 0.005
OPTIONS_RE = re.compile(
    r"[（(]\s*((?:(?:起点|增益|淡入|淡出)[：:]|叠音(?=\s*(?:[；;）)]|$)))[^（）()]*)[）)]\s*$"
)
OPTION_RE = re.compile(r"^(起点|增益|淡入|淡出)[：:]\s*([+-]?[0-9]+(?:\.[0-9]+)?)\s*(dB)?$", re.I)
# Fields a cut writes once, so without a number.
SINGLE_FIELD_NUMBERED_RE = re.compile(
    r"^(?:来源|入点|出点|时长|取舍|重放|声音|原声|画面|字幕时间|运镜|环境声)\s*\d+$"
)
NUMBERED_RE = {
    "字幕": re.compile(r"^字幕(?:\s*(\d+))?$"),
    "画面文字": re.compile(r"^画面文字(?:\s*(\d+))?$"),
    "音效": re.compile(r"^音效(?:\s*(\d+))?$"),
    "配音": re.compile(r"^配音(?:\s*(\d+))?$"),
}


# BEGIN SHARED: delivery_spec
# The 交付规格 lines of 剪辑单.md, read the same way by the edit tool (which
# renders from them and refuses what it cannot read) and the dashboard (which
# shows them and leaves an unreadable value blank). Each reader raises
# ValueError with the creator-facing reason; the caller decides what to do.
GRAIN_LIMIT = 20.0
LOUDNESS_RANGE_LUFS = (-70.0, -5.0)
TRUE_PEAK_RANGE_DBTP = (-9.0, 0.0)
END_FADE_LIMIT = 5.0
_MINUS_SIGNS = str.maketrans({"−": "-", "－": "-", "﹣": "-", "＋": "+"})
_SPEC_SECONDS = re.compile(r"(?:约|大约)?\s*([0-9]+(?:\.[0-9]+)?)\s*(?:s|秒|sec)?", re.I)
_SPEC_MINUTES = re.compile(
    r"(?:约|大约)?\s*([0-9]+)\s*(?:分钟?|min)\s*(?:([0-9]+(?:\.[0-9]+)?)\s*(?:s|秒)?)?", re.I
)
_SPEC_CLOCK = re.compile(r"(?:约|大约)?\s*([0-9]+)[:：]([0-5][0-9](?:\.[0-9]+)?)")
_SPEC_NUMBER = r"[+-]?[0-9]+(?:\.[0-9]+)?"
# A unit is followed by anything but another Latin letter: `-1 dBTP上限` reads,
# `\b` would not (a CJK character is a word character to `re`). A `± 1`
# tolerance after the target is allowed and not used.
_UNIT_END = r"(?![A-Za-z])"
_TOLERANCE = r"(?:\s*±\s*[0-9]+(?:\.[0-9]+)?)?"


def strip_parentheticals(value: str) -> str:
    """The text outside （…） / (…) notes, nested brackets included."""
    out: list[str] = []
    depth = 0
    for ch in value:
        if ch in {"（", "("}:
            depth += 1
        elif ch in {"）", ")"} and depth > 0:
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def spec_value(value: str) -> str:
    """A delivery value with its notes removed and every minus sign made ASCII."""
    return strip_parentheticals(value).translate(_MINUS_SIGNS).strip()


def clip_sound_text(value: str) -> str:
    """A cut's 「原声」 without its （…） remarks and closing 。; 「保留原声」 is 「保留」.

    A remark that states a setting stays, so 「保留（增益：-6）」 is refused, not
    played at full level.
    """
    setting = r"(?:增益|提前|延后)\s*[：:]?\s*(?:大?约)?\s*[+-]?\.?[0-9]"
    text, bare = value.translate(_MINUS_SIGNS), spec_value(value)
    if len(re.findall(setting, text)) != len(re.findall(setting, bare)):
        return text.strip()
    bare = bare.rstrip("；;。 　")
    return "保留" if bare == "保留原声" else bare


def parse_spec_seconds(value: str) -> float:
    """`90`, `90 秒`, `约 90s`, `1分30秒`, `1:30` -> seconds; anything else is refused."""
    text = spec_value(value)
    found = _SPEC_SECONDS.fullmatch(text)
    if found:
        return float(found.group(1))
    found = _SPEC_MINUTES.fullmatch(text)
    if found:
        return int(found.group(1)) * 60 + float(found.group(2) or 0)
    found = _SPEC_CLOCK.fullmatch(text)
    if found:
        return int(found.group(1)) * 60 + float(found.group(2))
    raise ValueError(
        f"看不懂成片目标时长「{value.strip()}」；写成秒数（如 90 秒）、分秒（如 1分30秒）或 1:30"
    )


def _search_first(pattern: str, texts: tuple[str, ...]) -> re.Match[str] | None:
    for text in texts:
        found = re.search(pattern, text, re.I)
        if found:
            return found
    return None


def read_delivery_field(name: str, value: str) -> dict[str, Any]:
    """What one 交付规格 field sets: keys among target / lufs / true_peak / burn /
    grain / shot_match / end_fade / frame / fps. An unrelated field sets nothing."""
    if name == "成片目标时长":
        return {"target": parse_spec_seconds(value)}
    if name == "交付响度":
        value = value.translate(_MINUS_SIGNS)
        # Body text first: a number in a （…） note is a remark, not the target.
        texts = (strip_parentheticals(value), value)
        found: dict[str, Any] = {}
        peak = _search_first(rf"({_SPEC_NUMBER}){_TOLERANCE}\s*dBTP{_UNIT_END}", texts)
        if peak:
            parsed_peak = float(peak.group(1))
            low, high = TRUE_PEAK_RANGE_DBTP
            if not low <= parsed_peak <= high:
                raise ValueError(
                    f"交付响度的真峰 {parsed_peak:g} dBTP 超出允许范围（{low:g} 到 {high:g} dBTP）"
                )
            found["true_peak"] = parsed_peak
        lufs = _search_first(rf"({_SPEC_NUMBER}){_TOLERANCE}\s*LUFS{_UNIT_END}", texts)
        if lufs:
            loudness = float(lufs.group(1))
        else:
            outside = re.sub(
                rf"{_SPEC_NUMBER}{_TOLERANCE}\s*dBTP{_UNIT_END}", " ", texts[0], flags=re.I
            )
            bare = re.search(_SPEC_NUMBER, outside)
            if bare is None:
                raise ValueError(f"看不懂交付响度「{value.strip()}」；写成如 -16 LUFS")
            loudness = float(bare.group(0))
        low, high = LOUDNESS_RANGE_LUFS
        if not low <= loudness <= high:
            raise ValueError(
                f"交付响度 {loudness:g} LUFS 超出 {low:g} 到 {high:g} LUFS；检查负号是否写对"
            )
        found["lufs"] = loudness
        return found
    if name == "字幕":
        return {"burn": spec_value(value) != "无" and "不烧" not in value}
    if name == "颗粒":
        if spec_value(value) in {"无", "不加"}:
            return {"grain": None}
        amount_text = re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", spec_value(value))
        if amount_text is None:
            raise ValueError(f"看不懂颗粒「{value.strip()}」；写 0–{GRAIN_LIMIT:g} 的数字或「无」")
        amount = float(amount_text.group(0))
        if not 0.0 <= amount <= GRAIN_LIMIT:
            raise ValueError(
                f"颗粒 {amount} 超出 0–{GRAIN_LIMIT:g}；这一档以上不再像胶片，像信号故障"
            )
        return {"grain": amount or None}
    if name == "片尾淡出":
        stated = spec_value(value).rstrip("。 　")
        if stated in {"无", "不加", "不淡出"}:
            return {"end_fade": None}
        try:
            fade = parse_spec_seconds(stated)
        except ValueError:
            raise ValueError(f"看不懂片尾淡出「{value.strip()}」；写秒数（如 0.80 秒）或「无」") from None
        if not 0.0 <= fade <= END_FADE_LIMIT:
            raise ValueError(f"片尾淡出 {fade:g} 秒超出 0–{END_FADE_LIMIT:g} 秒")
        return {"end_fade": fade or None}
    if name == "接镜匹配":
        switch = re.split(r"[，,。；;\s]", spec_value(value), maxsplit=1)[0]
        if switch in {"无", "关", "关闭", "关掉", "不开", "不做", "不用", "不需要"}:
            return {"shot_match": False}
        if switch in {"开", "开启", "启用", "是", "做", "默认", "默认开启", "自动", "自动接镜"}:
            return {"shot_match": True}
        raise ValueError(f"看不懂接镜匹配「{value.strip()}」；关闭写「无」，开启写「开」或不写这一行")
    if name == "画幅与帧率":
        result: dict[str, Any] = {}
        size = re.search(r"([0-9]{2,5})\s*[×xX*]\s*([0-9]{2,5})", value)
        if size:
            width, height = int(size.group(1)), int(size.group(2))
            if width <= 0 or height <= 0:
                raise ValueError(f"画幅「{size.group(0)}」的宽高必须大于 0")
            result["frame"] = (width, height)
        rate = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(?:fps|帧)", value, re.I)
        if rate:
            fps = float(rate.group(1))
            if fps <= 0:
                raise ValueError(f"帧率「{rate.group(0)}」必须大于 0")
            result["fps"] = fps
        if not result:
            raise ValueError(f"看不懂画幅与帧率「{value.strip()}」；写成如 1080×1920 · 24fps")
        return result
    return {}
# END SHARED: delivery_spec


def _delivery(lines: list[str], warnings: Optional[list[str]] = None) -> dict[str, Any]:
    """The 交付规格 as the edit tool reads it (same shared reader); a value the
    edit tool would refuse is left blank and reported instead of guessed."""
    delivery: dict[str, Any] = {
        "target": None,
        "lufs": None,
        "burn": True,
        "frame": None,
        "fps": None,
        "grain": None,
        # The edit tool matches shots within a scene unless 「接镜匹配：无」.
        "shot_match": True,
        "end_fade": None,
    }
    keys = set(delivery)
    for raw in lines:
        match = CUT_FIELD_RE.match(raw)
        if not match:
            continue
        name = _strip_emphasis(match.group(1))
        try:
            found = read_delivery_field(name, match.group(2).strip())
        except ValueError as exc:
            if warnings is not None:
                warnings.append(f"{CUT_LIST}：{exc}")
            if name == "接镜匹配":
                delivery["shot_match"] = None
            continue
        for key, value in found.items():
            if key in keys:
                delivery[key] = list(value) if key == "frame" else value
    return delivery


def _entries(fields: dict[str, str], label: str, unread: Optional[list[str]] = None) -> tuple[bool, list[str]]:
    """One kind of field, written once plain or as 「<label> 1..N」, in order.

    Returns whether the numbered form was used, and the values.
    """

    numbered: list[tuple[int, str]] = []
    plain: Optional[str] = None
    for key, value in fields.items():
        match = NUMBERED_RE[label].match(key)
        if not match:
            continue
        if match.group(1) is None:
            plain = value
        else:
            numbered.append((int(match.group(1)), value))
    if numbered:
        numbered.sort()
        if unread is not None and (
            plain is not None or [number for number, _ in numbered] != list(range(1, len(numbered) + 1))
        ):
            unread.append(label)
        return True, [value for _, value in numbered]
    return False, [] if plain is None else [plain]


def _subtitles(fields: dict[str, str], unread: Optional[list[str]] = None) -> list[dict[str, Any]]:
    def refuse(name: str) -> None:
        if unread is not None:
            unread.append(name)

    def keywords(value: str) -> tuple[str, list[str]]:
        marked = KEYWORDS_RE.search(value)
        if not marked:
            return value.strip(), []
        line = value[: marked.start()].strip()
        words = [word.strip() for word in marked.group(1).split("｜")]
        if any(word not in line or not word.strip("，、；：。～,.;:~…— \u3000") for word in words):
            refuse("字幕重点词")
        return line, words

    numbered, entries = _entries(fields, "字幕", unread)
    timed = fields.get("字幕时间")
    cues: list[dict[str, Any]] = []
    if numbered:
        if timed is not None:
            refuse("字幕时间")
        for value in entries:
            found = CUE_RE.match(value)
            if not found:
                refuse("字幕")
                continue
            text, words = keywords(found.group(3))
            cues.append({"s": float(found.group(1)), "e": float(found.group(2)), "text": text, "keys": words})
        if any(later["s"] < earlier["e"] for earlier, later in zip(cues, cues[1:])):
            refuse("字幕")
        return cues
    if not entries or entries[0].strip() == "无":
        if timed is not None and timed.strip() not in ("", "无"):
            refuse("字幕时间")
        return []
    inline = inline_subtitle_timing(entries[0])
    if inline is not None:
        if timed is not None:
            refuse("字幕时间")
        text, words = keywords(inline[2])
        return [{"s": inline[0], "e": inline[1], "text": text, "keys": words}]
    text, words = keywords(entries[0])
    window = WINDOW_RE.match(timed or "")
    if timed is not None and window is None:
        refuse("字幕时间")
    return [{
        "s": float(window.group(1)) if window else None,
        "e": float(window.group(2)) if window else None,
        "text": text, "keys": words,
    }]


def _screen_texts(fields: dict[str, str], unread: list[str]) -> list[dict[str, Any]]:
    texts: list[dict[str, Any]] = []
    for value in _entries(fields, "画面文字", unread)[1]:
        if value.strip() == "无":
            continue
        countdown: Optional[float] = None
        resume = False
        counted = COUNTDOWN_RE.search(value)
        if counted:
            value = value[: counted.start()]
            if counted.group(1) == "接续":
                resume = True
            else:
                countdown = float(counted.group(1))
        found = SCREEN_TEXT_RE.match(value)
        if not found:
            unread.append("画面文字")
            continue
        style = found.group(3)
        items, rarities = [], []
        for raw in found.group(4).split("｜"):
            item = raw.strip()
            rare = RARITY_RE.search(item)
            cleaned = item[: rare.start()].strip() if rare else item
            items.append(re.sub(r"([0-9][0-9,]*\s*)／(?=\s*[0-9])", r"\1/", cleaned))
            rarities.append(rare.group(1) if rare else None)
        if (
            not all(items)
            or (counted and style not in COUNTDOWN_STYLES)
            or (any(rarities) and style not in RARITY_STYLES)
        ):
            unread.append("画面文字")
        texts.append({
            "s": float(found.group(1)), "e": float(found.group(2)), "style": style,
            "items": items, "rarities": rarities, "countdown": countdown, "resume": resume,
        })
    # The corner chip has its own place; everything else shares one.
    for corner in (True, False):
        placed = sorted((text for text in texts if (text["style"] == "角标") == corner), key=lambda text: text["s"])
        if any(later["s"] < earlier["e"] - CUE_OVERLAP for earlier, later in zip(placed, placed[1:])):
            unread.append("画面文字")
    return texts


def _sound_effects(fields: dict[str, str], unread: list[str]) -> list[dict[str, Any]]:
    effects = []
    for value in _entries(fields, "音效", unread)[1]:
        if value.strip() == "无":
            continue
        stated = _options(value)
        found = CUE_RE.match(stated[0]) if stated else None
        if not stated or not found:
            unread.append("音效")
            continue
        effects.append({
            "s": float(found.group(1)), "e": float(found.group(2)), "path": found.group(3),
            "gain": stated[1].get("增益", 0.0), "from": stated[1].get("起点", 0.0),
        })
    return effects


def _options(
    value: str, *, allow_overlap: bool = False, allow_fades: bool = False
) -> Optional[tuple[str, dict[str, float], bool]]:
    """Split 「（起点：<秒>；增益：<dB>；叠音）」 off a sound line: (rest, what it states, 叠音).

    None when the edit tool refuses it: the file name it would leave is not one.
    """

    stated = OPTIONS_RE.search(value)
    if not stated:
        return value, {}, False
    options: dict[str, float] = {}
    overlap = False
    for part in re.split(r"[；;]", stated.group(1)):
        token = part.strip()
        if allow_overlap and token == "叠音" and not overlap:
            overlap = True
            continue
        found = OPTION_RE.match(token)
        if (
            not found or found.group(1) in options
            or (found.group(3) and found.group(1) != "增益")
            or (found.group(1) in ("淡入", "淡出") and not allow_fades)
        ):
            return None
        options[found.group(1)] = float(found.group(2))
    low, high = CLIP_GAIN_RANGE_DB
    if not low <= options.get("增益", 0.0) <= high or any(
        seconds < 0 for name, seconds in options.items() if name != "增益"
    ):
        return None
    return value[: stated.start()], options, overlap


def _voices(fields: dict[str, str], unread: list[str]) -> list[dict[str, Any]]:
    voices = []
    for value in _entries(fields, "配音", unread)[1]:
        if value.strip() == "无":
            continue
        stated = _options(value, allow_overlap=True)
        found = VOICE_RE.match(stated[0]) if stated else None
        if not stated or not found:
            unread.append("配音")
            continue
        entry: dict[str, Any] = {
            "s": float(found.group(1)),
            "path": found.group(2),
            "gain": stated[1].get("增益", 0.0),
            "from": stated[1].get("起点", 0.0),
        }
        if stated[2]:
            entry["overlap"] = True
        voices.append(entry)
    return voices


def _clip_sound(fields: dict[str, str], still: bool, unread: list[str]) -> dict[str, Any]:
    """「原声」 of a cut, by the edit tool's grammar; the default when unwritten or unreadable."""

    sound: dict[str, Any] = {"muted": False, "gain": 0.0, "lead": 0.0, "tail": 0.0}
    if "原声" not in fields:
        return sound
    text = clip_sound_text(fields["原声"])
    if text in ("保留", "静音") and not still:
        return {**sound, "muted": text == "静音"}
    options: dict[str, float] = {}
    for part in re.split(r"[；;]", text):
        found = CLIP_SOUND_RE.match(part.strip())
        unit = (found.group(3) or "").lower() if found else ""
        if (
            still or not found or found.group(1) in options
            or (unit and (unit == "db") != (found.group(1) == "增益"))
        ):
            unread.append("原声")
            return sound
        options[found.group(1)] = float(found.group(2))
    gain, lead, tail = (options.get(name, 0.0) for name in ("增益", "提前", "延后"))
    if not CLIP_GAIN_RANGE_DB[0] <= gain <= CLIP_GAIN_RANGE_DB[1] or lead < 0 or tail < 0:
        unread.append("原声")
        return sound
    return {"muted": False, "gain": gain, "lead": lead, "tail": tail}


def _bed(fields: dict[str, str], unread: list[str]) -> Optional[dict[str, Any]]:
    """A 「环境声」 line: where it starts in its cut and what loops; path None is 「无」.

    ``fade_out`` None is unwritten: on 「无」 a written one is how the bed before it ends.
    """

    if "环境声" not in fields:
        return None
    stated = _options(fields["环境声"], allow_fades=True)
    found = BED_RE.match(stated[0]) if stated else None
    # A bed has a start, not a window: it runs until the next 环境声 line.
    if not stated or not found or CUE_RE.match(stated[0]):
        unread.append("环境声")
        return None
    options = stated[1]
    path = None if found.group(2) == "无" else found.group(2)
    if path is None and "淡入" in options:
        unread.append("环境声")
        return None
    return {
        "s": float(found.group(1) or 0.0), "path": path,
        "gain": options.get("增益", 0.0), "from": options.get("起点", 0.0),
        "fade_in": options.get("淡入", BED_FADE), "fade_out": options.get("淡出"),
    }


def _move(fields: dict[str, str], still: bool, unread: list[str]) -> Optional[dict[str, Any]]:
    """A still's 「运镜」; 固定 when unwritten or unreadable, None on a video cut."""

    if not still:
        if "运镜" in fields:
            unread.append("运镜")
        return None
    written = fields.get("运镜", "").strip()
    paced = MOVE_RATE_RE.match(written)
    if paced and MOVE_RANGE_RATE[0] <= float(paced.group(2)) <= MOVE_RANGE_RATE[1]:
        return {"kind": paced.group(1), "amount": 0, "rate": float(paced.group(2))}
    found = MOVE_RE.match(written)
    if found and MOVE_RANGE_PERCENT[0] <= int(found.group(2)) <= MOVE_RANGE_PERCENT[1]:
        return {"kind": found.group(1), "amount": int(found.group(2)), "rate": None}
    if "运镜" in fields and written != "固定":
        unread.append("运镜")
    return {"kind": "固定", "amount": 0, "rate": None}


def _seconds(value: Optional[str]) -> Optional[float]:
    """Cut-list seconds in the edit tool's grammar; anything else is unread."""
    text = (value or "").strip()
    return float(text) if re.fullmatch(SECONDS, text) else None


def _picture(fields: dict[str, str], unread: list[str]) -> Any:
    if "画面" not in fields:
        return None
    raw = fields["画面"].strip()
    if not raw or raw == "无":
        return None
    if raw == "不校":
        return "不校"
    parsed = {
        PICTURE_KEYS[label]: float(value)
        for label, value in PICTURE_TERM_RE.findall(raw)
    }
    if not parsed or any(
        not PICTURE_RANGES[key][0] <= value <= PICTURE_RANGES[key][1] for key, value in parsed.items()
    ):
        unread.append("画面")
    return parsed or None


def _split_unused_items(value: str) -> list[str]:
    items: list[str] = []
    buf: list[str] = []
    depth = 0
    for ch in value:
        if ch in "（(":
            depth += 1
            buf.append(ch)
        elif ch in "）)":
            if depth > 0:
                depth -= 1
            buf.append(ch)
        elif ch in "；;" and depth == 0:
            piece = "".join(buf).strip()
            if piece:
                items.append(piece)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        items.append(tail)
    return items


# A shorter stretch is too narrow to draw or click on the timeline. It says
# nothing about how long a pause should be.
SHORTEST_PAUSE = 1.0


def dialogue_pauses(cuts: list[dict[str, Any]], total: float, breaks: list[float]) -> dict[str, Any]:
    """Where nobody speaks, in film seconds, by the times the subtitles state.

    A line may run over its cut's end, so the film is read as one stretch. Where
    the lines of a cut cannot be told it is ``unknown``, and ``why``: ``untimed``
    (a line has no time), ``unread`` (its time is written wrong) or ``voice`` (a
    recording no subtitle covers). A pause next to it is ``atLeast`` as long as
    what is certain. ``breaks`` are places where an unread cut belongs.
    """

    spoken: list[tuple[float, float]] = []
    unknown: list[tuple[float, float, str, str]] = []
    recordings: list[tuple[float, str]] = []
    for cut in cuts:
        start, end = cut["at"], cut["at"] + cut["sec"]
        timed = [
            (start + sub["s"], start + sub["e"])
            for sub in cut["subs"]
            if sub["s"] is not None and sub["s"] < min(sub["e"], cut["sec"])
        ]
        spoken.extend(timed)
        if cut.get("untimed") or len(timed) < len(cut["subs"]):
            plain = not cut.get("untimed") and any(sub["s"] is None for sub in cut["subs"])
            unknown.append((start, end, cut["id"], "untimed" if plain else "unread"))
        else:
            recordings.extend((start + voice["s"], cut["id"]) for voice in cut["voices"])
    for start, owner in recordings:
        if any(low <= start < high for low, high in spoken):
            continue
        # Where a recording starts is written, where it stops is not: without a
        # subtitle on it, nobody can tell before the next line starts.
        until = min([low for low, _ in spoken if low > start], default=total)
        known = until - start < SHORTEST_PAUSE
        spoken.append((start, until if known else start))
        if not known:
            unknown.append((start, until, owner, "voice"))
    ends = round(total, 3)

    def place(at: float) -> float:
        return min(max(round(at, 3), 0.0), ends)

    covered = sorted(
        [(place(low), place(high), "spoken") for low, high in spoken]
        + [(place(low), place(high), "unknown") for low, high, *_ in unknown]
        + [(place(at), place(at), "break") for at in breaks]
        + [(ends, ends, "end")]
    )
    marks: list[dict[str, Any]] = []
    cursor, unsure = 0.0, False
    for low, high, kind in covered:
        if low - cursor >= SHORTEST_PAUSE:
            meets = {other for start, _, other in covered if start == low}
            marks.append({
                "s": round(cursor, 2), "e": round(low, 2),
                "atLeast": unsure or "break" in meets or meets == {"unknown"},
            })
        if high > cursor:
            unsure = kind != "spoken"
        elif high == cursor:
            unsure = kind == "break" or (unsure and kind == "unknown")
        cursor = max(cursor, high)
    return {
        "marks": marks,
        "unknown": [
            {"id": owner, "s": round(place(low), 2), "e": round(place(high), 2), "why": why}
            for low, high, owner, why in sorted(unknown)
        ],
        "shortest": SHORTEST_PAUSE,
    }


def parse_cut_list(
    text: str,
    motion_shots: Optional[dict[str, str]] = None,
    group_shots: Optional[dict[str, list[str]]] = None,
) -> dict[str, Any]:
    text = check._strip_html_comments(_normalize_text(text))
    preamble: list[str] = []
    unused: list[str] = []
    pending: list[dict[str, Any]] = []
    current: Optional[dict[str, Any]] = None
    for raw in text.splitlines():
        heading = CUT_HEADING_RE.match(raw)
        if heading:
            current = {"id": heading.group(1), "title": (heading.group(2) or "").strip(), "fields": {}, "repeated": []}
            pending.append(current)
            continue
        if re.match(r"^##[ \t\u3000]+", raw):
            current = None
            continue
        if current is None:
            preamble_field = CUT_FIELD_RE.match(raw)
            if preamble_field and _strip_emphasis(preamble_field.group(1)) == "未采用镜头":
                unused.extend(_split_unused_items(preamble_field.group(2)))
            preamble.append(raw)
            continue
        field = CUT_FIELD_RE.match(raw)
        if field:
            key = _strip_emphasis(field.group(1))
            if key not in current["fields"]:
                current["fields"][key] = field.group(2).strip()
            elif key not in current["repeated"]:
                current["repeated"].append(key)
    warnings: list[str] = []
    delivery = _delivery(preamble, warnings)
    cuts = []
    skipped: list[dict[str, Any]] = []
    breaks: list[float] = []
    cursor = 0.0
    for item in pending:
        fields = item["fields"]
        if item["repeated"]:
            names = "".join(f"「{name}」" for name in item["repeated"])
            warnings.append(f"{CUT_LIST}：{item['id']} 的{names}写了两遍，渲染会报错；页面按前一遍显示。")
        source = SOURCE_RE.match(fields.get("来源", ""))
        start, end, declared = (_seconds(fields.get(name)) for name in ("入点", "出点", "时长"))
        motion = source.group(1) if source else ""
        still = motion.startswith(("SHOT-", "IMG-"))
        resolved_group_shots: Optional[list[str]] = None
        # A still names its storyboard shot directly; an IMG- still names none.
        if motion.startswith("SHOT-"):
            shot = motion
        elif still:
            shot = None
        elif motion.startswith("GROUP-"):
            resolved_group_shots = list((group_shots or {}).get(motion, []))
            shot = resolved_group_shots[0] if resolved_group_shots else None
        else:
            shot = (motion_shots or {}).get(motion) or ("SHOT-" + motion[len("MOTION-") :])
        if source is None or start is None or end is None or declared is None:
            # The edit tool refuses this cut; the dashboard shows the rest and says so.
            read = {"来源": source, "入点": start, "出点": end, "时长": declared}
            missing = "、".join(name for name, value in read.items() if value is None)
            warnings.append(
                f"{CUT_LIST}：{item['id']} 的{missing}读不出，时间线没有这一段，后面各段的时间都不准。"
            )
            breaks.append(cursor)
            if source is not None:
                # Its footage is spoken for, though the cut has no place on the timeline.
                skipped.append({
                    "id": item["id"], "shot": shot, "group_shots": resolved_group_shots or [],
                    "media": source.group(2),
                })
            continue
        unread = [name for name in fields if SINGLE_FIELD_NUMBERED_RE.match(name)]
        if still != source.group(2).lower().endswith(STILL_SUFFIXES):
            unread.append("来源")
        cut_entry: dict[str, Any] = {
            "id": item["id"], "n": _number(item["id"]), "title": item["title"],
            "motion": motion, "shot": shot, "still": still, "move": _move(fields, still, unread),
            "media": source.group(2), "in": start, "out": end, "sec": declared,
            "at": round(cursor, 3),
            "subs": _subtitles(fields, unread), "texts": _screen_texts(fields, unread),
            "sfx": _sound_effects(fields, unread), "voices": _voices(fields, unread),
            "bed": _bed(fields, unread), "sound": _clip_sound(fields, still, unread),
            "soundNote": fields.get("声音", "").strip(),
        }
        if resolved_group_shots is not None:
            cut_entry["group_shots"] = resolved_group_shots
        replay_raw = fields.get("重放", "").strip()
        if "重放" in fields and not replay_raw:
            unread.append("重放")
        if replay_raw and replay_raw != "无":
            cut_entry["replay"] = replay_raw
        picture_value = _picture(fields, unread)
        if picture_value is not None:
            cut_entry["picture"] = picture_value
        if unread:
            if {"字幕", "字幕时间", "配音"} & set(unread):
                cut_entry["untimed"] = True
            names = "".join(f"「{name}」" for name in dict.fromkeys(unread))
            warnings.append(f"{CUT_LIST}：{item['id']} 的{names}写法不对，渲染会报错；页面只显示读得出的部分。")
        cuts.append(cut_entry)
        cursor += declared
    if not cuts:
        raise ValueError("没有读到可用的 `## CUT-… · 标题` 段落（每段要有来源、入点、出点、时长）")
    return {
        **delivery, "unused": unused, "cuts": cuts, "skipped": skipped,
        "seconds": round(cursor, 3), "pauses": dialogue_pauses(cuts, cursor, breaks), "warnings": warnings,
    }


# ------------------------------------------------------------------ films

RECORD_CUT_ID_RE = re.compile(r"CUT-[^\s·]{1,80}")
# Rounding in the record, not an edit: one frame is 0.0167 seconds at 60 fps.
SAME_LENGTH = 0.002
# Cuts of one film meet; further apart, the record contradicts itself.
RECORD_SEAM = 0.01


def record_cuts(record: Any) -> Optional[list[dict[str, Any]]]:
    """「cuts」 of a render record, or None: written by an older tool, or not to be trusted as a whole."""

    listed = record.get("cuts") if isinstance(record, dict) else None
    if not isinstance(listed, list) or not listed:
        return None
    cuts: list[dict[str, Any]] = []
    for item in listed:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            return None
        numbers = (item.get("start"), item.get("duration"))
        if any(
            isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 1e6
            for value in numbers
        ):
            return None
        cut = {"id": item["id"], "start": float(item["start"]), "duration": float(item["duration"])}
        expected = cuts[-1]["start"] + cuts[-1]["duration"] if cuts else 0.0
        if (
            RECORD_CUT_ID_RE.fullmatch(cut["id"]) is None or cut["duration"] == 0
            or abs(cut["start"] - expected) > RECORD_SEAM
        ):
            return None
        cuts.append(cut)
    return cuts if len({cut["id"] for cut in cuts}) == len(cuts) else None


def compare_films(now: list[dict[str, Any]], before: list[dict[str, Any]]) -> dict[str, Any]:
    """Two films cut by cut, matched by cut ID, in the order of the film now.

    ``now``/``before`` of a row are its place in each film, None where it is not
    in it; ``nowAt``/``beforeAt`` are then the join where it would be.
    """

    in_now = {cut["id"]: cut for cut in now}
    in_before = {cut["id"]: cut for cut in before}

    def joins(own: list[dict[str, Any]], other: dict[str, dict[str, Any]]) -> dict[str, float]:
        places: dict[str, float] = {}
        at = 0.0
        for cut in own:
            twin = other.get(cut["id"])
            at = twin["start"] + twin["duration"] if twin else at
            places[cut["id"]] = round(twin["start"] if twin else at, 3)
        return places

    before_at, now_at = joins(now, in_before), joins(before, in_now)
    order = [cut["id"] for cut in now]
    after = ""
    for cut in before:
        if cut["id"] not in in_now:
            order.insert(order.index(after) + 1 if after else 0, cut["id"])
        after = cut["id"]
    rows = []
    for name in order:
        new, old = in_now.get(name), in_before.get(name)
        if new and old:
            longer = round(new["duration"] - old["duration"], 3)
            change = "same" if abs(longer) < SAME_LENGTH else "longer" if longer > 0 else "shorter"
        else:
            change = "added" if new else "removed"
        rows.append({
            "id": name, "change": change, "now": new, "before": old,
            "nowAt": new["start"] if new else now_at[name],
            "beforeAt": old["start"] if old else before_at[name],
        })
    kept = [cut["id"] for cut in now if cut["id"] in in_before]
    return {"rows": rows, "reordered": kept != [cut["id"] for cut in before if cut["id"] in in_now]}


# ------------------------------------------------------------------ review

# The review stage's suggested structure. Rule ids and the reviewer's internal
# severity names stay on the server: the creator reads what to change.
FINDING_RE = re.compile(r"^##[ \t\u3000]+(\S+) · (REV-[A-Za-z0-9-]+) · ([^\r\n]+)\r?$", re.MULTILINE)
DELETED_HOOKS_RE = re.compile(r"^##[ \t\u3000]*被删的强钩子[ \t\u3000]*\r?$", re.MULTILINE)
SEVERITIES = {
    "blocker": "must", "必须改": "must", "major": "should", "建议改": "should",
    "minor": "could", "可以更好": "could",
}
# The review skill writes one of these values in `- 结论：`. Label, tone and
# the next-step kind are read from the value, never from free text: a
# sentence like 「不可以继续」 contains 「可以继续」.
VERDICTS = {
    "PASS": ("可以继续", "ok", "continue"),
    "REVISE": ("需要修改", "bad", "revise"),
    "APPROVE": ("可以继续", "ok", "continue"),
    "APPROVE_WITH_NOTES": ("可以继续，有建议", "ok", "continue"),
    "PROVISIONAL": ("待补材料复核", "warn", "recheck"),
    "REJECT": ("需要重做", "bad", "redo"),
}
TARGET_RE = re.compile(r"SHOT-[A-Z0-9-]+|CUT-[A-Z0-9-]+|(?:[A-Za-z0-9]+-)+SC[0-9]+")


def parse_review(text: str) -> dict[str, Any]:
    text = check._strip_html_comments(_normalize_text(text))
    head = {
        _strip_emphasis(key): value.strip()
        for key, value in FIELD_RE.findall(_slice_until_h2(text, 0))
    }
    parts = list(FINDING_RE.finditer(text))
    findings = []
    for match in parts:
        body = _slice_until_h2(text, match.end())
        fields = {_strip_emphasis(key): value.strip() for key, value in FIELD_RE.findall(body)}
        where = fields.get("位置", "")
        findings.append({
            "sev": SEVERITIES.get(match.group(1).casefold(), "could"),
            "id": match.group(2),
            "title": match.group(3).strip(),
            "where": where,
            "targets": list(dict.fromkeys(TARGET_RE.findall(where))),
            "evidence": fields.get("证据", ""),
            "impact": fields.get("影响", ""),
            "fix": fields.get("修改要求", ""),
        })
    deleted_hooks: list[str] = []
    for hook_match in DELETED_HOOKS_RE.finditer(text):
        hook_body = _slice_until_h2(text, hook_match.end())
        for raw_line in hook_body.splitlines():
            cleaned = re.sub(
                r"^[ \t\u3000]*(?:[-*+]|\d+[.、)])[ \t\u3000]+",
                "",
                raw_line.strip(),
            ).strip()
            if cleaned:
                deleted_hooks.append(cleaned)
    verdict = head.get("结论", "").strip()
    mapped = VERDICTS.get(verdict.upper())
    # A value outside the list is shown as written and asks for a look: the
    # dashboard does not guess whether a sentence means pass or fail.
    verdict_label, verdict_tone, verdict_kind = mapped if mapped else (verdict, "warn", "")
    return {
        "scope": head.get("范围", "").strip(),
        "verdict": verdict_label,
        "verdictTone": verdict_tone,
        "verdictKind": verdict_kind,
        "independent": "独立" in head.get("复核方式", ""),
        "findings": findings,
        "deleted_hooks": deleted_hooks,
    }


# ------------------------------------------------------------------ episode

def _attempt(
    problems: list[str], document: str, reader: Callable[[str], Any], text: Optional[str]
) -> Any:
    if text is None:
        return None
    try:
        return reader(text)
    except (ValueError, KeyError, IndexError, AttributeError, TypeError) as exc:
        detail = str(exc) if isinstance(exc, ValueError) and str(exc) else "格式和约定不一致"
        problems.append(f"{document} 没有按结构读出来：{detail}。下面按原文显示。")
        return None


_UNREAD_RE = re.compile(r"(\S+) 没有按结构读出来：(.*)。下面按原文显示。", re.S)
_UNGROUPED_RE = re.compile(rf"{re.escape(VIDEO_PROMPTS)}：(GROUP-\S+) (.*)，按逐镜显示", re.S)
_CUT_FAULT_RE = re.compile(rf"{re.escape(CUT_LIST)}：(CUT-\S+) 的(.*)", re.S)
_NOTHING_FOUND = {
    SCREENPLAY: "没有找到场次标题",
    SETTINGS: "没有找到人物、造型、地点或道具的条目",
    STORYBOARD: "没有找到镜头标题",
    IMAGE_PROMPTS: "没有找到图片提示词的条目",
    VIDEO_PROMPTS: "没有找到视频提示词的条目",
    CUT_LIST: "没有一段剪辑写全了来源、入点、出点和时长",
}
# What the checker says of a document as a whole: the document, and its words for one, a few and many entries.
_UNNAMED = {
    "SHOT 标题必须写成": (STORYBOARD, "分镜里有镜头没写名称", "镜 {} ", "分镜里 {} 镜"),
    "MOTION 标题必须写成": (VIDEO_PROMPTS, "有视频提示词没写名称", "视频提示词 {} ", "{} 条视频提示词"),
}


def unnamed_entries(parsed: dict[str, Any]) -> dict[str, list[str]]:
    """The shots and video prompts whose heading is only an ID, by document."""

    return {
        STORYBOARD: [shot["id"] for shot in (parsed.get("board") or {}).get("shots", []) if not shot["title"]],
        VIDEO_PROMPTS: [prompt["id"] for prompt in parsed.get("videoPrompts") or [] if not prompt["title"]],
    }


def reading_notices(
    episode_id: str, problems: list[str], unnamed: Optional[dict[str, list[str]]] = None
) -> list[dict[str, Any]]:
    """What of an episode could not be read, as its creator is told: one entry per cause, in plain words.

    ``shown`` says what the page does about it, ``doc`` is whose fault it is,
    ``ids`` the entries it is about, ``open`` and ``at`` where to put it right,
    and ``ask`` what to hand the assistant, which is where the exact wording goes.
    """

    causes: dict[tuple[str, str], list[str]] = {}
    for problem in problems:
        for kind, pattern in (("group", _UNGROUPED_RE), ("cut", _CUT_FAULT_RE)):
            found = pattern.fullmatch(problem)
            if found:
                causes.setdefault((kind, found.group(2)), []).append(found.group(1))
                break
        else:
            causes.setdefault(("", problem), [])
    notices = []
    for (kind, said), ids in causes.items():
        names, shown = "、".join(ids), ""
        if kind == "group":
            finding = re.sub(r"^未并入复制队列（(.*)）$", r"\1", said, flags=re.S)
            document = VIDEO_PROMPTS
            known = next((words for start, words in _UNNAMED.items() if start in finding), None)
            named = ""
            if known:
                opens, plain, few, many = known
                missing = (unnamed or {}).get(opens, [])
                at = missing[0] if missing else ""
                if missing:
                    which = few.format("、".join(map(_number, missing))) if len(missing) < 4 else many.format(len(missing))
                    plain, named = f"{which}没写名称", f"没写名称的是 {'、'.join(missing)}。"
            else:
                plain = finding.split(": ", 1)[-1]
                opens = STORYBOARD if plain.startswith("分镜") else document
                at = "" if opens != document else ids[0]
            text, shown = f"{len(ids)} 组提示词没能合成一条：{plain}", "先按单镜列出"
            ask = (
                f"{episode_id} 的 {document} 里 {names} 没能合成一条来复制：{finding}。"
                f"{named}请只把格式改对，提示词正文不要动。"
            )
        elif kind == "cut":
            document = opens = CUT_LIST
            at, text = ids[0], f"{document}：{names} 的{said}"
            ask = f"请改对 {episode_id} 的 {text}"
        else:
            unread = _UNREAD_RE.fullmatch(said)
            document = unread.group(1) if unread else said.replace("：", " ").split(" ")[0]
            if document.endswith("审查.md") or document == "审查意见":
                document = "review"
            opens, at, text, ask = document, "", said, f"请处理 {episode_id} 的这处问题：{said}"
            if unread:
                detail = unread.group(2)
                scene = re.search(r"：##[ \t\u3000]+(\S+)", detail)
                if document == SCREENPLAY and scene:
                    at, text = scene.group(1), "场次标题没写全内外、地点和时间"
                else:
                    text = _NOTHING_FOUND.get(document, "格式和约定不一样")
                shown = "先按原文显示"
                ask = f"{episode_id} 的 {unread.group(1)} 读不出结构：{detail}。请只把格式改对，正文一个字都不要动。"
        notices.append({"doc": document, "text": text, "shown": shown, "ask": ask, "open": opens, "at": at, "ids": ids})
    return notices


def extract_screenplay_title(text: Optional[str]) -> str:
    """Extract the H1 episode title from raw screenplay Markdown even if scenes fail to parse."""
    if not text:
        return ""
    for paragraph in _paragraphs(text):
        if re.match(r"^#[ \t\u3000]+", paragraph):
            found = TITLE_RE.match(paragraph)
            return (found.group(1) if found else re.sub(r"^#[ \t\u3000]+", "", paragraph)).strip()
    return ""


def episode_title(script: Optional[dict[str, Any]], raw_script: Optional[str] = None) -> str:
    if script:
        return str(script.get("title", ""))
    return extract_screenplay_title(raw_script)


def metrics(script: Optional[dict[str, Any]], board: Optional[dict[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {"shots": 0, "seconds": 0, "avg": None, "close": None, "unsized": 0,
                              "vo": None, "spoken": 0}
    if board:
        shots = board["shots"]
        timed = [shot["sec"] for shot in shots if shot["secDeclared"]]
        sized = [shot for shot in shots if shot["scale"]]
        # What no shot states is not known, which is not the same as 0.
        result.update({
            "shots": len(shots),
            "seconds": round(sum(timed), 3) if timed else None,
            "untimed": len(shots) - len(timed),
            "avg": round(sum(timed) / len(timed), 2) if timed else None,
            "close": round(sum(1 for shot in shots if shot["close"]) / len(shots), 3) if sized else None,
            "closeCount": sum(1 for shot in shots if shot["close"]),
            "unsized": len(shots) - len(sized),
        })
    if script:
        counts = voice_share(script)
        result["spoken"] = counts["spoken"]
        result["vo"] = round(counts["vo"] / counts["spoken"], 3) if counts["spoken"] else None
    return result


def read_episode(episode_id: str, documents: dict[str, Optional[str]], review: Optional[str]) -> dict[str, Any]:
    """Parse whatever of the episode exists. Missing documents are ``None``."""

    documents = {
        name: _normalize_text(value) if value is not None else None
        for name, value in documents.items()
    }
    if review is not None:
        review = _normalize_text(review)
    problems: list[str] = []
    script = _attempt(problems, SCREENPLAY, parse_screenplay, documents.get(SCREENPLAY))
    settings = _attempt(problems, SETTINGS, parse_settings, documents.get(SETTINGS))
    board = _attempt(problems, STORYBOARD, parse_storyboard, documents.get(STORYBOARD))
    images = _attempt(problems, IMAGE_PROMPTS, parse_image_prompts, documents.get(IMAGE_PROMPTS))
    videos = _attempt(problems, VIDEO_PROMPTS, parse_video_prompts, documents.get(VIDEO_PROMPTS))
    groups = usable_groups(documents.get(VIDEO_PROMPTS), problems, documents) if videos else []
    if settings:
        # `入画` is resolved the way the checker resolves it: every shot whose
        # 出场设定 lists the entry. Without a storyboard there are none yet.
        for item in settings["items"]:
            item_locks = item.get("locks") or ([item["lock"]] if item.get("lock") else [])
            for lock in item_locks:
                if lock and lock["shots"] == [check.IN_FRAME_SCOPE]:
                    lock["scope"] = check.IN_FRAME_SCOPE
                    lock["shots"] = [
                        shot["id"]
                        for shot in (board or {}).get("shots", [])
                        if any(
                            b["cat"] == item["cat"] and b["name"] == item["name"]
                            for b in shot["basis"]
                        )
                    ]
    motion_shots = {v["id"]: v["shot"] for v in (videos or []) if v.get("shot")}
    group_shots: dict[str, list[str]] = {}
    raw_video = documents.get(VIDEO_PROMPTS)
    music = parse_music_prompts(raw_video) if raw_video else []
    if raw_video:
        for raw_group in parse_video_groups(raw_video):
            resolved_members: list[str] = []
            for member in raw_group["members"]:
                member_shot = motion_shots.get(member)
                if not member_shot and member.startswith("MOTION-"):
                    member_shot = "SHOT-" + member[len("MOTION-") :]
                if member_shot:
                    resolved_members.append(member_shot)
            group_shots[raw_group["id"]] = resolved_members
    cutlist = _attempt(
        problems,
        CUT_LIST,
        lambda raw: parse_cut_list(raw, motion_shots=motion_shots, group_shots=group_shots),
        documents.get(CUT_LIST),
    )
    if cutlist:
        problems.extend(cutlist.pop("warnings"))
    parsed_review = _attempt(problems, "审查意见", parse_review, review)
    return {
        "id": episode_id,
        "title": episode_title(script, documents.get(SCREENPLAY)),
        "script": script,
        "settings": settings,
        "board": board,
        "imagePrompts": images,
        "videoPrompts": videos,
        "videoGroups": groups,
        "musicPrompts": music,
        "cutlist": cutlist,
        "review": parsed_review,
        "metrics": metrics(script, board),
        "problems": problems,
    }


def review_counts(review: Optional[dict[str, Any]]) -> dict[str, int]:
    counts = {"must": 0, "should": 0, "could": 0}
    for finding in (review or {}).get("findings", []):
        counts[finding["sev"]] += 1
    return counts


# ------------------------------------------------------------------ search

def titles_only(parsed: dict[str, Any]) -> list[str]:
    """The prompt documents that list entries and have no text to copy in any of them."""

    entries = {
        IMAGE_PROMPTS: parsed.get("imagePrompts") or [],
        VIDEO_PROMPTS: [
            prompt for name in ("videoPrompts", "videoGroups", "musicPrompts") for prompt in parsed.get(name) or []
        ],
    }
    return [name for name, listed in entries.items() if listed and not any(entry["prompt"] for entry in listed)]


def search_entries(episode: dict[str, Any]) -> list[dict[str, Any]]:
    """Everything a creator asks "where is it" about, one row per findable thing.

    ``view``/``arg`` name where the result opens, in the dashboard's own terms.
    """

    ep = episode["id"]
    rows: list[dict[str, Any]] = []

    def add(group: str, who: str, title: str, extra: str, view: str, arg: str = "", **more: Any) -> None:
        rows.append({"g": group, "w": who, "t": title, "x": extra, "ep": ep, "view": view, "arg": arg, **more})

    for shot in (episode.get("board") or {}).get("shots", []):
        add("镜头", f"{shot['n']} {shot['scale']}".strip(), shot["title"],
            " ".join([shot["purpose"], shot["framing"], shot["move"], shot["start"], shot["action"],
                      shot["end"], shot["sound"], shot["screenText"],
                      shot.get("keyframe", ""), shot.get("closing_keyframe", "")]),
            "board", shot["id"])
    for scene in (episode.get("script") or {}).get("scenes", []):
        short = _number(scene["id"])
        for block in scene["blocks"]:
            if block["k"] == "line":
                add("台词", block["who"], block["text"], "", "script", scene["id"], line=block["text"])
            elif block["k"] == "tag":
                group = {"画面文字": "画面文字", "SFX": "音效"}.get(block["tag"], "剧本")
                add(group, f"SC{short}", block["text"], "", "script", scene["id"], line=block["text"])
            else:
                add("剧本动作", f"SC{short}", block["text"], "", "script", scene["id"])
    for item in (episode.get("settings") or {}).get("items", []):
        item_locks = item.get("locks") or ([item["lock"]] if item.get("lock") else [])
        lock_terms = [
            part
            for lk in item_locks
            if lk
            for part in (lk.get("id", ""), lk.get("name", ""), lk.get("surface", ""))
            if part
        ]
        add("设定", item["cat"], item["name"],
            " ".join([*item["desc"], *item["fields"].values(), *item["designators"], *lock_terms]),
            "settings", item["name"])
    group_of = {member: group["id"] for group in episode.get("videoGroups") or [] for member in group["members"]}
    known_shots = {shot["id"] for shot in (episode.get("board") or {}).get("shots", [])}
    for group in episode.get("videoGroups") or []:
        add("提示词", group["id"], group["title"], group["prompt"], "prompts", "video", id=group["id"])
    for prompt in episode.get("videoPrompts") or []:
        if prompt["id"] in group_of and prompt["shot"] in known_shots:
            # Its own card is folded into the group's; the shot drawer still shows it.
            add("提示词", prompt["id"], prompt["title"], prompt["prompt"], "board", prompt["shot"])
        elif prompt["id"] in group_of:
            add("提示词", prompt["id"], prompt["title"], prompt["prompt"], "prompts", "video", id=group_of[prompt["id"]])
        else:
            add("提示词", prompt["id"], prompt["title"], prompt["prompt"], "prompts", "video", id=prompt["id"])
    for prompt in episode.get("imagePrompts") or []:
        add("提示词", prompt["id"], prompt["title"], prompt["prompt"] + " " + prompt["use"],
            "prompts", "image", id=prompt["id"])
    for music in episode.get("musicPrompts") or []:
        add("配乐", music["id"], music["title"],
            " ".join(
                part
                for part in (
                    music["prompt"],
                    music["use"],
                    music["mood"],
                    music["range"],
                    music.get("style", ""),
                    music.get("instruments", ""),
                    music.get("tempo", ""),
                    music.get("avoid", ""),
                    music.get("notes", ""),
                )
                if part
            ),
            "prompts", "video", id=music["id"])
    for finding in (episode.get("review") or {}).get("findings", []):
        label = {"must": "必须改", "should": "建议改", "could": "可以更好"}[finding["sev"]]
        add("审查", label, finding["title"],
            " ".join([finding["evidence"], finding["impact"], finding["fix"], " ".join(finding["targets"])]),
            "review", finding["id"])
    for hook in (episode.get("review") or {}).get("deleted_hooks", []):
        add("审查", "被删的强钩子", hook, "", "review", "deleted-hooks")
    for cut in (episode.get("cutlist") or {}).get("cuts", []):
        for sub in cut["subs"]:
            add("剪辑", cut["id"], sub["text"], cut["title"], "film", "", cut=cut["id"])
        for text in cut["texts"]:
            add("剪辑", cut["id"], "｜".join(text["items"]), text["style"], "film", "", cut=cut["id"])
    return rows


def search(rows: list[dict[str, Any]], query: str, limit: int = 60) -> list[dict[str, Any]]:
    """Rows whose title, label or body contain the query, with where it matched."""

    needle = query.strip()
    if not needle:
        return []
    pattern = re.compile(re.escape(needle), re.IGNORECASE)
    hits = []
    for row in rows:
        for field in ("t", "w", "x"):
            haystack = str(row[field])
            found = pattern.search(haystack)
            if not found:
                continue
            at, end = found.start(), found.end()
            start = max(0, at - 24) if field == "x" else 0
            snippet = haystack[start : end + 60] if field == "x" else haystack
            hits.append({
                **{key: value for key, value in row.items() if key != "x"},
                "field": field,
                "snippet": snippet,
                "clipped": start > 0,
                "at": at - start,
                "len": end - at,
            })
            break
        if len(hits) >= limit:
            break
    return hits
