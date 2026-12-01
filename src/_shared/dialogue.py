"""Dialogue grammar of 剧本.md, vendored into standalone skill scripts.

Source of truth for `tools/sync_shared.py`. Do not import this module directly
from `skills/*/scripts/*.py` (skills must remain self-contained standalone
units); instead run `python3 tools/sync_shared.py --write` to sync the marked
region into each consumer script.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Iterable, Optional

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
