#!/usr/bin/env python3
"""Assemble a short-drama episode from its cut list.

Three subcommands, deliberately separated so a report can never borrow one's
evidence for another's claim:

``check``   parse and cross-check ``剪辑单.md`` against the project. No rendering.
``inspect`` look at raw clips before planning: likely shot changes, where each
            shot has sound, and a contact sheet. Measurements and pictures only.
``render``  cut video and draw stills, join, mix sound effects and voice lines,
            burn subtitles and screen text, and normalize loudness into
            制作成果/成片/.
``verify``  measure an already-rendered film and print the numbers.

``verify`` prints measurements, never verdicts. Whether the film is any good is
a question for review or for the creator, and no number here answers it.
"""

from __future__ import annotations

import argparse
from array import array
import contextlib
import hashlib
import json
import math
import operator
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path
from typing import Any, Callable, Iterable, NamedTuple, Optional, Sequence, Union

MINIMUM_PYTHON = (3, 9)
if sys.version_info < MINIMUM_PYTHON:
    raise SystemExit(
        "short-drama-edit needs Python {}.{} or newer; this interpreter is {}.{}".format(
            *MINIMUM_PYTHON, sys.version_info.major, sys.version_info.minor
        )
    )

CUT_LIST_NAME = "剪辑单.md"
MOTION_DOCUMENT = "视频提示词.md"
SCREENPLAY_DOCUMENT = "剧本.md"
OUTPUT_DIRECTORY = Path("制作成果") / "成片"
SEGMENT_DIRECTORY = "分段"
FILM_NAME = "成片.mp4"
# What the film was made from, written beside it by render and read by the
# dashboard to tell a current film from a stale, partial or unsubtitled one.
RENDER_RECORD = "渲染记录.json"
# The film the latest render replaced, with its own record, to compare against.
PREVIOUS_FILM = "上一版成片.mp4"
PREVIOUS_RECORD = "上一版渲染记录.json"
# A CJK subtitle needs a font that actually has the glyphs. libass falls back
# through fontconfig when this one is absent, which is the right behaviour: a
# missing font shows as a different typeface, never as empty boxes.
SUBTITLE_FONT = "Noto Sans CJK SC"
_MACOS_CJK_FONT_CANDIDATES = (
    ("PingFang SC", ("/System/Library/Fonts/PingFang.ttc", "/System/Library/Fonts/Supplemental/PingFang.ttc")),
    ("Hiragino Sans GB", ("/System/Library/Fonts/Hiragino Sans GB.ttc",)),
    ("STHeiti", ("/System/Library/Fonts/STHeiti Medium.ttc",)),
)


def _resolve_subtitle_font() -> str:
    """Pick an installed CJK font on macOS when Noto Sans CJK SC is absent."""

    if sys.platform != "darwin":
        return SUBTITLE_FONT
    noto_dirs = (Path("/Library/Fonts"), Path.home() / "Library/Fonts")
    for directory in noto_dirs:
        if directory.is_dir() and any(
            "notosanscjk" in child.name.lower() or "noto sans cjk" in child.name.lower()
            for child in directory.iterdir()
        ):
            return SUBTITLE_FONT
    for family, paths in _MACOS_CJK_FONT_CANDIDATES:
        if any(Path(path).is_file() for path in paths):
            return family
    return SUBTITLE_FONT
# The optional Remotion route ships as source only. Its `node_modules` is
# hundreds of megabytes of third-party code that is neither creative content nor
# part of the skill, so the runnable copy lives outside the project entirely --
# the same rule the suite applies to adapter configuration and credentials.
REMOTION_SOURCE = Path(__file__).resolve().parent.parent / "assets" / "remotion"
REMOTION_SOURCE_FILES = (
    "package.json",
    "tsconfig.json",
    "remotion.config.ts",
    "src/index.ts",
    "src/schema.ts",
    "src/Root.tsx",
    "src/Overlay.tsx",
    "src/Subtitles.tsx",
    "src/font.ts",
    "src/rules.mjs",
    "src/screen/ScreenText.tsx",
    "src/screen/tokens.ts",
    "src/screen/chrome.tsx",
    "src/screen/Caption.tsx",
    "src/screen/Card.tsx",
    "src/screen/SystemPanel.tsx",
    "src/screen/TaskPanel.tsx",
    "src/screen/CornerChip.tsx",
)
DEFAULT_REMOTION_WORKSPACE = Path.home() / ".cache" / "short-drama-edit" / "remotion"
REMOTION_COMPOSITION = "Overlay"
# Remotion defaults its worker count to the machine's core count, and each worker
# is a browser holding a full frame. On a 10-core / 8 GB laptop that took the
# machine down mid-render. Raise this only after measuring the host.
DEFAULT_REMOTION_CONCURRENCY = 2
SUBTITLE_RENDERERS = ("ffmpeg", "remotion")
SCREEN_TEXT_MODES = ("auto", "remotion", "ffmpeg", "off")
FFMPEG_SCREEN_TEXT_STYLES = frozenset({"caption"})

CUT_HEADING = re.compile(r"^##\s+(CUT-[^\s·]+)\s*(?:·\s*(.*))?$")
MOTION_HEADING = re.compile(r"^##\s+(MOTION-[^\s·]+)")
GROUP_HEADING = re.compile(r"^##\s+(GROUP-[^\s·]+)")
MOTION_REFERENCE = re.compile(r"MOTION-[A-Za-z0-9-]+")
FIELD = re.compile(r"^[ \t　]*[-*+][ \t　]+([^：:\n]+?)[ \t]*[：:][ \t]*(.*)$")
_EMPHASIZED_COLON_FIELD = re.compile(
    r"^[ \t　]*[-*+][ \t　]+"
    r"(?:"
    r"\*\*\*([^：:\n*]+?)[ \t　]*[：:][ \t　]*\*\*\*"
    r"|___([^：:\n_]+?)[ \t　]*[：:][ \t　]*___"
    r"|\*\*([^：:\n*]+?)[ \t　]*[：:][ \t　]*\*\*"
    r"|__([^：:\n_]+?)[ \t　]*[：:][ \t　]*__"
    r"|(?<!\*)\*([^：:\n*]+?)[ \t　]*[：:][ \t　]*\*(?!\*)"
    r"|(?<!_)_([^：:\n_]+?)[ \t　]*[：:][ \t　]*_(?!_)"
    r")"
    r"[ \t　]*(.*)$"
)
UNUSED_LINE = re.compile(
    r"^[ \t　]*[-*+][ \t　]+"
    r"(?:"
    r"\*\*\*未采用镜头[ \t　]*[：:][ \t　]*\*\*\*"
    r"|___未采用镜头[ \t　]*[：:][ \t　]*___"
    r"|\*\*未采用镜头[ \t　]*[：:][ \t　]*\*\*"
    r"|__未采用镜头[ \t　]*[：:][ \t　]*__"
    r"|(?<!\*)\*未采用镜头[ \t　]*[：:][ \t　]*\*(?!\*)"
    r"|(?<!_)_未采用镜头[ \t　]*[：:][ \t　]*_(?!_)"
    r"|(?:\*\*\*未采用镜头\*\*\*|___未采用镜头___|\*\*未采用镜头\*\*|__未采用镜头__|(?<!\*)\*未采用镜头\*(?!\*)|(?<!_)_未采用镜头_(?!_)|未采用镜头)"
    r"[ \t　]*[：:]"
    r")"
    r"[ \t　]*(.*)$"
)
_FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})([^\r\n]*)\r?$", re.MULTILINE)
_INLINE_CODE_RE = re.compile(r"(?<!`)(`+)(?!`)([^\r\n]*?)(?<!`)\1(?!`)")
_COPYABLE_BLOCK_RE = re.compile(
    r"^###[ \t\u3000]+(?:可复制提示词|首帧提示词|尾帧提示词)[ \t\u3000]*\r?$",
    re.MULTILINE,
)
_COPYABLE_END_RE = re.compile(r"^#{1,6}[ \t\u3000]+", re.MULTILINE)
# A source line is "MOTION-... · relative/path" (or "GROUP-... · relative/path").
# The separator is the same middle dot the storyboard uses for reference slots,
# so the two documents read alike; a plain slash would collide with the path
# itself. A still cut -- the static 漫剧 route, keyframes and voiceover -- names
# the storyboard shot or the image prompt its picture answers to instead.
SOURCE = re.compile(r"^((?:MOTION|GROUP|SHOT|IMG)-\S+)\s*·\s*(.+?)\s*$")
IMAGE_DOCUMENT = "图片提示词.md"
IMAGE_HEADING = re.compile(r"^##\s+(IMG-[^\s·]+)")
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
# A still holds the screen for as long as it is written to; shorter than this
# it reads as a flash frame rather than a shot.
STILL_MINIMUM = 0.50
# 「运镜：推近 8%」 moves the frame across a still. Past 30% the picture is
# being re-framed, not moved, and the upscale starts to show.
CAMERA_MOVES = ("推近", "拉远", "左移", "右移", "上移", "下移")
CAMERA_MOVE = re.compile(r"^(" + "|".join(CAMERA_MOVES) + r")\s*([0-9]+)\s*[%％]$")
# 「推近 2.5%/秒」: a speed rather than a distance, so a scene's cuts can share
# one and the move runs on through the cut instead of settling at every one.
CAMERA_RATE = re.compile(
    r"^(" + "|".join(CAMERA_MOVES) + r")\s*([0-9]+(?:\.[0-9]+)?)\s*[%％]\s*[/／]\s*秒$"
)
CAMERA_HOLD = "固定"
CAMERA_MOVE_LIMITS = (1, 30)
CAMERA_RATE_LIMITS = (0.1, 10.0)
# A move that starts or stops from rest ramps its speed over this long.
CAMERA_EASE = 0.5
CAMERA_OPPOSITES = {"推近": "拉远", "拉远": "推近", "左移": "右移", "右移": "左移", "上移": "下移", "下移": "上移"}
# Adjacent moves in one scene whose speeds differ by more than this read as a lurch.
CAMERA_SPEED_NOTICE = 0.30
# 「环境声：[<起>] <文件>」 lays a room under the film from this cut on, looping the
# file, until the next 环境声 line (「无」 stops it).
BED_FIELD = "环境声"
BED = re.compile(r"^\s*(?:(-?[0-9]+(?:\.[0-9]+)?)\s+)?(.+?)\s*$")
BED_FADE = 0.3
# verify says this beside the level of each bed: the two numbers are not voice against music.
BED_LEVEL_NOTE = (
    "「同时段原声」含配音和掌声、风雨等现场声，不等于人声；两个响度都是整片统一响度之前量的，"
    "够不够低以手机外放听清每个字为准"
)
# The silent track under a still when there is no video audio to match.
STILL_AUDIO = (48000, "stereo")
# 「配音 N：<起> <文件>」 plays a voice file to its end, from its cut's start plus
# 起. It may run on over the cuts after it (an L-cut), and 起 may be negative, as
# far back as the previous cut's start (a J-cut): the line is part of the film's
# sound, not of one picture.
VOICE_FIELD = re.compile(r"^配音(?:\s*(\d+))?$")
VOICE = re.compile(r"^\s*(-?[0-9]+(?:\.[0-9]+)?)\s+(.+?)\s*$")
VOICE_OVERRUN = 0.05
VOICE_OVERLAP_NOTICE = 0.50
ASPECT_RATIO_TOLERANCE = 0.03
# A sound line's trailing 「（起点：<秒>；增益：<dB>；叠音）」, in any order; 环境声
# takes 「淡入：<秒>；淡出：<秒>」 as well.
SOUND_OPTIONS = re.compile(
    r"[（(]\s*((?:(?:起点|增益|淡入|淡出)[：:]|叠音(?=\s*(?:[；;）)]|$)))[^（）()]*)[）)]\s*$"
)
SOUND_OPTION = re.compile(r"^(起点|增益|淡入|淡出)[：:]\s*([+-]?[0-9]+(?:\.[0-9]+)?)\s*(dB)?$", re.I)
# What counts as audible in a voice file: a 20 ms window within this many dB of
# its loudest window. TTS pads each line with a breath of silence at both ends;
# measured on the files, the checks would keep two lines 0.4 s apart that are
# not overlapping at all.
AUDIBLE_RANGE_DB = 40.0
AUDIBLE_WINDOW = 0.02
AUDIBLE_RATE = 8000
# 「原声」 is what render does with a video cut's own sound. 声音 stays a remark.
CLIP_SOUND_FIELD = "原声"
CLIP_SOUND_TERM = re.compile(r"^(增益|提前|延后)\s*[：:]?\s*([+-]?[0-9]+(?:\.[0-9]+)?)\s*(dB|秒|s)?$", re.I)
# Two takes butted together step from one waveform to another, which clicks.
# Each side of such a seam closes over this many seconds; a cut that runs
# straight on in the same clip is left alone.
SEAM_FADE = 0.003
# A clip running straight on at another gain moves to it over this many seconds.
GAIN_RAMP = 0.06
# How far ahead of the wanted source frame render seeks.
SEEK_MARGIN = 0.001
# Stills are RGB. Left to itself ffmpeg turns them into yuv by the BT.601 rule,
# and a frame held after its own clip changes colour at the cut.
BT709 = "scale=out_color_matrix=bt709:out_range=tv,setparams=colorspace=bt709:range=tv"
# Two reads of one clip this close together are the same unbroken recording.
SAMPLE_GAP = 0.00005
# A sound track may start later than its picture; keep that silence, so a second
# in the clip is the same second in its sound. Resampled before any trimming:
# afterwards, the hard edge would ring where two halves of a wave meet.
SOUND_FROM_ZERO = "aresample=48000:async=1:first_pts=0"
# A sound that arrives before its picture eases in over the shot already playing.
CLIP_LEAD_FADE = 0.03
# `inspect`: a scene score above this is listed as a likely shot change inside a
# clip, and a window this far under the clip's loud passages counts as a gap.
SHOT_CHANGE_SCORE = 0.2
SPEECH_RANGE_DB = 14.0
SPEECH_JOIN_GAP = 0.25
SPEECH_SHORTEST = 0.08
# An edge this far inside a voiced stretch may be cutting a word.
SPEECH_EDGE = 0.06
SHEET_COLUMNS = 8
SHEET_STEP = 0.25
SHEET_CELLS = 128
SHEET_WIDTH = 320
# verify's cut preview: frames on each side of a cut, and cuts per sheet.
SEAM_FRAMES = 3
SEAM_ROWS = 30
SEAM_WIDTH = 240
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
_RANGE_DASH = RANGE_DASH
_SECONDS = SECONDS
SUBTITLE_WINDOW = re.compile(rf"^\s*({_SECONDS})\s*{_RANGE_DASH}\s*({_SECONDS})\s*$")
# One shot can carry several lines: an exchange of three is one shot, not three.
# Numbered fields keep them ordered and let each one state its own window.
SUBTITLE_FIELD = re.compile(r"^字幕(?:\s*(\d+))?$")
SUBTITLE_CUE = re.compile(
    rf"^\s*({_SECONDS})\s*{_RANGE_DASH}\s*({_SECONDS})\s+(.+?)\s*$"
)
# Burned subtitles follow GY/T 288 and short-drama practice: no closing
# punctuation, a pause inside a line shows as a full-width space, and ？ ！ … — stay
# because they change how the line reads: a question, a cry, a line trailing off
# or cut short. Only the burned text changes: the cut
# list keeps the screenplay's punctuation, so the line is still checked against
# 剧本.md as written. ASCII marks are left alone mid-line: they sit inside
# numbers such as 1,000.
SUBTITLE_PAUSE_MARKS = "，、；：。"
SUBTITLE_KEPT_END_MARKS = "？！?!…—"
SUBTITLE_CLOSERS = "”’」』）)】》"
SUBTITLE_END_MARKS = "".join(
    mark for mark in "，、；：。…—～！？,.;:!?~" if mark not in SUBTITLE_KEPT_END_MARKS
)
# One line on screen: a longer line is split at its pauses into cues shown one
# after another, each given a share of the window by its character count.
# CJK lines cap at 12 visible characters; space-delimited Latin/English lines
# wrap on word boundaries at 40 characters so words are never chopped mid-word.
SUBTITLE_MAX_VISIBLE = 12
SUBTITLE_MAX_VISIBLE_LANDSCAPE = 22
SUBTITLE_MAX_LATIN = 40
# 「不！」「什么？！」: this many characters or fewer flash by as a cue of their own.
SUBTITLE_SHORT_CRY = 2
# Scripts written without spaces between words; any other letters wrap on spaces.
# Scripts that separate words with spaces. Only a line written entirely in
# these wraps on word boundaries; anything else -- CJK, kana, Hangul, Thai, Lao,
# Khmer, Myanmar, or a script not listed -- keeps the per-character split, which
# always respects the line limit.
_SPACED_SCRIPTS = (
    "LATIN", "CYRILLIC", "GREEK", "ARMENIAN", "GEORGIAN", "HEBREW", "ARABIC",
    "DEVANAGARI", "BENGALI", "GURMUKHI", "GUJARATI", "TAMIL", "TELUGU", "KANNADA",
    "MALAYALAM",
)
# 「字幕：… （重点：词｜词）」 marks words to highlight; they must occur in the line.
SUBTITLE_KEYWORDS = re.compile(r"[（(]重点[：:]\s*(.+?)\s*[）)]\s*$")
# Colour by who is speaking, read from 剧本.md rather than written again here:
# `[VO] 系统：` / `[VO] System:` is the system voice, any other `[VO]` an inner or narrating voice.
# BEGIN SHARED: dialogue
# 剧本.md dialogue, as `short-drama-write/references/screenplay-format.md` §3.2
# defines it: `角色名（可选提示）：台词`. A Chinese screenplay puts a full-width
# `：` after the speaker; a half-width `:` is dialogue only for a declared or
# recurring speaker, and inside a `[VO]` / `[OS]` line. Every reader -- the write
# skill's estimate, the cross-document checker, the dashboard and the edit
# tool -- reads speakers through this one grammar.
DIALOGUE_WS = r"[ \t　]"
MAX_SPEAKER_LENGTH = 40
VOICED_TAGS = frozenset({"VO", "OS"})
PRODUCTION_TAGS = ("VO", "OS", "SFX", "画面文字", "连续性", "转场")
# A clock (`07:30`) or a URL scheme is never a speaker.
NOT_SPEAKER_PREFIX = (
    r"(?!\d{1,2}[:：]\d{2}(?:\D|$))"
    r"(?![A-Za-z][A-Za-z0-9+.-]*://)"
    r"(?!(?:https?|ftp|mailto|file|ws|wss):(?://|\s|$))"
)
SPEAKER_TOKEN = r"[^\s：:（）()\[\]#，。！？；,!?;—]+"
SPEAKER_LABEL = (
    rf"(?=.{{1,{MAX_SPEAKER_LENGTH}}}(?:{DIALOGUE_WS}*[（(]|：|:))"
    rf"{SPEAKER_TOKEN}(?: {SPEAKER_TOKEN}){{0,3}}"
)
OPTIONAL_CUE = (
    rf"(?:{DIALOGUE_WS}*(?:（(?P<cue_fw>[^（）\r\n]+)）|\((?P<cue_hw>[^()\r\n]+)\)))?"
)
OPTIONAL_CUE_UNNAMED = rf"(?:{DIALOGUE_WS}*(?:（[^（）\r\n]+）|\([^()\r\n]+\)))?"
# Any speaker, full-width colon: dialogue when the speaker is declared, otherwise
# a colon-led phrase the write owner must sort out (`第二格：…`).
FULLWIDTH_DIALOGUE_RE = re.compile(
    rf"^{NOT_SPEAKER_PREFIX}(?P<speaker>{SPEAKER_LABEL}){OPTIONAL_CUE}："
    rf"{DIALOGUE_WS}*(?P<text>\S[\s\S]*)$"
)
# Either colon: a declared speaker's line, or the body of a `[VO]` / `[OS]` tag.
DIALOGUE_LINE_RE = re.compile(
    rf"^{NOT_SPEAKER_PREFIX}(?P<speaker>{SPEAKER_LABEL}){OPTIONAL_CUE}[：:]"
    rf"{DIALOGUE_WS}*(?P<text>\S[\s\S]*)$"
)
ASCII_DIALOGUE_HEAD_RE = re.compile(
    rf"^{NOT_SPEAKER_PREFIX}{SPEAKER_LABEL}{OPTIONAL_CUE_UNNAMED}:{DIALOGUE_WS}*\S"
)
PRODUCTION_TAG_RE = re.compile(
    r"^\[(?P<tag>VO|OS|SFX|画面文字|连续性|转场)\]\s*(?P<body>\S[\s\S]*)$"
)
ANY_TAG_RE = re.compile(r"^\[(?P<tag>[^\]\r\n]+)\]")
MALFORMED_TAG_RE = re.compile(r"^\[(?:VO|OS|SFX|画面文字|连续性|转场)(?:\s|：|:)")
# `人物：` declares the cast, before the first scene or right under a scene heading.
CAST_LINE_RE = re.compile(
    rf"^{DIALOGUE_WS}*(?:[-*+]{DIALOGUE_WS}+)?(?:人物{DIALOGUE_WS}*[：:]|"
    rf"(?P<m>\*\*\*|___|\*\*|__|\*|_)人物(?:{DIALOGUE_WS}*(?P=m){DIALOGUE_WS}*[：:]"
    rf"|{DIALOGUE_WS}*[：:]{DIALOGUE_WS}*(?P=m))"
    rf"){DIALOGUE_WS}*(?P<body>.*)$"
)
CAST_PLACEHOLDERS = frozenset(
    {
        "无", "暂无", "待定", "待补", "待确认", "待填", "填写", "未定", "略", "空", "未知",
        "tbd", "todo", "tba", "none", "null", "n/a", "na", "nil",
    }
)
DIALOGUE_COMMENT_RE = re.compile(r"<!--[\s\S]*?-->")
CLOCK_PREFIX_RE = re.compile(r"^\d{1,2}[:：]\d{2}(?=\D|$)")
URL_SCHEME_NON_SPEAKER_RE = re.compile(r"^(?:https?|ftp|mailto|file|ws|wss)$", re.IGNORECASE)
BARE_INTEGER_RE = re.compile(r"^(?:[0０]+|[1-9１-９]\d*)$")
DISQUALIFYING_SPEAKER_PUNCT_RE = re.compile(r"[，。！？；、,;!?”“’‘\"—…《》<>\[\]【】]")


def is_placeholder_cast_token(token: str) -> bool:
    return (
        not token
        or token.lower() in CAST_PLACEHOLDERS
        or token.startswith(("【", "[", "<", "〈", "《", "{"))
        or token.endswith(("】", "]", ">", "〉", "》", "}"))
        or (token.startswith("__") and token.endswith("__"))
        or re.fullmatch(r"[-–—.~…？?＊*＿_]+", token) is not None
    )


def parse_cast_speakers(raw_body: str) -> set[str]:
    """Valid speaker names from a `人物：` declaration body."""
    cleaned = DIALOGUE_COMMENT_RE.sub("", raw_body).strip()
    previous: Optional[str] = None
    while previous != cleaned:
        previous = cleaned
        cleaned = re.sub(r"（[^（）]*）|\([^()]*\)", "", cleaned)
    cleaned = re.sub(
        r"[。．；;，,、\s]+$", "", re.sub(r"(?i)\bn\s*/\s*a\b", "", cleaned)
    ).strip()
    if not cleaned or is_placeholder_cast_token(cleaned):
        return set()
    speakers: set[str] = set()
    # Only explicit list separators split the cast: a space may sit inside one
    # name (陈 默, Dr. Lin), so guessing from spacing splits or merges wrongly.
    for raw_item in re.split(r"[、，,；;｜|/]+", cleaned):
        normalized = " ".join(re.sub(r"[。．]+$", "", raw_item.strip()).strip().split())
        if (
            not is_placeholder_cast_token(normalized)
            and len(normalized) <= MAX_SPEAKER_LENGTH
            and FULLWIDTH_DIALOGUE_RE.fullmatch(f"{normalized}：占位") is not None
        ):
            speakers.add(normalized)
    return speakers


def is_latin_speaker_phrase(name: str) -> bool:
    tokens = name.split()
    if not (1 <= len(tokens) <= 4 and len(name) <= MAX_SPEAKER_LENGTH):
        return False
    has_latin = False
    for ch in name:
        if ch.isspace() or ch in ".-'’" or (ch.isascii() and ch.isdigit()):
            continue
        if ch.isalpha() and "LATIN" in unicodedata.name(ch, ""):
            has_latin = True
            continue
        return False
    return has_latin


def is_plausible_auto_speaker(candidate: str, occurrences: int) -> bool:
    """Structural-only speaker filter when no `人物：` is declared."""
    name = " ".join(candidate.split())
    if (
        not name
        or len(name) > MAX_SPEAKER_LENGTH
        or name.startswith(("[", "【"))
        or CLOCK_PREFIX_RE.match(name) is not None
        or URL_SCHEME_NON_SPEAKER_RE.fullmatch(name) is not None
        or BARE_INTEGER_RE.fullmatch(name) is not None
        or DISQUALIFYING_SPEAKER_PUNCT_RE.search(name) is not None
    ):
        return False
    if occurrences >= 2 or is_latin_speaker_phrase(name):
        return True
    return 1 <= len(re.sub(r"[\s.\-·・]", "", name)) <= 6


def _starts_another_block(line: str) -> bool:
    return (
        DIALOGUE_LINE_RE.fullmatch(line) is not None
        or ASCII_DIALOGUE_HEAD_RE.match(line) is not None
        or PRODUCTION_TAG_RE.fullmatch(line) is not None
        or ANY_TAG_RE.match(line) is not None
        or MALFORMED_TAG_RE.match(line) is not None
    )


def discover_speakers(paragraphs: Iterable[str]) -> frozenset[str]:
    """Speakers of a screenplay with no `人物：`, from its in-scene paragraphs.

    A name counts once it opens a line with a full-width colon or a `[VO]` /
    `[OS]` line, or opens two lines with any colon -- and still looks like a name.
    """
    counts: dict[str, int] = {}
    strong: dict[str, int] = {}

    def record(raw: str, is_strong: bool) -> None:
        name = " ".join(raw.split())
        counts[name] = counts.get(name, 0) + 1
        if is_strong:
            strong[name] = strong.get(name, 0) + 1

    for raw in paragraphs:
        paragraph = DIALOGUE_COMMENT_RE.sub("", raw).strip()
        lines = [line.strip() for line in paragraph.splitlines() if line.strip()]
        if len(lines) > 1 and any(_starts_another_block(line) for line in lines[1:]):
            continue
        tag = PRODUCTION_TAG_RE.fullmatch(paragraph)
        if tag and tag.group("tag") in VOICED_TAGS:
            voice = DIALOGUE_LINE_RE.fullmatch(tag.group("body"))
            if voice:
                record(voice.group("speaker"), True)
        elif not (tag or ANY_TAG_RE.match(paragraph) or MALFORMED_TAG_RE.match(paragraph)):
            fullwidth = FULLWIDTH_DIALOGUE_RE.fullmatch(paragraph)
            if fullwidth is not None:
                record(fullwidth.group("speaker"), True)
            else:
                either = DIALOGUE_LINE_RE.fullmatch(paragraph)
                if either is not None:
                    record(either.group("speaker"), False)

    return frozenset(
        name
        for name, count in counts.items()
        if (strong.get(name, 0) >= 1 or count >= 2) and is_plausible_auto_speaker(name, count)
    )


def spoken_line(
    paragraph: str, speakers: Iterable[str]
) -> Optional[tuple[str, re.Match[str]]]:
    """`(tag, match)` when the paragraph is a spoken line, else None.

    `tag` is `VO`, `OS` or `""`; the match carries `speaker`, `cue_fw` / `cue_hw`
    and `text`. `[VO]` / `[OS]` lines speak whoever they name; a plain line only
    when its speaker is one of `speakers`. A paragraph whose later line opens
    another block lacks a separator and is not a spoken line.
    """
    active = frozenset(speakers)
    text = DIALOGUE_COMMENT_RE.sub("", paragraph).strip()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) > 1:
        for line in lines[1:]:
            later = DIALOGUE_LINE_RE.fullmatch(line)
            if (later is not None and later.group("speaker") in active) or (
                FULLWIDTH_DIALOGUE_RE.fullmatch(line) is not None
                or ASCII_DIALOGUE_HEAD_RE.match(line) is not None
                or PRODUCTION_TAG_RE.fullmatch(line) is not None
                or ANY_TAG_RE.match(line) is not None
                or MALFORMED_TAG_RE.match(line) is not None
            ):
                return None
    tag = PRODUCTION_TAG_RE.fullmatch(text)
    if tag is not None:
        if tag.group("tag") not in VOICED_TAGS:
            return None
        voice = DIALOGUE_LINE_RE.fullmatch(tag.group("body"))
        return (tag.group("tag"), voice) if voice is not None else None
    if ANY_TAG_RE.match(text) or MALFORMED_TAG_RE.match(text):
        return None
    plain = DIALOGUE_LINE_RE.fullmatch(text)
    if plain is not None and plain.group("speaker") in active:
        return ("", plain)
    return None


# `[VO]` / `[OS]` belong at the head of the line. Written after the speaker
# (`系统音（冰冷机械音）[VO]：…`, `林晚[OS]：…`) the line matches no dialogue
# grammar and would silently read as action.
MISPLACED_VOICE_TAG_RE = re.compile(
    rf"^{NOT_SPEAKER_PREFIX}(?P<speaker>{SPEAKER_LABEL}){OPTIONAL_CUE}"
    rf"{DIALOGUE_WS}*\[(?P<tag>VO|OS)\]{OPTIONAL_CUE_UNNAMED}{DIALOGUE_WS}*[：:]"
)


def misplaced_voice_tag(paragraph: str) -> Optional[str]:
    """The `VO` / `OS` tag written after the speaker's name, or None.

    Checks the paragraph's first line; a correct line-leading tag never matches.
    """
    text = DIALOGUE_COMMENT_RE.sub("", paragraph).strip()
    first = text.splitlines()[0].strip() if text else ""
    if not first or ANY_TAG_RE.match(first):
        return None
    found = MISPLACED_VOICE_TAG_RE.match(first)
    return found.group("tag") if found is not None else None


# A fenced example in 剧本.md is not screenplay. The opener follows CommonMark:
# up to three spaces of indent, three or more backticks or tildes, and a
# backtick fence whose info string contains a backtick is not a fence.
SCREENPLAY_FENCE_OPEN_RE = re.compile(r"^[ \t\u3000]{0,3}(`{3,}|~{3,})([^\r\n]*)$")


def fence_open(line_text: str) -> Optional[tuple[str, int]]:
    """The fence character and length if `line_text` opens a fenced block."""
    match = SCREENPLAY_FENCE_OPEN_RE.match(line_text)
    if match is None or (match.group(1)[0] == "`" and "`" in match.group(2)):
        return None
    return match.group(1)[0], len(match.group(1))


def fence_close(line_text: str, fence_char: str, min_length: int) -> bool:
    """Whether `line_text` closes a fence opened with `fence_char` × `min_length`."""
    return (
        re.match(
            rf"^[ \t\u3000]{{0,3}}{re.escape(fence_char)}{{{min_length},}}[ \t\u3000]*$",
            line_text,
        )
        is not None
    )


WORD_SCRIPTS = ("LATIN", "CYRILLIC", "GREEK")
WORD_JOINERS = frozenset("'’-")
_VOICED_CJK_PUNCT_RE = re.compile(r"[，。！？、；：「」『』《》【】￥…]")
_VOICED_NUMERIC_CUE_RE = re.compile(r"[$€£¢%/!?.]")


def strip_comments_and_format_chars(text: str) -> str:
    return "".join(
        ch for ch in DIALOGUE_COMMENT_RE.sub("", text) if unicodedata.category(ch) != "Cf"
    )


def spoken_characters(line: str) -> int:
    """Characters on the page that are spoken: no whitespace, comments or directions.

    This is the `dialogue_characters` the estimate reports and the dashboard
    shows; `voiced_units` below is what pacing prices (punctuation is silent).
    """
    return len(
        re.sub(r"\s", "", re.sub(r"（[^）]*）|\([^)]*\)", "", strip_comments_and_format_chars(line)))
    )


def is_word_letter(character: str) -> bool:
    return character.isalpha() and any(
        script in unicodedata.name(character, "") for script in WORD_SCRIPTS
    )


def voiced_units(line: str, *, prefer_words: bool = False) -> tuple[int, int]:
    """What a speaker actually pronounces, as (characters, words).

    Directions in brackets, whitespace, punctuation and symbols are silent;
    Latin, Cyrillic and Greek count as words, everything else per character.
    """
    cleaned = strip_comments_and_format_chars(line)
    text = "".join(
        ch
        for ch in unicodedata.normalize("NFC", re.sub(r"（[^）]*）|\([^)]*\)", "", cleaned))
        if unicodedata.category(ch) != "Cf"
    )
    characters = words = 0
    digit_runs: list[int] = []
    position, length = 0, len(text)
    while position < length:
        character = text[position]
        if is_word_letter(character) or character.isdigit():
            end, has_letter, digits = position, False, 0
            while end < length:
                current = text[end]
                if is_word_letter(current):
                    has_letter = True
                elif unicodedata.category(current).startswith("M"):
                    pass
                elif current.isdigit():
                    digits += 1
                elif (
                    not has_letter
                    and digits > 0
                    and current in ".,"
                    and end + 1 < length
                    and text[end + 1].isdigit()
                ):
                    pass
                elif not (
                    current in WORD_JOINERS
                    and end + 1 < length
                    and (is_word_letter(text[end + 1]) or text[end + 1].isdigit())
                ):
                    break
                end += 1
            if has_letter:
                words += 1
            else:
                digit_runs.append(digits)
            position = end
            continue
        if not character.isspace() and unicodedata.category(character)[0] not in "PMSC":
            characters += 1
        position += 1
    if (words and not characters) or (
        not words
        and not characters
        and digit_runs
        and _VOICED_CJK_PUNCT_RE.search(text) is None
        and (prefer_words or _VOICED_NUMERIC_CUE_RE.search(text) is not None)
    ):
        words += len(digit_runs)
    else:
        characters += sum(digit_runs)
    return characters, words
# END SHARED: dialogue
# A line that opens a spoken block: the shared speaker grammar, either colon,
# optionally inside `[VO]` / `[OS]`. Only `[VO]` matters for colour, so a plain
# colon-led line just starts a new block here.
SPOKEN_BLOCK_HEAD = re.compile(
    rf"^(?:\[(VO|OS)\]{DIALOGUE_WS}*)?{NOT_SPEAKER_PREFIX}({SPEAKER_LABEL})"
    rf"{OPTIONAL_CUE_UNNAMED}[：:]{DIALOGUE_WS}*(.*)$"
)
NON_SPOKEN_TAG_LINE = re.compile(r"^\s*\[(?!(?:VO|OS)\])[^\]\r\n]+\]")
# The system voice is a speaker whose name ends in 系统 / System (签到系统,
# AI SYSTEM), not any name that merely contains it (系统管理员老王 is a person).
_SYSTEM_SPEAKER = re.compile(r"(?:系统|(?<![A-Za-z])system)$", re.I)
# Text the picture had to leave blank -- a system panel, a countdown, follower
# counts on a monitor -- because video models garble it. It is drawn here, over
# the finished picture, and every item must come from a [画面文字] line.
SCREEN_TEXT_FIELD = re.compile(r"^画面文字(?:\s*(\d+))?$")
SCREEN_TEXT_STYLES = {
    "字卡": "caption",
    "字卡左": "caption",
    "字卡右": "caption",
    "卡片": "card",
    "系统面板": "system",
    "任务面板": "task",
    "角标": "corner",
}
# Which side of a landscape frame the caption stands on, when the cut list says.
CAPTION_SIDES = {"字卡左": "left", "字卡右": "right"}
SCREEN_TEXT = re.compile(
    rf"^\s*({_SECONDS})\s*{_RANGE_DASH}\s*({_SECONDS})\s+("
    + "|".join(SCREEN_TEXT_STYLES)
    + r")\s+(.+?)\s*$"
)
SCREEN_TEXT_ITEM_SEPARATOR = "｜"
COUNTDOWN = re.compile(r"[（(]倒计时[：:]\s*([0-9]+(?:\.[0-9]+)?|接续)\s*[）)]\s*$")
COUNTDOWN_STYLES = {"任务面板", "角标"}
# 「现金 10 万（传说）」: an item's rarity sets its colour. Unmarked items are 稀有.
RARITY = re.compile(r"[（(](传说|史诗|稀有)[）)]$")
RARITY_STYLES = {"系统面板", "任务面板"}
# Caption and the three panels share the main upper-frame slot; the chip has its own corner.
SCREEN_TEXT_SLOTS = {
    "字卡": "面板",
    "字卡左": "面板",
    "字卡右": "面板",
    "卡片": "面板",
    "系统面板": "面板",
    "任务面板": "面板",
    "角标": "角标",
}
SCREENPLAY_SCREEN_TEXT = re.compile(r"^\s*\[画面文字\]\s*(.+?)\s*$", re.MULTILINE)
SCREENPLAY_SCENE_HEADING = re.compile(r"^##\s+(?:[A-Za-z0-9]+-)*SC[0-9]+\b(.*)$", re.MULTILINE)
PROGRESS_ITEM = re.compile(r"^\s*([0-9][0-9,]*)\s*[/／]\s*([0-9][0-9,]*)\s*$")
# Two pieces of the same screen text that meet at a cut are one piece on
# screen: a chip that persists across five shots must not re-enter five times.
SCREEN_TEXT_JOIN_GAP = 0.05
SOUND_EFFECT_FIELD = re.compile(r"^音效(?:\s*(\d+))?$")
# Every field a cut may carry. A new field belongs here and in format-spec.md.
NUMBERED_FIELDS = (
    (SUBTITLE_FIELD, "字幕"), (SCREEN_TEXT_FIELD, "画面文字"), (SOUND_EFFECT_FIELD, "音效"),
    (VOICE_FIELD, "配音"),
)
SINGLE_FIELDS = frozenset({
    "来源", "入点", "出点", "时长", "取舍", "重放", "声音", CLIP_SOUND_FIELD, "画面", "字幕时间",
    "运镜", BED_FIELD,
})
# Written for people and never executed, so a number on them changes nothing.
NOTE_FIELDS = frozenset({"声音", "取舍"})
GAIN_LIMITS = (-40.0, 6.0)
# A shot-match is three numbers and nothing else. Anything richer belongs in a
# grading tool, and anything implicit belongs nowhere: a correction the cut list
# does not state is a correction no reviewer can see.
PICTURE_KEYS = {"亮度": "brightness", "饱和": "saturation", "色温": "warmth"}
PICTURE_TERM = re.compile(r"(亮度|饱和|色温)\s*([+-]?[0-9]*\.?[0-9]+)")
# Each term's real range, not a symmetric magnitude: ffmpeg's `eq` takes
# saturation in 0..3, so a negative value that passes an abs() bound is accepted
# by the document and then rejected by the renderer, halfway through a render.
PICTURE_LIMITS = {
    "brightness": (-0.25, 0.25),
    "saturation": (0.0, 2.0),
    "warmth": (-30.0, 30.0),
}
# 「画面：不校」 keeps a cut exactly as generated: no stated correction and no
# automatic one. 「画面：无」 only says nothing is stated.
PICTURE_UNTOUCHED = "不校"
# Clips are generated one by one and come back up to ~35 luma apart at a cut,
# which reads as a flash. Within one scene, render pulls each cut this far
# toward the scene's median per-channel mean and spread: close enough to stop
# the flash, short of flattening a deliberate change inside the scene.
SHOT_MATCH_STRENGTH = 0.7
# A near-flat clip (a black insert) has almost no spread; stretching it to the
# scene's would amplify noise, so the gain is held to a plausible grade.
SHOT_MATCH_GAIN_LIMITS = (0.6, 1.6)
SHOT_MATCH_SAMPLE = "fps=4,scale=64:-2"
STORYBOARD_DOCUMENT = "分镜.md"
SHOT_HEADING = re.compile(r"^##\s+(SHOT-[^\s·]+)")
SHOT_REFERENCE = re.compile(r"SHOT-[A-Za-z0-9-]+")
# The same scene-id shape the cross-document checker accepts, season prefix included.
SCENE_ID = re.compile(r"(?:[A-Za-z0-9]+-)+SC[0-9]+")
QUOTED_SPAN = re.compile(r'「[^」]*」|『[^』]*』|“[^”]*”|"[^"]*"')
# verify reads the delivered film at this size in grey, one value per pixel.
FRAME_PROBE_SIZE = (90, 160)
# A frame is suspect when it differs from both neighbours by more than this
# (mean absolute difference, 0-255) while the neighbours differ from each other
# by less than this share of it: a picture that belongs to neither side, such
# as a strip of another shot decoded into the top of the frame.
FLASH_FRAME_DIFFERENCE = 8.0
FLASH_NEIGHBOUR_SHARE = 0.5
# A panel entering over 2-3 frames of glitch trips the detector too; a suspect
# frame this soon after a screen text starts is labelled as that.
SCREEN_TEXT_ENTRANCE = 0.15
# Mean-luma change across a cut (0-255) above which verify asks for a look.
CUT_JUMP_NOTICE = 20.0
# verify compares the film's sound on either side of each cut: RMS over a
# window this long, kept this far off the cut so neither side straddles it,
# decoded at this rate as two channels, each measured on its own so that
# out-of-phase stereo does not cancel. Silence measures -inf and is held to
# the floor.
CUT_LEVEL_WINDOW = 0.4
CUT_LEVEL_GUARD = 0.03
CUT_LEVEL_RATE = 16000
CUT_LEVEL_CHANNELS = 2
CUT_LEVEL_FLOOR = -70.0
# A side shorter than this, on a very short cut, says too little to compare.
CUT_LEVEL_SHORTEST = 0.1
# Listing threshold (craft_default, EDT-23), not a quality gate: a level change
# across a cut above this many dB is listed to listen to. Assembled films jump
# this much at about a third of their cuts, some of them intended impacts.
CUT_LEVEL_NOTICE = 10.0
TOLERANCE = 0.005
# Room left under the declared true peak for what the AAC encoder adds back.
PEAK_RESERVE_DB = 1.0
# How far under the target the limiter may leave the film before its gain is raised, once.
LOUDNESS_SHORTFALL = 0.3
PEAK_RATE = 192000
PEAK_WINDOW = 0.02
PEAK_LEVEL = re.compile(r"pts_time:([0-9.]+)\s+lavfi\.astats\.Overall\.Peak_level=(\S+)")
# Limited peaks render reports: at least this deep, one entry per blow or run of blows, the deepest few.
PEAK_LIMITED_NOTICE = 1.0
PEAK_JOIN_GAP = 1.0
PEAKS_LISTED = 5
# ffmpeg's `noise` strength runs to 100, which is snow, not grain. The useful
# band for a finished film is single digits; the cap keeps a typo from shipping
# a broken-signal look that measures perfectly fine.


class EditError(Exception):
    """A defect in the cut list or its inputs, reported rather than raised through."""


class ScreenText(NamedTuple):
    start: float
    end: float
    style: str
    items: tuple[str, ...]
    # Seconds left at `start`; None when nothing counts down.
    countdown: Optional[float] = None
    # 「倒计时：接续」 carries on from the latest earlier countdown in the film.
    resume: bool = False
    # One per item: 传说 / 史诗 / 稀有, or None where the item names none.
    rarities: tuple[Optional[str], ...] = ()


# (start, end, text as in 剧本.md, words to highlight); times relative to the cut.
Subtitle = tuple[Optional[float], Optional[float], str, tuple[str, ...]]


class SoundEffect(NamedTuple):
    start: float
    end: float
    path: str
    gain_db: float = 0.0
    # 「起点」: where in the file playback begins.
    offset: float = 0.0


class CameraMove(NamedTuple):
    """「运镜」 on a still: 固定, a push, pull or pan of `amount` percent, or at `rate` %/s."""

    kind: str = CAMERA_HOLD
    amount: float = 0
    rate: Optional[float] = None


class Bed(NamedTuple):
    """One 「环境声」 line: from `start` seconds into its cut, `path` looping; None is 「无」.

    `fade_out` is None when unwritten; on 「无」 it is how the bed before it goes out.
    """

    start: float
    path: Optional[str]
    gain_db: float = 0.0
    offset: float = 0.0
    fade_in: float = BED_FADE
    fade_out: Optional[float] = None


class Placed(NamedTuple):
    """A sound laid on the film: output start and length, the file, and how it is played."""

    start: float
    duration: float
    path: str
    gain_db: float = 0.0
    offset: float = 0.0
    loop: bool = False
    fade_in: float = 0.0
    fade_out: float = 0.05


class Voice(NamedTuple):
    """One 「配音」 line: the file from `offset` to its end, `start` seconds into the cut."""

    start: float
    path: str
    gain_db: float = 0.0
    offset: float = 0.0


class ClipSound(NamedTuple):
    """「原声」 of one video cut: how its own sound is used.

    `lead` seconds of it start before the picture (J-cut) and `tail` seconds
    run on after it (L-cut), both read from the same clip, on either side of
    入点 and 出点.
    """

    muted: bool = False
    gain_db: float = 0.0
    lead: float = 0.0
    tail: float = 0.0


class Audible(NamedTuple):
    """A sound file's length and the span inside it that is not silence, in seconds."""

    duration: float
    head: float
    tail: float


class Cut(NamedTuple):
    cut_id: str
    title: str
    # The source ID: MOTION-... for a video cut, SHOT-... or IMG-... for a still.
    motion: str
    media: str
    start: float
    end: float
    declared: float
    subtitles: tuple[Subtitle, ...]
    picture: dict[str, float]
    line_number: int
    screen_texts: tuple[ScreenText, ...] = ()
    sound_effects: tuple[SoundEffect, ...] = ()
    # 「画面：不校」: neither a stated nor an automatic correction.
    untouched: bool = False
    # Stills only; None on a video cut.
    move: Optional[CameraMove] = None
    voices: tuple[Voice, ...] = ()
    bed: Optional[Bed] = None
    # 「重放：<叙事理由>」 explicitly permits reusing overlapping source video frames.
    replay: Optional[str] = None
    # Per-voice 「（叠音）」 flags aligned with `voices`, keeping `Voice` a 4-tuple.
    voice_overlaps: tuple[bool, ...] = ()
    sound: ClipSound = ClipSound()
    # (name, line) of fields render does not know.
    unknown_fields: tuple[tuple[str, int], ...] = ()

    @property
    def still(self) -> bool:
        return not self.motion.startswith(("MOTION-", "GROUP-"))


DEFAULT_TRUE_PEAK_DBTP = -1.5


class Delivery(NamedTuple):
    target_seconds: Optional[float]
    loudness_lufs: Optional[float]
    burn_subtitles: bool
    frame_size: Optional[tuple[int, int]]
    fps: Optional[float]
    grain: Optional[float]
    # 「接镜匹配：无」 turns the automatic within-scene match off.
    shot_match: bool = True
    true_peak_dbtp: float = DEFAULT_TRUE_PEAK_DBTP
    end_fade: Optional[float] = None
    unknown_fields: tuple[str, ...] = ()


class ChannelStats(NamedTuple):
    """Per-channel (R, G, B) mean and standard deviation, 0-255."""

    mean: tuple[float, ...]
    spread: tuple[float, ...]


class ShotMatch(NamedTuple):
    """Per-channel `value * gain + offset`, applied to one cut."""

    gains: tuple[float, ...]
    offsets: tuple[float, ...]


def _seconds(raw: str, *, field: str, line: int) -> float:
    # The shared seconds grammar: `3`, `3.00`, `.5`. float() alone would also
    # take `nan`, `inf` and `1_0`.
    if re.fullmatch(SECONDS, raw.strip()) is None:
        raise EditError(f"{CUT_LIST_NAME}:{line}: {field} 不是秒数: {raw!r}")
    return float(raw.strip())


def _strip_field_emphasis(key: str) -> str:
    """Strip balanced outer Markdown emphasis (`**...**`, `__...__`, `*...*`, `_..._`)."""

    cleaned = key.strip()
    while True:
        for marker in ("**", "__", "*", "_"):
            if (
                len(cleaned) > 2 * len(marker)
                and cleaned.startswith(marker)
                and cleaned.endswith(marker)
            ):
                inner = cleaned[len(marker) : -len(marker)].strip()
                if inner and marker not in inner:
                    cleaned = inner
                    break
        else:
            return cleaned


def _match_field(raw: str) -> Optional[tuple[str, str]]:
    """Match a bullet field line, accepting emphasis around either `key` or `key：`."""

    emph = _EMPHASIZED_COLON_FIELD.match(raw)
    if emph:
        key = next(group for group in emph.groups()[:-1] if group is not None)
        return key.strip(), emph.groups()[-1].strip()
    plain = FIELD.match(raw)
    if plain:
        return _strip_field_emphasis(plain.group(1)), plain.group(2).strip()
    return None


def _normalize_markdown_text(text: str) -> str:
    if text.startswith("\ufeff"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _line_opens_multiline_comment(line: str) -> bool:
    idx = 0
    while True:
        open_at = line.find("<!--", idx)
        if open_at == -1:
            return False
        close_at = line.find("-->", open_at + 4)
        if close_at == -1:
            return True
        idx = close_at + 3


def _copyable_protected_end(text: str, heading_end: int) -> int:
    length = len(text)
    cursor = heading_end
    if cursor < length and text[cursor] == "\r":
        cursor += 1
    if cursor < length and text[cursor] == "\n":
        cursor += 1
    last_quote_end: Optional[int] = None
    while cursor < length:
        nl = text.find("\n", cursor)
        line_end = length if nl == -1 else nl + 1
        raw_line = text[cursor:line_end].rstrip("\r\n")
        if _COPYABLE_END_RE.match(raw_line):
            break
        if raw_line.lstrip(" \t\u3000").startswith(">"):
            last_quote_end = line_end
        elif _line_opens_multiline_comment(raw_line):
            break
        cursor = line_end
    return last_quote_end if last_quote_end is not None else heading_end


def _strip_html_comments(text: str, *, preserve_copyable: bool = False) -> str:
    """Strip HTML comments outside Markdown code spans/fences while keeping line numbers."""

    if "<!--" not in text:
        return text
    out: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        comment_open = text.find("<!--", pos)
        if comment_open == -1:
            out.append(text[pos:])
            break
        protected_start: Optional[int] = None
        protected_end: Optional[int] = None

        fence = _FENCE_OPEN_RE.search(text, pos)
        while (
            fence is not None
            and fence.start() < comment_open
            and fence.group(1)[0] == "`"
            and "`" in fence.group(2)
        ):
            fence = _FENCE_OPEN_RE.search(text, fence.end())
        if fence is not None and fence.start() < comment_open:
            marker = fence.group(1)
            after_open = text.find("\n", fence.end())
            if after_open == -1:
                protected_start, protected_end = fence.start(), length
            else:
                close_re = re.compile(
                    rf"^[ \t]{{0,3}}{re.escape(marker[0])}{{{len(marker)},}}[ \t]*\r?$",
                    re.MULTILINE,
                )
                close = close_re.search(text, after_open + 1)
                protected_start = fence.start()
                protected_end = length if close is None else close.end()

        if preserve_copyable:
            copy_block = _COPYABLE_BLOCK_RE.search(text, pos)
            if (
                copy_block is not None
                and copy_block.start() < comment_open
                and (protected_start is None or copy_block.start() < protected_start)
            ):
                protected_start = copy_block.start()
                protected_end = _copyable_protected_end(text, copy_block.end())

        inline_code = _INLINE_CODE_RE.search(text, pos)
        if (
            inline_code is not None
            and inline_code.start() < comment_open
            and (protected_start is None or inline_code.start() < protected_start)
        ):
            protected_start = inline_code.start()
            protected_end = inline_code.end()

        if protected_start is not None and protected_end is not None:
            out.append(text[pos:protected_end])
            pos = protected_end
            continue

        out.append(text[pos:comment_open])
        comment_close = text.find("-->", comment_open + 4)
        if comment_close == -1:
            out.append("\n" * text[comment_open:].count("\n"))
            pos = length
            break
        comment_end = comment_close + 3
        out.append("\n" * text[comment_open:comment_end].count("\n"))
        pos = comment_end
    return "".join(out)


def _read_markdown(path: Path, *, preserve_copyable: bool = False) -> str:
    return _strip_html_comments(
        _normalize_markdown_text(path.read_text(encoding="utf-8")),
        preserve_copyable=preserve_copyable,
    )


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


def _parse_delivery(lines: Sequence[str], opening: Optional[int] = None) -> Delivery:
    """Read the delivery spec; only the first `opening` lines, before any cut, can hold a misspelt field."""

    target = None
    loudness = None
    burn = True
    frame_size: Optional[tuple[int, int]] = None
    fps: Optional[float] = None
    grain: Optional[float] = None
    shot_match = True
    true_peak = DEFAULT_TRUE_PEAK_DBTP
    end_fade: Optional[float] = None
    unknown: list[str] = []
    for index, raw in enumerate(lines):
        matched = _match_field(raw)
        if matched is None:
            continue
        try:
            found = read_delivery_field(*matched)
        except ValueError as exc:
            raise EditError(f"{CUT_LIST_NAME}: {exc}") from None
        if not found and matched[0] != "未采用镜头" and (opening is None or index < opening):
            unknown.append(matched[0])
        target = found.get("target", target)
        loudness = found.get("lufs", loudness)
        true_peak = found.get("true_peak", true_peak)
        burn = found.get("burn", burn)
        grain = found.get("grain", grain)
        shot_match = found.get("shot_match", shot_match)
        end_fade = found.get("end_fade", end_fade)
        frame_size = found.get("frame", frame_size)
        fps = found.get("fps", fps)
    return Delivery(target, loudness, burn, frame_size, fps, grain, shot_match, true_peak,
                    end_fade, tuple(dict.fromkeys(unknown)))


def _split_unused_items(raw: str) -> list[str]:
    trimmed = raw.strip()
    if trimmed.endswith("。"):
        trimmed = trimmed[:-1].strip()
    if not trimmed or re.fullmatch(r"无(?:[（(][^）)\n]*[）)])?", trimmed):
        return []
    items: list[str] = []
    start = 0
    depth = 0
    for index, ch in enumerate(trimmed):
        if ch in {"（", "("}:
            depth += 1
        elif ch in {"）", ")"} and depth > 0:
            depth -= 1
        elif ch in {"；", ";"} and depth == 0:
            piece = trimmed[start:index].strip()
            if piece:
                items.append(piece)
            start = index + 1
    tail = trimmed[start:].strip()
    if tail:
        items.append(tail)
    return items


def parse_cut_list(path: Path) -> tuple[Delivery, list[Cut], list[str]]:
    """Read 剪辑单.md into a delivery spec, ordered cuts, and unused-material notes."""

    if not path.is_file():
        raise EditError(f"没有 {path}")
    lines = _read_markdown(path).splitlines()
    preamble: list[str] = []
    unused: list[str] = []
    cuts: list[Cut] = []
    current: Optional[dict[str, Any]] = None
    opening: Optional[int] = None

    def close(pending: Optional[dict[str, Any]]) -> None:
        if pending is None:
            return
        cuts.append(_finish_cut(pending))

    for number, raw in enumerate(lines, start=1):
        heading = CUT_HEADING.match(raw)
        if heading:
            close(current)
            if opening is None:
                opening = len(preamble)
            current = {
                "cut_id": heading.group(1),
                "title": (heading.group(2) or "").strip(),
                "line": number,
                "fields": {},
            }
            continue
        if raw.startswith("## "):
            close(current)
            current = None
            continue
        if current is None:
            unused_match = UNUSED_LINE.match(raw)
            if unused_match:
                unused.extend(_split_unused_items(unused_match.group(1)))
            else:
                preamble_field = _match_field(raw)
                if preamble_field is not None and preamble_field[0] == "未采用镜头":
                    unused.extend(_split_unused_items(preamble_field[1]))
            preamble.append(raw)
            continue
        field = _match_field(raw)
        if field is not None:
            name, value = field
            if name in current["fields"]:
                raise EditError(_repeated_field(name, current["cut_id"], number))
            current["fields"][name] = (value, number)
    close(current)
    return _parse_delivery(preamble, opening), cuts, unused


def _repeated_field(name: str, cut_id: str, line: int) -> str:
    """A field written twice in one cut: the second would silently replace the first."""

    where = f"{CUT_LIST_NAME}:{line}: {cut_id} 的「{name}」写了两遍"
    for pattern, label in NUMBERED_FIELDS:
        if pattern.match(name):
            return f"{where}；一段有多条{label}时全部编号，且编号不重复：「{label} 1」「{label} 2」…"
    return f"{where}；这一项一段只写一次"


def _finish_cut(pending: dict[str, Any]) -> Cut:
    fields: dict[str, tuple[str, int]] = pending["fields"]
    cut_id: str = pending["cut_id"]
    line: int = pending["line"]

    def required(name: str) -> tuple[str, int]:
        if name not in fields:
            raise EditError(f"{CUT_LIST_NAME}:{line}: {cut_id} 缺少「{name}」")
        return fields[name]

    source_raw, source_line = required("来源")
    source = SOURCE.match(source_raw)
    if not source:
        raise EditError(
            f"{CUT_LIST_NAME}:{source_line}: {cut_id} 的来源要写成 "
            f"「MOTION-... · 项目相对路径」或「GROUP-... · 项目相对路径」，"
            f"静帧写「SHOT-... · 图片路径」或「IMG-... · 图片路径」，"
            f"当前是 {source_raw!r}"
        )
    still = not source.group(1).startswith(("MOTION-", "GROUP-"))
    if still != (Path(source.group(2)).suffix.lower() in IMAGE_SUFFIXES):
        raise EditError(
            f"{CUT_LIST_NAME}:{source_line}: {cut_id} 的来源 {source.group(1)} 与文件类型不符；"
            "视频素材写 MOTION-... 或 GROUP-...，静帧（" + "/".join(sorted(IMAGE_SUFFIXES))
            + "）写 SHOT-... 或 IMG-..."
        )
    start_raw, start_line = required("入点")
    end_raw, end_line = required("出点")
    declared_raw, declared_line = required("时长")
    subtitles = _parse_subtitles(fields, cut_id=cut_id, line=line)
    picture: dict[str, float] = {}
    picture_raw = fields.get("画面")
    untouched = picture_raw is not None and picture_raw[0].strip() == PICTURE_UNTOUCHED
    if picture_raw is not None:
        text, where = picture_raw
        if text.strip() not in {"", "无", PICTURE_UNTOUCHED}:
            for label, value in PICTURE_TERM.findall(text):
                key = PICTURE_KEYS[label]
                number = float(value)
                low, high = PICTURE_LIMITS[key]
                if not low <= number <= high:
                    raise EditError(
                        f"{CUT_LIST_NAME}:{where}: {cut_id} 的画面「{label}」超出允许范围"
                        f"（{low:g} 到 {high:g}）：{number}"
                    )
                picture[key] = number
            if not picture:
                raise EditError(
                    f"{CUT_LIST_NAME}:{where}: {cut_id} 的画面写了内容但没有可执行的项；"
                    "只认「亮度 <数>」「饱和 <数>」「色温 <数>」，不需要校正时写「无」，"
                    f"连自动接镜也不要时写「{PICTURE_UNTOUCHED}」"
                )
    replay: Optional[str] = None
    if "重放" in fields:
        replay_raw, replay_where = fields["重放"]
        cleaned_replay = replay_raw.strip()
        if not cleaned_replay:
            raise EditError(f"{CUT_LIST_NAME}:{replay_where}: {cut_id} 的「重放」必须写明叙事理由")
        if cleaned_replay != "无":
            replay = cleaned_replay
    voices, voice_overlaps = _parse_voices(fields, cut_id=cut_id, line=line)
    return Cut(
        cut_id=cut_id,
        title=pending["title"],
        motion=source.group(1),
        media=source.group(2),
        start=_seconds(start_raw, field="入点", line=start_line),
        end=_seconds(end_raw, field="出点", line=end_line),
        declared=_seconds(declared_raw, field="时长", line=declared_line),
        subtitles=subtitles,
        picture=picture,
        line_number=line,
        screen_texts=_parse_screen_texts(fields, cut_id=cut_id, line=line),
        sound_effects=_parse_sound_effects(fields, cut_id=cut_id, line=line),
        untouched=untouched,
        move=_parse_move(fields, cut_id=cut_id, still=still),
        voices=voices,
        bed=_parse_bed(fields, cut_id=cut_id),
        replay=replay,
        voice_overlaps=voice_overlaps,
        sound=_parse_clip_sound(fields, cut_id=cut_id, still=still),
        unknown_fields=tuple(
            (name, where) for name, (_, where) in fields.items()
            if name not in SINGLE_FIELDS
            and not any(pattern.match(name) for pattern, _ in NUMBERED_FIELDS)
        ),
    )


def _parse_clip_sound(
    fields: dict[str, tuple[str, int]], *, cut_id: str, still: bool
) -> ClipSound:
    """Read 「原声：静音」 or 「原声：增益 <dB>；提前 <秒>；延后 <秒>」."""

    raw = fields.get(CLIP_SOUND_FIELD)
    if raw is None:
        return ClipSound()
    where = f"{CUT_LIST_NAME}:{raw[1]}: {cut_id} 的「{CLIP_SOUND_FIELD}」"
    if still:
        raise EditError(f"{where}只用于视频段；静帧没有原声")
    text = clip_sound_text(raw[0])
    if text == "保留":
        return ClipSound()
    if text == "静音":
        return ClipSound(muted=True)
    options: dict[str, float] = {}
    for part in re.split(r"[；;]", text):
        found = CLIP_SOUND_TERM.match(part.strip())
        unit = (found.group(3) or "").lower() if found else ""
        if (
            not found
            or found.group(1) in options
            or (unit and (unit == "db") != (found.group(1) == "增益"))
        ):
            raise EditError(
                f"{where}要写成「保留」「静音」，或用「；」分隔的「增益 <dB>」「提前 <秒>」"
                f"「延后 <秒>」（各至多一次），当前是 {part.strip()!r}"
            )
        options[found.group(1)] = float(found.group(2))
    gain, lead, tail = (options.get(name, 0.0) for name in ("增益", "提前", "延后"))
    low, high = GAIN_LIMITS
    if not low <= gain <= high:
        raise EditError(f"{where}增益 {gain:g} dB 超出 {low:g} 到 {high:g}")
    if lead < 0 or tail < 0:
        raise EditError(f"{where}提前和延后写正的秒数")
    return ClipSound(False, gain, lead, tail)


def _parse_bed(fields: dict[str, tuple[str, int]], *, cut_id: str) -> Optional[Bed]:
    """Read 「环境声：[<起>] <文件>（起点：<秒>；增益：<dB>；淡入：<秒>；淡出：<秒>）」 or
    「环境声：[<起>] 无（淡出：<秒>）」."""

    raw = fields.get(BED_FIELD)
    if raw is None:
        return None
    value, gain, offset, _, fades = _sound_options(
        raw[0], BED_FIELD, cut_id=cut_id, where=raw[1], allow_fades=True
    )
    found = BED.match(value)
    # A bed has a start, not a window: it runs until the next 环境声 line.
    if not found or SUBTITLE_CUE.match(value):
        raise EditError(
            f"{CUT_LIST_NAME}:{raw[1]}: {cut_id} 的「环境声」要写成「[<起>] <项目相对路径>」或「[<起>] 无」"
        )
    path = None if found.group(2) == "无" else found.group(2)
    if path is None and "淡入" in fades:
        raise EditError(f"{CUT_LIST_NAME}:{raw[1]}: {cut_id} 的「环境声」写「无」时只能带「淡出：<秒>」")
    return Bed(float(found.group(1) or 0.0), path, gain, offset,
               fades.get("淡入", BED_FADE), fades.get("淡出"))


def _parse_move(
    fields: dict[str, tuple[str, int]], *, cut_id: str, still: bool
) -> Optional[CameraMove]:
    """Read 「运镜：固定|推近 <n>%|拉远|左移|右移|上移|下移」. Stills only; default 固定."""

    raw = fields.get("运镜")
    if raw is None:
        return CameraMove() if still else None
    value, where = raw[0].strip(), raw[1]
    if not still:
        raise EditError(
            f"{CUT_LIST_NAME}:{where}: {cut_id} 是视频段，「运镜」只写在静帧段上；"
            "视频的运镜在生成时就定了"
        )
    if value == CAMERA_HOLD:
        return CameraMove()
    paced = CAMERA_RATE.match(value)
    if paced:
        low, high = CAMERA_RATE_LIMITS
        rate = float(paced.group(2))
        if not low <= rate <= high:
            raise EditError(
                f"{CUT_LIST_NAME}:{where}: {cut_id} 的运镜速度 {rate:g}%/秒 超出 {low:g}–{high:g}"
            )
        return CameraMove(paced.group(1), 0, rate)
    found = CAMERA_MOVE.match(value)
    low, high = CAMERA_MOVE_LIMITS
    if not found or not low <= int(found.group(2)) <= high:
        raise EditError(
            f"{CUT_LIST_NAME}:{where}: {cut_id} 的运镜要写成「{CAMERA_HOLD}」、"
            f"「{'/'.join(CAMERA_MOVES)} <{low}–{high}>%」或「… <速度>%/秒」，当前是 {value!r}"
        )
    return CameraMove(found.group(1), int(found.group(2)))


def _field_entries(
    fields: dict[str, tuple[str, int]],
    pattern: re.Pattern[str],
    label: str,
    *,
    cut_id: str,
    line: int,
) -> tuple[bool, list[tuple[int, str, int]]]:
    """Collect one kind of field, written once plain or as 「<label> 1..N」.

    Returns whether the numbered form was used, and (number, value, line) rows
    in number order. The plain form comes back as a single row numbered 1.
    """

    numbered: list[tuple[int, str, int]] = []
    plain: Optional[tuple[str, int]] = None
    for key, (value, where) in fields.items():
        match = pattern.match(key.strip())
        if not match:
            continue
        if match.group(1) is None:
            plain = (value, where)
        else:
            numbered.append((int(match.group(1)), value, where))

    if numbered and plain is not None:
        raise EditError(
            f"{CUT_LIST_NAME}:{line}: {cut_id} 同时写了「{label}」和「{label} N」；"
            f"一段用一种写法——一条用「{label}」，多条全部编号"
        )
    if not numbered:
        return False, [] if plain is None else [(1, plain[0], plain[1])]
    numbered.sort()
    expected = list(range(1, len(numbered) + 1))
    if [item[0] for item in numbered] != expected:
        raise EditError(
            f"{CUT_LIST_NAME}:{line}: {cut_id} 的{label}编号要从 1 连续排到 "
            f"{len(numbered)}，当前是 {[item[0] for item in numbered]}"
        )
    return True, numbered


def _normalize_screen_item_numbers(text: str) -> str:
    """Normalize full-width numeric slashes so progress bars and mono digits match."""

    return re.sub(r"([0-9][0-9,]*\s*)／(?=\s*[0-9])", r"\1/", text)


def _parse_screen_texts(
    fields: dict[str, tuple[str, int]], *, cut_id: str, line: int
) -> tuple[ScreenText, ...]:
    """Read 「画面文字 N：<起>-<止> <样式> <项>｜<项>…（倒计时：<秒>|接续）」 lines."""

    _, entries = _field_entries(fields, SCREEN_TEXT_FIELD, "画面文字", cut_id=cut_id, line=line)
    texts: list[ScreenText] = []
    for index, value, where in entries:
        if value.strip() == "无":
            continue
        countdown: Optional[float] = None
        resume = False
        counted = COUNTDOWN.search(value)
        if counted:
            value = value[: counted.start()]
            if counted.group(1) == "接续":
                resume = True
            else:
                countdown = float(counted.group(1))
        found = SCREEN_TEXT.match(value)
        if not found:
            raise EditError(
                f"{CUT_LIST_NAME}:{where}: {cut_id} 的「画面文字 {index}」要写成"
                f"「<起>-<止> <样式> <文字>」，样式是 {'/'.join(SCREEN_TEXT_STYLES)}"
            )
        style = found.group(3)
        items: list[str] = []
        rarities: list[Optional[str]] = []
        for raw in found.group(4).split(SCREEN_TEXT_ITEM_SEPARATOR):
            item = raw.strip()
            rare = RARITY.search(item)
            if rare and style not in RARITY_STYLES:
                raise EditError(
                    f"{CUT_LIST_NAME}:{where}: {cut_id} 的「画面文字 {index}」是{style}，"
                    f"稀有度只用在{'或'.join(sorted(RARITY_STYLES))}上"
                )
            cleaned = item[: rare.start()].strip() if rare else item
            items.append(_normalize_screen_item_numbers(cleaned))
            rarities.append(rare.group(1) if rare else None)
        if not all(items):
            raise EditError(
                f"{CUT_LIST_NAME}:{where}: {cut_id} 的「画面文字 {index}」有空项；"
                f"「{SCREEN_TEXT_ITEM_SEPARATOR}」两边都要有文字"
            )
        if counted and style not in COUNTDOWN_STYLES:
            raise EditError(
                f"{CUT_LIST_NAME}:{where}: {cut_id} 的「画面文字 {index}」是{style}，"
                f"倒计时只放在{'或'.join(sorted(COUNTDOWN_STYLES))}上"
            )
        texts.append(ScreenText(
            float(found.group(1)), float(found.group(2)), style, tuple(items),
            countdown, resume, tuple(rarities),
        ))

    by_slot: dict[str, list[ScreenText]] = {}
    for text in texts:
        by_slot.setdefault(SCREEN_TEXT_SLOTS[text.style], []).append(text)
    for slot, group in by_slot.items():
        ordered = sorted(group, key=lambda item: item.start)
        for earlier, later in zip(ordered, ordered[1:]):
            if later.start < earlier.end - TOLERANCE:
                raise EditError(
                    f"{CUT_LIST_NAME}:{line}: {cut_id} 的画面文字时间重叠：同一位置（{slot}）"
                    f"{earlier.start:g}-{earlier.end:g} 与 {later.start:g}-{later.end:g}"
                )
    return tuple(texts)


def _sound_options(
    value: str,
    label: str,
    *,
    cut_id: str,
    where: int,
    allow_overlap: bool = False,
    allow_fades: bool = False,
) -> tuple[str, float, float, bool, dict[str, float]]:
    """Split the trailing 「（…）」 off a sound line: (rest, dB, 起点, 叠音, 淡入/淡出 as written)."""

    stated = SOUND_OPTIONS.search(value)
    if not stated:
        return value, 0.0, 0.0, False, {}
    options: dict[str, float] = {}
    overlap = False
    for part in re.split(r"[；;]", stated.group(1)):
        token = part.strip()
        if allow_overlap and token == "叠音" and not overlap:
            overlap = True
            continue
        found = SOUND_OPTION.match(token)
        if (
            not found
            or found.group(1) in options
            or (found.group(3) and found.group(1) != "增益")
            or (found.group(1) in ("淡入", "淡出") and not allow_fades)
        ):
            allowed_desc = (
                "「起点：<秒>」「增益：<dB>」和「叠音」"
                if allow_overlap
                else "「起点：<秒>」「增益：<dB>」「淡入：<秒>」和「淡出：<秒>」"
                if allow_fades
                else "「起点：<秒>」和「增益：<dB>」"
            )
            raise EditError(
                f"{CUT_LIST_NAME}:{where}: {cut_id} 的「{label}」括号里只写{allowed_desc}"
                f"，各至多一次，用「；」分隔，当前是 {token!r}"
            )
        options[found.group(1)] = float(found.group(2))
    gain, offset = options.get("增益", 0.0), options.get("起点", 0.0)
    low, high = GAIN_LIMITS
    if not low <= gain <= high:
        raise EditError(
            f"{CUT_LIST_NAME}:{where}: {cut_id} 的「{label}」增益 {gain:g} dB "
            f"超出 {low:g} 到 {high:g}"
        )
    if offset < 0:
        raise EditError(f"{CUT_LIST_NAME}:{where}: {cut_id} 的「{label}」起点不能为负")
    fades: dict[str, float] = {name: options[name] for name in ("淡入", "淡出") if name in options}
    if any(seconds < 0 for seconds in fades.values()):
        raise EditError(f"{CUT_LIST_NAME}:{where}: {cut_id} 的「{label}」淡入和淡出不能为负")
    return value[: stated.start()], gain, offset, overlap, fades


def _parse_sound_effects(
    fields: dict[str, tuple[str, int]], *, cut_id: str, line: int
) -> tuple[SoundEffect, ...]:
    """Read 「音效 N：<起>-<止> <文件>（起点：<秒>；增益：<dB>）」 lines."""

    _, entries = _field_entries(fields, SOUND_EFFECT_FIELD, "音效", cut_id=cut_id, line=line)
    effects: list[SoundEffect] = []
    for index, value, where in entries:
        if value.strip() == "无":
            continue
        value, gain, offset, _, _ = _sound_options(value, f"音效 {index}", cut_id=cut_id, where=where)
        found = SUBTITLE_CUE.match(value)
        if not found:
            raise EditError(
                f"{CUT_LIST_NAME}:{where}: {cut_id} 的「音效 {index}」要写成"
                "「<起>-<止> <项目相对路径>」"
            )
        effects.append(SoundEffect(
            float(found.group(1)), float(found.group(2)), found.group(3), gain, offset
        ))
    return tuple(effects)


def _parse_voices(
    fields: dict[str, tuple[str, int]], *, cut_id: str, line: int
) -> tuple[tuple[Voice, ...], tuple[bool, ...]]:
    """Read 「配音 N：<起> <文件>（起点：<秒>；增益：<dB>；叠音）」 lines."""

    _, entries = _field_entries(fields, VOICE_FIELD, "配音", cut_id=cut_id, line=line)
    voices: list[Voice] = []
    overlaps: list[bool] = []
    for index, value, where in entries:
        if value.strip() == "无":
            continue
        value, gain, offset, overlap, _ = _sound_options(
            value, f"配音 {index}", cut_id=cut_id, where=where, allow_overlap=True
        )
        found = VOICE.match(value)
        if not found:
            raise EditError(
                f"{CUT_LIST_NAME}:{where}: {cut_id} 的「配音 {index}」要写成"
                "「<起> <项目相对路径>」，从起点放到文件结束"
            )
        voices.append(Voice(float(found.group(1)), found.group(2), gain, offset))
        overlaps.append(overlap)
    return tuple(voices), tuple(overlaps)


def _parse_subtitles(
    fields: dict[str, tuple[str, int]], *, cut_id: str, line: int
) -> tuple[Subtitle, ...]:
    """Read every subtitle a cut declares, in written order.

    A shot is not one line. The exchange "就是什么 / 就是少了点东西 / 少了什么" is a
    single over-shoulder shot carrying three, and a cut list that can hold only
    one of them silently drops the other two — the film then plays lines that
    never reach the screen, and nothing reports it.
    """

    is_numbered, entries = _field_entries(
        fields, SUBTITLE_FIELD, "字幕", cut_id=cut_id, line=line
    )
    window_raw = fields.get("字幕时间")

    def keywords(value: str, where: int) -> tuple[str, tuple[str, ...]]:
        marked = SUBTITLE_KEYWORDS.search(value)
        if not marked:
            return value.strip(), ()
        text = value[: marked.start()].strip()
        words = tuple(
            word.strip() for word in marked.group(1).split(SCREEN_TEXT_ITEM_SEPARATOR)
        )
        stray = [
            word for word in words if word not in text or not _display_line(word)
        ]
        if stray:
            raise EditError(
                f"{CUT_LIST_NAME}:{where}: {cut_id} 的字幕重点词不在这句里或只有标点: {stray}"
            )
        return text, words

    if is_numbered:
        if window_raw is not None:
            raise EditError(
                f"{CUT_LIST_NAME}:{window_raw[1]}: {cut_id} 已使用编号「字幕 N」自带时间，"
                "不能再同时写「字幕时间」"
            )
        cues: list[Subtitle] = []
        for index, value, where in entries:
            found = SUBTITLE_CUE.match(value)
            if not found:
                raise EditError(
                    f"{CUT_LIST_NAME}:{where}: {cut_id} 的「字幕 {index}」要写成"
                    "「<起>-<止> <台词>」，多句必须各自带时间"
                )
            text, words = keywords(found.group(3), where)
            cues.append((float(found.group(1)), float(found.group(2)), text, words))
        for earlier, later in zip(cues, cues[1:]):
            if later[0] is not None and earlier[1] is not None and later[0] < earlier[1]:
                raise EditError(
                    f"{CUT_LIST_NAME}:{line}: {cut_id} 的字幕时间重叠：两句不能同时在屏上"
                )
        return tuple(cues)

    if not entries or entries[0][1].strip() == "无":
        if window_raw is not None and window_raw[0].strip() not in {"", "无"}:
            raise EditError(
                f"{CUT_LIST_NAME}:{window_raw[1]}: {cut_id} 写了「字幕时间」，"
                "但缺少有效的「字幕」台词"
            )
        return ()
    raw_value, where = entries[0][1], entries[0][2]
    # Unnumbered `字幕：` inline timing (shared rule, the dashboard reads it the
    # same way); check notes a line that only opens like a range. Numbered
    # `字幕 N` always parses via SUBTITLE_CUE above.
    inline_cue = inline_subtitle_timing(raw_value)
    if inline_cue is not None:
        if window_raw is not None:
            raise EditError(
                f"{CUT_LIST_NAME}:{where}: {cut_id} 同时在「字幕」行内和「字幕时间」写了起止时间；"
                "单句定时请只保留一种写法"
            )
        text, words = keywords(inline_cue[2], where)
        return ((inline_cue[0], inline_cue[1], text, words),)
    text, words = keywords(raw_value, where)
    if window_raw is None:
        return ((None, None, text, words),)
    found = SUBTITLE_WINDOW.match(window_raw[0])
    if not found:
        raise EditError(
            f"{CUT_LIST_NAME}:{window_raw[1]}: {cut_id} 的字幕时间要写成「起-止」秒数"
        )
    return ((float(found.group(1)), float(found.group(2)), text, words),)


def _which(name: str) -> Optional[str]:
    found = shutil.which(name)
    if found is None and name in {"ffmpeg", "ffprobe"} and os.environ.get("PATH", ""):
        for folder in (
            Path.home() / ".local" / "bin",
            Path("/opt/homebrew/bin"),
            Path("/usr/local/bin"),
        ):
            candidate = shutil.which(name, path=str(folder))
            if candidate is not None:
                return candidate
    return found


def _require(name: str) -> str:
    found = _which(name)
    if found is None:
        raise EditError(
            f"PATH 上找不到 {name}，请先安装 ffmpeg（含 ffprobe）后再运行。"
        )
    return found


def _has_ffmpeg_filter(ffmpeg: str, name: str) -> bool:
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-filters"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return False
    return (
        re.search(rf"^\s*[A-Z.]+\s+{re.escape(name)}\s+", result.stdout, re.MULTILINE)
        is not None
    )


def _ffmpeg_filter_path(path: Path) -> str:
    """Two-pass FFmpeg filtergraph escaping for an unquoted `filename=...` option."""

    escaped = str(path).replace("\\", "/").replace(":", r"\:").replace("'", r"\'")
    for char in ("\\", "'", "[", "]", ",", ";"):
        escaped = escaped.replace(char, "\\" + char)
    return escaped


def _literal_input(media: Path) -> list[str]:
    """`-i media`, for a picture too: before ffmpeg 9 a `%03d` anywhere in its path
    meant a numbered sequence, and another picture could be read in its place;
    `%[` and the like meant a wildcard, which matched nothing."""

    if media.suffix.lower() in IMAGE_SUFFIXES and re.search(r"%(?:[0-9]*d|[*?\[{])", str(media)):
        return ["-f", "image2", "-pattern_type", "none", "-i", str(media)]
    return ["-i", str(media)]


def probe_duration(media: Path) -> float:
    probe = _require("ffprobe")
    result = subprocess.run(
        [probe, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(media)],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        raise EditError(f"ffprobe 读不出时长: {media} ({result.stderr.strip()})")
    raw = result.stdout.strip()
    try:
        duration = float(raw)
    except (TypeError, ValueError) as error:
        raise EditError(f"ffprobe 读不出时长: {media} ({raw!r})") from error
    if not math.isfinite(duration) or duration <= 0:
        raise EditError(f"ffprobe 读不出时长: {media} ({raw!r})")
    return duration


def _late_start(stream: dict[str, Any], container: dict[str, Any]) -> float:
    """How long after the file opens its picture does, in seconds."""

    try:
        late = float(stream.get("start_time") or 0.0) - float(container.get("start_time") or 0.0)
    except (TypeError, ValueError):
        return 0.0
    return late if math.isfinite(late) and late > 0 else 0.0


def probe_stream(media: Path) -> dict[str, Any]:
    probe = _require("ffprobe")
    result = subprocess.run(
        [probe, "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height,r_frame_rate,start_time:stream_side_data=rotation",
         "-show_entries", "format=duration,start_time",
         "-of", "json", *_literal_input(media)],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        raise EditError(f"ffprobe 读不出流信息: {media} ({result.stderr.strip()})")
    try:
        document = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise EditError(f"ffprobe 返回了损坏的 JSON: {media}") from error
    streams = document.get("streams") or []
    if not streams or not isinstance(streams[0], dict):
        raise EditError(f"ffprobe 找不到视频流: {media}")
    stream = streams[0]
    width = stream.get("width")
    height = stream.get("height")
    if (
        not isinstance(width, int)
        or isinstance(width, bool)
        or not isinstance(height, int)
        or isinstance(height, bool)
        or width <= 0
        or height <= 0
    ):
        raise EditError(f"ffprobe 读不出画面宽高: {media}")
    # ffmpeg turns such a picture upright when it decodes, so report it upright.
    turned = [side.get("rotation") for side in stream.get("side_data_list") or [] if isinstance(side, dict)]
    if any(isinstance(angle, (int, float)) and round(abs(angle)) % 180 == 90 for angle in turned):
        width, height = height, width
    rate = str(stream.get("r_frame_rate") or "0/1")
    numerator, _, denominator = rate.partition("/")
    try:
        fps = float(numerator) / float(denominator) if float(denominator or 0) else 0.0
    except ValueError:
        fps = 0.0
    is_still = media.suffix.lower() in IMAGE_SUFFIXES
    raw_duration = (document.get("format") or {}).get("duration")
    if is_still and raw_duration in (None, "", "N/A"):
        duration = 0.0
    else:
        if raw_duration is None:
            raise EditError(f"ffprobe 读不出时长: {media} ({raw_duration!r})")
        try:
            duration = float(raw_duration)
        except (TypeError, ValueError) as error:
            raise EditError(
                f"ffprobe 读不出时长: {media} ({raw_duration!r})"
            ) from error
        if not math.isfinite(duration) or (duration <= 0 and not is_still):
            raise EditError(f"ffprobe 读不出时长: {media} ({raw_duration!r})")
    return {
        "width": width,
        "height": height,
        "fps": round(fps, 3),
        "duration": duration,
        "start": _late_start(stream, document.get("format") or {}),
    }


def _parse_excused_item(note: str) -> Optional[tuple[str, str]]:
    """Parse one `ID（理由：...）` item with balanced outer parens and non-empty reason."""

    cleaned = note.strip()
    match = re.match(r"^((?:MOTION|GROUP|SHOT|IMG)-[\w-]+)\s*([（(])(.*)$", cleaned, re.DOTALL)
    if not match:
        return None
    tail = match.group(2) + match.group(3)
    depth = 0
    for index, ch in enumerate(tail):
        if ch in {"（", "("}:
            depth += 1
        elif ch in {"）", ")"}:
            depth -= 1
            if depth < 0:
                return None
            if depth == 0 and index != len(tail) - 1:
                return None
    if depth != 0:
        return None
    inner = tail[1:-1].strip()
    reason_match = re.match(r"^理由[：:]\s*(.+)$", inner, re.DOTALL)
    if not reason_match or not reason_match.group(1).strip():
        return None
    return match.group(1), reason_match.group(1).strip()


def _excused(unused: Sequence[str]) -> set[str]:
    """IDs listed under 「未采用镜头」 with a non-empty reason."""

    excused: set[str] = set()
    for note in unused:
        parsed = _parse_excused_item(note)
        if parsed is not None:
            excused.add(parsed[0])
    return excused


def _malformed_unused(unused: Sequence[str]) -> list[str]:
    """Items under 「未采用镜头」 that fail `ID（理由：...）` syntax."""

    malformed: list[str] = []
    for note in unused:
        cleaned = note.strip()
        if not cleaned or re.fullmatch(r"无(?:[（(][^）)\n]*[）)])?", cleaned):
            continue
        if _parse_excused_item(cleaned) is None:
            malformed.append(cleaned)
    return malformed


def probe_audio(media: Path) -> Optional[tuple[int, str]]:
    """(sample rate, channel layout) of the first audio stream; None when it has none."""

    probe = _require("ffprobe")
    result = subprocess.run(
        [probe, "-v", "error", "-select_streams", "a:0", "-show_entries",
         "stream=sample_rate,channels,channel_layout", "-of", "json", str(media)],
        capture_output=True, text=True, check=False,
    )
    streams = json.loads(result.stdout or "{}").get("streams") if result.returncode == 0 else None
    if not streams:
        return None
    stream = streams[0]
    layout = stream.get("channel_layout") or ("mono" if stream.get("channels") == 1 else "stereo")
    return int(stream.get("sample_rate") or STILL_AUDIO[0]), layout


def _unaccounted_shots(
    known: set[str],
    cuts: Sequence[Cut],
    unused: Sequence[str],
    *,
    accounted: Iterable[str] = (),
) -> list[str]:
    """Require each source to be used, accounted for another way, or omitted with a reason."""

    used = {cut.motion for cut in cuts} | set(accounted)
    missing = sorted(known - used - _excused(unused))
    if not missing:
        return []
    return [
        f"{CUT_LIST_NAME}: 以下镜头未采用，且缺少「未采用镜头」及理由："
        + "、".join(missing)
    ]


def _headings(path: Path, heading: re.Pattern[str]) -> Optional[set[str]]:
    """The IDs a document declares as `##` headings; None when it does not exist."""

    if not path.is_file():
        return None
    cleaned = _read_markdown(path, preserve_copyable=True)
    return {
        match.group(1)
        for match in map(heading.match, cleaned.splitlines())
        if match
    }


def _motion_shots(episode: Path) -> dict[str, str]:
    """`{MOTION-...: SHOT-...}` from each video prompt's 「分镜」 line."""

    fields = _heading_fields(episode / MOTION_DOCUMENT, MOTION_HEADING, "分镜")
    return {
        motion: found.group(0)
        for motion, value in fields.items()
        for found in [SHOT_REFERENCE.search(value)]
        if found
    }


def _group_members(episode: Path) -> dict[str, tuple[str, ...]]:
    """`{GROUP-...: (MOTION-..., ...)}` from each delivery group's 「成员」 line."""

    fields = _heading_fields(episode / MOTION_DOCUMENT, GROUP_HEADING, "成员")
    return {
        group: tuple(dict.fromkeys(MOTION_REFERENCE.findall(value)))
        for group, value in fields.items()
    }


def _source_checks(
    episode: Path, cuts: Sequence[Cut], unused: Sequence[str], *, partial: bool = False
) -> tuple[list[str], list[str]]:
    """Each source ID exists in its document, and each shot is in the film or excused."""

    findings: list[str] = []
    notices: list[str] = []
    for bad in _malformed_unused(unused):
        findings.append(
            f"{CUT_LIST_NAME}: 「未采用镜头」条目格式无效"
            f"（需写成「<MOTION/GROUP/SHOT/IMG-...>（理由：…）」并用分号分隔）：{bad}"
        )

    excused_ids = _excused(unused)
    documents = (
        ("MOTION-", MOTION_DOCUMENT, MOTION_HEADING),
        ("SHOT-", STORYBOARD_DOCUMENT, SHOT_HEADING),
        ("IMG-", IMAGE_DOCUMENT, IMAGE_HEADING),
    )
    known: dict[str, Optional[set[str]]] = {}
    for prefix, name, heading in documents:
        using = [cut for cut in cuts if cut.motion.startswith(prefix)]
        load_doc = bool(using) or (
            prefix == "MOTION-" and any(cut.motion.startswith("GROUP-") for cut in cuts)
        )
        declared = known[prefix] = _headings(episode / name, heading) if load_doc else None
        if not load_doc:
            continue
        if declared is None:
            source_label = "GROUP" if prefix == "MOTION-" and not using else prefix[:-1]
            findings.append(f"没有 {episode / name}，来源 {source_label} 无法核对")
            continue
        findings.extend(
            f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的来源 "
            f"{cut.motion} 不在《{name}》中"
            for cut in using if cut.motion not in declared
        )

    using_groups = [cut for cut in cuts if cut.motion.startswith("GROUP-")]
    excused_groups = sorted(gid for gid in excused_ids if gid.startswith("GROUP-"))
    if using_groups or excused_groups:
        declared_groups = _headings(episode / MOTION_DOCUMENT, GROUP_HEADING)
        if declared_groups is None:
            if not any(
                f"没有 {episode / MOTION_DOCUMENT}" in item for item in findings
            ):
                findings.append(
                    f"没有 {episode / MOTION_DOCUMENT}，来源 GROUP 无法核对"
                )
        else:
            findings.extend(
                f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的来源 "
                f"{cut.motion} 不在《{MOTION_DOCUMENT}》中"
                for cut in using_groups if cut.motion not in declared_groups
            )
            findings.extend(
                f"{CUT_LIST_NAME}: 「未采用镜头」中的 {gid} 不在《{MOTION_DOCUMENT}》中"
                for gid in excused_groups if gid not in declared_groups
            )

    shot_of = _motion_shots(episode)
    group_members = _group_members(episode)
    used = {cut.motion for cut in cuts}
    active_groups = {gid for gid in (used | excused_ids) if gid.startswith("GROUP-")}
    group_accounted_motions = {
        member for gid in active_groups for member in group_members.get(gid, ())
    }
    motions, shots = known["MOTION-"], known["SHOT-"]
    omitted_sink = notices if partial else findings
    if motions is not None:
        omitted_sink.extend(_unaccounted_shots(
            motions,
            cuts,
            unused,
            accounted={m for m in motions if shot_of.get(m) in used} | group_accounted_motions,
        ))
    if shots is not None:
        omitted_sink.extend(_unaccounted_shots(
            shots,
            cuts,
            unused,
            accounted={
                shot_of[m]
                for m in (used | excused_ids | group_accounted_motions)
                if m in shot_of
            },
        ))
    return findings, notices


def probe_audible(media: Path) -> Audible:
    """A sound file's length and where its sound starts and stops, decoded small and mono."""

    return _audible_span(_pcm_samples(_require("ffmpeg"), media, AUDIBLE_RATE, 1), AUDIBLE_RATE)


def _pcm_samples(ffmpeg: str, media: Path, rate: int, channels: int) -> Sequence[int]:
    """The media's sound as interleaved signed 16-bit samples. Raises when it cannot be read."""

    result = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(media), "-af", SOUND_FROM_ZERO,
         "-ac", str(channels), "-ar", str(rate),
         "-f", "s16le", "-"],
        capture_output=True, check=False,
    )
    if result.returncode != 0:
        raise EditError(f"ffmpeg 读不出声音: {media} ({result.stderr.decode(errors='replace').strip()})")
    samples = array("h")
    samples.frombytes(result.stdout[: len(result.stdout) // 2 * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def _audible_span(samples: Sequence[int], rate: int) -> Audible:
    """The first and last 20 ms window within AUDIBLE_RANGE_DB of the loudest one."""

    size = max(1, round(rate * AUDIBLE_WINDOW))
    energies = [
        sum(value * value for value in samples[at:at + size]) / len(samples[at:at + size])
        for at in range(0, len(samples), size)
    ]
    duration = len(samples) / rate
    loudest = max(energies, default=0.0)
    if loudest <= 0:
        return Audible(duration, 0.0, 0.0)
    floor = loudest * 10 ** (-AUDIBLE_RANGE_DB / 10)
    heard = [index for index, energy in enumerate(energies) if energy >= floor]
    return Audible(duration, heard[0] * size / rate, min(duration, (heard[-1] + 1) * size / rate))


def _voiced_spans(samples: Sequence[int], rate: int) -> list[tuple[float, float]]:
    """Stretches of a clip near its loud level, short gaps joined.

    Loud is the 95th percentile of the 20 ms windows, so one impact does not
    set the bar. It measures level, not speech: applause and music count too.
    """

    size = max(1, round(rate * AUDIBLE_WINDOW))
    energies = [
        sum(value * value for value in samples[at:at + size]) / len(samples[at:at + size])
        for at in range(0, len(samples), size)
    ]
    # Silence is left out, or one short line in a long clip would not count.
    audible = max(energies, default=0.0) * 10 ** (-AUDIBLE_RANGE_DB / 10)
    heard = sorted(energy for energy in energies if energy > 0 and energy >= audible)
    if not heard:
        return []
    loud = heard[int(len(heard) * 0.95)]
    floor = loud * 10 ** (-SPEECH_RANGE_DB / 10)
    step = size / rate
    spans: list[tuple[float, float]] = []
    for index, energy in enumerate(energies):
        if energy < floor:
            continue
        start, end = index * step, min(len(samples) / rate, (index + 1) * step)
        if spans and start - spans[-1][1] <= SPEECH_JOIN_GAP:
            spans[-1] = (spans[-1][0], end)
        else:
            spans.append((start, end))
    return [span for span in spans if span[1] - span[0] >= SPEECH_SHORTEST]


def _speech_edge_notices(
    episode: Path,
    project_root: Path,
    cuts: Sequence[Cut],
    spans: Sequence[float],
    fps: Optional[float],
) -> list[str]:
    """Cut edges that fall inside a voiced stretch of their clip: maybe half a word.

    One notice for the whole film: applause and room noise land here as well,
    so it is a list of places to listen to, not a list of faults.
    """

    places: list[str] = []
    heard: dict[str, list[tuple[float, float]]] = {}
    cuts = _on_source_frames(cuts, spans, [{"fps": fps}] * len(cuts))
    seams = _seam_filters(cuts, spans)
    for cut, length, seam in zip(cuts, spans, seams):
        if cut.still or cut.sound.muted:
            continue
        if cut.media not in heard:
            media = _resolve_media(episode, project_root, cut.media)
            try:
                heard[cut.media] = [] if media is None or probe_audio(media) is None else _voiced_spans(
                    _pcm_samples(_require("ffmpeg"), media, AUDIBLE_RATE, 1), AUDIBLE_RATE
                )
            except EditError:
                heard[cut.media] = []
        edges = []
        # A seam the same clip runs straight through carries no fade and cuts nothing.
        if "t=in" in seam or cut.sound.lead:
            edges.append(("入点", cut.start - cut.sound.lead))
        if "t=out" in seam or cut.sound.tail:
            edges.append(("出点", cut.start + length + cut.sound.tail))
        for label, at in edges:
            if any(start + SPEECH_EDGE < at < end - SPEECH_EDGE for start, end in heard[cut.media]):
                places.append(f"{cut.cut_id} {label}（素材 {at:.2f} 秒）")
    if not places:
        return []
    return [
        f"{CUT_LIST_NAME}: 这些切点落在素材的有声处，听一下是否切断字音（掌声、环境响动不算）："
        f"{'、'.join(places)}；切断了就先把入点或出点挪到整句之外，确实要让画面先切时再用「原声」的提前或延后"
    ]


def _voice_sounds(episode: Path, project_root: Path, cuts: Sequence[Cut]) -> dict[str, Audible]:
    """Every 「配音」 file, measured, keyed as written. Raises when one cannot be read."""

    sounds: dict[str, Audible] = {}
    for cut in cuts:
        for voice in cut.voices:
            if voice.path in sounds:
                continue
            media = _resolve_media(episode, project_root, voice.path)
            if media is None:
                raise EditError(f"配音文件不存在或不在项目目录内: {voice.path}")
            sounds[voice.path] = probe_audible(media)
    return sounds


def _voice_spans_with_flags(
    cuts: Sequence[Cut], sounds: dict[str, Audible], lengths: Sequence[float]
) -> list[tuple[float, float, Cut, Voice, bool]]:
    spans: list[tuple[float, float, Cut, Voice, bool]] = []
    for cut, cursor, length in _timeline(cuts, lengths):
        flags = list(cut.voice_overlaps) + [False] * max(0, len(cut.voices) - len(cut.voice_overlaps))
        for voice, allow_overlap in zip(cut.voices, flags):
            sound = sounds[voice.path]
            zero = _at(cut, cursor, length, voice.start) - voice.offset
            spans.append((
                zero + max(sound.head, voice.offset),
                zero + sound.tail,
                cut,
                voice,
                allow_overlap,
            ))
    return sorted(spans, key=lambda span: span[0])


def _voice_spans(
    cuts: Sequence[Cut], sounds: dict[str, Audible], lengths: Sequence[float]
) -> list[tuple[float, float, Cut, Voice]]:
    """Each voice line's audible span in film seconds, cuts laid end to end at `lengths`."""

    return [
        (start, end, cut, voice)
        for start, end, cut, voice, _ in _voice_spans_with_flags(cuts, sounds, lengths)
    ]


def _voice_checks(
    cuts: Sequence[Cut], sounds: dict[str, Audible], lengths: Sequence[float]
) -> tuple[list[str], list[str]]:
    """Check voice lines against film end and overlaps; short/explicit overlaps become notices."""

    total = sum(lengths)
    findings: list[str] = []
    notices: list[str] = []
    latest: Optional[tuple[float, float, Cut, Voice, bool]] = None
    for span in _voice_spans_with_flags(cuts, sounds, lengths):
        start, end, cut, voice, allow_overlap = span
        where = f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id}"
        if end <= start:
            findings.append(f"{where} 的配音 {voice.path} 起点 {voice.offset:g} 秒之后没有声音")
            continue
        if end > total + VOICE_OVERRUN:
            findings.append(
                f"{where} 的配音 {voice.path} 在成片 {start:.2f} 秒开口、{end:.2f} 秒才说完，"
                f"超出成片结尾 {total:.2f}；加长末几段或提前起点"
            )
        if latest is not None and start < latest[1] - TOLERANCE:
            overlap_seconds = latest[1] - start
            message = (
                f"{where} 的配音 {voice.path}（成片 {start:.2f} 秒开口）压在 {latest[2].cut_id} 的"
                f"配音 {latest[3].path} 上（说到 {latest[1]:.2f} 秒）"
            )
            if allow_overlap or latest[4] or overlap_seconds < VOICE_OVERLAP_NOTICE - TOLERANCE:
                notices.append(message)
            else:
                findings.append(message)
        if latest is None or end > latest[1]:
            latest = span
    return findings, notices


def _subtitle_findings(cuts: Sequence[Cut], lengths: Sequence[float]) -> list[str]:
    """A subtitle may run on past its cut, but stays in the film and off every other subtitle."""

    total = sum(lengths)
    placed: list[tuple[float, float, Cut]] = []
    findings: list[str] = []
    for cut, cursor, length in _timeline(cuts, lengths):
        for window_start, window_end, _, _ in cut.subtitles:
            start = 0.0 if window_start is None else window_start
            end = cut.declared if window_end is None else window_end
            shown = (_at(cut, cursor, length, start), _at(cut, cursor, length, end))
            if not 0 <= start < min(end, cut.declared) or shown[1] > total + TOLERANCE:
                findings.append(
                    f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的字幕时间要从本段内开始、"
                    f"在成片结尾之前结束: {start:g}-{end:g}"
                )
            placed.append((*shown, cut))
    placed.sort(key=lambda item: item[0])
    for (_, end, earlier), (start, _, later) in zip(placed, placed[1:]):
        if earlier is not later and start < end - TOLERANCE:
            findings.append(
                f"{CUT_LIST_NAME}:{later.line_number}: {later.cut_id} 的字幕与 {earlier.cut_id} "
                f"跨过来的字幕同时在屏上（成片 {start:.2f} 秒）"
            )
    return findings


def _unknown_field_checks(
    cuts: Sequence[Cut], delivery: Optional[Delivery]
) -> tuple[list[str], list[str]]:
    """(findings, notices) for fields render would silently skip.

    A field that is written once per cut but carries a number is a certain
    mistake; any other unknown name may be the creator's own remark. A numbered
    声音 or 取舍 is such a remark and loses nothing.
    """

    findings: list[str] = []
    unknown: dict[str, list[str]] = {}
    for cut in cuts:
        for name, line in cut.unknown_fields:
            bare = re.sub(r"\s*\d+$", "", name)
            if bare in NOTE_FIELDS:
                continue
            if bare != name and bare in SINGLE_FIELDS:
                findings.append(
                    f"{CUT_LIST_NAME}:{line}: {cut.cut_id} 的「{name}」不带编号；"
                    f"「{bare}」一段只写一条，去掉编号，否则 render 不会执行"
                )
            else:
                unknown.setdefault(name, []).append(cut.cut_id)
    notices: list[str] = []
    if unknown:
        listed = "、".join(f"「{name}」（{'、'.join(ids)}）" for name, ids in unknown.items())
        notices.append(
            f"{CUT_LIST_NAME}: 有不认识的字段，render 不会执行：{listed}；配乐写「{BED_FIELD}」，"
            f"素材自带的声音写「{CLIP_SOUND_FIELD}」，备注写进「声音」或「取舍」"
        )
    if delivery is not None and delivery.unknown_fields:
        listed = "、".join(f"「{name}」" for name in delivery.unknown_fields)
        notices.append(
            f"{CUT_LIST_NAME}: 开头的交付规格里有不认识的字段，render 不会执行：{listed}；"
            "请核对名称是否写错，只是备注可以忽略"
        )
    return findings, notices


def _same_aspect_ratio(size_a: tuple[Any, Any], size_b: tuple[Any, Any]) -> bool:
    w1, h1 = size_a
    w2, h2 = size_b
    if not (
        isinstance(w1, (int, float))
        and isinstance(h1, (int, float))
        and isinstance(w2, (int, float))
        and isinstance(h2, (int, float))
    ):
        return False
    if w1 <= 0 or h1 <= 0 or w2 <= 0 or h2 <= 0:
        return False
    lhs, rhs = float(w1) * float(h2), float(w2) * float(h1)
    return abs(lhs - rhs) <= ASPECT_RATIO_TOLERANCE * max(lhs, rhs)


def _inspect_cuts(
    episode: Path,
    cuts: Sequence[Cut],
    project_root: Path,
    *,
    probe: bool,
    unused: Sequence[str] = (),
    delivery: Optional[Delivery] = None,
    listen: Optional[bool] = None,
    partial: bool = False,
    plan_only: bool = False,
) -> tuple[list[str], list[str]]:
    """Run all mechanical checks and return (blocking_findings, non_blocking_notices)."""

    if listen is None:
        listen = probe

    findings: list[str] = []
    notices: list[str] = []
    if not cuts:
        findings.append(f"{CUT_LIST_NAME}: 没有 CUT 条目")
        return findings, notices

    seen: set[str] = set()
    for cut in cuts:
        if cut.cut_id in seen:
            findings.append(f"{CUT_LIST_NAME}:{cut.line_number}: CUT ID 重复: {cut.cut_id}")
        seen.add(cut.cut_id)

    field_findings, field_notices = _unknown_field_checks(cuts, delivery)
    findings.extend(field_findings)
    notices.extend(field_notices)

    source_findings, source_notices = _source_checks(episode, cuts, unused, partial=partial)
    findings.extend(source_findings)
    notices.extend(source_notices)

    spec: Optional[tuple[Any, Any, float]] = None
    if delivery is not None and delivery.frame_size is not None and any(
        side % 2 for side in delivery.frame_size
    ):
        findings.append(
            f"{CUT_LIST_NAME}: 交付画幅 {delivery.frame_size[0]}×{delivery.frame_size[1]} "
            "有奇数边；编码成 4:2:0 时宽高都要是偶数"
        )
    if any(cut.still for cut in cuts):
        if delivery is None or delivery.frame_size is None or delivery.fps is None:
            findings.append(
                f"{CUT_LIST_NAME}: 有静帧段时，交付规格必须写「画幅与帧率」"
                "（如 1080×1920 · 24fps）；静帧按它出画"
            )
        else:
            spec = (*delivery.frame_size, round(delivery.fps, 3))
    elif delivery is not None and delivery.frame_size is not None and delivery.fps is not None:
        spec = (*delivery.frame_size, round(delivery.fps, 3))

    screenplay = ""
    screenplay_path = episode / SCREENPLAY_DOCUMENT
    if screenplay_path.is_file():
        screenplay = _read_markdown(screenplay_path)

    media_format: Optional[tuple[Any, Any, float]] = None
    voiced = True
    for cut in cuts:
        span = cut.end - cut.start
        if cut.start < 0:
            findings.append(f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 入点为负")
        if span <= 0:
            findings.append(
                f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 出点不晚于入点"
            )
        elif abs(span - cut.declared) > TOLERANCE:
            findings.append(
                f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 出点 - 入点 = "
                f"{span:.2f}，与「时长：{cut.declared:.2f}」不符"
            )
        if cut.still and abs(cut.start) > TOLERANCE:
            findings.append(
                f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 是静帧，入点必须是 0.00，"
                "出点等于时长"
            )
        media, media_status = _inspect_media_path(episode, project_root, cut.media)
        if media is None:
            if plan_only and media_status == "missing":
                notices.append(
                    f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的素材尚未生成"
                    f"（--plan-only 纸面预检）: {cut.media}"
                )
            elif plan_only:
                findings.append(
                    f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的素材路径不安全或不在项目目录内: "
                    f"{cut.media}"
                )
            else:
                findings.append(
                    f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的素材不存在或不在项目目录内: {cut.media}"
                )
        elif probe and cut.still:
            try:
                probe_stream(media)
            except EditError as error:
                findings.append(
                    f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的图片读不出: {error}"
                )
        elif probe:
            try:
                stream = probe_stream(media)
            except EditError as error:
                findings.append(
                    f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的视频读不出: {error}"
                )
            else:
                available = float(stream.get("duration", 0.0))
                current_format: tuple[Any, Any, float] = (
                    stream.get("width"),
                    stream.get("height"),
                    float(stream.get("fps") or 0.0),
                )
                if media_format is None:
                    media_format = current_format
                    if (delivery is None or delivery.frame_size is None) and (
                        isinstance(current_format[0], int)
                        and isinstance(current_format[1], int)
                        and (current_format[0] % 2 or current_format[1] % 2)
                    ):
                        findings.append(
                            f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的素材画幅 "
                            f"{current_format[0]}×{current_format[1]} 有奇数边；"
                            "编码成 4:2:0 时宽高都要是偶数"
                        )
                if spec is not None:
                    target_format: tuple[Any, Any, float] = spec
                    target_label = f"交付规格 {spec}"
                elif delivery is not None and delivery.frame_size is not None:
                    target_format = (*delivery.frame_size, media_format[2])
                    target_label = f"交付规格 {delivery.frame_size[0]}×{delivery.frame_size[1]}"
                elif delivery is not None and delivery.fps is not None:
                    target_format = (media_format[0], media_format[1], round(delivery.fps, 3))
                    target_label = f"交付规格 {delivery.fps:g}fps"
                else:
                    target_format = media_format
                    target_label = f"首段 {media_format}"
                if current_format != target_format:
                    if _same_aspect_ratio(current_format[:2], target_format[:2]):
                        notices.append(
                            f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的分辨率或帧率 "
                            f"{current_format} 与{target_label} 不同（同宽高比）；"
                            "render 会自动缩放并统一帧率"
                        )
                    else:
                        findings.append(
                            f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的画幅宽高比 "
                            f"{current_format} 与{target_label} 不一致；"
                            "先在外部裁切或留边统一画幅"
                        )
                if cut.end > available + TOLERANCE:
                    findings.append(
                        f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 出点 {cut.end:.2f} "
                        f"超过素材实际时长 {available:.2f}"
                    )
                elif cut.end + cut.sound.tail > available + TOLERANCE:
                    findings.append(
                        f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的原声延后 "
                        f"{cut.sound.tail:g} 秒超过素材：出点之后只剩 {available - cut.end:.2f} 秒"
                    )
                if (cut.sound.lead or cut.sound.tail) and probe_audio(media) is None:
                    findings.append(
                        f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的素材没有音轨，"
                        "原声不能提前或延后"
                    )
        for start, _, text, _ in cut.subtitles:
            if start is None and len(cut.subtitles) == 1 and SUBTITLE_CUE.match(text):
                notices.append(
                    f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的字幕以数字区间开头，"
                    "已按台词原文处理；若要定时，两端都写成小数（如 0.20-1.50）"
                    "或改用「字幕时间」"
                )
            if screenplay and _normalize(text) not in _normalize(screenplay):
                findings.append(
                    f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的字幕在《"
                    f"{SCREENPLAY_DOCUMENT}》里找不到原文: {text}"
                )
        for effect in cut.sound_effects:
            if not 0 <= effect.start < effect.end <= span + TOLERANCE:
                findings.append(
                    f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的音效时间超出本段区间"
                    f": {effect.start:g}-{effect.end:g}"
                )
            effect_media, effect_status = _inspect_media_path(episode, project_root, effect.path)
            if effect_media is None:
                if plan_only and effect_status == "missing":
                    notices.append(
                        f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的音效文件尚未生成"
                        f"（--plan-only 纸面预检）: {effect.path}"
                    )
                elif plan_only:
                    findings.append(
                        f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的音效文件路径不安全或不在项目目录内: "
                        f"{effect.path}"
                    )
                else:
                    findings.append(
                        f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的音效文件不存在或不在项目目录内: "
                        f"{effect.path}"
                    )
            elif probe:
                if probe_audio(effect_media) is None:
                    findings.append(
                        f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的音效文件没有音轨: "
                        f"{effect.path}"
                    )
                else:
                    try:
                        available_sound = probe_duration(effect_media)
                        if effect.offset > 0 and effect.offset >= available_sound:
                            findings.append(
                                f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的音效起点 "
                                f"{effect.offset:g} 必须小于 {effect.path} 的实际时长 {available_sound:g}"
                            )
                    except EditError as error:
                        findings.append(
                            f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的音效读不出: {error}"
                        )
        for voice in cut.voices:
            voice_media, voice_status = _inspect_media_path(episode, project_root, voice.path)
            if voice_media is None:
                voiced = False
                if plan_only and voice_status == "missing":
                    notices.append(
                        f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的配音文件尚未生成"
                        f"（--plan-only 纸面预检）: {voice.path}"
                    )
                elif plan_only:
                    findings.append(
                        f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的配音文件路径不安全或不在项目目录内: "
                        f"{voice.path}"
                    )
                else:
                    findings.append(
                        f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的配音文件不存在或不在项目目录内: "
                        f"{voice.path}"
                    )

    # The film's rate: the spec's, else the one the probe loop read off the video.
    fps = delivery.fps if delivery is not None and delivery.fps else (media_format or (0, 0, 0.0))[2]
    still_hard_min = round(2.0 / (fps or 24.0), 3)
    for cut in cuts:
        if not cut.still:
            continue
        if cut.declared < still_hard_min - TOLERANCE:
            findings.append(
                f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 是静帧，时长 "
                f"{cut.declared:.2f} 短于 2 帧硬下限 {still_hard_min:.2f} 秒"
            )
        elif cut.declared < STILL_MINIMUM - TOLERANCE:
            notices.append(
                f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 是静帧，时长 "
                f"{cut.declared:.2f} 短于 {STILL_MINIMUM:.2f} 秒（快闪静帧提醒复核）"
            )

    lengths = _film_spans(cuts, fps)
    for index, cut in enumerate(cuts):
        where = f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id}"
        if cut.move is not None and cut.move.rate is not None:
            reach = cut.move.rate * lengths[index]
            if reach > CAMERA_MOVE_LIMITS[1]:
                findings.append(
                    f"{where} 的运镜 {cut.move.rate:g}%/秒 走完这一段是 {reach:.0f}%，"
                    f"超过 {CAMERA_MOVE_LIMITS[1]}%；放慢或缩短这一段"
                )
        if cut.bed is not None:
            earliest = -lengths[index - 1] if index else 0.0
            if not earliest - TOLERANCE <= cut.bed.start < cut.end - cut.start:
                findings.append(
                    f"{where} 的环境声起点 {cut.bed.start:g} 要在 {earliest:g}（上一段开头）到本段结尾之间"
                )
            if cut.bed.path is not None:
                bed_media, bed_status = _inspect_media_path(episode, project_root, cut.bed.path)
                if bed_media is None:
                    if plan_only and bed_status == "missing":
                        notices.append(
                            f"{where} 的环境声文件尚未生成（--plan-only 纸面预检）: {cut.bed.path}"
                        )
                    elif plan_only:
                        findings.append(
                            f"{where} 的环境声文件路径不安全或不在项目目录内: {cut.bed.path}"
                        )
                    else:
                        findings.append(f"{where} 的环境声文件不存在或不在项目目录内: {cut.bed.path}")
                elif probe:
                    if probe_audio(bed_media) is None:
                        findings.append(f"{where} 的环境声文件没有音轨: {cut.bed.path}")
                    else:
                        try:
                            available_bed = probe_duration(bed_media)
                            if cut.bed.offset > 0 and cut.bed.offset >= available_bed:
                                findings.append(
                                    f"{where} 的环境声起点 {cut.bed.offset:g} 必须小于 "
                                    f"{cut.bed.path} 的实际时长 {available_bed:g}"
                                )
                        except EditError as error:
                            findings.append(f"{where} 的环境声读不出: {error}")
        for voice in cut.voices:
            # A J-cut reaches back at most to the previous cut's start.
            earliest = -lengths[index - 1] if index else 0.0
            if not earliest - TOLERANCE <= voice.start < cut.end - cut.start:
                findings.append(
                    f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的配音起点 {voice.start:g} "
                    f"要在 {earliest:g}（上一段开头）到本段结尾之间"
                )
    for bed in _placed_beds(cuts, lengths):
        if bed.fade_in + bed.fade_out > bed.duration + TOLERANCE and (
            max(bed.fade_in, bed.fade_out) > BED_FADE
        ):
            notices.append(
                f"{CUT_LIST_NAME}: 环境声 {bed.path} 在成片 {bed.start:.2f} 秒起只铺 {bed.duration:.2f} 秒，"
                f"放不下淡入 {bed.fade_in:g} 秒加淡出 {bed.fade_out:g} 秒，渲染时会按比例缩短"
            )
    findings.extend(_subtitle_findings(cuts, lengths))
    findings.extend(_clip_sound_findings(cuts, lengths, fps or None))
    if listen:
        notices.extend(_speech_edge_notices(episode, project_root, cuts, lengths, fps or None))
    if listen and voiced and any(cut.voices for cut in cuts):
        try:
            voice_findings, voice_notices = _voice_checks(
                cuts, _voice_sounds(episode, project_root, cuts), lengths
            )
            findings.extend(voice_findings)
            notices.extend(voice_notices)
        except EditError as error:
            findings.append(f"{CUT_LIST_NAME}: {error}")

    findings.extend(_screen_text_findings(cuts, screenplay))
    findings.extend(_overlap_findings(cuts, episode, project_root))
    notices.extend(_stale_window_findings(episode, project_root, cuts))
    notices.extend(move_notices(cuts, _scene_keys(episode, cuts), lengths))
    notices.extend(_soft_timing_notices(cuts, delivery, partial=partial))
    if delivery is None or delivery.burn_subtitles:
        size = delivery.frame_size if delivery is not None else None
        notices.extend(_subtitle_break_notices(cuts, size or (media_format or (None, None))[:2]))
    return findings, notices


def _soft_timing_notices(
    cuts: Sequence[Cut],
    delivery: Optional[Delivery],
    *,
    partial: bool = False,
) -> list[str]:
    """Soft-gate heuristics for target-duration drift and cramped subtitle windows."""

    notices: list[str] = []
    total_declared = sum(cut.end - cut.start for cut in cuts)
    if (
        not partial
        and delivery is not None
        and delivery.target_seconds is not None
        and delivery.target_seconds > 0
        and abs(total_declared - delivery.target_seconds)
        > max(5.0, delivery.target_seconds * 0.15)
    ):
        notices.append(
            f"{CUT_LIST_NAME}: 各段时长之和 {total_declared:.2f} 秒与目标时长 "
            f"{delivery.target_seconds:.2f} 秒相差 {total_declared - delivery.target_seconds:+.2f} 秒；"
            "如为参考区间可忽略，不必为凑时长裁停顿；硬性时长交付请与创作者商定取舍"
        )
    for cut in cuts:
        for window_start, window_end, text, _ in cut.subtitles:
            if window_start is None or window_end is None:
                continue
            window_dur = window_end - window_start
            if window_dur <= 0:
                continue
            shown = _display_line(text)
            if not shown:
                continue
            min_readable = (
                len(shown) * 0.025
                if _is_latin_subtitle(shown)
                else _visible(shown) * 0.08
            )
            if min_readable > 0 and window_dur < min_readable - TOLERANCE:
                notices.append(
                    f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的字幕时间窗偏短"
                    f"（{window_dur:.2f} 秒显示「{shown}」），请复核观众是否来得及读完"
                )
    return notices


def _subtitle_break_notices(cuts: Sequence[Cut], size: tuple[Any, ...]) -> list[str]:
    """One notice listing the lines that are cut by length because they hold no pause."""

    if not size[0] or not size[1]:
        return []
    limit = _subtitle_limit(size[0], size[1])
    broken: list[str] = []
    for cut in cuts:
        for _, _, text, words in cut.subtitles:
            shown = _display_line(text)
            pieces = _split_for_frame(shown, limit, [_display_line(word) for word in words])
            if _breaks_inside_phrase(shown, pieces):
                broken.append(f"「{' / '.join(pieces)}」（{cut.cut_id}）")
    if not broken:
        return []
    return [
        f"{CUT_LIST_NAME}: 有 {len(broken)} 句字幕太长、中间又没有停顿，压字幕时按字数断开，"
        f"可能切开词：{'；'.join(broken)}。断得不对就按语义拆成「字幕 1」「字幕 2」，"
        "文字照抄，时间按实际发声分"
    ]


def check_cuts(
    episode: Path,
    cuts: Sequence[Cut],
    project_root: Path,
    *,
    probe: bool,
    unused: Sequence[str] = (),
    delivery: Optional[Delivery] = None,
    listen: Optional[bool] = None,
    partial: bool = False,
    plan_only: bool = False,
) -> list[str]:
    """Every mechanical cross-check the cut list can be held to. Returns findings."""

    return _inspect_cuts(
        episode,
        cuts,
        project_root,
        probe=probe,
        unused=unused,
        delivery=delivery,
        listen=listen,
        partial=partial,
        plan_only=plan_only,
    )[0]


def collect_notices(
    episode: Path,
    cuts: Sequence[Cut],
    project_root: Path,
    *,
    probe: bool = False,
    unused: Sequence[str] = (),
    delivery: Optional[Delivery] = None,
    listen: Optional[bool] = None,
    partial: bool = False,
    plan_only: bool = False,
) -> list[str]:
    """Collect non-blocking notices (short stills, short/tagged voice overlap, stale mtime, etc.)."""

    return _inspect_cuts(
        episode,
        cuts,
        project_root,
        probe=probe,
        unused=unused,
        delivery=delivery,
        listen=listen,
        partial=partial,
        plan_only=plan_only,
    )[1]


def _item_matches_screenplay(
    item: str,
    style: str,
    sources: Sequence[str],
    scene_headings: Sequence[str],
) -> bool:
    norm = _normalize(item)
    if not norm:
        return False
    if any(norm in source for source in sources):
        return True
    if style == "任务面板":
        progress = PROGRESS_ITEM.match(item)
        if progress and all(
            any(_normalize(part) in source for source in sources)
            for part in progress.groups()
        ):
            return True
    if SCREEN_TEXT_STYLES.get(style) == "caption":
        if any(norm in heading for heading in scene_headings):
            return True
        parts = [
            _normalize(part)
            for part in re.split(r"[·・\s　/／｜]+", item)
            if _normalize(part)
        ]
        if parts and any(all(part in heading for part in parts) for heading in scene_headings):
            return True
    return False


def _screen_text_findings(cuts: Sequence[Cut], screenplay: str) -> list[str]:
    """Screen text is held to 剧本.md's [画面文字] lines (and scene headings for 字卡).

    Without a screenplay the check is skipped exactly as the subtitle one is;
    with one, a screenplay that declares no matching source rejects invented text.
    """

    findings: list[str] = []
    cleaned_screenplay = (
        _strip_html_comments(_normalize_markdown_text(screenplay)) if screenplay else ""
    )
    sources = [_normalize(body) for body in SCREENPLAY_SCREEN_TEXT.findall(cleaned_screenplay)]
    scene_headings = [
        _normalize(tail) for tail in SCREENPLAY_SCENE_HEADING.findall(cleaned_screenplay)
    ]
    counting = False
    for cut in cuts:
        span = cut.end - cut.start
        for text in sorted(cut.screen_texts, key=lambda item: item.start):
            where = f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id}"
            if not 0 <= text.start < text.end <= span + TOLERANCE:
                findings.append(
                    f"{where} 的画面文字时间超出本段区间: {text.start:g}-{text.end:g}"
                )
            if screenplay:
                for item in text.items:
                    if not _item_matches_screenplay(item, text.style, sources, scene_headings):
                        origin = (
                            "「[画面文字]」或场头时间地点"
                            if SCREEN_TEXT_STYLES[text.style] == "caption"
                            else "「[画面文字]」行"
                        )
                        findings.append(
                            f"{where} 的画面文字在《{SCREENPLAY_DOCUMENT}》的"
                            f"{origin}里找不到: {item}"
                        )
            if text.resume and not counting:
                findings.append(
                    f"{where} 的画面文字写了「倒计时：接续」，但成片里在它之前没有倒计时"
                )
            counting = counting or text.countdown is not None or text.resume
    return findings


def _stale_window_findings(
    episode: Path, project_root: Path, cuts: Sequence[Cut]
) -> list[str]:
    """Material newer than the cut list means the timings were measured on something else.

    Regenerating one shot is routine — the take was hazy, the action was wrong.
    What is easy to forget is that every subtitle window bound to it was reverse-
    engineered from the *old* take's audio. Nothing else notices: the numbers are
    still in range, the render still succeeds, and the subtitle simply appears at
    a moment when nobody is speaking. This is the one form of staleness the file
    system can see, so it is reported rather than trusted to memory.
    """

    listing = episode / CUT_LIST_NAME
    try:
        authored = listing.stat().st_mtime
    except OSError:
        return []
    findings: list[str] = []
    for cut in cuts:
        timed = (
            any(subtitle[0] is not None for subtitle in cut.subtitles)
            or cut.screen_texts
            or cut.sound_effects
            or cut.voices
        )
        if not timed:
            continue
        # A still's timings were measured on its voice/offset-effect files, not on the picture.
        written = list(
            dict.fromkeys(
                [voice.path for voice in cut.voices]
                + [effect.path for effect in cut.sound_effects if effect.offset > 0]
                + ([] if cut.still else [cut.media])
            )
        )
        for relative in written:
            media = _resolve_media(episode, project_root, relative)
            if media is None:
                continue
            try:
                changed = media.stat().st_mtime
            except OSError:
                continue
            if changed > authored + 1.0:
                findings.append(
                    f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的素材比剪辑单新"
                    f"（{relative}）；正式交付前请重测并核对字幕、画面文字与声音时间窗是否仍对齐"
                )
    return findings


def _overlap_findings(
    cuts: Sequence[Cut],
    episode: Optional[Path] = None,
    project_root: Optional[Path] = None,
) -> list[str]:
    """Two cuts drawn from one file must not reuse the same frames unless marked 重放 (EDT-06)."""

    findings: list[str] = []
    by_media: dict[str, list[Cut]] = {}
    for cut in cuts:
        # A keyframe reused in a shot/reverse-shot is a choice, not repeated footage.
        if cut.still:
            continue
        resolved = (
            _resolve_media(episode, project_root, cut.media)
            if episode is not None and project_root is not None
            else None
        )
        media_key = str(resolved) if resolved is not None else cut.media
        earlier_cuts = by_media.setdefault(media_key, [])
        if not cut.replay:
            for earlier in earlier_cuts:
                if max(earlier.start, cut.start) < min(earlier.end, cut.end) - TOLERANCE:
                    first, second = (
                        (earlier, cut) if earlier.start <= cut.start else (cut, earlier)
                    )
                    findings.append(
                        f"{CUT_LIST_NAME}: {first.cut_id} 与 {second.cut_id} 在同一素材 "
                        f"{cut.media} 上区间重叠（{second.start:.2f} < {first.end:.2f}）"
                    )
                    break
        earlier_cuts.append(cut)
    return findings


def _normalize(text: str) -> str:
    """Compare dialogue and screen text ignoring punctuation and spacing.

    NFKC folds full- and half-width forms together; punctuation and separators
    are then dropped by their Unicode category, so `?` and `？`, `「」` and
    Markdown emphasis such as `**` never decide a match. `～` folds to `~`, a
    math symbol that Chinese dialogue uses as punctuation, so it is dropped
    too. Every other symbol is content: screen text that is only `✓`, `→` or
    an emoji must still match the screenplay's own `✓`.
    """

    folded = unicodedata.normalize("NFKC", text)
    return "".join(
        char
        for char in folded
        if not char.isspace() and char != "~" and unicodedata.category(char)[0] not in "PZ"
    )


def _is_within_root(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _lexical_within_root(base_resolved: Path, relative: str, root: Path) -> bool:
    """Return True if walking `relative` from `base_resolved` stays lexically inside `root`."""

    current = base_resolved
    for part in Path(relative).parts:
        if part in ("", "."):
            continue
        if part == "..":
            if current == root:
                return False
            current = current.parent
            if not _is_within_root(current, root):
                return False
            continue
        current = current / part
    return _is_within_root(current, root)


def _has_symlink_component(base_resolved: Path, relative: str) -> bool:
    """Return True if any traversed path segment under `base_resolved` is a symlink."""

    current = base_resolved
    parts = Path(relative).parts
    for index, part in enumerate(parts):
        if part in ("", "."):
            continue
        if part == "..":
            current = current.parent
            continue
        current = current / part
        if current.is_symlink():
            return True
        if not current.exists() and ".." not in parts[index + 1 :]:
            break
    return False


def _inspect_media_path(
    episode: Path, project_root: Path, relative: str
) -> tuple[Optional[Path], str]:
    """Classify a media path against episode and project roots as 'ok', 'missing', or 'unsafe'."""

    cleaned = relative.strip()
    if (
        not cleaned
        or "\x00" in cleaned
        or Path(cleaned).is_absolute()
        or cleaned.startswith(("/", "\\"))
        or re.match(r"^[A-Za-z]:", cleaned) is not None
    ):
        return None, "unsafe"
    root = project_root.resolve()
    bases: list[Path] = []
    for base in (episode, project_root):
        resolved_base = base.resolve()
        if resolved_base not in bases and _is_within_root(resolved_base, root):
            bases.append(resolved_base)
    valid_missing = False
    for base_resolved in bases:
        if not _lexical_within_root(base_resolved, cleaned, root):
            continue
        if _has_symlink_component(base_resolved, cleaned):
            return None, "unsafe"
        candidate = (base_resolved / cleaned).resolve()
        if not _is_within_root(candidate, root):
            continue
        if candidate.is_file():
            return candidate, "ok"
        if candidate.exists():
            return None, "unsafe"
        valid_missing = True
    return (None, "missing") if valid_missing else (None, "unsafe")


def _resolve_media(episode: Path, project_root: Path, relative: str) -> Optional[Path]:
    """The file a cut list names, against the episode then the project; None if absent.

    A path that leaves the project (`../`, an absolute path, a link out) is
    treated as absent: the cut list describes this project's material only.
    """

    path, _ = _inspect_media_path(episode, project_root, relative)
    return path


def render(
    episode: Path,
    project_root: Path,
    cuts: Sequence[Cut],
    delivery: Delivery,
    *,
    burn_subtitles: bool,
    renderer: str = "ffmpeg",
    screen_text_mode: str = "auto",
    remotion_workspace: Path = DEFAULT_REMOTION_WORKSPACE,
    remotion_concurrency: int = DEFAULT_REMOTION_CONCURRENCY,
    overlay_renderer: Optional[str] = None,
    partial: bool = False,
    cut_list_sha256: Optional[str] = None,
) -> dict[str, Any]:
    """Render the film and its 渲染记录.json; until the film is ready the present ones stay.

    The film it replaces is kept beside it as 上一版成片.mp4, unless that was a trial.

    `cut_list_sha256` is the hash of 剪辑单.md as `cuts` were read from it.
    """

    listing_path = episode / CUT_LIST_NAME
    if cut_list_sha256 is None and listing_path.is_file():
        cut_list_sha256 = _sha256(listing_path)
    ffmpeg = _require("ffmpeg")
    _require("ffprobe")
    external_cmd = overlay_renderer.strip() if overlay_renderer is not None else None
    if overlay_renderer is not None and not external_cmd:
        raise EditError("--overlay-renderer 不能为空")
    screen_text_route, auto_fallback = _resolve_screen_text_route(
        cuts,
        screen_text_mode=screen_text_mode,
        renderer=renderer,
        remotion_workspace=remotion_workspace,
        overlay_renderer=external_cmd,
    )
    needs_remotion_subtitles = (
        external_cmd is None
        and burn_subtitles
        and renderer == "remotion"
        and any(cut.subtitles for cut in cuts)
    )
    if (
        remotion_workspace != DEFAULT_REMOTION_WORKSPACE
        or needs_remotion_subtitles
        or screen_text_route == "remotion"
    ):
        _validate_remotion_workspace(remotion_workspace, project_root=project_root)
    needs_ffmpeg_subtitles = (
        burn_subtitles and renderer != "remotion" and any(cut.subtitles for cut in cuts)
    )
    needs_ffmpeg_screen_text = screen_text_route == "ffmpeg"
    if (needs_ffmpeg_subtitles or needs_ffmpeg_screen_text) and not _has_ffmpeg_filter(
        ffmpeg, "ass"
    ):
        if needs_ffmpeg_subtitles:
            raise EditError(
                "当前 ffmpeg 未编译 libass（缺少 ass 字幕滤镜），无法用默认路线压制字幕；"
                "请安装带 libass 的 ffmpeg（如 macOS 上安装 ffmpeg-full），"
                "或改传 --subtitles remotion / --no-subtitles。"
            )
        raise EditError(
            "当前 ffmpeg 未编译 libass（缺少 ass 滤镜），无法用 ffmpeg 路线压制字卡；"
            "请安装带 libass 的 ffmpeg（如 macOS 上安装 ffmpeg-full），"
            "或改传 --screen-text-mode remotion / --screen-text-mode off。"
        )
    output_root = episode / OUTPUT_DIRECTORY
    segments_root = output_root / SEGMENT_DIRECTORY
    segments_root.mkdir(parents=True, exist_ok=True)
    # Taken before the footage is read: a take replaced while rendering shows as changed.
    sources: dict[Path, dict[str, Any]] = {}
    for cut in cuts:
        _note_source(sources, _resolve_media(episode, project_root, cut.media), project_root)

    def measure(cut: Cut) -> Optional[ChannelStats]:
        media = _resolve_media(episode, project_root, cut.media)
        if media is None:
            return None
        if cut.still:
            return None if delivery.frame_size is None else _still_stats(
                ffmpeg, media, delivery.frame_size
            )
        return _channel_stats(ffmpeg, media, cut.start, cut.end - cut.start)

    probed_streams: dict[Path, dict[str, Any]] = {}

    def get_stream(path: Path) -> dict[str, Any]:
        if path not in probed_streams:
            probed_streams[path] = probe_stream(path)
        return probed_streams[path]

    scenes = _scene_keys(episode, cuts)
    pictures, auto = _picture_plan(cuts, scenes, measure, enabled=delivery.shot_match)
    several = _multi_shot_cuts(ffmpeg, episode, project_root, cuts, scenes, auto)
    silence = _silent_track(episode, project_root, cuts, delivery)
    sounds = _voice_sounds(episode, project_root, cuts)
    fps = _film_fps(episode, project_root, cuts, delivery, probe=True)
    spans = _film_spans(cuts, fps)
    target_size: Optional[tuple[int, int]] = delivery.frame_size
    if target_size is None:
        for cut in cuts:
            if cut.still:
                continue
            first_media = _resolve_media(episode, project_root, cut.media)
            if first_media is not None:
                first_stream = get_stream(first_media)
                first_w, first_h = first_stream.get("width"), first_stream.get("height")
                if isinstance(first_w, int) and isinstance(first_h, int) and first_w > 0 and first_h > 0:
                    target_size = (first_w, first_h)
                break

    eases = _move_ease(cuts, scenes)
    written_total = sum(cut.end - cut.start for cut in cuts)
    # From here on 入点 is where the clip is really read, for picture and sound alike.
    clips = [None if cut.still else _resolve_media(episode, project_root, cut.media) for cut in cuts]
    cuts = _on_source_frames(cuts, spans, [None if clip is None else get_stream(clip) for clip in clips])
    segments: list[Path] = []
    # Where each cut's sound is read from: ffmpeg input arguments and filters.
    sound_reads: list[tuple[list[str], list[str]]] = []
    for cut, match, length, ease in zip(cuts, pictures, spans, eases):
        media = _resolve_media(episode, project_root, cut.media)
        if media is None:
            raise EditError(f"{cut.cut_id} 的素材不存在或不在项目目录内: {cut.media}")
        segment = segments_root / f"{cut.cut_id}.mp4"
        sound_read: tuple[list[str], list[str]] = (["-i", str(segment)], [])
        if cut.still:
            command = _still_command(ffmpeg, media, cut, delivery, silence, match, length, ease)
        else:
            clip_stream = get_stream(media)
            clip_w, clip_h = clip_stream.get("width"), clip_stream.get("height")
            clip_fps = clip_stream.get("fps")
            clip_duration = float(clip_stream.get("duration") or 0.0)
            # Read enough source for the whole frames the film gives this cut.
            span = max(cut.end - cut.start, length)
            input_span = span
            if fps:
                source_step = (
                    1.0 / float(clip_fps)
                    if isinstance(clip_fps, (int, float)) and clip_fps > 0
                    else 1.0 / fps
                )
                margin = max(0.25, 2.0 / fps, 2.0 * source_step)
                if clip_duration > cut.start:
                    input_span = max(
                        span,
                        min(span + margin, clip_duration - cut.start + source_step),
                    )
                else:
                    input_span = span + margin
            # The picture is sought a hair early so its first frame is never
            # skipped; the same hair is trimmed off the sound again.
            early = min(SEEK_MARGIN, cut.start)
            command = [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-ss", f"{cut.start - early:.6f}", "-t", f"{input_span:.6f}", "-i", str(media),
            ]
            af_stages = _sound_from(early)
            if cut.sound.muted or probe_audio(media) is None:
                rate, layout = silence
                command += [
                    "-f", "lavfi", "-t", f"{span:.3f}", "-i", f"anullsrc=r={rate}:cl={layout}",
                    "-map", "0:v", "-map", "1:a",
                ]
                af_stages = []
            vf_stages: list[str] = []
            if (
                target_size is not None
                and isinstance(clip_w, int)
                and isinstance(clip_h, int)
                and (clip_w, clip_h) != target_size
            ):
                tw, th = target_size
                vf_stages.append(
                    f"scale={tw}:{th}:force_original_aspect_ratio=increase:flags=lanczos,"
                    f"crop={tw}:{th},setsar=1"
                )
            elif target_size is not None:
                vf_stages.append("setsar=1")
            if fps:
                vf_stages.append(f"fps={fps:g}:start_time=0")
            if match:
                vf_stages.append(match)
            if vf_stages:
                command += ["-vf", ",".join(vf_stages)]
            if af_stages and cut.sound.gain_db:
                af_stages.append(f"volume={cut.sound.gain_db:g}dB")
            if af_stages:
                command += ["-af", ",".join(af_stages)]
                # Sought to a whole second, which is a whole sample at any rate,
                # then cut: a sound leading or trailing this one is cut the same way.
                second = max(0, math.floor(cut.start) - 1)
                sound_read = (
                    ["-ss", str(second), "-i", str(media)],
                    [*_sound_from(cut.start - second), *af_stages[len(_sound_from(early)):]],
                )
            if fps:
                command += ["-frames:v", str(round(length * fps)), "-t", f"{length:.6f}"]
        command += [
            "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
            "-ar", str(silence[0]), "-channel_layout", silence[1],
            "-c:a", "aac", "-b:a", "192k", str(segment),
        ]
        _run(command)
        segments.append(segment)
        sound_reads.append(sound_read)
        # Everything after this cut is placed by `spans`; a segment that came
        # out short (the source ran out of frames) would shift all of it.
        rendered = probe_duration(segment)
        if fps and abs(rendered - length) > 1.5 / fps:
            raise EditError(
                f"{cut.cut_id} 渲染出 {rendered:.3f} 秒，按 {fps:g} fps 应为 {length:.3f} 秒；"
                "素材在出点附近可能不够帧，先把出点提前一帧"
            )

    with tempfile.TemporaryDirectory() as scratch:
        listing = Path(scratch) / "segments.txt"
        listing.write_text(
            "".join(
                f"file '{segment.as_posix().replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'\n"
                for segment in segments
            ),
            encoding="utf-8",
        )
        joined = output_root / "成片-未混音.mp4"
        # Pictures are stream-copied, but sound is not: every AAC segment opens
        # with an encoder-priming frame, and copying the segments end to end
        # left that frame as a ~32 ms dropout at each cut. AAC also gets its
        # first samples wrong, which ticks where a clip runs straight on. So
        # sound is read from the clips as PCM, joined sample-exact, encoded once.
        picture_track = Path(scratch) / "pictures.mp4"
        _run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
              "-f", "concat", "-safe", "0", "-i", str(listing), "-map", "0:v",
              "-c", "copy", str(picture_track)])
        sound_listing = Path(scratch) / "sound.txt"
        pieces = []
        seams = _seam_filters(cuts, spans)
        for index, ((source, stages), length, seam) in enumerate(zip(sound_reads, spans, seams)):
            piece = Path(scratch) / f"{index:04d}.wav"
            # Cut (or pad) every piece to the length its picture holds.
            _run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *source,
                  "-vn", "-af", ",".join([*stages, seam]), "-t", f"{length:.6f}",
                  "-ar", "48000", "-channel_layout", silence[1],
                  "-c:a", "pcm_s16le", str(piece)])
            pieces.append(piece)
        sound_listing.write_text(
            "".join(
                f"file '{piece.as_posix().replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'\n"
                for piece in pieces
            ),
            encoding="utf-8",
        )
        clip_sound = Path(scratch) / "sound.wav"
        _run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
              "-f", "concat", "-safe", "0", "-i", str(sound_listing), "-c", "copy", str(clip_sound)])
        _run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
              "-i", str(picture_track), "-i", str(clip_sound),
              "-map", "0:v", "-map", "1:a", "-c:v", "copy",
              "-c:a", "aac", "-b:a", "192k", str(joined)])

        effects: list[Placed] = []
        placed = (
            _placed_sound_effects(cuts, spans) + _placed_voices(cuts, sounds, spans)
            + _placed_beds(cuts, spans) + _placed_clip_sounds(cuts, spans)
        )
        for sound in placed:
            resolved = _resolve_media(episode, project_root, sound.path)
            if resolved is None:
                raise EditError(f"音效、配音或环境声文件不存在或不在项目目录内: {sound.path}")
            _note_source(sources, resolved, project_root)
            effects.append(sound._replace(path=str(resolved)))
        if effects:
            # Mixed into its own file first, so the loudness pass below measures
            # the film the audience hears rather than the one before the chimes.
            mixed = output_root / "成片-含音效.mp4"
            _run(_sound_effect_command(ffmpeg, joined, effects, mixed, clip_sound))
            joined = mixed

        filters: list[str] = []
        render_notices: list[str] = []
        subtitle_path = None
        styled_path = None
        screen_text_ass_path = None
        overlay_path = None
        layers = _screen_text_layers(cuts, spans)
        active_layers = [] if screen_text_route == "off" else layers
        has_subtitles = burn_subtitles and any(cut.subtitles for cut in cuts)
        canvas = probe_stream(segments[0]) if has_subtitles or active_layers else {}
        cjk_limit = _subtitle_limit(canvas.get("width") or 0, canvas.get("height") or 0)
        cues = (
            _display_cues(
                _subtitle_cues(cuts, spans),
                _screenplay_text(episode),
                cjk_limit=cjk_limit,
            )
            if has_subtitles
            else []
        )
        if cues:
            subtitle_path = output_root / "字幕.srt"
            subtitle_path.write_text(_build_srt(cues), encoding="utf-8")
        if screen_text_route == "off" and layers:
            render_notices.append(
                f"已按 --screen-text-mode off 跳过 {len(layers)} 条画面文字叠层"
            )
        elif auto_fallback and active_layers:
            render_notices.append(
                "未检测到可用的 Remotion 运行环境，已自动改用 ffmpeg ASS 兜底渲染字卡"
                "（复杂面板需安装 Remotion，跳过叠层可传 --screen-text-mode off）"
            )
        if (
            screen_text_route == "remotion"
            and any(layer["side"] for layer in active_layers)
            and (canvas.get("width") or 0) > (canvas.get("height") or 0)
        ):
            render_notices.append(
                "走 Remotion 时「字卡左」「字卡右」仍显示在顶部居中；要放在侧边，"
                "只有字卡时改传 --screen-text-mode ffmpeg"
            )
        # Complex screen-text styles (panels, countdowns, badges) go through
        # Remotion or an external `--overlay-renderer`; plain 字卡 can also
        # render via ffmpeg ASS without Node.js.
        overlay_cues = cues if renderer == "remotion" else []
        overlay_layers = active_layers if screen_text_route in {"remotion", "external"} else []
        used_external_overlay = False
        if overlay_cues or overlay_layers:
            if external_cmd is not None:
                overlay_path = _render_external_overlay(
                    external_cmd, output_root, overlay_cues, overlay_layers, canvas, sum(spans)
                )
                used_external_overlay = True
            else:
                overlay_path = _render_remotion_overlay(
                    output_root, overlay_cues, overlay_layers, canvas, sum(spans),
                    remotion_workspace,
                    concurrency=remotion_concurrency,
                    needed_for="画面文字" if overlay_layers else "字幕",
                    project_root=project_root,
                )
        if active_layers and screen_text_route == "ffmpeg":
            screen_text_ass = _build_screen_text_ass(
                active_layers, canvas.get("width") or 1080, canvas.get("height") or 1920
            )
            screen_text_ass_path = output_root / "画面文字.ass"
            screen_text_ass_path.write_text(screen_text_ass, encoding="utf-8")
            staged_screen_text = Path(scratch) / "screen_text.ass"
            staged_screen_text.write_text(screen_text_ass, encoding="utf-8")
            filters.append(f"ass=filename={_ffmpeg_filter_path(staged_screen_text)}")
        if cues and renderer != "remotion":
            ass_text = _build_ass(cues, canvas["width"] or 1080, canvas["height"] or 1920)
            styled = styled_path = output_root / "字幕.ass"
            styled.write_text(ass_text, encoding="utf-8")
            staged_ass = Path(scratch) / "subtitles.ass"
            staged_ass.write_text(ass_text, encoding="utf-8")
            filters.append(f"ass=filename={_ffmpeg_filter_path(staged_ass)}")

        # Grain goes on last, over the whole assembled film, so one texture sits
        # across every cut. `t` makes it move frame to frame — static noise reads
        # as dirt on the lens, not as film.
        grain = (
            f"noise=alls={delivery.grain:g}:allf=t+u"
            if delivery.grain is not None
            else None
        )
        if grain is not None:
            filters.append(grain)

        # The end fade closes picture and sound together, over the grain and titles.
        total = sum(spans)
        end_fade = min(delivery.end_fade or 0.0, total)
        closing = f"t=out:st={total - end_fade:.6f}:d={end_fade:.6f}" if end_fade else None
        if closing is not None:
            filters.append(f"fade={closing}")

        final = output_root / FILM_NAME
        draft = output_root / ".成片-渲染中.mp4"
        # Segments can differ in colour tags alone. ffmpeg would rebuild the whole
        # filter graph at such a cut and lose the frames waiting in the overlay.
        command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                   "-reinit_filter", "0", "-i", str(joined)]
        if overlay_path is not None:
            command += _overlay_input_args(overlay_path, external=used_external_overlay)
            # ffmpeg-route subtitles and grain follow the composite, so the
            # subtitle sits above the screen text and one grain covers both.
            # WebM rounds frame times to milliseconds; both sides go onto the
            # film's own frame grid, or the overlay adds frames of its own.
            grid = f"fps={fps:g}," if fps else ""
            composite = f"[0:v]{grid}null[film];[1:v]{grid}null[over];[film][over]overlay=0:0:format=auto"
            chain = ",".join([composite, *filters])
            command += [
                "-filter_complex",
                f"{chain},format=yuv420p[v]",
                "-map", "[v]", "-map", "0:a",
                "-c:v", "libx264", "-preset", "medium", "-crf", "18",
            ]
        elif filters:
            command += ["-vf", ",".join(filters), "-c:v", "libx264",
                        "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p"]
        else:
            command += ["-c:v", "copy"]
        sound_stages: list[str] = []
        if delivery.loudness_lufs is not None:
            levelled = _loudness_filter(
                ffmpeg, joined, delivery.loudness_lufs, delivery.true_peak_dbtp
            )
            if levelled is None:
                render_notices.append("整片音轨为静音（实测响度为 -inf），已跳过响度标准化")
            else:
                sound_stages.append(levelled[0])
                if levelled[1]:
                    render_notices.append(levelled[1])
        if closing is not None:
            sound_stages.append(f"afade={closing}")
        if sound_stages:
            command += ["-af", ",".join(sound_stages),
                        "-c:a", "aac", "-b:a", "192k", "-ar", "48000"]
        else:
            command += ["-c:a", "copy"]
        command.append(str(draft))
        try:
            _run(command)
            record = None if cut_list_sha256 is None else {
                "version": 1,
                "film": FILM_NAME,
                "film_size": draft.stat().st_size,
                "cut_list_sha256": cut_list_sha256,
                "partial": partial,
                "subtitles_burned": burn_subtitles or not (
                    delivery.burn_subtitles and any(cut.subtitles for cut in cuts)
                ),
                "cuts": [
                    {"id": cut.cut_id, "start": round(cursor, 6), "duration": round(length, 6)}
                    for cut, cursor, length in _timeline(cuts, spans)
                ],
                "sources": list(sources.values()),
            }
            render_notices.extend(_install_film(draft, final, record))
        finally:
            draft.unlink(missing_ok=True)

    previous_film = final.with_name(PREVIOUS_FILM)
    subtitle_renderer_label: Optional[str] = None
    if subtitle_path:
        subtitle_renderer_label = (
            "external" if used_external_overlay and renderer == "remotion" else renderer
        )
    report: dict[str, Any] = {
        "成片": str(final),
        "上一版成片": str(previous_film) if previous_film.is_file() else None,
        "分段": [str(segment) for segment in segments],
        "字幕": str(subtitle_path) if subtitle_path else None,
        "压制字幕": str(styled_path) if styled_path else None,
        "压制画面文字": str(screen_text_ass_path) if screen_text_ass_path else None,
        "叠层": str(overlay_path) if overlay_path else None,
        "字幕渲染": subtitle_renderer_label,
        "画面文字": len(active_layers),
        "画面文字渲染": screen_text_route,
        "音效": sum(len(cut.sound_effects) for cut in cuts),
        "配音": sum(len(cut.voices) for cut in cuts),
        "环境声": len(_placed_beds(cuts, spans)),
        "静帧段": sum(cut.still for cut in cuts),
        "自动接镜": _shot_match_report(auto, scenes, enabled=delivery.shot_match, several=several),
        "段数": len(segments),
        "各段时长之和": round(written_total, 2),
    }
    if render_notices:
        report["提醒"] = render_notices
    return report


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _note_source(
    sources: dict[Path, dict[str, Any]], media: Optional[Path], project_root: Path
) -> None:
    """Add one file to the render record's sources, once."""

    if media is None or media in sources:
        return
    stat = media.stat()
    sources[media] = {
        "path": media.relative_to(project_root.resolve()).as_posix(),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "sha256": _sha256(media),
    }


def _write_whole(path: Path, content: bytes) -> None:
    draft = path.with_name(f".{path.name}.tmp")
    try:
        draft.write_bytes(content)
        os.replace(draft, path)
    finally:
        draft.unlink(missing_ok=True)


def _own_record(film: Path) -> tuple[Optional[bytes], bool]:
    """(the record beside `film` when it is about that film, whether it says the film is a trial)."""

    try:
        content = film.with_name(RENDER_RECORD).read_bytes()
        record = json.loads(content.decode("utf-8"))
        size = film.stat().st_size
    except (OSError, ValueError, RecursionError):
        return None, False
    if not isinstance(record, dict) or record.get("film_size", size) != size:
        return None, False
    return content, record.get("partial") is True or record.get("subtitles_burned") is False


def _swap_film(source: Path, film: Path, record: Path) -> None:
    """Move `source` over `film`, first taking away the record of the film it replaces.

    Stopped at any point, this leaves a film with its own record or with none,
    never with another film's. A film that cannot be replaced gets its record back.
    """

    previous = record.read_bytes() if record.is_file() else None
    try:
        record.unlink(missing_ok=True)
        os.replace(source, film)
    except BaseException:
        if previous is not None and source.exists() and not record.exists():
            with contextlib.suppress(OSError):
                _write_whole(record, previous)
        raise


def _swap_notes(path: Path) -> dict[int, bytes]:
    """The record of each film a stopped swap was moving, by film size; {} when there is none."""

    try:
        notes = json.loads(path.read_text(encoding="utf-8"))
        return {int(size): str(text).encode("utf-8") for size, text in notes.items()}
    except (OSError, ValueError, AttributeError, RecursionError):
        return {}


def _install_film(draft: Path, final: Path, record: Optional[dict[str, Any]]) -> list[str]:
    """Put a finished film in place, then its record; returns what the creator should know.

    The film it replaces becomes 上一版成片.mp4 with its own record, unless it was
    a trial. It waits under a hidden name until the new film is in, so a render
    that cannot replace the film leaves the kept version alone too. A hidden note
    holds the records meanwhile: when this is stopped halfway, the next render
    can still tell a trial from a version, and finishes the job first.
    """

    held, note = final.with_name(".成片-换下.mp4"), final.with_name(".换片中.json")
    new_record = final.with_name(RENDER_RECORD)
    kept_film, kept_record = final.with_name(PREVIOUS_FILM), final.with_name(PREVIOUS_RECORD)

    def keep(own: Optional[bytes]) -> None:
        _swap_film(held, kept_film, kept_record)
        if own is not None:
            _write_whole(kept_record, own)

    written = None if record is None else json.dumps(record, ensure_ascii=False, indent=2).encode("utf-8")
    keeping = waiting = noting = False
    try:
        if held.is_file() and not final.exists():
            # An earlier run was killed between the two renames below.
            os.replace(held, final)
        noted = _swap_notes(note)
        own, trial = _own_record(final)
        if own is None and final.is_file() and final.stat().st_size in noted:
            # An earlier run was stopped while this film had no record.
            _write_whole(new_record, noted[final.stat().st_size])
            own, trial = _own_record(final)
        records = {} if own is None else {final.stat().st_size: own}
        # Another film than the one in place: the version that run had just replaced.
        waiting = held.is_file() and not os.path.samefile(held, final)
        if waiting and (trial or own is None):
            keeping, own = True, noted.get(held.stat().st_size)
            if own is not None:
                records[held.stat().st_size] = own
        else:
            if waiting:
                with contextlib.suppress(OSError):
                    keep(noted.get(held.stat().st_size))
                waiting = False
            with contextlib.suppress(OSError):
                held.unlink(missing_ok=True)
            keeping = final.is_file() and not trial
        if written is not None:
            records[draft.stat().st_size] = written
        noting = True  # From here the note is this run's own.
        with contextlib.suppress(OSError):
            _write_whole(note, json.dumps(
                {size: content.decode("utf-8") for size, content in records.items()}, ensure_ascii=False
            ).encode("utf-8"))
        if keeping and not waiting:
            try:
                # A second name for the same file: 成片.mp4 is never missing.
                os.link(final, held)
            except (OSError, NotImplementedError):
                os.replace(final, held)
        _swap_film(draft, final, new_record)
    except BaseException as error:
        if noting and not waiting and draft.exists():
            with contextlib.suppress(OSError):
                if keeping and held.exists():
                    if final.exists():
                        held.unlink()
                    else:
                        os.replace(held, final)
                note.unlink(missing_ok=True)
        if not isinstance(error, OSError):
            raise
        raise EditError(
            f"新成片放不到 {final}（{error}）；原来的成片没有改动，关掉正在播放它的程序再渲染"
        ) from None
    notices: list[str] = []
    if written is not None:
        try:
            _write_whole(new_record, written)
        except OSError:
            notices.append(f"成片已写好，但 {RENDER_RECORD} 没写成，创作台无法确认它是不是当前版")
    if keeping:
        try:
            keep(own)
        except OSError as error:
            with contextlib.suppress(OSError):
                held.unlink(missing_ok=True)
            notices.append(f"成片已换新，但换下来的那一版没能完整留作 {PREVIOUS_FILM}（{error}）")
    if written is None or new_record.is_file():
        # Otherwise the next render can still write the record from it.
        with contextlib.suppress(OSError):
            note.unlink(missing_ok=True)
    return notices


def _silent_track(
    episode: Path, project_root: Path, cuts: Sequence[Cut], delivery: Delivery
) -> tuple[int, str]:
    """Shared (sample rate, layout) for every rendered segment.

    Segments are joined by stream copy, so every segment needs an audio track
    encoded like the first video audio beside it, including audible clips: a
    segment without one shifts every sound after it, and a mismatched one
    decodes wrong. 48 kHz stereo when no clip has sound.
    """

    if any(cut.still for cut in cuts) and (delivery.frame_size is None or delivery.fps is None):
        raise EditError("有静帧段时，交付规格必须写「画幅与帧率」；静帧按它出画")
    for cut in cuts:
        media = None if cut.still else _resolve_media(episode, project_root, cut.media)
        heard = probe_audio(media) if media is not None else None
        if heard is not None:
            return heard
    return STILL_AUDIO


def _move_ease(
    cuts: Sequence[Cut], scenes: Sequence[Optional[tuple[str, ...]]]
) -> list[tuple[bool, bool]]:
    """(ease in, ease out) per cut: a move ramps only where it starts or stops from rest.

    Two adjacent rate moves (「%/秒」) in the same direction and the same scene
    run straight through the cut between them: the camera does not stop at the
    join. A move eases in where the cut before it is in another scene, is 固定,
    or moves some other way, and eases out likewise. The percentage form always
    eases at both ends: it states where the move ends, not how fast it goes.
    """

    def continues(earlier: int, later: int) -> bool:
        first, second = cuts[earlier].move, cuts[later].move
        return (
            first is not None and second is not None
            and first.rate is not None and second.rate is not None
            and first.kind == second.kind != CAMERA_HOLD
            and scenes[earlier] is not None and scenes[earlier] == scenes[later]
        )

    last = len(cuts) - 1
    return [
        (not (index and continues(index - 1, index)), not (index < last and continues(index, index + 1)))
        for index in range(len(cuts))
    ]


def _move_progress(
    move: CameraMove, frames: int, fps: float, ease: tuple[bool, bool]
) -> tuple[str, float]:
    """How far the move has gone at output frame `on`, in percent, and how far it goes in all.

    A rate move cruises at its speed and ramps (a half cosine, CAMERA_EASE long)
    only at the ends `ease` names, so where it does not ease its speed at the
    cut equals the next cut's. The percentage form eases over the whole cut.
    """

    last = max(frames - 1, 1)
    if move.rate is None:
        return f"({move.amount}*(1-cos(PI*on/{last}))/2)", float(move.amount)
    span = last / fps
    ramp_in = min(CAMERA_EASE, span / 2) if ease[0] else 0.0
    ramp_out = min(CAMERA_EASE, span / 2) if ease[1] else 0.0
    t = f"(on/{fps:g})"
    terms = [t]
    # Distance lost to each ramp so far: the integral of (1 - speed / cruise).
    if ramp_in:
        a = f"min({t},{ramp_in:.6f})"
        terms.append(f"-({a}+{ramp_in / 3.141592653589793:.6f}*sin(PI*{a}/{ramp_in:.6f}))/2")
    if ramp_out:
        b = f"max(0,{t}-{span - ramp_out:.6f})"
        terms.append(f"-({b}-{ramp_out / 3.141592653589793:.6f}*sin(PI*{b}/{ramp_out:.6f}))/2")
    total = move.rate * (span - ramp_in / 2 - ramp_out / 2)
    return f"({move.rate:g}*({''.join(terms)}))", total


def _still_filter(
    move: CameraMove, width: int, height: int, frames: int,
    fps: float = 24.0, ease: tuple[bool, bool] = (True, True),
) -> str:
    """Cover-fit a still to the frame and move across it on an eased curve.

    The move is a window over the fitted picture, `1/zoom` of it on each side,
    whose corners `perspective` samples per frame at sub-pixel positions.
    zoompan and crop place the window on whole pixels, which is what makes a
    slow push judder. Measured on 1080×1920 renders, the frame-to-frame motion
    of a push wavered 0.34 px rms with zoompan, 0.14 px with zoompan at 4×
    internal scale and 0.10 px here; of a pan, 0.84, 0.23 and 0.11 px. This
    route also renders no slower than the 4× one.
    """

    fitted = (
        f"scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
        f"crop={width}:{height},setsar=1,{BT709},format=yuv444p"
    )
    if move.kind == CAMERA_HOLD:
        return fitted
    gone, total = _move_progress(move, frames, fps, ease)
    reach = total / 100
    # Share of the move done, 0 to 1.
    eased = f"({gone}/{total:.6f})" if total > 0 else "0"
    zoom = {
        "推近": f"(1+{reach:.6f}*{eased})",
        "拉远": f"(1+{reach:.6f}*(1-{eased}))",
    }.get(move.kind, f"{1 + reach:.6f}")
    across, down = f"(W/{zoom})", f"(H/{zoom})"
    room_x, room_y = f"(W-{across})", f"(H-{down})"
    # A camera move: 左移 slides the window left, so the picture drifts right.
    x = {"左移": f"{room_x}*(1-{eased})", "右移": f"{room_x}*{eased}"}.get(move.kind, f"{room_x}/2")
    y = {"上移": f"{room_y}*(1-{eased})", "下移": f"{room_y}*{eased}"}.get(move.kind, f"{room_y}/2")
    corners = ((x, y), (f"{x}+{across}", y), (x, f"{y}+{down}"), (f"{x}+{across}", f"{y}+{down}"))
    points = ":".join(f"x{i}='{cx}':y{i}='{cy}'" for i, (cx, cy) in enumerate(corners))
    return f"{fitted},perspective={points}:interpolation=cubic:eval=frame"


def _still_command(
    ffmpeg: str,
    image: Path,
    cut: Cut,
    delivery: Delivery,
    silence: tuple[int, str],
    match: str,
    seconds: float,
    ease: tuple[bool, bool] = (True, True),
) -> list[str]:
    """The input half of a still segment's command: picture, move, correction and silence.

    `seconds` is the cut's span from `_film_spans`, a whole number of frames.
    """

    assert delivery.frame_size is not None and delivery.fps is not None
    width, height = delivery.frame_size
    frames = max(1, round(seconds * delivery.fps))
    chain = _still_filter(cut.move or CameraMove(), width, height, frames, delivery.fps, ease)
    rate, layout = silence
    return [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-loop", "1", "-framerate", f"{delivery.fps:g}", *_literal_input(image),
        "-f", "lavfi", "-t", f"{seconds:.3f}", "-i", f"anullsrc=r={rate}:cl={layout}",
        "-vf", ",".join(filter(None, [chain, match, BT709, "format=yuv420p"])),
        "-map", "0:v", "-map", "1:a", "-frames:v", str(frames), "-t", f"{seconds:.3f}",
    ]


def _placed_voices(
    cuts: Sequence[Cut], sounds: dict[str, Audible], spans: Sequence[float]
) -> list[Placed]:
    """Each voice line in the form `_placed_sound_effects` gives, for the same mix.

    Its start follows the rendered cut positions, like an effect's. Its length
    does not: an effect's window is a stretch of its cut and scales with the
    frame rounding, but a voice plays its file from 起点 to the end, and
    scaling that would clip the line. It is laid at its cut's start plus 起
    however far past the cut it runs, which is what makes an L-cut.
    """

    return [
        Placed(max(0.0, _at(cut, cursor, length, voice.start)), sounds[voice.path].duration - voice.offset,
               voice.path, voice.gain_db, voice.offset)
        for cut, cursor, length in _timeline(cuts, spans)
        for voice in cut.voices
    ]


def _clip_sound_findings(
    cuts: Sequence[Cut], spans: Sequence[float], fps: Optional[float]
) -> list[str]:
    """A sound that leads or trails its picture needs clip before 入点 and film to land on."""

    findings: list[str] = []
    total = sum(spans)
    for cut, cursor, length in _timeline(cuts, spans):
        where = f"{CUT_LIST_NAME}:{cut.line_number}: {cut.cut_id} 的原声"
        if cut.sound.lead > cut.start + TOLERANCE:
            findings.append(
                f"{where}提前 {cut.sound.lead:g} 秒超过素材：入点之前只有 {cut.start:.2f} 秒"
            )
        if cut.sound.lead > cursor + (1.0 / fps if fps else TOLERANCE):
            findings.append(f"{where}提前 {cut.sound.lead:g} 秒会早于成片开头")
        if cursor + length + cut.sound.tail > total + VOICE_OVERRUN:
            findings.append(
                f"{where}延后 {cut.sound.tail:g} 秒会超出成片结尾 {total:.2f}；后面补画面或缩短延后"
            )
    return findings


def _sound_from(seconds: float) -> list[str]:
    """Filters that start a sound `seconds` in, keeping any silence it opens with."""

    return [SOUND_FROM_ZERO, f"atrim=start={seconds:.6f}", "asetpts=PTS-STARTPTS"]


def _on_source_frames(
    cuts: Sequence[Cut], spans: Sequence[float], streams: Sequence[Optional[dict[str, Any]]]
) -> list[Cut]:
    """Move each 入点 onto the frame of its clip that the written seconds name.

    2 or 3 decimals rarely land on a frame time, and a seek even 0.1 ms past
    one skips that frame: the segment then opens a frame late and the shot
    before it hangs on screen over the cut. A cut written to run straight on
    from the one before starts exactly where that one really ended, so its
    sound continues without a missing or repeated stretch.
    """

    framed: list[Cut] = []
    for index, (cut, stream) in enumerate(zip(cuts, streams)):
        rate = float((stream or {}).get("fps") or 0.0)
        if cut.still or rate <= 0:
            framed.append(cut)
            continue
        before = cuts[index - 1] if index else None
        if before is not None and before.media == cut.media and abs(before.end - cut.start) <= TOLERANCE:
            start = framed[index - 1].start + spans[index - 1]
        else:
            first = float((stream or {}).get("start") or 0.0)
            start = first + round((cut.start - first) * rate) / rate
        framed.append(cut._replace(start=max(0.0, start)))
    return framed


def _placed_clip_sounds(cuts: Sequence[Cut], spans: Sequence[float]) -> list[Placed]:
    """The parts of each clip's own sound that lie outside its picture.

    They meet the part inside the picture at the cut, sample against sample in
    one recording, so that end takes no fade.
    """

    placed: list[Placed] = []
    for cut, cursor, length in _timeline(cuts, spans):
        sound = cut.sound
        # Moving 入点 and 时长 onto whole frames can leave a hair less clip or
        # film before the cut than the list asks for: shorten the early end.
        lead = min(sound.lead, cut.start, cursor)
        if lead > 0:
            placed.append(Placed(cursor - lead, lead, cut.media, sound.gain_db, cut.start - lead,
                                 fade_in=CLIP_LEAD_FADE, fade_out=0.0))
        if sound.tail:
            placed.append(Placed(cursor + length, sound.tail, cut.media, sound.gain_db,
                                 cut.start + length))
    return placed


def _seam_filters(cuts: Sequence[Cut], spans: Sequence[float]) -> list[str]:
    """Each cut's edge fades. An edge that its own clip carries on past takes none.

    When the clip carries on at another 增益, the later cut opens at the earlier
    one's level and moves to its own over GAIN_RAMP.
    """

    def runs_on(before: Cut, after: Cut, length: float) -> bool:
        return (
            before.media == after.media
            and before.sound.muted == after.sound.muted
            and not (before.sound.tail or after.sound.lead)
            and abs(before.start + length - after.start) <= SAMPLE_GAP
        )

    filters: list[str] = []
    for index, (cut, length) in enumerate(zip(cuts, spans)):
        continues = index > 0 and runs_on(cuts[index - 1], cut, spans[index - 1])
        opens = not cut.sound.lead and not continues
        closes = not cut.sound.tail and not (
            index + 1 < len(cuts) and runs_on(cut, cuts[index + 1], length)
        )
        fade = min(SEAM_FADE, length / 4)
        stages = [f"afade=t=in:st=0:d={fade:.4f}"] if opens else []
        step = cuts[index - 1].sound.gain_db - cut.sound.gain_db if continues else 0.0
        if step and not cut.sound.muted:
            ramp = min(GAIN_RAMP, length)
            stages.append(f"aeval='val(ch)*(1+{10 ** (step / 20) - 1:.6f}*max(0,1-t/{ramp:.4f}))':c=same")
        stages.append("apad")
        if closes:
            stages.append(f"afade=t=out:st={length - fade:.6f}:d={fade:.4f}")
        filters.append(",".join(stages))
    return filters


def _shot_match_filter(cut: Cut) -> str:
    """The correction a cut states in 「画面：」. It replaces the automatic match."""

    stages: list[str] = []
    eq = [
        f"{name}={cut.picture[key]}"
        for key, name in (("brightness", "brightness"), ("saturation", "saturation"))
        if key in cut.picture
    ]
    if eq:
        stages.append("eq=" + ":".join(eq))
    warmth = cut.picture.get("warmth")
    if warmth:
        # Positive is warmer: lift red, drop blue, by the same small amount.
        amount = warmth / 100.0
        stages.append(f"colorbalance=rm={amount:.4f}:bm={-amount:.4f}")
    return ",".join(stages)


def _heading_fields(path: Path, heading: re.Pattern[str], field: str) -> dict[str, str]:
    """`{ID: value}` for one `- <field>：` line under each matching `##` heading."""

    if not path.is_file():
        return {}
    found: dict[str, str] = {}
    current: Optional[str] = None
    for raw in _read_markdown(path, preserve_copyable=True).splitlines():
        match = heading.match(raw)
        if match:
            current = match.group(1)
            continue
        if raw.startswith("## "):
            current = None
            continue
        line = _match_field(raw)
        if current and line is not None and line[0] == field:
            found.setdefault(current, line[1])
    return found


# BEGIN SHARED: scene_source
# A `来源` field opens with the scene id this shot carries, or several joined by
# 、/，; a quote or note after them is prose about the shot. Only that opening
# list names sources, so 「紧接 EP001-SC001 的争吵」 does not add a scene. The
# checker, the dashboard and the edit tool read it this way.
SOURCE_SCENE_ID_PATTERN = r"(?:[A-Za-z0-9]+-)+SC[0-9]+"
LEADING_SOURCE_SCENES_RE = re.compile(
    rf"{SOURCE_SCENE_ID_PATTERN}(?:[ \t　]*[、,，][ \t　]*{SOURCE_SCENE_ID_PATTERN})*"
    r"(?![A-Za-z0-9-])"
)


def leading_source_scenes(value: str) -> tuple[str, ...]:
    """The scene ids a `来源` value opens with, in order; () if it opens with none."""
    leading = LEADING_SOURCE_SCENES_RE.match(value.strip())
    if leading is None:
        return ()
    return tuple(dict.fromkeys(re.findall(SOURCE_SCENE_ID_PATTERN, leading.group(0))))
# END SHARED: scene_source


def _shot_scenes(shot: Optional[str], sources: dict[str, str]) -> tuple[str, ...]:
    """The scene ids the shot's `来源` opens with; a note naming another scene is prose."""
    if not shot:
        return ()
    return leading_source_scenes(sources.get(shot, ""))


def _scene_keys(episode: Path, cuts: Sequence[Cut]) -> list[Optional[tuple[str, ...]]]:
    """Each cut's scene: MOTION → its 分镜 SHOT → the scene IDs that SHOT's 来源 names.

    A GROUP- video cut resolves to the shared scene key when all its member
    MOTION entries resolve to the same single scene (None if multi-scene or
    unresolved). A SHOT- still starts at the SHOT. A shot drawing on two scenes
    keys on both, so it matches neither neighbour. None where the chain breaks.
    """

    shots = _motion_shots(episode)
    groups = _group_members(episode)
    sources = _heading_fields(episode / STORYBOARD_DOCUMENT, SHOT_HEADING, "来源")
    keys: list[Optional[tuple[str, ...]]] = []
    for cut in cuts:
        if cut.motion.startswith("GROUP-"):
            members = groups.get(cut.motion, ())
            if not members:
                keys.append(None)
                continue
            member_scenes = [_shot_scenes(shots.get(member), sources) for member in members]
            first = member_scenes[0]
            if len(first) == 1 and all(scene == first for scene in member_scenes):
                keys.append(first)
            else:
                keys.append(None)
            continue
        shot = cut.motion if cut.motion.startswith("SHOT-") else shots.get(cut.motion)
        scenes = _shot_scenes(shot, sources)
        keys.append(scenes or None)
    return keys


def move_notices(
    cuts: Sequence[Cut], scenes: Sequence[Optional[tuple[str, ...]]], lengths: Sequence[float]
) -> list[str]:
    """Joins inside one scene that will read as a jolt: a speed jump or a reversed move.

    Not errors: a deliberate change of pace is the creator's to make.
    """

    def speed(cut: Cut, length: float) -> Optional[float]:
        move = cut.move
        if move is None or move.kind == CAMERA_HOLD:
            return None
        return move.rate if move.rate is not None else move.amount / length if length else None

    notices: list[str] = []
    for index in range(1, len(cuts)):
        before, after = cuts[index - 1], cuts[index]
        if scenes[index - 1] is None or scenes[index - 1] != scenes[index]:
            continue
        first, second = speed(before, lengths[index - 1]), speed(after, lengths[index])
        if first is None or second is None or before.move is None or after.move is None:
            continue
        pair = f"{before.cut_id}（{before.move.kind} 约 {first:.1f}%/秒）→ {after.cut_id}（{after.move.kind} 约 {second:.1f}%/秒）"
        if CAMERA_OPPOSITES[before.move.kind] == after.move.kind:
            notices.append(
                f"{pair}：同一场相邻镜头运镜方向相反，请复核切点是否出现顿挫，按需评估是否改为同向或固定"
            )
        elif max(first, second) > (1 + CAMERA_SPEED_NOTICE) * min(first, second):
            notices.append(
                f"{pair}：同一场相邻运镜速度相差 {max(first, second) / min(first, second) - 1:.0%}，"
                "请复核切点速度衔接，需要连贯推进时可考虑统一「%/秒」速度"
            )
    return notices


def _scene_runs(scenes: Sequence[Optional[tuple[str, ...]]]) -> list[list[int]]:
    """Indexes of consecutive cuts from one scene. Intercut scenes form separate runs."""

    runs: list[list[int]] = []
    for index, scene in enumerate(scenes):
        if scene is None:
            continue
        if runs and scenes[index - 1] == scene:
            runs[-1].append(index)
        else:
            runs.append([index])
    return runs


def _median(values: Sequence[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


def _match_toward(
    stats: ChannelStats, reference: ChannelStats, strength: float = SHOT_MATCH_STRENGTH
) -> ShotMatch:
    """Gain and offset per channel moving mean and spread `strength` of the way to `reference`."""

    low, high = SHOT_MATCH_GAIN_LIMITS
    gains: list[float] = []
    offsets: list[float] = []
    for mean, spread, target_mean, target_spread in zip(
        stats.mean, stats.spread, reference.mean, reference.spread
    ):
        mean_to = mean + strength * (target_mean - mean)
        spread_to = spread + strength * (target_spread - spread)
        gain = min(high, max(low, spread_to / spread)) if spread > 1e-6 else 1.0
        gains.append(gain)
        offsets.append(mean_to - gain * mean)
    return ShotMatch(tuple(gains), tuple(offsets))


def _continues(before: Cut, after: Cut) -> bool:
    """True when `after` picks its clip up where `before` left it: one take, cut in the list only."""

    return (
        not after.still and before.media == after.media
        and abs(before.end - after.start) <= TOLERANCE
    )


def _match_units(cuts: Sequence[Cut], run: Sequence[int]) -> list[list[Cut]]:
    """The cuts of one scene run the automatic match applies to, unbroken takes kept together."""

    units: list[list[Cut]] = []
    last: Optional[int] = None
    for index in run:
        cut = cuts[index]
        if cut.picture or cut.untouched:
            continue
        if last is not None and last == index - 1 and _continues(cuts[last], cut):
            units[-1].append(cut)
        else:
            units.append([cut])
        last = index
    return units


def _whole_take(unit: Sequence[Cut]) -> Cut:
    return unit[0]._replace(end=unit[-1].end)


def _plan_shot_match(
    cuts: Sequence[Cut],
    scenes: Sequence[Optional[tuple[str, ...]]],
    measure: Callable[[Cut], Optional[ChannelStats]],
    strength: float = SHOT_MATCH_STRENGTH,
) -> dict[str, ShotMatch]:
    """The automatic match for every cut it applies to, by CUT ID.

    Within each run of one scene, the cuts that state no correction are pulled
    toward the median of those same cuts. A cut with 「画面：<校正>」 or
    「画面：不校」 is neither corrected nor counted in the median. Cuts that run
    straight on in one clip are measured as one and share one correction, or a
    face would change colour mid-shot. `measure(cut)` returns ChannelStats, or
    None when the clip cannot be read.
    """

    plan: dict[str, ShotMatch] = {}
    for run in _scene_runs(scenes):
        units = _match_units(cuts, run)
        measured = [(unit, measure(_whole_take(unit))) for unit in units] if len(units) > 1 else []
        known = [(unit, stats) for unit, stats in measured if stats is not None]
        if len(known) < 2:
            continue
        reference = ChannelStats(
            tuple(_median([stats.mean[c] for _, stats in known]) for c in range(3)),
            tuple(_median([stats.spread[c] for _, stats in known]) for c in range(3)),
        )
        for unit, stats in known:
            match = _match_toward(stats, reference, strength)
            plan.update((cut.cut_id, match) for cut in unit)
    return plan


def _multi_shot_cuts(
    ffmpeg: str,
    episode: Path,
    project_root: Path,
    cuts: Sequence[Cut],
    scenes: Sequence[Optional[tuple[str, ...]]],
    auto: dict[str, ShotMatch],
) -> set[str]:
    """Matched cuts whose stretch of clip holds several shots, so its mean says framing, not colour."""

    several: set[str] = set()
    for run in _scene_runs(scenes):
        for unit in _match_units(cuts, run):
            take = _whole_take(unit)
            media = None if take.still else _resolve_media(episode, project_root, take.media)
            if media is None or take.cut_id not in auto:
                continue
            length = take.end - take.start
            try:
                changes = _shot_changes(ffmpeg, media, (take.start, length))
            except EditError:
                continue
            # A leftover frame or two at either end does not move the mean.
            if any(0.1 < at < length - 0.1 for at in changes):
                several.update(cut.cut_id for cut in unit)
    return several


def _auto_match_filter(match: ShotMatch) -> str:
    """One `lutrgb` stage on 8-bit RGB; the lookup clips to 0-255 itself.

    The numbers were measured on a 0-255 scale. Left to negotiate, a 10-bit
    source runs the lookup at 16 bits a channel and the offsets barely move it.
    """

    return "format=rgb24,lutrgb=" + ":".join(
        f"{channel}='val*{gain:.4f}{offset:+.3f}'"
        for channel, gain, offset in zip("rgb", match.gains, match.offsets)
    )


def _picture_plan(
    cuts: Sequence[Cut],
    scenes: Sequence[Optional[tuple[str, ...]]],
    measure: Callable[[Cut], Optional[ChannelStats]],
    *,
    enabled: bool,
) -> tuple[list[str], dict[str, ShotMatch]]:
    """Each cut's picture filter: its stated correction, else the automatic match, else none."""

    auto = _plan_shot_match(cuts, scenes, measure) if enabled else {}
    filters = [
        _shot_match_filter(cut) if cut.picture
        else _auto_match_filter(auto[cut.cut_id]) if cut.cut_id in auto
        else ""
        for cut in cuts
    ]
    return filters, auto


def _shot_match_report(
    auto: dict[str, ShotMatch], scenes: Sequence[Optional[tuple[str, ...]]], *, enabled: bool,
    several: Iterable[str] = (),
) -> Any:
    """What the automatic match did, so the correction is on the record."""

    if not enabled:
        return "关（剪辑单写了「接镜匹配：无」）"
    if not any(scenes):
        return f"未执行（按《{MOTION_DOCUMENT}》与《{STORYBOARD_DOCUMENT}》找不到各段所属场景）"
    return {
        cut_id: {
            "增益": [round(gain, 3) for gain in match.gains],
            "偏移": [round(offset, 1) for offset in match.offsets],
            **({"注意": "测量范围含多镜（首尾相接的几段合起来量），均值受景别影响，请看肤色"} if cut_id in several else {}),
        }
        for cut_id, match in auto.items()
    }


def _channel_stats(
    ffmpeg: str, media: Path, start: float, duration: float
) -> Optional[ChannelStats]:
    """Per-channel mean and spread of one cut's source range, sampled small."""

    return _sampled_stats([
        ffmpeg, "-v", "error", "-ss", f"{start:.3f}", "-t", f"{duration:.3f}",
        "-i", str(media), "-vf", SHOT_MATCH_SAMPLE,
    ])


def _still_stats(ffmpeg: str, image: Path, frame_size: tuple[int, int]) -> Optional[ChannelStats]:
    """Per-channel mean and spread of a still as the frame shows it, cover-fitted.

    An image has no timeline: `fps` drops its only frame, and a seek on a JPEG
    returns none, so it is read once, whole.
    """

    width, height = frame_size
    return _sampled_stats([
        ffmpeg, "-v", "error", *_literal_input(image), "-vf",
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height},scale=64:-2",
    ])


def _sampled_stats(command: list[str]) -> Optional[ChannelStats]:
    result = subprocess.run(
        command + ["-pix_fmt", "rgb24", "-f", "rawvideo", "-"], capture_output=True, check=False
    )
    if result.returncode != 0 or len(result.stdout) < 3:
        return None
    return _rgb_stats(result.stdout)


def _rgb_stats(raw: bytes) -> ChannelStats:
    means: list[float] = []
    spreads: list[float] = []
    for channel in range(3):
        values = raw[channel::3]
        count = len(values)
        mean = sum(values) / count
        square = sum(map(operator.mul, values, values)) / count
        means.append(mean)
        spreads.append(max(0.0, square - mean * mean) ** 0.5)
    return ChannelStats(tuple(means), tuple(spreads))


def _measure_loudness(
    ffmpeg: str, source: Sequence[str], stages: Sequence[str] = ()
) -> tuple[Optional[tuple[float, float]], str]:
    """(LUFS, dBTP) of a sound after `stages`, None when silent, and what the filters printed."""

    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-nostats", *source, "-vn",
         "-af", ",".join([*stages, "loudnorm=print_format=json"]), "-f", "null", "-"],
        capture_output=True, text=True, check=False,
    )
    measured = _last_json_object(result.stderr)
    try:
        if result.returncode != 0 or measured is None:
            raise ValueError
        level, peak = float(measured["input_i"]), float(measured["input_tp"])
    except (KeyError, TypeError, ValueError) as error:
        raise EditError("量不出响度：loudnorm 没有返回可用的测量结果；检查音轨是否为空或损坏") from error
    return ((level, peak) if math.isfinite(level) and math.isfinite(peak) else None), result.stdout


def _loudness_filter(
    ffmpeg: str, media: Path, target: float, true_peak: float = DEFAULT_TRUE_PEAK_DBTP
) -> Optional[tuple[str, Optional[str]]]:
    """One constant gain that brings the film to `target`, and what to tell the creator.

    The gain never follows the sound, so a silence stays as far under the lines
    as it was mixed. `loudnorm` cannot promise that: once the gain would lift a
    peak over the ceiling it rides the level instead. Here only those peaks are
    held down, by a limiter. Limiting costs a little loudness, made up once.
    None when the film is silent.
    """

    measured, windows = _measure_loudness(ffmpeg, ["-i", str(media)], [
        f"aresample={PEAK_RATE}", f"asetnsamples=n={round(PEAK_RATE * PEAK_WINDOW)}:p=0",
        "astats=metadata=1:reset=1:measure_perchannel=none:measure_overall=Peak_level",
        "ametadata=mode=print:key=lavfi.astats.Overall.Peak_level:file=-",
    ])
    if measured is None:
        return None
    level, peak = measured
    ceiling = true_peak - PEAK_RESERVE_DB
    gain = target - level
    if peak + gain <= ceiling:
        return f"volume={gain:.2f}dB:precision=float", None

    def limited(gain: float) -> str:
        return (
            f"volume={gain:.2f}dB:precision=float,aresample={PEAK_RATE},"
            f"alimiter=limit={10 ** (ceiling / 20):.4f}:attack=1:release=80:level=false,aresample=48000"
        )

    after, _ = _measure_loudness(ffmpeg, ["-i", str(media)], [limited(gain)])
    if after is not None and target - after[0] > LOUDNESS_SHORTFALL:
        gain += target - after[0]
    peaks = [(float(at), float(top)) for at, top in PEAK_LEVEL.findall(windows)]
    return limited(gain), _limiting_notice(peaks, gain, ceiling, target)


def _limiting_notice(
    peaks: Sequence[tuple[float, float]], gain: float, ceiling: float, target: float
) -> Optional[str]:
    """Where the limiter bites: `peaks` are (seconds, dBFS) before the gain.

    Peaks close together are one entry, named by its loudest moment, or by its
    span once it runs on long enough that one moment would hide the rest.
    """

    # (loudest at, dB over, from, to)
    blows: list[tuple[float, float, float, float]] = []
    last = -math.inf
    for at, top in peaks:
        over = top + gain - ceiling
        if over < PEAK_LIMITED_NOTICE:
            continue
        if at - last > PEAK_JOIN_GAP:
            blows.append((at, over, at, at))
        else:
            loudest_at, most, begins, _ = blows[-1]
            blows[-1] = (at, over, begins, at) if over > most else (loudest_at, most, begins, at)
        last = at
    if not blows:
        return None
    listed = sorted(sorted(blows, key=lambda blow: -blow[1])[:PEAKS_LISTED])
    where = "、".join(
        f"{at:.1f}" if ends - begins <= 2 * PEAK_JOIN_GAP else f"{begins:.1f}–{ends:.1f}"
        for at, _, begins, ends in listed
    )
    count = f"等 {len(blows)} 处" if len(blows) > len(listed) else ""
    moved = f"提了 {gain:.1f} dB" if gain >= 0 else f"降了 {-gain:.1f} dB"
    return (
        f"为达到 {target:g} LUFS 全片{moved}，{where} 秒{count}尖峰被限幅，"
        f"最多压掉 {max(over for _, over, _, _ in blows):.1f} dB："
        "回听这些重击有没有变软；变软就把交付响度调低 1–2 LU"
    )


def _validate_remotion_workspace(
    workspace: Path, *, project_root: Optional[Path] = None
) -> Path:
    lexical = Path(os.path.abspath(workspace.expanduser()))
    darwin_root_links = (
        {Path("/var"), Path("/tmp"), Path("/etc")}  # noqa: S108  # macOS system root symlinks
        if sys.platform == "darwin"
        else set()
    )
    current = Path(lexical.anchor)
    for part in lexical.parts[1:]:
        current = current / part
        if current in darwin_root_links:
            continue
        if current.is_symlink():
            raise EditError(f"Remotion 工作区路径不能包含符号链接: {current}")
    resolved = lexical.resolve()
    source_resolved = REMOTION_SOURCE.resolve()
    if (
        resolved == source_resolved
        or source_resolved in resolved.parents
        or resolved in source_resolved.parents
    ):
        raise EditError(f"Remotion 工作区不能位于技能源码目录或其父目录内: {workspace}")
    if project_root is not None:
        proj_resolved = project_root.expanduser().resolve()
        if (
            resolved == proj_resolved
            or proj_resolved in resolved.parents
            or resolved in proj_resolved.parents
        ):
            raise EditError(f"Remotion 工作区必须在项目目录之外: {workspace}")
    if resolved.exists():
        if not resolved.is_dir():
            raise EditError(f"Remotion 工作区不是目录: {workspace}")
        nm_root = (resolved / "node_modules").resolve() if (resolved / "node_modules").exists() else None
        if (resolved / "node_modules").is_symlink():
            raise EditError(f"Remotion 工作区不能包含符号链接: {resolved / 'node_modules'}")
        for walk_root, dirnames, filenames in os.walk(resolved, followlinks=False):
            parent = Path(walk_root)
            in_node_modules = (
                nm_root is not None
                and (parent == nm_root or nm_root in parent.parents)
            )
            for entry_name in (*dirnames, *filenames):
                candidate = parent / entry_name
                if not candidate.is_symlink():
                    continue
                if not in_node_modules:
                    raise EditError(f"Remotion 工作区不能包含符号链接: {candidate}")
                assert nm_root is not None
                target_resolved = candidate.resolve()
                if target_resolved != nm_root and nm_root not in target_resolved.parents:
                    raise EditError(f"Remotion 工作区内的符号链接越出 node_modules: {candidate}")
    return resolved


def _sync_remotion_workspace(
    workspace: Path, *, project_root: Optional[Path] = None
) -> Path:
    """Copy the shipped composition into a runnable workspace outside the project.

    Editing the composition means editing the skill's own source; the workspace
    is a build directory that is rewritten on every run, so a change here can
    never be quietly lost, and `node_modules` never lands inside the repository.
    """

    workspace = _validate_remotion_workspace(workspace, project_root=project_root)
    for name in REMOTION_SOURCE_FILES:
        source = REMOTION_SOURCE / name
        if not source.is_file():
            raise EditError(f"技能里缺少 Remotion 源文件: {name}")
        destination = workspace / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.is_symlink():
            raise EditError(f"Remotion 工作区不能包含符号链接: {destination}")
        shutil.copyfile(source, destination)
    return workspace


def _overlay_props(
    cues: Sequence[DisplayCue],
    layers: Sequence[dict[str, Any]],
    canvas: dict[str, Any],
    duration: float,
) -> dict[str, Any]:
    """The whole contract with the composition, in output seconds.

    Typography -- faces, sizes, colours -- is the composition's own; only what
    to draw and when crosses this boundary.
    """

    return {
        "cues": [
            {"start": round(cue.start, 3), "end": round(cue.end, 3), "text": cue.text,
             "kind": cue.kind, "keys": list(cue.keys)}
            for cue in cues
        ],
        "screenTexts": [
            {
                **layer,
                "start": round(layer["start"], 3),
                "end": round(layer["end"], 3),
                "countdown": (
                    None if layer["countdown"] is None else round(layer["countdown"], 3)
                ),
            }
            for layer in layers
        ],
        "width": canvas.get("width") or 1080,
        "height": canvas.get("height") or 1920,
        "fps": canvas.get("fps") or 24,
        "durationInSeconds": round(duration, 3),
    }


def _missing_remotion_packages(workspace: Path) -> list[str]:
    """Dependencies the synced package.json names that the workspace has not installed.

    The fonts are packages too: a workspace installed before they were added
    has `node_modules` but no faces, and the bundle would fail halfway in.
    """

    manifest = json.loads((workspace / "package.json").read_text(encoding="utf-8"))
    return sorted(
        name for name in manifest.get("dependencies", {})
        if not (workspace / "node_modules" / name / "package.json").is_file()
    )


def _remotion_available(workspace: Path) -> bool:
    """True when `npx` is on PATH and every shipped Remotion dependency is installed."""

    if _which("npx") is None:
        return False
    source_manifest = REMOTION_SOURCE / "package.json"
    if not source_manifest.is_file():
        return False
    try:
        manifest = json.loads(source_manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    dependencies = manifest.get("dependencies", {})
    if not isinstance(dependencies, dict):
        return False
    resolved = workspace.expanduser()
    return all(
        (resolved / "node_modules" / name / "package.json").is_file()
        for name in dependencies
    )


def _resolve_screen_text_route(
    cuts: Sequence[Cut],
    *,
    screen_text_mode: str,
    renderer: str,
    remotion_workspace: Path,
    overlay_renderer: Optional[str] = None,
) -> tuple[Optional[str], bool]:
    """Choose how screen text is rendered: (route, fell_back_from_auto).

    Plain ``字卡`` can fall back to ffmpeg ASS when Remotion/Node is absent or
    when ``--screen-text-mode ffmpeg`` is passed. Complex styles (``卡片``,
    ``系统面板``, ``任务面板``, ``角标``) still require Remotion (or an explicit
    ``--overlay-renderer``) unless skipped via ``--screen-text-mode off``.
    """

    if screen_text_mode not in SCREEN_TEXT_MODES:
        raise EditError(
            f"不支持的画面文字渲染模式: {screen_text_mode!r}；"
            f"可选值：{' / '.join(SCREEN_TEXT_MODES)}"
        )
    styles = {
        SCREEN_TEXT_STYLES[text.style]
        for cut in cuts
        for text in cut.screen_texts
    }
    if not styles:
        return None, False
    if screen_text_mode == "off":
        return "off", False
    if screen_text_mode == "ffmpeg":
        unsupported = sorted(
            label
            for label, key in SCREEN_TEXT_STYLES.items()
            if key in styles - FFMPEG_SCREEN_TEXT_STYLES
        )
        if unsupported:
            raise EditError(
                "--screen-text-mode ffmpeg 仅支持无框「字卡」；"
                f"当前剪辑单包含 {'、'.join(unsupported)}，"
                "需改用 Remotion（--screen-text-mode remotion / auto）"
                "或传 --screen-text-mode off 跳过画面文字叠层。"
            )
        return "ffmpeg", False
    if overlay_renderer:
        return "external", False
    if screen_text_mode == "remotion":
        return "remotion", False
    unsupported = sorted(
        label
        for label, key in SCREEN_TEXT_STYLES.items()
        if key in styles - FFMPEG_SCREEN_TEXT_STYLES
    )
    if (
        not unsupported
        and renderer != "remotion"
        and remotion_workspace == DEFAULT_REMOTION_WORKSPACE
        and not _remotion_available(remotion_workspace)
    ):
        return "ffmpeg", True
    return "remotion", False


def _probe_video_codec(media: Path) -> Optional[str]:
    probe = _which("ffprobe")
    if probe is None or not media.is_file():
        return None
    result = subprocess.run(
        [
            probe, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_name", "-of", "default=nw=1:nk=1", str(media),
        ],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        return None
    codec = result.stdout.strip().lower()
    return codec or None


def _overlay_input_args(overlay_path: Path, *, external: bool) -> list[str]:
    """Input arguments for compositing a transparent overlay video with alpha intact."""

    if external:
        codec = _probe_video_codec(overlay_path)
        if codec == "vp8":
            return ["-c:v", "libvpx", "-i", str(overlay_path)]
        if codec == "vp9":
            return ["-c:v", "libvpx-vp9", "-i", str(overlay_path)]
        return ["-i", str(overlay_path)]
    # VP8 carries its alpha as WebM block additions, so the decoder has
    # to be named: the default one drops it and the overlay arrives as
    # an opaque black rectangle.
    return ["-c:v", "libvpx", "-i", str(overlay_path)]


def _render_external_overlay(
    command_template: str,
    output_root: Path,
    cues: Sequence[DisplayCue],
    layers: Sequence[dict[str, Any]],
    canvas: dict[str, Any],
    duration: float,
) -> Path:
    """Write overlay props JSON and invoke an external transparent overlay renderer."""

    try:
        argv = shlex.split(command_template, posix=(os.name != "nt"))
    except ValueError as error:
        raise EditError(f"--overlay-renderer 命令语法无效: {error}") from error
    if not argv:
        raise EditError("--overlay-renderer 不能为空")
    has_props = any("{props}" in token for token in argv)
    has_output = any("{output}" in token for token in argv)
    if has_props != has_output:
        raise EditError("--overlay-renderer 使用占位符时必须同时包含 {props} 和 {output}")
    props = output_root / "叠层.props.json"
    if props.is_symlink():
        raise EditError(f"叠层参数路径不得为符号链接: {props}")
    if props.exists() and not props.is_file():
        raise EditError(f"叠层参数路径不是普通文件: {props}")
    overlay = output_root / "叠层.webm"
    if overlay.is_symlink():
        raise EditError(f"叠层输出路径不得为符号链接: {overlay}")
    if overlay.exists():
        if not overlay.is_file():
            raise EditError(f"叠层输出路径不是普通文件: {overlay}")
        overlay.unlink()
    payload = _overlay_props(cues, layers, canvas, duration)
    payload["layers"] = payload["screenTexts"]
    props.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    if has_props:
        cmd = [
            token.replace("{props}", str(props)).replace("{output}", str(overlay))
            for token in argv
        ]
    else:
        cmd = [*argv, "--props", str(props), "--output", str(overlay)]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError as error:
        raise EditError(f"无法启动外部叠层渲染命令 {cmd[0]!r}: {error}") from error
    if overlay.is_symlink():
        raise EditError(f"外部叠层渲染器不得输出符号链接: {overlay}")
    if result.returncode != 0 or not overlay.is_file() or overlay.stat().st_size == 0:
        detail = (result.stderr or result.stdout or "").strip()[-2000:]
        reason = (
            f"（退出码 {result.returncode}）"
            if result.returncode != 0
            else "（未生成有效叠层文件）"
        )
        raise EditError(f"外部叠层渲染失败{reason}" + (f"：\n{detail}" if detail else ""))
    return overlay


def _render_remotion_overlay(
    output_root: Path,
    cues: Sequence[DisplayCue],
    layers: Sequence[dict[str, Any]],
    canvas: dict[str, Any],
    duration: float,
    workspace_root: Path,
    concurrency: int = DEFAULT_REMOTION_CONCURRENCY,
    needed_for: str = "字幕",
    project_root: Optional[Path] = None,
) -> Path:
    """Render subtitles and screen text as one transparent video with Remotion.

    The picture is never re-drawn by the browser: only the type is, onto an
    empty frame, and ffmpeg composites that over untouched footage. So the
    route costs one overlay pass and buys real typography — weight, rim, safe
    area, wrapping and an entry animation — expressed once in CSS instead of in
    a subtitle format whose own scaling has to be reasoned about.

    Remotion is a separate project with its own licence: free for individuals
    and small companies, paid above that. It is opt-in for exactly that reason,
    and nothing installs it behind the creator's back.
    """

    if isinstance(concurrency, bool) or not isinstance(concurrency, int) or concurrency < 1:
        raise EditError(f"Remotion 并发数必须是正整数，当前是 {concurrency!r}")
    workspace = _sync_remotion_workspace(workspace_root, project_root=project_root)
    alternative = (
        "若仅需无框「字卡」可改用 --screen-text-mode ffmpeg（无需 Node/Remotion），"
        "或传 --screen-text-mode off 跳过画面文字叠层。"
        if needed_for == "画面文字"
        else "或改用默认的 ffmpeg 字幕（去掉 --subtitles remotion）。"
    )
    missing = _missing_remotion_packages(workspace)
    if missing:
        raise EditError(
            f"Remotion 叠层的依赖没装全（缺 {'、'.join(missing)}），{needed_for}需要它们。先运行一次：\n"
            f'  cd "{workspace}"\n'
            "  npm install\n"
            f"{alternative}\n"
            "注意 Remotion 有自己的许可证：个人与小团队免费，超出规模需要商业授权；"
            "本工具不会替你安装它。"
        )
    npx = _which("npx")
    if npx is None:
        raise EditError(
            f"PATH 上没有 npx，无法运行 Remotion 绘制{needed_for}；先装好 Node.js。{alternative}"
        )
    props = output_root / "叠层.props.json"
    props.write_text(
        json.dumps(_overlay_props(cues, layers, canvas, duration), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    overlay = output_root / "叠层.webm"
    result = subprocess.run(
        [npx, "remotion", "render", REMOTION_COMPOSITION, str(overlay),
         f"--props={props}", "--log=error",
         f"--concurrency={max(1, concurrency)}"],
        cwd=str(workspace), capture_output=True, text=True, check=False,
    )
    if result.returncode != 0 or not overlay.is_file():
        raise EditError(
            "Remotion 渲染失败：\n" + (result.stderr or result.stdout or "").strip()[-2000:]
        )
    return overlay


def _subtitle_cues(
    cuts: Sequence[Cut], spans: Sequence[float]
) -> list[tuple[float, float, str, tuple[str, ...]]]:
    """Place each line in film seconds, on the frame-rounded spans the segments are rendered at.

    A segment lands on a frame boundary, so it runs a few milliseconds off the
    length the cut list declares. Accumulating the declared numbers instead
    drifts -- a third of a second by the end of eight cuts here -- and the
    subtitle leaves before the actor stops speaking.
    """

    cues: list[tuple[float, float, str, tuple[str, ...]]] = []
    for cut, cursor, length in _timeline(cuts, spans):
        for window_start, window_end, text, words in cut.subtitles:
            start = 0.0 if window_start is None else window_start
            end = cut.declared if window_end is None else window_end
            cues.append((_at(cut, cursor, length, start), _at(cut, cursor, length, end), text, words))
    return cues


def _film_spans(cuts: Sequence[Cut], fps: Optional[float]) -> list[float]:
    """How long each cut runs in the film: its declared length rounded to whole frames.

    render writes every segment as exactly this many frames, and everything
    that places or checks something on the film -- subtitles, screen text,
    effects, voices, the film's end -- lays the cuts end to end at these spans.
    Nothing re-derives timing from the declared lengths, so no path can drift
    from the picture by the frame rounding. Without a known rate, the declared
    lengths are all there is.
    """

    if not fps:
        return [cut.declared for cut in cuts]
    return [max(1, round(cut.declared * fps)) / fps for cut in cuts]


def _film_fps(
    episode: Path, project_root: Path, cuts: Sequence[Cut], delivery: Optional[Delivery], *, probe: bool
) -> Optional[float]:
    """The film's frame rate: the delivery spec's, else the first video cut's."""

    if delivery is not None and delivery.fps:
        return delivery.fps
    if probe:
        for cut in cuts:
            media = None if cut.still else _resolve_media(episode, project_root, cut.media)
            if media is not None:
                return probe_stream(media)["fps"] or None
    return None


def _timeline(
    cuts: Sequence[Cut], spans: Sequence[float]
) -> list[tuple[Cut, float, float]]:
    """Each cut with its start in the film and its span there."""

    placed: list[tuple[Cut, float, float]] = []
    cursor = 0.0
    for cut, span in zip(cuts, spans):
        placed.append((cut, cursor, span))
        cursor += span
    return placed


def _at(cut: Cut, cursor: float, span: float, seconds: float) -> float:
    """A time written against a cut, in film seconds.

    Inside the cut it keeps its place relative to the cut's rendered length, so
    a window written to end with the cut still does. Before or past the cut --
    a J-cut's start, an L-cut subtitle's end -- it is plain seconds from the
    cut's start, the same clock a voice file plays on.
    """

    if 0 <= seconds <= cut.declared and cut.declared > 0:
        return cursor + seconds * span / cut.declared
    return cursor + seconds


class DisplayCue(NamedTuple):
    """One subtitle as burned: output seconds, display text, speaker kind, highlights."""

    start: float
    end: float
    text: str
    kind: str = "line"
    keys: tuple[str, ...] = ()


def _display_line(text: str) -> str:
    """The burned form of a line: no closing punctuation, pauses as full-width spaces."""

    shown = re.sub(r"\.{3,}", "…", text).strip().rstrip(SUBTITLE_END_MARKS + " 　")
    if not shown.strip("…— 　"):
        return ""  # a silence written as 「……」 has nothing to read
    shown = re.sub(f"[{SUBTITLE_PAUSE_MARKS}]+[ 　]*", "　", shown)
    return re.sub(r"[ 　]{2,}", "　", shown).strip(" 　")


def _visible(text: str) -> int:
    return len(re.sub(r"[ 　]", "", text))


def _ends_sentence(piece: str) -> bool:
    return piece.rstrip(" 　" + SUBTITLE_CLOSERS).endswith(("？", "！", "?", "!"))


def _is_spaced_letter(char: str) -> bool:
    return unicodedata.name(char, "").startswith(_SPACED_SCRIPTS)


def _is_latin_subtitle(text: str) -> bool:
    """True when the line's letters are all from scripts that space their words."""

    letters = [char for char in text if char.isalpha()]
    return bool(letters) and all(_is_spaced_letter(char) for char in letters)


def _split_latin_display(text: str, limit: int, held: set[int]) -> list[str]:
    """Wrap space-delimited Latin/English text on word boundaries without chopping words."""

    stripped = text.strip(" 　")
    if len(stripped) <= limit:
        return [stripped]
    words: list[tuple[int, int]] = []
    for found in re.finditer(r"[^ 　]+", text):
        start, end = found.span()
        if words and any(at in held for at in range(words[-1][1], start + 1)):
            words[-1] = (words[-1][0], end)
        else:
            words.append((start, end))
    # A word (or a kept phrase) longer than the limit cannot fit on any line, so
    # it is cut into limit-sized pieces; no returned line may exceed the limit.
    units: list[tuple[int, int]] = []
    for start, end in words:
        units.extend(
            (at, min(end, at + limit)) for at in range(start, end, max(limit, 1))
        )
    count = len(units)
    if count <= 1:
        return [stripped]

    min_lines = 1
    line_start = units[0][0]
    for index in range(1, count):
        if units[index][1] - line_start > limit:
            min_lines += 1
            line_start = units[index][0]
    target = len(stripped) / min_lines

    inf = (count + 1, float("inf"))
    dp: list[tuple[int, float]] = [inf] * (count + 1)
    nxt: list[int] = [count] * count
    dp[count] = (0, 0.0)
    for i in range(count - 1, -1, -1):
        best_cost = inf
        best_j = i + 1
        for j in range(i + 1, count + 1):
            span_len = units[j - 1][1] - units[i][0]
            if j > i + 1 and span_len > limit:
                break
            rest_lines, rest_bad = dp[j]
            penalty = (span_len - target) ** 2
            if j < count:
                tail = text[units[j - 1][0] : units[j - 1][1]]
                if tail[-1] in "?!":
                    penalty -= 25.0
                elif tail[-1] in ",;:":
                    penalty -= 9.0
            candidate = (rest_lines + 1, rest_bad + penalty)
            if candidate < best_cost:
                best_cost = candidate
                best_j = j
        dp[i] = best_cost
        nxt[i] = best_j

    pieces: list[str] = []
    index = 0
    while index < count:
        stop = nxt[index]
        pieces.append(text[units[index][0] : units[stop - 1][1]].strip(" 　"))
        index = stop
    return pieces


def _split_display(
    text: str, limit: Optional[int] = None, keep: Sequence[str] = ()
) -> list[str]:
    """Break a displayed line into one-line pieces of at most `limit` characters.

    CJK text defaults to 12 visible characters and breaks at pauses (full-width
    spaces and ？！) before falling back to near-equal cuts. Space-delimited
    Latin/English text defaults to 40 characters and wraps strictly on ASCII
    word boundaries so words are never chopped mid-word. No break falls inside
    a word in `keep`.
    """

    held = {
        at
        for word in keep if word
        for found in re.finditer(re.escape(word), text)
        for at in range(found.start() + 1, found.end())
    }
    # 「……」 and 「——」 stay whole, on the line of the words they trail off from;
    # after a pause they open the next sentence instead.
    held.update(
        at for found in re.finditer(r"[…—]+", text)
        for at in range(found.start() + (text[max(found.start() - 1, 0)] in " 　"), found.end())
    )
    if _is_latin_subtitle(text):
        latin_limit = SUBTITLE_MAX_LATIN if limit is None else limit
        return _split_latin_display(text, latin_limit, held)

    cjk_limit = SUBTITLE_MAX_VISIBLE if limit is None else limit
    if _visible(text) <= cjk_limit:
        return [text]
    phrases: list[tuple[int, int]] = []
    ending = f"[？！?!]+[{re.escape(SUBTITLE_CLOSERS)}]*"
    for found in re.finditer(f"[^　？！?!]+(?:{ending})*|(?:{ending})+", text):
        start, end = found.span()
        if phrases and any(at in held for at in range(phrases[-1][1], start + 1)):
            phrases[-1] = (phrases[-1][0], end)
        else:
            phrases.append((start, end))

    def even_parts(start: int, end: int) -> list[tuple[int, int]]:
        count = _visible(text[start:end])
        if count <= cjk_limit:
            return [(start, end)]
        free = [at for at in range(start + 1, end) if at not in held]
        first: Optional[list[tuple[int, int]]] = None
        for parts in range(-(-count // cjk_limit), count + 1):
            size = -(-count // parts)
            cuts = [start]
            for index in range(1, parts):
                ideal = start + index * size
                later = [at for at in free if at > cuts[-1]]
                if not later:
                    break
                cuts.append(min(later, key=lambda at: (abs(at - ideal), at)))
            spans = list(zip(cuts, cuts[1:] + [end]))
            if all(_visible(text[a:b]) <= cjk_limit for a, b in spans):
                return spans
            first = first or spans
        return first or [(start, end)]

    spans_flat = [span for phrase in phrases for span in even_parts(*phrase)]
    packed: list[tuple[int, int]] = []
    for index, (start, end) in enumerate(spans_flat):
        # Joining by slicing the line keeps whatever stood between the pieces.
        # A clause that goes on past this piece (「林晚秋　你怕是…」) is not glued
        # onto the sentence before it. A piece that is itself a whole sentence
        # is, and so is anything after a cry too short to be read on its own.
        opens_clause = bool(
            packed
            and index + 1 < len(spans_flat)
            and _ends_sentence(text[packed[-1][0]:packed[-1][1]])
            and not _ends_sentence(text[start:end])
            and len(re.sub(r"[\W_]", "", text[packed[-1][0]:packed[-1][1]])) > SUBTITLE_SHORT_CRY
        )
        if packed and _visible(text[packed[-1][0]:end]) <= cjk_limit and not opens_clause:
            packed[-1] = (packed[-1][0], end)
        else:
            packed.append((start, end))
    return [text[start:end].strip(" 　") for start, end in packed]


def _subtitle_limit(width: int, height: int) -> int:
    return SUBTITLE_MAX_VISIBLE_LANDSCAPE if width > height else SUBTITLE_MAX_VISIBLE


def _split_for_frame(line: str, cjk_limit: Optional[int], keep: Sequence[str]) -> list[str]:
    """The cues a displayed line is burned as; the frame's limit counts CJK characters only."""

    return _split_display(line, None if _is_latin_subtitle(line) else cjk_limit, keep)


def _breaks_inside_phrase(text: str, pieces: Sequence[str]) -> bool:
    """Whether `_split_display` broke `text` where the line itself has no pause."""

    if _is_latin_subtitle(text):
        return False  # wrapped between words
    at = 0
    for piece in pieces[:-1]:
        at = text.index(piece, at) + len(piece)
        if text[at] not in " 　" and piece.rstrip(SUBTITLE_CLOSERS)[-1:] not in SUBTITLE_KEPT_END_MARKS:
            return True
    return False


def _is_system_speaker(speaker: str) -> bool:
    return _SYSTEM_SPEAKER.search(speaker.strip()) is not None


def _screenplay_text(episode: Path) -> str:
    path = episode / SCREENPLAY_DOCUMENT
    return _read_markdown(path) if path.is_file() else ""


def _line_kind(text: str, screenplay: str) -> str:
    """`system`, `vo` or `line`, from the 剧本.md line or paragraph the subtitle quotes."""

    needle = _normalize(text)
    if not needle:
        return "line"
    cleaned = _strip_html_comments(_normalize_markdown_text(screenplay))
    blocks: list[tuple[Optional[str], str, list[str]]] = []
    current: Optional[tuple[Optional[str], str, list[str]]] = None
    for raw in cleaned.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith(("#", "△")) or NON_SPOKEN_TAG_LINE.match(raw):
            if current is not None:
                blocks.append(current)
                current = None
            continue
        head = SPOKEN_BLOCK_HEAD.match(stripped)
        if head:
            if current is not None:
                blocks.append(current)
            current = (head.group(1), head.group(2), [head.group(3)])
            continue
        if current is not None:
            current[2].append(stripped)
    if current is not None:
        blocks.append(current)

    for tag, speaker, parts in blocks:
        if needle not in _normalize("\n".join(parts)):
            continue
        if tag == "VO":
            return "system" if _is_system_speaker(speaker) else "vo"
        return "line"
    return "line"


def _display_cues(
    cues: Sequence[tuple[float, float, str, tuple[str, ...]]],
    screenplay: str = "",
    *,
    cjk_limit: Optional[int] = None,
) -> list[DisplayCue]:
    """Turn placed lines into what is burned: display text, split, coloured by speaker.

    A split line shares its window by character count, so each piece stays up
    about as long as it takes to read.
    """

    shown: list[DisplayCue] = []
    for start, end, text, words in cues:
        kind = _line_kind(text, screenplay)
        # Highlights are matched in their burned form: 「十万，现金」 shows as 「十万　现金」.
        burned = tuple(_display_line(word) for word in words)
        pieces = _split_for_frame(_display_line(text), cjk_limit, burned)
        # A line that is all punctuation ("……") has nothing left to show.
        pieces = [piece for piece in pieces if _visible(piece)]
        lost = [word for word in burned if not word or not any(word in p for p in pieces)]
        if lost:
            raise EditError(f"字幕「{text}」的重点词在压制后的字幕里找不到: {lost}")
        total = sum(_visible(piece) for piece in pieces)
        cursor = start
        for piece in pieces:
            length = (end - start) * _visible(piece) / total
            keys = tuple(word for word in burned if word in piece)
            shown.append(DisplayCue(cursor, cursor + length, piece, kind, keys))
            cursor += length
    return shown


def _screen_text_layers(
    cuts: Sequence[Cut], spans: Sequence[float]
) -> list[dict[str, Any]]:
    """Place screen text in output time and resolve every countdown to a number.

    「接续」 continues the latest earlier countdown: its value here is that one's
    value minus the output time between them, so a chip picks up exactly where
    the task panel left off however long the cuts in between came out. A piece
    that meets an identical piece at a cut is extended instead of re-entering.
    """

    layers: list[dict[str, Any]] = []
    latest_any: Optional[dict[str, Any]] = None
    latest_by_style: dict[str, dict[str, Any]] = {}
    for cut, cursor, length in _timeline(cuts, spans):
        for text in sorted(cut.screen_texts, key=lambda item: item.start):
            start = _at(cut, cursor, length, text.start)
            end = _at(cut, cursor, length, text.end)
            style = SCREEN_TEXT_STYLES[text.style]
            countdown = text.countdown
            if text.resume:
                anchor = latest_by_style.get(style) or latest_any
                if anchor is None:
                    raise EditError(
                        f"{cut.cut_id} 的画面文字写了「倒计时：接续」，但在它之前没有倒计时"
                    )
                countdown = anchor["countdown"] - (start - anchor["start"])
            items = [
                {"text": _normalize_screen_item_numbers(item), "rarity": rarity}
                for item, rarity in zip(text.items, text.rarities or (None,) * len(text.items))
            ]
            previous = next((layer for layer in reversed(layers) if layer["style"] == style), None)
            same_countdown_clock = (
                text.resume
                and countdown is not None
                and previous is not None
                and previous["countdown"] is not None
                and abs(
                    (previous["countdown"] - (start - previous["start"])) - countdown
                )
                <= TOLERANCE
            )
            if (
                previous is not None
                and previous["items"] == items
                and previous["side"] == CAPTION_SIDES.get(text.style)
                and abs(previous["end"] - start) <= SCREEN_TEXT_JOIN_GAP
                and (
                    same_countdown_clock
                    or (countdown is None and previous["countdown"] is None)
                )
            ):
                previous["end"] = end
                if countdown is not None:
                    latest_any = previous
                    latest_by_style[style] = previous
                continue
            layer = {
                "start": start,
                "end": end,
                "style": style,
                "side": CAPTION_SIDES.get(text.style),
                "items": items,
                "countdown": countdown,
            }
            layers.append(layer)
            if countdown is not None:
                latest_any = layer
                latest_by_style[style] = layer
    return layers


def _placed_sound_effects(cuts: Sequence[Cut], spans: Sequence[float]) -> list[Placed]:
    """Each effect in output seconds, with its path as written."""

    return [
        Placed(max(0.0, _at(cut, cursor, length, effect.start)),
               _at(cut, cursor, length, effect.end) - _at(cut, cursor, length, effect.start),
               effect.path, effect.gain_db, effect.offset)
        for cut, cursor, length in _timeline(cuts, spans)
        for effect in cut.sound_effects
    ]


def _placed_beds(cuts: Sequence[Cut], spans: Sequence[float]) -> list[Placed]:
    """Each 「环境声」 run, looping its file with no break at the cuts it spans.

    A run starts at its line's cut plus 起 and lasts until the next 环境声 line:
    to that line's cut start, or to its 起 when that is later. A negative 起
    therefore overlaps the two rooms across the cut, a sound bridge. It fades
    only at its own two ends, and a 「无」 that states 淡出 settles how it goes out.
    """

    lines = [
        (_at(cut, cursor, length, cut.bed.start), cursor, cut.bed)
        for cut, cursor, length in _timeline(cuts, spans) if cut.bed is not None
    ]
    total = sum(spans)
    placed: list[Placed] = []
    for index, (start, _, bed) in enumerate(lines):
        if bed.path is None:
            continue
        end = total if index + 1 == len(lines) else max(lines[index + 1][0], lines[index + 1][1])
        start = max(0.0, start)
        fade_out = BED_FADE if bed.fade_out is None else bed.fade_out
        if index + 1 < len(lines):
            after = lines[index + 1][2]
            if after.path is None and after.fade_out is not None:
                fade_out = after.fade_out
        if end - start > TOLERANCE:
            placed.append(Placed(start, end - start, bed.path, bed.gain_db, bed.offset,
                                 loop=True, fade_in=bed.fade_in, fade_out=fade_out))
    return placed


def _placed_stages(sound: Placed) -> str:
    """The filters that cut a placed sound to length, fade its ends and set its gain."""

    fade_in = min(sound.fade_in, sound.duration / 2)
    fade_out = min(sound.fade_out, sound.duration / 2)
    if sound.loop:
        # A bed stopped dead still closes over a click's width, and written fades
        # longer than the bed shrink together.
        fade_in, fade_out = max(sound.fade_in, SEAM_FADE), max(sound.fade_out, SEAM_FADE)
        room = min(1.0, sound.duration / (fade_in + fade_out))
        fade_in, fade_out = fade_in * room, fade_out * room
    # afade reads a length of 0 as its default, most of a second: write enough
    # decimals for the shortest fade, and leave out one that would still print as 0.
    return (
        ("" if sound.loop else f"{SOUND_FROM_ZERO},")
        + f"atrim=start={sound.offset:.6f}:duration={sound.duration:.6f},asetpts=PTS-STARTPTS,"
        + (f"afade=t=in:st=0:d={fade_in:.6f}," if fade_in > 1e-6 else "")
        + (f"afade=t=out:st={sound.duration - fade_out:.6f}:d={fade_out:.6f}," if fade_out > 1e-6 else "")
        + f"volume={sound.gain_db:g}dB"
    )


def _sound_effect_command(
    ffmpeg: str,
    film: Path,
    effects: Sequence[Union[Placed, tuple[Any, ...]]],
    output: Path,
    base: Optional[Path] = None,
) -> list[str]:
    """Lay each effect, voice and bed into the film's own audio at its output time.

    `normalize=0` keeps the dialogue at its level: amix's default divides every
    input by the input count, and the film would get quieter each time a chime
    is added. A short fade closes each sound so a trimmed tail does not click;
    a bed loops its file and fades in and out only at its own ends.

    `base` is the film's own sound before it was encoded. A sound that carries on
    over a cut meets the film there mid-wave, and AAC's error on either side of
    that hard edge would tick; the two add up cleanly as PCM.
    """

    command = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(film)]
    # The film's channel layout is left as it is: forcing mono dialogue up to
    # stereo costs it 3 dB, and the effects are converted to match instead.
    first = 1
    if base is not None:
        command += ["-i", str(base)]
        first = 2
    stages = [f"[{first - 1}:a]aformat=sample_rates=48000[a0]"]
    labels = ["[a0]"]
    for index, raw in enumerate(effects, start=first):
        sound = Placed(*raw)
        command += (["-stream_loop", "-1"] if sound.loop else []) + ["-i", str(sound.path)]
        stages.append(
            f"[{index}:a]{_placed_stages(sound)},aformat=sample_rates=48000,"
            f"adelay={round(sound.start * 48000)}S:all=1[s{index}]"
        )
        labels.append(f"[s{index}]")
    stages.append(
        f"{''.join(labels)}amix=inputs={len(labels)}:duration=first:"
        "dropout_transition=0:normalize=0[a]"
    )
    return command + [
        "-filter_complex", ";".join(stages),
        "-map", "0:v", "-map", "[a]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", str(output),
    ]


def _build_srt(cues: Sequence[DisplayCue]) -> str:
    """The screenplay's words in their burned form; only the timing is ours."""

    return "\n".join(
        f"{index}\n{_timecode(cue.start)} --> {_timecode(cue.end)}\n{cue.text}\n"
        for index, cue in enumerate(cues, start=1)
    )


def _ass_line(cue: DisplayCue) -> str:
    """Escaped subtitle text. Every subtitle is white: the style sets the colour,
    and neither the speaker nor a `（重点：…）` word changes it."""

    return _ass_text(cue.text)


def _build_ass(cues: Sequence[DisplayCue], width: int, height: int) -> str:
    """Author the ASS directly so the type size is stated in frame pixels.

    Letting ffmpeg convert the SRT hands libass a 384-high canvas, and every
    size in the style is then scaled by height/384 on the way to the frame.
    Computing a FontSize from the real height on top of that scales it twice:
    the first attempt here produced type a third of the frame wide, sitting in
    the middle of the picture with both ends of the line cut off. Declaring
    PlayRes as the frame removes the conversion, so one unit is one pixel.
    """

    # The same measures as the Remotion layer: type 4.3% of frame height, a
    # 0.42% dark rim, and baseline 24% up for portrait (9:16, clear of platform
    # UI) or 9% up for landscape (16:9).
    font_name = _resolve_subtitle_font()
    font_size = max(18, round(height * 0.043))
    outline = max(2, round(height * 0.0042))
    margin_v = max(24, round(height * (0.09 if width > height else 0.24)))
    margin_h = max(24, round(width * 0.06))
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
        "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding\n"
        f"Style: 正片,{font_name},{font_size},&H00FFFFFF,&H00FFFFFF,"
        f"&H00120D0B,&H80000000,-1,0,0,0,100,100,0,0,1,{outline},1,2,"
        f"{margin_h},{margin_h},{margin_v},1\n"
        "\n[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
        "Effect, Text\n"
    )
    lines = [
        f"Dialogue: 0,{_ass_time(cue.start)},{_ass_time(cue.end)},正片,,0,0,0,,{_ass_line(cue)}"
        for cue in cues
    ]
    return header + "\n".join(lines) + "\n"


def _build_screen_text_ass(
    layers: Sequence[dict[str, Any]], width: int, height: int
) -> str:
    """Author an ASS track for plain ``字卡`` overlays without Node.js/Remotion.

    Portrait frames (height >= width) mirror ``Caption.tsx`` (top-centered subtle
    caption box). Landscape frames (width > height) use minimalist cinema side
    bars with thin vertical accent rules, to stay clear of faces in the center
    frame: one line (a place, a time) on the left, several lines (who someone
    is) on the right, unless 「字卡左」 or 「字卡右」 names the side.
    """

    font_name = _resolve_subtitle_font()
    if width > height:
        loc_size = max(22, round(height * 0.042))
        title_size = max(24, round(height * 0.044))
        sub_size = max(16, round(height * 0.030))
        outline = max(1.5, round(height * 0.0024, 1))
        margin_x = max(48, round(width * 0.055))
        header = (
            "[Script Info]\n"
            "ScriptType: v4.00+\n"
            "WrapStyle: 2\n"
            "ScaledBorderAndShadow: yes\n"
            f"PlayResX: {width}\n"
            f"PlayResY: {height}\n"
            "\n[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
            "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
            "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
            "MarginL, MarginR, MarginV, Encoding\n"
            f"Style: 字卡竖,{font_name},{loc_size},&H00FAF7F2,&H00FAF7F2,"
            f"&H00120D0A,&H80000000,0,0,0,0,100,100,2,0,1,{outline},1.2,7,"
            f"{margin_x},{margin_x},40,1\n"
            f"Style: 字卡左,{font_name},{title_size},&H00FAF7F2,&H00FAF7F2,"
            f"&H00120D0A,&H80000000,0,0,0,0,100,100,2,0,1,{outline},1.2,4,"
            f"{margin_x},{margin_x},40,1\n"
            f"Style: 字卡右,{font_name},{title_size},&H00FAF7F2,&H00FAF7F2,"
            f"&H00120D0A,&H80000000,0,0,0,0,100,100,2,0,1,{outline},1.2,6,"
            f"{margin_x},{margin_x},40,1\n"
            "\n[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
            "Effect, Text\n"
        )
        lines: list[str] = []
        line_w = max(2, round(width * 0.0016))
        for layer in layers:
            items = [str(item["text"]) for item in layer.get("items", ())]
            if not items:
                continue
            start_ts = _ass_time(layer["start"])
            end_ts = _ass_time(layer["end"])
            use_right = (layer.get("side") or ("left" if len(items) == 1 else "right")) == "right"
            # Single concise CJK location/time caption → vertical cinema bar.
            # Digits and Latin letters stacked one by one do not read: those lie flat.
            if (
                len(items) == 1
                and not any(ch.isdigit() or _is_spaced_letter(ch)
                            for ch in unicodedata.normalize("NFKC", items[0]))
                and 2 <= len(items[0].strip()) <= 12
                and not any(ch in items[0] for ch in "{}\\")
            ):
                chars = [ch for ch in items[0].strip() if not ch.isspace()]
                vertical = "\\N".join(_ass_text(ch) for ch in chars)
                inset = margin_x + max(16, round(width * 0.014))
                text_x, bar_x = (
                    (width - inset, width - margin_x) if use_right else (inset, margin_x)
                )
                text_y = round(height * 0.14)
                bar_h = max(loc_size * 2, round(len(chars) * loc_size * 1.02))
                lines.append(
                    f"Dialogue: 1,{start_ts},{end_ts},字卡竖,,0,0,0,,"
                    f"{{\\an{9 if use_right else 7}\\fad(220,220)\\pos({text_x},{text_y})}}{vertical}"
                )
                lines.append(
                    f"Dialogue: 2,{start_ts},{end_ts},字卡竖,,0,0,0,,"
                    f"{{\\fad(220,220)\\pos({bar_x},{text_y + 4})\\1c&H00B5D3E8&\\bord0\\shad0\\p1}}"
                    f"m 0 0 l {line_w} 0 l {line_w} {bar_h} l 0 {bar_h}{{\\p0}}"
                )
                continue

            style_name = "字卡右" if use_right else "字卡左"
            rendered = [f"{{\\b1\\fs{title_size}}}{_ass_text(items[0])}"]
            for secondary in items[1:]:
                rendered.append(
                    f"{{\\b0\\fs{sub_size}\\1c&H00D8CFC2&}}{_ass_text(secondary)}"
                )
            joined_text = "\\N".join(rendered)
            card_y = round(height * 0.38)
            bar_h = max(title_size + 12, round(title_size + len(items[1:]) * (sub_size + 8)))
            bar_y = card_y - bar_h // 2
            if use_right:
                text_x = width - margin_x - max(14, round(width * 0.011))
                bar_x = width - margin_x
            else:
                text_x = margin_x + max(14, round(width * 0.011))
                bar_x = margin_x
            lines.append(
                f"Dialogue: 1,{start_ts},{end_ts},{style_name},,0,0,0,,"
                f"{{\\fad(220,220)\\pos({text_x},{card_y})}}{joined_text}"
            )
            lines.append(
                f"Dialogue: 2,{start_ts},{end_ts},字卡竖,,0,0,0,,"
                f"{{\\fad(220,220)\\pos({bar_x},{bar_y})\\1c&H00B5D3E8&\\bord0\\shad0\\p1}}"
                f"m 0 0 l {line_w} 0 l {line_w} {bar_h} l 0 {bar_h}{{\\p0}}"
            )
        return header + "\n".join(lines) + "\n"

    main_size = max(16, round(height * 0.028))
    sub_size = max(14, round(height * 0.021))
    padding = max(6, round(height * 0.01))
    margin_v = max(20, round(height * 0.14))
    margin_h = max(24, round(width * 0.08))
    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n"
        "\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, "
        "OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, "
        "ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding\n"
        f"Style: 字卡,{font_name},{main_size},&H00FCFAF7,&H00FCFAF7,"
        f"&H471A100C,&H80000000,-1,0,0,0,100,100,0,0,3,{padding},0,8,"
        f"{margin_h},{margin_h},{margin_v},1\n"
        "\n[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
        "Effect, Text\n"
    )
    portrait_lines: list[str] = []
    for layer in layers:
        items = [str(item["text"]) for item in layer.get("items", ())]
        if not items:
            continue
        rendered = [_ass_text(items[0])]
        for secondary in items[1:]:
            rendered.append(
                f"{{\\fs{sub_size}\\b0\\1a&H33&}}{_ass_text(secondary)}"
            )
        joined_text = "\\N".join(rendered)
        portrait_lines.append(
            f"Dialogue: 0,{_ass_time(layer['start'])},{_ass_time(layer['end'])},"
            f"字卡,,0,0,0,,{joined_text}"
        )
    return header + "\n".join(portrait_lines) + "\n"


def _ass_text(text: str) -> str:
    """Escape a line so ASS renders its characters instead of reading them.

    `{`…`}` is an override block in ASS and `\\N` / `\\n` / `\\h` are control
    sequences (libass does not treat `\\\\` as an escaped backslash), so a
    quoted line containing them would lose characters or break lines on screen.
    Inserting a word joiner (`\\u2060`) between `\\` and `N`/`n`/`h` neutralizes
    the control sequence while keeping the visible text identical.
    """

    escaped = re.sub(r"\\(?=[Nnh])", lambda _: "\\\u2060", text)
    return escaped.replace("{", "\\{").replace("}", "\\}")


def _ass_time(seconds: float) -> str:
    hundredths = int(round(seconds * 100))
    hours, hundredths = divmod(hundredths, 360000)
    minutes, hundredths = divmod(hundredths, 6000)
    whole, hundredths = divmod(hundredths, 100)
    return f"{hours:d}:{minutes:02d}:{whole:02d}.{hundredths:02d}"


def _timecode(seconds: float) -> str:
    milliseconds = int(round(seconds * 1000))
    hours, milliseconds = divmod(milliseconds, 3_600_000)
    minutes, milliseconds = divmod(milliseconds, 60_000)
    whole, milliseconds = divmod(milliseconds, 1000)
    return f"{hours:02d}:{minutes:02d}:{whole:02d},{milliseconds:03d}"


def _segment_colour(ffmpeg: str, path: Path) -> Optional[tuple[float, float]]:
    """Mean luma and blue-red difference of one segment, on a 0-255 scale."""

    result = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(path), "-vf", "fps=2,scale=96:-1",
         "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
        capture_output=True,
    )
    raw = result.stdout
    if result.returncode != 0 or len(raw) < 3:
        return None
    count = len(raw) // 3
    red = sum(raw[i * 3] for i in range(count)) / count
    green = sum(raw[i * 3 + 1] for i in range(count)) / count
    blue = sum(raw[i * 3 + 2] for i in range(count)) / count
    return 0.299 * red + 0.587 * green + 0.114 * blue, blue - red


def _segment_colours(ffmpeg: str, output_root: Path, cuts: Sequence[Cut]) -> list[dict[str, Any]]:
    """Report current cut segments individually, without imposing a shared grade."""

    rows: list[dict[str, Any]] = []
    for cut in cuts:
        path = output_root / SEGMENT_DIRECTORY / f"{cut.cut_id}.mp4"
        colour = _segment_colour(ffmpeg, path) if path.is_file() else None
        row: dict[str, Any] = {"分段": path.name}
        if colour is None:
            row["测量"] = "未测（分段缺失或不可读）"
        else:
            row.update({"平均亮度": round(colour[0], 1), "蓝减红": round(colour[1], 1)})
        rows.append(row)
    return rows


def verify(
    episode: Path, cuts: Sequence[Cut], delivery: Delivery, project_root: Optional[Path] = None
) -> dict[str, Any]:
    """Measure the rendered film. Every entry is a number or an honest 未测."""

    ffmpeg = _require("ffmpeg")
    final = episode / OUTPUT_DIRECTORY / FILM_NAME
    if not final.is_file():
        raise EditError(f"没有 {final}；先运行 render")
    stream = probe_stream(final)
    expected = sum(cut.end - cut.start for cut in cuts)
    measurements: dict[str, Any] = {
        "成片": str(final),
        "实测时长": round(stream["duration"], 2),
        "各段时长之和": round(expected, 2),
        "时长差": round(stream["duration"] - expected, 2),
        "画幅": f"{stream['width']}×{stream['height']}",
        "画幅是否等于交付规格": _matches_frame_size(delivery, stream),
        "帧率": stream["fps"],
        "帧率是否等于交付规格": _matches_fps(delivery, stream),
        "目标时长": delivery.target_seconds,
        "与目标时长的差": (
            round(stream["duration"] - delivery.target_seconds, 2)
            if delivery.target_seconds is not None
            else "未测（剪辑单没有声明目标时长）"
        ),
    }
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-nostats", "-i", str(final),
         "-af", "loudnorm=print_format=json", "-f", "null", "-"],
        capture_output=True, text=True, check=False,
    )
    measured = _last_json_object(result.stderr)
    if measured and "input_i" in measured and "input_tp" in measured:
        try:
            input_i = float(measured["input_i"])
            input_tp = float(measured["input_tp"])
        except (TypeError, ValueError):
            measurements["实测响度 LUFS"] = "未测（loudnorm 返回了无法解析的测量值）"
            measurements["实测真峰 dBTP"] = "未测（loudnorm 返回了无法解析的测量值）"
        else:
            if math.isfinite(input_i) and math.isfinite(input_tp):
                measurements["实测响度 LUFS"] = input_i
                measurements["实测真峰 dBTP"] = input_tp
            else:
                measurements["实测响度 LUFS"] = "未测（成片音轨静音）"
                measurements["实测真峰 dBTP"] = "未测（成片音轨静音）"
    else:
        measurements["实测响度 LUFS"] = "未测（loudnorm 没有返回可解析的测量结果）"
    measurements["交付响度目标"] = delivery.loudness_lufs
    if delivery.loudness_lufs is not None:
        measurements["交付真峰上限 dBTP"] = delivery.true_peak_dbtp
    measurements["分段色彩观测"] = _segment_colours(ffmpeg, episode / OUTPUT_DIRECTORY, cuts)
    measurements["画内可读文字"] = (
        "未测（抽有画内文字的帧，逐字对《剧本.md》的「画面文字」与提示词声明的内容）"
    )
    # The same spans render placed everything on; the film's own rate when no spec states one.
    spans = _film_spans(cuts, delivery.fps or stream["fps"])
    if any(cut.screen_texts or cut.sound_effects for cut in cuts):
        measurements.update(_placements_for_sampling(cuts, spans))
    beds = _placed_beds(cuts, spans)
    if beds:
        levels = _bed_levels(ffmpeg, episode, project_root or episode, cuts, spans, beds)
        measurements["环境声落点"] = [
            {"起": round(bed.start, 2), "止": round(bed.start + bed.duration, 2), "文件": bed.path, **level}
            for bed, level in zip(beds, levels)
        ]
        measurements["环境声落点说明"] = BED_LEVEL_NOTE
    if any(cut.voices for cut in cuts):
        measurements["配音落点"] = _voice_placements(
            episode, project_root or episode, cuts, spans
        )
    measurements["台词完整性"] = "未测（本工具不做转写；在成片上转写后逐句对《剧本.md》原文）"
    scenes = _scene_keys(episode, cuts)
    measurements.update(_frame_report(_grey_frames(ffmpeg, final), stream["fps"], cuts, spans, scenes))
    if probe_audio(final) is None:
        measurements["切点音量变化"] = "未测（成片没有音轨）"
    else:
        try:
            sound: Optional[Sequence[int]] = _pcm_samples(
                ffmpeg, final, CUT_LEVEL_RATE, CUT_LEVEL_CHANNELS
            )
        except EditError:
            sound = None
        measurements.update(
            _level_report(sound, CUT_LEVEL_RATE, cuts, spans, scenes, CUT_LEVEL_CHANNELS)
        )
    try:
        preview: Union[str, dict[str, Any]] = _seam_preview(ffmpeg, final, stream, cuts, spans)
    except EditError as error:
        preview = f"未生成（{error}）"
    if preview:
        measurements["切点预览"] = preview
    measurements["边界帧"] = (
        "未测（打开切点预览逐行看：黑场、白场、串入别镜的残帧、动作是否接得上）"
        if isinstance(preview, dict) and preview
        else "未测（抽剪辑点前后各一帧目视核对黑场/白场/半渲染帧）"
    )
    verify_notices: list[str] = []
    measured_i = measurements.get("实测响度 LUFS")
    measured_tp = measurements.get("实测真峰 dBTP")
    if (
        delivery.loudness_lufs is not None
        and isinstance(measured_i, (int, float))
        and abs(measured_i - delivery.loudness_lufs) > 1.0
    ):
        verify_notices.append(
            f"实测响度 {measured_i:.1f} LUFS 与交付目标 {delivery.loudness_lufs:g} LUFS "
            f"相差 {measured_i - delivery.loudness_lufs:+.1f} LU（参考容差 ±1.0 LU），"
            "请复核是否需外部精修或由创作者确认接受"
        )
    if (
        delivery.loudness_lufs is not None
        and isinstance(measured_tp, (int, float))
        and measured_tp > delivery.true_peak_dbtp + 0.1
    ):
        verify_notices.append(
            f"实测真峰 {measured_tp:.1f} dBTP 高于交付上限 {delivery.true_peak_dbtp:g} dBTP，"
            "请复核是否需外部限幅或由创作者确认接受"
        )
    for key in ("请逐帧查看", "请回听"):
        items = measurements.get(key)
        if isinstance(items, list):
            verify_notices.extend(str(item) for item in items)
    if verify_notices:
        measurements["提醒"] = verify_notices
    return measurements


def _picture_sheet(ffmpeg: str, cells: Sequence[bytes], size: tuple[int, int], columns: int,
                   output: Path) -> None:
    """Lay equal RGB frames out left to right, top to bottom, and write one JPEG."""

    width, height = size
    row_bytes = width * 3
    blank = bytes(row_bytes * height)
    padded = [*cells, *([blank] * (-len(cells) % columns))]
    rows = bytearray()
    for at in range(0, len(padded), columns):
        group = padded[at:at + columns]
        for line in range(height):
            for cell in group:
                rows += cell[line * row_bytes:(line + 1) * row_bytes]
    output.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [ffmpeg, "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{width * columns}x{height * (len(padded) // columns)}", "-i", "-",
         "-frames:v", "1", "-q:v", "3", "-update", "1", str(output)],
        input=bytes(rows), capture_output=True, check=False,
    )
    if result.returncode != 0:
        raise EditError(f"拼图写不出来: {output} ({result.stderr.decode(errors='replace').strip()})")


def _sampled_frames(
    ffmpeg: str, media: Path, picker: str, size: tuple[int, int]
) -> list[bytes]:
    """The frames `picker` (a filter) lets through, scaled to `size`, as RGB."""

    width, height = size
    result = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(media), "-map", "0:v:0",
         "-vf", f"{picker},scale={width}:{height},setsar=1",
         "-fps_mode", "passthrough", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True, check=False,
    )
    if result.returncode != 0:
        raise EditError(f"ffmpeg 读不出画面: {media} ({result.stderr.decode(errors='replace').strip()})")
    step = width * height * 3
    raw = result.stdout
    return [raw[at:at + step] for at in range(0, len(raw) - step + 1, step)]


def _thumbnail_size(stream: dict[str, Any], width: int) -> tuple[int, int]:
    source_width, source_height = stream.get("width") or 16, stream.get("height") or 9
    if source_height > source_width:
        width = width * 9 // 16
    return width // 2 * 2, max(2, round(width * source_height / source_width / 2) * 2)


def _seam_preview(
    ffmpeg: str, final: Path, stream: dict[str, Any], cuts: Sequence[Cut], spans: Sequence[float]
) -> dict[str, Any]:
    """One row per cut or shot change: the last frames before it, then the first after it.

    A clip used whole brings its own cuts along; they are found by the jump in
    the picture, so a flash can be listed among them.
    """

    for stale in final.parent.glob("切点预览-*.jpg"):
        stale.unlink()
    fps = stream["fps"]
    if not fps:
        return {}
    timeline = _timeline(cuts, spans)
    changes = [round(at * fps) for at in _shot_changes(ffmpeg, final)]
    seams: list[tuple[int, dict[str, Any]]] = []
    for (before, _, _), (after, cursor, _) in zip(timeline, timeline[1:]):
        at = round(cursor * fps)
        same = _continues(before, after) and not any(abs(at - change) <= 1 for change in changes)
        seams.append((at, {"切点秒": round(cursor, 2), "类型": "同镜续接" if same else "剪辑切点",
                           "前段": before.cut_id, "后段": after.cut_id}))
    borders = [at for at, _ in seams]
    last: Optional[int] = None
    for change in changes:
        # Neighbouring frames that both jump (a flash) fit in one row.
        if any(abs(change - at) <= 1 for at in borders) or (last is not None and change - last <= 1):
            continue
        last = change
        for cut, cursor, length in timeline:
            if round(cursor * fps) <= change < round((cursor + length) * fps):
                # 素材秒 is where to split the cut when this change needs a trim.
                seams.append((change, {
                    "切点秒": round(change / fps, 2), "类型": "素材内切镜",
                    "素材秒": round(cut.start + change / fps - cursor, 2),
                    "前段": cut.cut_id, "后段": cut.cut_id,
                }))
    if not seams:
        return {}
    seams.sort(key=lambda seam: seam[0])
    wanted = sorted({max(0, at + step) for at, *_ in seams for step in range(-SEAM_FRAMES, SEAM_FRAMES)})
    size = _thumbnail_size(stream, SEAM_WIDTH)
    # Frame numbers are matched by window rather than one by one: a long
    # expression of single frames outgrows ffmpeg's parser on a full episode.
    windows: list[list[int]] = []
    for number in wanted:
        if windows and number == windows[-1][1] + 1:
            windows[-1][1] = number
        else:
            windows.append([number, number])
    frames: dict[int, bytes] = {}
    for at in range(0, len(windows), SEAM_ROWS):
        group = windows[at:at + SEAM_ROWS]
        picker = "select='" + "+".join(f"between(n,{low},{high})" for low, high in group) + "'"
        numbers = [n for low, high in group for n in range(low, high + 1)]
        frames.update(zip(numbers, _sampled_frames(ffmpeg, final, picker, size)))
    blank = bytes(size[0] * size[1] * 3)
    files: list[str] = []
    rows: list[dict[str, Any]] = []
    for at in range(0, len(seams), SEAM_ROWS):
        group_seams = seams[at:at + SEAM_ROWS]
        output = final.parent / f"切点预览-{at // SEAM_ROWS + 1}.jpg"
        _picture_sheet(
            ffmpeg,
            [frames.get(first + step, blank) for first, *_ in group_seams
             for step in range(-SEAM_FRAMES, SEAM_FRAMES)],
            size, SEAM_FRAMES * 2, output,
        )
        files.append(str(output))
        rows.extend(
            {"图": output.name, "行": row, **seam}
            for row, (_, seam) in enumerate(group_seams, start=1)
        )
    return {
        "文件": files,
        "读法": f"每行一个切点，左 {SEAM_FRAMES} 格是切前、右 {SEAM_FRAMES} 格是切后，相邻格差一帧；"
                "「素材内切镜」按画面跳变推测，闪光也可能算进来",
        "切点": rows,
    }


def _shot_changes(
    ffmpeg: str, media: Path, window: Optional[tuple[float, float]] = None
) -> list[float]:
    """Where the picture jumps enough inside one clip to look like a cut.

    With `window` (start, length) only that stretch is read, and times count from its start.
    """

    stretch = [] if window is None else ["-ss", f"{window[0]:.3f}", "-t", f"{window[1]:.3f}"]
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-nostats", *stretch, "-i", str(media), "-map", "0:v:0",
         "-vf", f"select='gt(scene,{SHOT_CHANGE_SCORE})',showinfo", "-f", "null", "-"],
        capture_output=True, text=True, errors="replace", check=False,
    )
    if result.returncode != 0:
        raise EditError(f"ffmpeg 读不出画面: {media}")
    return [float(found) for found in re.findall(r"pts_time:\s*([0-9.]+)", result.stderr)]


def inspect_clip(media: Path, sheets: Path) -> dict[str, Any]:
    """What an editor needs to see before choosing in and out points in one clip."""

    ffmpeg = _require("ffmpeg")
    if not media.is_file():
        raise EditError(f"素材不存在: {media}")
    stream = probe_stream(media)
    duration = float(stream["duration"])
    voiced = [] if probe_audio(media) is None else _voiced_spans(
        _pcm_samples(ffmpeg, media, AUDIBLE_RATE, 1), AUDIBLE_RATE
    )
    edges = [0.0, *(at for at in _shot_changes(ffmpeg, media) if 0 < at < duration), duration]
    shots = []
    for start, end in zip(edges, edges[1:]):
        inside = [(max(start, low), min(end, high)) for low, high in voiced if high > start and low < end]
        shots.append({
            "起": round(start, 3), "止": round(end, 3), "时长": round(end - start, 2),
            "有声": [[round(low, 2), round(high, 2)] for low, high in inside],
            "开口前无声": round(inside[0][0] - start, 2) if inside else None,
            "说完后无声": round(end - inside[-1][1], 2) if inside else None,
        })
    step = SHEET_STEP
    while duration / step > SHEET_CELLS:
        step *= 2
    cells = _sampled_frames(
        ffmpeg, media, f"fps={1 / step:g}:start_time=0:round=up", _thumbnail_size(stream, SHEET_WIDTH)
    )
    sheet = sheets / f"{media.stem}-拉片.jpg"
    _picture_sheet(ffmpeg, cells, _thumbnail_size(stream, SHEET_WIDTH), SHEET_COLUMNS, sheet)
    return {
        "素材": str(media), "时长": round(duration, 2),
        "画幅": f"{stream['width']}×{stream['height']}", "帧率": stream["fps"],
        "镜头": shots, "拼图": str(sheet),
        "拼图读法": f"每行 {SHEET_COLUMNS} 格，相邻格 {step:g} 秒；第 r 行第 c 格约在 "
                   f"((r-1)×{SHEET_COLUMNS}+c-1)×{step:g} 秒",
        "说明": "镜头切点与有声区间按画面跳变和音量推测（掌声、音乐也算有声）；无声处可能正是表演，"
               "拼图看不出细微的眼神和呼吸，播放素材看过再定入出点",
    }


def _grey_frames(ffmpeg: str, media: Path) -> Optional[list[bytes]]:
    """Every frame of the film, grey, at FRAME_PROBE_SIZE."""

    width, height = FRAME_PROBE_SIZE
    result = subprocess.run(
        [ffmpeg, "-v", "error", "-i", str(media), "-vf", f"scale={width}:{height},format=gray",
         "-f", "rawvideo", "-"],
        capture_output=True, check=False,
    )
    size = width * height
    if result.returncode != 0 or len(result.stdout) < size:
        return None
    raw = result.stdout
    return [raw[at:at + size] for at in range(0, len(raw) - size + 1, size)]


def _mean_difference(first: bytes, second: bytes) -> float:
    return float(sum(map(abs, map(operator.sub, first, second))) / len(first))


def _suspect_frames(frames: Sequence[bytes]) -> list[tuple[int, float, float, float]]:
    """Frames unlike both neighbours while the neighbours are alike: (index, prev, next, across).

    A hard cut differs from one side only; fast motion differs from both, but
    its neighbours differ from each other even more.
    """

    steps = [_mean_difference(a, b) for a, b in zip(frames, frames[1:])]
    suspects: list[tuple[int, float, float, float]] = []
    for index in range(1, len(frames) - 1):
        before, after = steps[index - 1], steps[index]
        if min(before, after) <= FLASH_FRAME_DIFFERENCE:
            continue
        across = _mean_difference(frames[index - 1], frames[index + 1])
        if across < FLASH_NEIGHBOUR_SHARE * min(before, after):
            suspects.append((index, before, after, across))
    return suspects


def _cut_jumps(
    means: Sequence[float],
    fps: float,
    cuts: Sequence[Cut],
    spans: Sequence[float],
    scenes: Sequence[Optional[tuple[str, ...]]],
) -> list[dict[str, Any]]:
    """Mean-luma change from the last frame before each cut to the first after it."""

    rows: list[dict[str, Any]] = []
    cursor = 0.0
    for index in range(1, len(cuts)):
        cursor += spans[index - 1]
        frame = round(cursor * fps)
        if not 0 < frame < len(means):
            continue
        before, after = scenes[index - 1], scenes[index]
        rows.append({
            "切点秒": round(cursor, 2),
            "前段": cuts[index - 1].cut_id,
            "后段": cuts[index].cut_id,
            "亮度变化": round(means[frame] - means[frame - 1], 1),
            "场景": _scene_change(before, after),
        })
    return rows


def _scene_change(before: Optional[tuple[str, ...]], after: Optional[tuple[str, ...]]) -> str:
    return "未知" if before is None or after is None else "同场" if before == after else "换场"


def _rms_db(samples: Sequence[int], count: int) -> float:
    """RMS level in dBFS over `count` samples, those missing counted silent, held to CUT_LEVEL_FLOOR."""

    energy = sum(value * value for value in samples) / count
    if energy <= 0:
        return CUT_LEVEL_FLOOR
    return max(CUT_LEVEL_FLOOR, 10 * math.log10(energy / 32768 ** 2))


def _cut_level_jumps(
    samples: Sequence[int],
    rate: int,
    cuts: Sequence[Cut],
    spans: Sequence[float],
    scenes: Sequence[Optional[tuple[str, ...]]],
    channels: int = 1,
) -> list[dict[str, Any]]:
    """Sound level just before each cut against just after it, each side kept inside its own cut.

    `samples` interleave `channels` channels; a side's level is its loudest channel's. Sound that
    ends before the picture does counts as silence, so a dropout at a cut is measured, not skipped.
    """

    bounds = [0.0]
    for span in spans:
        bounds.append(bounds[-1] + span)
    shortest = round(CUT_LEVEL_SHORTEST * rate)
    rows: list[dict[str, Any]] = []
    for index in range(1, min(len(cuts), len(spans))):
        at = bounds[index]
        sides = (
            (max(bounds[index - 1], at - CUT_LEVEL_GUARD - CUT_LEVEL_WINDOW), at - CUT_LEVEL_GUARD),
            (at + CUT_LEVEL_GUARD, min(bounds[index + 1], at + CUT_LEVEL_GUARD + CUT_LEVEL_WINDOW)),
        )
        row: dict[str, Any] = {
            "切点秒": round(at, 2),
            "前段": cuts[index - 1].cut_id,
            "后段": cuts[index].cut_id,
        }
        frames = [(max(0, round(start * rate)), round(stop * rate)) for start, stop in sides]
        if min(stop - start for start, stop in frames) < shortest:
            row["未比"] = f"一侧不足 {CUT_LEVEL_SHORTEST:g} 秒"
        else:
            before, after = (
                max(
                    _rms_db(samples[start * channels + channel:stop * channels:channels], stop - start)
                    for channel in range(channels)
                )
                for start, stop in frames
            )
            row["切前 dBFS"] = round(before, 1)
            row["切后 dBFS"] = round(after, 1)
            # + 0.0 turns the -0.0 of two equal levels into 0.0.
            row["音量变化 dB"] = round(after - before, 1) + 0.0
        row["场景"] = _scene_change(scenes[index - 1], scenes[index])
        rows.append(row)
    return rows


def _level_report(
    samples: Optional[Sequence[int]],
    rate: int,
    cuts: Sequence[Cut],
    spans: Sequence[float],
    scenes: Sequence[Optional[tuple[str, ...]]],
    channels: int = 1,
) -> dict[str, Any]:
    """Sound level changes at cuts, with which to listen to. Nothing here blocks."""

    if samples is None:
        return {"切点音量变化": "未测（读不出成片的声音）"}
    jumps = _cut_level_jumps(samples, rate, cuts, spans, scenes, channels)
    return {
        "切点音量变化": jumps,
        "请回听": [
            f"{row['切点秒']:.2f} 秒 {row['前段']} → {row['后段']}（{row['场景']}）音量变化 "
            f"{row['音量变化 dB']:+.1f} dB：用耳朵听，是有意的冲击还是接缝跳了一下"
            for row in jumps if abs(row.get("音量变化 dB", 0.0)) > CUT_LEVEL_NOTICE
        ],
    }


def _frame_report(
    frames: Optional[Sequence[bytes]],
    fps: float,
    cuts: Sequence[Cut],
    spans: Optional[Sequence[float]],
    scenes: Sequence[Optional[tuple[str, ...]]],
) -> dict[str, Any]:
    """Luma jumps at cuts and suspect frames, with what to look at. Nothing here blocks."""

    if frames is None or not fps:
        reason = "未测（读不出成片的逐帧画面）"
        return {"切点亮度变化": reason, "疑似坏帧": reason}
    notes: list[str] = []
    report: dict[str, Any] = {}
    if spans is None:
        report["切点亮度变化"] = "未测（分段缺失，无法换算切点时间）"
        entrances: list[float] = []
    else:
        jumps = _cut_jumps([sum(frame) / len(frame) for frame in frames], fps, cuts, spans, scenes)
        report["切点亮度变化"] = jumps
        notes.extend(
            f"{row['切点秒']:.2f} 秒 {row['前段']} → {row['后段']}（{row['场景']}）亮度变化 "
            f"{row['亮度变化']:+.1f}：看是否像闪了一下"
            for row in jumps if abs(row["亮度变化"]) > CUT_JUMP_NOTICE
        )
        placed = _placed_layers(cuts, spans)
        entrances = [] if isinstance(placed, str) else [layer["start"] for layer in placed]
    suspects = []
    for index, before, after, across in _suspect_frames(frames):
        seconds = index / fps
        entering = any(0 <= seconds - start <= SCREEN_TEXT_ENTRANCE for start in entrances)
        suspects.append({
            "秒": round(seconds, 3), "帧": index,
            "与前帧差": round(before, 1), "与后帧差": round(after, 1), "前后帧互差": round(across, 1),
            "画面文字入场": entering,
        })
        notes.append(
            f"{seconds:.3f} 秒（第 {index} 帧）与前后两帧都不像："
            + ("画面文字正在入场，确认是入场效果" if entering else "逐帧看是否有错位或串入别的画面")
        )
    report["疑似坏帧"] = suspects
    report["请逐帧查看"] = notes
    return report


def _placed_layers(cuts: Sequence[Cut], spans: Sequence[float]) -> Union[list[dict[str, Any]], str]:
    """The screen text layers, or why they cannot be placed: verify reports, it does not stop."""

    try:
        return _screen_text_layers(cuts, spans)
    except EditError as error:
        return f"未测（{error}）"


def _placements_for_sampling(cuts: Sequence[Cut], spans: Optional[Sequence[float]]) -> dict[str, Any]:
    """Where the screen text and effects landed in the film, from the rendered segments.

    These are the frames and moments to sample; whether the text reads and the
    chime sits right is still for someone to look and listen.
    """

    if spans is None:
        reason = "未测（分段缺失，无法换算成片时间）"
        return {"画面文字落点": reason, "音效落点": reason}
    placed = _placed_layers(cuts, spans)
    return {
        "画面文字落点": placed if isinstance(placed, str) else [
            {
                "起": round(layer["start"], 2),
                "止": round(layer["end"], 2),
                "样式": next(
                    label for label, key in SCREEN_TEXT_STYLES.items()
                    if key == layer["style"] and CAPTION_SIDES.get(label) == layer["side"]
                ),
                "文字": SCREEN_TEXT_ITEM_SEPARATOR.join(item["text"] for item in layer["items"]),
            }
            for layer in placed
        ],
        "音效落点": _sound_placements(cuts, spans),
    }


def _sound_placements(cuts: Sequence[Cut], spans: Sequence[float]) -> list[dict[str, Any]]:
    return [
        {"起": round(start, 2), "止": round(start + duration, 2), "文件": written}
        for start, duration, written, *_ in _placed_sound_effects(cuts, spans)
    ]


def _bed_levels(
    ffmpeg: str, episode: Path, project_root: Path, cuts: Sequence[Cut], spans: Sequence[float],
    beds: Sequence[Placed],
) -> list[dict[str, Any]]:
    """How loud each bed is as laid, against the clips' own sound and the 配音 under it.

    Both are taken before the film's final gain, which moves them together.
    """

    names = ("配乐 LUFS", "同时段原声 LUFS", "低于原声 dB")
    film = episode / OUTPUT_DIRECTORY / "成片-未混音.mp4"
    heard = probe_audio(film) if film.is_file() else None
    if heard is None:
        return [dict.fromkeys(names, "未测（没有可读的 成片-未混音.mp4；先运行 render）") for _ in beds]
    rows: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as scratch:
        try:
            spoken = []
            for sound in (_placed_voices(cuts, _voice_sounds(episode, project_root, cuts), spans)
                          + _placed_clip_sounds(cuts, spans)):
                voice = _resolve_media(episode, project_root, sound.path)
                if voice is None:
                    raise EditError(f"素材不存在或不在项目目录内: {sound.path}")
                spoken.append(sound._replace(path=str(voice)))
            if spoken:
                mixed = Path(scratch) / "原声.mp4"
                _run(_sound_effect_command(ffmpeg, film, spoken, mixed))
                film = mixed
        except EditError as error:
            return [dict.fromkeys(names, f"未测（{error}）") for _ in beds]
        for bed in beds:
            media = _resolve_media(episode, project_root, bed.path)
            try:
                if media is None:
                    raise EditError(f"环境声文件不存在或不在项目目录内: {bed.path}")
                # In the film's own channel layout, which is how the mix hears it.
                music, _ = _measure_loudness(
                    ffmpeg, ["-stream_loop", "-1", "-i", str(media)],
                    [_placed_stages(bed), f"aformat=channel_layouts={heard[1]}"],
                )
                under, _ = _measure_loudness(ffmpeg, ["-i", str(film)], [
                    f"atrim=start={bed.start:.6f}:duration={bed.duration:.6f}", "asetpts=PTS-STARTPTS",
                ])
            except EditError as error:
                rows.append(dict.fromkeys(names, f"未测（{error}）"))
                continue
            rows.append(dict(zip(names, (
                round(music[0], 1) if music else "未测（这段铺底没有声音或太短）",
                round(under[0], 1) if under else "未测（这段原声没有声音或太短）",
                round(under[0] - music[0], 1) if music and under else "未测",
            ))))
    return rows


def _voice_placements(
    episode: Path, project_root: Path, cuts: Sequence[Cut], spans: Optional[Sequence[float]]
) -> Union[list[dict[str, Any]], str]:
    """Where each 「配音」 line is heard in the film, for listening back."""

    if spans is None:
        return "未测（分段缺失，无法换算成片时间）"
    try:
        sounds = _voice_sounds(episode, project_root, cuts)
    except EditError as error:
        return f"未测（{error}）"
    return [
        {"起": round(start, 2), "止": round(end, 2), "段": cut.cut_id, "文件": voice.path}
        for start, end, cut, voice in _voice_spans(cuts, sounds, spans)
    ]


def _matches_frame_size(delivery: Delivery, stream: dict[str, Any]) -> Any:
    if delivery.frame_size is None:
        return "未测（剪辑单没有声明画幅）"
    return (stream["width"], stream["height"]) == delivery.frame_size


def _matches_fps(delivery: Delivery, stream: dict[str, Any]) -> Any:
    if delivery.fps is None:
        return "未测（剪辑单没有声明帧率）"
    return abs(stream["fps"] - delivery.fps) < 0.05


def _last_json_object(text: str) -> Optional[dict[str, Any]]:
    """ffmpeg prints its own tail after the loudnorm block, so decode a prefix."""

    decoder = json.JSONDecoder()
    start = text.rfind("{")
    while start != -1:
        try:
            document, _ = decoder.raw_decode(text[start:].lstrip())
        except json.JSONDecodeError:
            start = text.rfind("{", 0, start)
            continue
        if isinstance(document, dict):
            return document
        start = text.rfind("{", 0, start)
    return None


def _run(command: Sequence[str]) -> None:
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise EditError(f"命令失败: {' '.join(command[:6])}…\n{result.stderr.strip()}")


def _emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False, allow_nan=False))


def _positive_int(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"必须是正整数: {raw!r}") from error
    if value < 1:
        raise argparse.ArgumentTypeError(f"必须大于等于 1: {raw!r}")
    return value


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="短剧剪辑：核对剪辑单、渲染成片、测量成片")
    parser.add_argument("command", choices=("inspect", "check", "render", "verify"))
    parser.add_argument(
        "targets", nargs="+", metavar="target",
        help="剧集/<EP> 目录；inspect 时为一个或多个视频素材",
    )
    parser.add_argument(
        "--out", type=Path, default=None,
        help="inspect 的拼图目录（默认写在第一个素材旁的「拉片」目录）",
    )
    parser.add_argument("--project-root", default=".", help="项目根目录（解析素材相对路径）")
    parser.add_argument(
        "--partial", action="store_true",
        help="局部试剪：未采用的上游镜头移入提醒，不阻断检查或渲染",
    )
    parser.add_argument(
        "--plan-only", action="store_true",
        help=(
            "投产前纸面预检（仅用于 check）：仍严格校验算术、上游 ID、剧本逐字字幕、"
            "画面文字、未采用镜头与路径安全，仅将尚未生成的本地素材降为提醒"
        ),
    )
    parser.add_argument("--no-subtitles", action="store_true", help="render 时不烧字幕")
    parser.add_argument(
        "--subtitles", choices=SUBTITLE_RENDERERS, default="ffmpeg",
        help="字幕渲染方式：ffmpeg（默认，无外部依赖）或 remotion（需先安装，排版更好）",
    )
    parser.add_argument(
        "--screen-text-mode", choices=SCREEN_TEXT_MODES, default="auto",
        help=(
            "画面文字渲染方式：auto（默认，复杂面板走 Remotion，无 Remotion 时纯字卡自动回退 ffmpeg ASS）、"
            "remotion（强制走 Remotion）、ffmpeg（纯字卡直出，无需 Node/Remotion）、"
            "off（跳过画面文字叠层，仍正常烧录字幕与导出成片）"
        ),
    )
    parser.add_argument(
        "--remotion-workspace", type=Path, default=DEFAULT_REMOTION_WORKSPACE,
        help=f"Remotion 运行工作区（默认 {DEFAULT_REMOTION_WORKSPACE}），必须在项目之外",
    )
    parser.add_argument(
        "--remotion-concurrency", type=_positive_int, default=DEFAULT_REMOTION_CONCURRENCY,
        help=(
            f"Remotion 的并发无头浏览器数（默认 {DEFAULT_REMOTION_CONCURRENCY}）。"
            "每个都持有一整帧，调高很容易把内存吃满"
        ),
    )
    parser.add_argument(
        "--overlay-renderer", default=None,
        help=(
            "可选外部透明叠层渲染命令：写入 叠层.props.json（含 width/height/fps/cues/layers）"
            "并调用外部命令输出透明叠层视频，留空则沿用内置 Remotion / ffmpeg 路线"
        ),
    )
    arguments = parser.parse_args(argv)

    if arguments.command != "inspect" and len(arguments.targets) != 1:
        parser.error(f"{arguments.command} 一次只处理一个剧集目录")
    episode = Path(arguments.targets[0]).resolve()
    project_root = Path(arguments.project_root).resolve()
    try:
        if arguments.command == "inspect":
            sheets = (arguments.out or episode.parent / "拉片").resolve()
            stems = [Path(target).stem for target in arguments.targets]
            if len(set(stems)) != len(stems):
                raise EditError("inspect 的素材不能同名：拼图按文件名保存，会互相覆盖")
            _emit({"素材": [inspect_clip(Path(target).resolve(), sheets)
                            for target in arguments.targets]})
            return 0
        if arguments.plan_only and arguments.command != "check":
            raise EditError(
                "--plan-only 仅用于 check 命令的投产前纸面预检，不能用于 render 或 verify"
            )
        listing = episode / CUT_LIST_NAME
        # Hashed before it is read: an edit in between then shows as a change.
        listing_sha256 = _sha256(listing) if listing.is_file() else None
        delivery, cuts, unused = parse_cut_list(listing)
        if arguments.command == "check":
            findings, notices = _inspect_cuts(
                episode, cuts, project_root,
                probe=_which("ffprobe") is not None, unused=unused, delivery=delivery,
                listen=_which("ffmpeg") is not None,
                partial=arguments.partial,
                plan_only=arguments.plan_only,
            )
            payload: dict[str, Any] = {
                "段数": len(cuts),
                "各段时长之和": round(sum(cut.end - cut.start for cut in cuts), 2),
                "目标时长": delivery.target_seconds,
                "未采用镜头": unused,
                "findings": findings,
            }
            if arguments.plan_only:
                payload["模式"] = "plan-only"
            if notices:
                payload["提醒"] = notices
            unmeasured = []
            if arguments.plan_only and any("尚未生成（--plan-only 纸面预检）" in item for item in notices):
                unmeasured.append("尚未生成素材的画幅、帧率、实际时长与配音有声区间（--plan-only 纸面预检）")
            if _which("ffprobe") is None:
                unmeasured.append("区间是否超过素材实际时长（PATH 上没有 ffprobe）")
            if _which("ffmpeg") is None and any(cut.voices for cut in cuts):
                unmeasured.append("配音是否越过成片结尾、是否互相重叠（PATH 上没有 ffmpeg）")
            if unmeasured:
                payload["未测"] = unmeasured
            _emit(payload)
            return 1 if findings else 0
        if arguments.command == "render":
            findings, notices = _inspect_cuts(
                episode, cuts, project_root,
                probe=True, unused=unused, delivery=delivery,
                listen=True, partial=arguments.partial,
            )
            if findings:
                failed: dict[str, Any] = {"findings": findings, "已渲染": False}
                if notices:
                    failed["提醒"] = notices
                _emit(failed)
                return 1
            result = render(
                episode, project_root, cuts, delivery,
                burn_subtitles=delivery.burn_subtitles and not arguments.no_subtitles,
                renderer=arguments.subtitles,
                screen_text_mode=arguments.screen_text_mode,
                remotion_workspace=arguments.remotion_workspace,
                remotion_concurrency=arguments.remotion_concurrency,
                overlay_renderer=arguments.overlay_renderer,
                partial=arguments.partial,
                cut_list_sha256=listing_sha256,
            )
            combined_notices = [*notices, *result.get("提醒", ())]
            if combined_notices:
                result["提醒"] = combined_notices
            _emit(result)
            return 0
        _emit(verify(episode, cuts, delivery, project_root))
        return 0
    except EditError as error:
        print(str(error), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
