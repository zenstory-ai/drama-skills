#!/usr/bin/env python3
"""Validate the executable cross-document contract of one creator-first episode."""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import unicodedata
from pathlib import Path, PurePosixPath
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple, Optional


MINIMUM_PYTHON = (3, 9)
if sys.version_info < MINIMUM_PYTHON:
    raise SystemExit(
        "creator_markdown_check.py requires Python {}.{}, running {}.{}".format(
            *MINIMUM_PYTHON, sys.version_info.major, sys.version_info.minor
        )
    )


# BEGIN SHARED: ref_slots
# A creator types slot punctuation in either width and with loose spacing:
# `REF-A(顺序:1)·a.png 《名》(用途:外貌; 控制:脸; 不得控制:衣服)`. Every reader of
# 输入参考图 / 参考 / 参考音频 rewrites the fixed punctuation to its canonical
# form first, so the cross-document checker and the production stage accept
# exactly the same declarations. Paths, names and scope text are left as written.
_SLOT_HEAD_PUNCTUATION_RE = re.compile(
    r"((?:REF|PLAN)-[A-Za-z0-9][A-Za-z0-9-]*)[ \t]*[（(][ \t]*顺序[ \t]*[：:][ \t]*"
    r"([1-9][0-9]*)[ \t]*[）)][ \t]*[·・][ \t]*",
    re.IGNORECASE,
)
# A scope key is recognised only where a field starts: at the opening of the
# bracket or right after a top-level ；/; separator. A key word inside a value
# -- `控制：角色：林晚的脸型` -- and anything inside a value's own brackets --
# `控制：脸型(不含妆容; 发型)` -- is value text and is never rewritten.
_SLOT_SCOPE_KEY_RE = re.compile(r"[ \t]*(用途|角色|不得控制|控制)[ \t]*[：:][ \t]*")
_SLOT_NAME_GAP_RE = re.compile(r"[ \t]+《")
_SLOT_JOIN_RE = re.compile(r"[ \t]*[；;][ \t]*(?=(?:REF|PLAN)-[A-Za-z0-9])", re.IGNORECASE)
_OPENERS = {"（": "）", "(": ")"}
# One scope value: plain text, or a bracketed note of either width inside it.
# The scope's own closing bracket is the one that balances its opening one.
SCOPE_VALUE = r"(?:[^；（）()\n]|（[^（）()\n]*）|\([^（）()\n]*\))+"


def _closing_bracket(text: str, start: int) -> int | None:
    """Index of the bracket that balances the one at ``start``, on the same line."""
    depth = 0
    for index in range(start, len(text)):
        ch = text[index]
        if ch == "\n":
            return None
        if ch in _OPENERS:
            depth += 1
        elif ch in {"）", ")"}:
            depth -= 1
            if depth == 0:
                return index
    return None


def _canonical_scope(inner: str) -> str | None:
    """`用途:外貌; 控制:脸型(不含妆容)` -> `用途：外貌；控制：脸型(不含妆容)`, or None."""
    chunks: list[str] = []
    depth = 0
    begin = 0
    for index, ch in enumerate(inner):
        if ch in _OPENERS:
            depth += 1
        elif ch in {"）", ")"}:
            depth -= 1
        elif ch in {"；", ";"} and depth == 0:
            chunks.append(inner[begin:index])
            begin = index + 1
    chunks.append(inner[begin:])
    fields: list[list[str]] = []
    for chunk in chunks:
        key = _SLOT_SCOPE_KEY_RE.match(chunk)
        if key is not None:
            fields.append([key.group(1), chunk[key.end():]])
        elif fields:
            fields[-1][1] += ";" + chunk
        else:
            return None
    return "；".join(name + "：" + text.strip(" \t") for name, text in fields)


def canonical_slot_punctuation(value: str) -> str:
    """`REF-A(顺序:1)・ a.png 《名》(控制:脸; 不得控制:衣服)` -> the fullwidth form."""

    def head(match: re.Match[str]) -> str:
        return f"{match.group(1)}（顺序：{match.group(2)}）· "

    value = _SLOT_NAME_GAP_RE.sub("《", _SLOT_HEAD_PUNCTUATION_RE.sub(head, value))
    out: list[str] = []
    cursor = 0
    while True:
        name_end = value.find("》", cursor)
        if name_end == -1:
            out.append(value[cursor:])
            break
        opening = name_end + 1
        while opening < len(value) and value[opening] in " \t":
            opening += 1
        closing = (
            _closing_bracket(value, opening)
            if opening < len(value) and value[opening] in _OPENERS
            else None
        )
        scope = None if closing is None else _canonical_scope(value[opening + 1 : closing])
        if closing is None or scope is None:
            out.append(value[cursor : name_end + 1])
            cursor = name_end + 1
            continue
        out.append(value[cursor : name_end + 1] + "（" + scope + "）")
        cursor = closing + 1
    return _SLOT_JOIN_RE.sub("；", "".join(out))

# The empty and pending forms of 输入参考图 / 参考. Every reader asks these
# same questions, so `无(文生视频)` or `无(待补参考图：…)` cannot be text-to-video
# for one stage and a broken declaration for the next.
_NONE_BRACKETS = {"（": "）", "(": ")"}
_PENDING_SUFFIX_RE = re.compile(r"[ \t]*[；;][ \t]*待补参考图[：:][^；;。\n]+。?$")


def _mentions_slot(value: str) -> bool:
    folded = value.casefold()
    return "ref-" in folded or "plan-" in folded


def _balanced(text: str) -> bool:
    stack: list[str] = []
    for ch in text:
        if ch in _NONE_BRACKETS:
            stack.append(_NONE_BRACKETS[ch])
        elif ch in {"）", ")"} and (not stack or stack.pop() != ch):
            return False
    return not stack


def none_note(value: str) -> str | None:
    """`无` -> "", `无（备注）` / `无(备注)` -> 备注, anything else -> None.

    One bracket pair of either width wraps the whole note; brackets inside
    the note must balance (「许棠人物图（IMG-...）」), and a note that names a
    slot is a declaration, not an empty value.
    """
    plain = value.strip()
    if plain.endswith("。"):
        plain = plain[:-1].rstrip()
    if _mentions_slot(plain):
        return None
    if plain == "无":
        return ""
    if len(plain) < 4 or plain[0] != "无" or _NONE_BRACKETS.get(plain[1]) != plain[-1]:
        return None
    note = plain[2:-1]
    return note if note.strip() and _balanced(note) else None


def is_text_to_video(value: str) -> bool:
    """`无` or `无（文生视频）` in either bracket width."""
    return none_note(value) in {"", "文生视频"}


def has_pending_references(value: str) -> bool:
    """`无（待补参考图…）`, or real slots followed by `；待补参考图：…`."""
    stripped = value.strip()
    if stripped.startswith(("无（待补参考图", "无(待补参考图")):
        return True
    return bool(_PENDING_SUFFIX_RE.search(stripped))


def strip_pending_suffix(value: str) -> str:
    """The declaration without its trailing `；待补参考图：…` gap list."""
    return _PENDING_SUFFIX_RE.sub("", value.strip()).rstrip()


def is_no_external_reference(value: str) -> bool:
    """An image prompt's 参考 that sends no picture: `无`, `无外部参考`, a note, a remark."""
    stripped = value.strip()
    if _mentions_slot(stripped) or "待补参考图" in stripped:
        return False
    if stripped.endswith("。"):
        stripped = stripped[:-1].rstrip()
    # The head ends at the first `；` outside brackets; a remark may follow it.
    depth = 0
    head = stripped
    for index, ch in enumerate(stripped):
        if ch in _NONE_BRACKETS:
            depth += 1
        elif ch in {"）", ")"} and depth > 0:
            depth -= 1
        elif ch in {"；", ";"} and depth == 0:
            head = stripped[:index].rstrip()
            break
    for prefix in ("无外部参考", "无"):
        if head.startswith(prefix):
            rest = head[len(prefix):]
            # The note follows the same rule as `none_note`: one bracket pair of
            # either width, brackets inside it balanced.
            return rest == "" or none_note("无" + rest) not in (None, "")
    return False


BOARD_IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_BOARD_IMG_STEM_RE = re.compile(r"^IMG-[A-Z0-9-]+$")


def find_rendered_board_images(
    episode_dir: Path, project_root: Path
) -> dict[str, str]:
    """Map uppercase `IMG-...` stems to project-relative POSIX image paths under `制作成果/`.

    Walks `episode_dir / "制作成果"` without following symlinks, keeping only
    regular image files whose resolved paths remain inside `project_root`.
    """
    outputs_dir = episode_dir / "制作成果"
    if outputs_dir.is_symlink() or not outputs_dir.is_dir():
        return {}
    try:
        resolved_root = project_root.resolve()
        resolved_outputs = outputs_dir.resolve()
    except OSError:
        return {}
    if resolved_outputs != resolved_root and resolved_root not in resolved_outputs.parents:
        return {}
    found: dict[str, str] = {}
    pending: list[Path] = [outputs_dir]
    while pending:
        current = pending.pop()
        try:
            children = sorted(current.iterdir(), key=lambda item: item.name)
        except OSError:
            continue
        for child in children:
            if child.is_symlink():
                continue
            if child.is_dir():
                pending.append(child)
                continue
            if not child.is_file():
                continue
            if child.suffix.casefold() not in BOARD_IMAGE_SUFFIXES:
                continue
            stem_upper = child.stem.upper()
            if _BOARD_IMG_STEM_RE.fullmatch(stem_upper) is None:
                continue
            try:
                resolved = child.resolve()
                if resolved != resolved_root and resolved_root not in resolved.parents:
                    continue
                rel_path = resolved.relative_to(resolved_root).as_posix()
            except (OSError, ValueError):
                continue
            existing = found.get(stem_upper)
            if existing is None or rel_path < existing:
                found[stem_upper] = rel_path
    return found
# END SHARED: ref_slots


REQUIRED_DOCUMENTS = (
    "剧本.md",
    "视觉设定.md",
    "图片提示词.md",
    "分镜.md",
    "视频提示词.md",
)
# Where an ID written at the start of a heading ends. Python's `\b` treats a
# CJK character as a word character, so `## SHOT-EP001-001\u955c\u5934` would backtrack
# to `SHOT-EP001-` under `\b`; the ID has to stop at whitespace, `\u00b7` or the end.
ID_END = r"(?=[ \t\u3000\u00b7]|$)"
SECTION_RE = re.compile(
    r"^##[ \t\u3000]+((?:IMG|SHOT|MOTION|GROUP|MUSIC)-[A-Z0-9-]+)" + ID_END, re.MULTILINE
)
# `## <ID> \u00b7 <\u6807\u9898>`: spaces around `\u00b7` are optional, the same as a scene
# heading (`screenplay-format.md`). One grammar for every titled entry.
TITLE_SEPARATOR = r"[ \t\u3000]*\u00b7[ \t\u3000]*"


def _titled_headings(document: str, kind: str) -> tuple[list[str], list[tuple[str, str]]]:
    """Every `## <kind>-...` heading id, and the (id, title) pairs that carry a title."""
    ids = re.findall(
        rf"^##[ \t\u3000]+({kind}-[A-Z0-9-]+){ID_END}", document, re.MULTILINE
    )
    titled = re.findall(
        rf"^##[ \t\u3000]+({kind}-[A-Z0-9-]+){TITLE_SEPARATOR}([^\n]*?)[ \t\u3000]*$",
        document,
        re.MULTILINE,
    )
    return ids, [(entry_id, title) for entry_id, title in titled if title.strip()]


# Owners of findings about a whole document rather than one entry in it.
WHOLE_DOCUMENT_OWNERS = frozenset({"分镜.md", "视频提示词.md", "分镜.md/视频提示词.md"})


ENTRY_ID_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9-])(?:IMG|SHOT|MOTION|GROUP|MUSIC)-[A-Z0-9]+(?:-[A-Z0-9]+)*(?![A-Za-z0-9-])"
)


def finding_owner(finding: str) -> str:
    """The entry id or document name a finding belongs to.

    Every finding this module emits is written `<owner>: <message>`, so the
    owner is the text before the first ": ".
    """
    owner, separator, _ = finding.partition(": ")
    return owner if separator else ""


def finding_subjects(finding: str) -> frozenset[str]:
    """The owner of a finding plus every entry id its message names.

    A group finding such as 「MOTION-…-001 已属于 GROUP-…-01」 is about the
    other group too. Entry ids are a fixed token grammar, so a reader can tell
    which entries a finding touches without interpreting the sentence.
    """
    owner = finding_owner(finding)
    message = finding.partition(": ")[2] if owner else finding
    return frozenset({owner, *ENTRY_ID_TOKEN_RE.findall(message)} - {""})


def _split_list(value: str) -> list[str]:
    """Items of a list written with \u3001 or a comma, stripped; empty items kept."""
    return [item.strip() for item in re.split(r"[、,，]", value)]
ANY_SECTION_RE = re.compile(r"^##[ \t\u3000]+", re.MULTILINE)
IMG_RE = re.compile(r"\b(IMG-[A-Z0-9-]+)《([^》]+)》（控制：([^）]+)）")
REF_SLOT_ID_PATTERN = r"REF-[A-Z0-9][A-Z0-9-]{0,79}"
PLAN_SLOT_ID_PATTERN = r"PLAN-[A-Z0-9][A-Z0-9-]{0,79}"
# 用途 is optional in the pattern on purpose: a declaration written before this
# field existed still parses, so the creator gets "REF 缺少用途" instead of the
# generic syntax error that gives no hint about what to add.
# The scope after 《名称》, on canonical punctuation: each value may carry its
# own bracketed note (`控制：脸型(不含妆容)`), the same SCOPE_VALUE the
# production stage reads.
_SCOPE = rf"（(?:用途：({SCOPE_VALUE})；)?控制：({SCOPE_VALUE})；不得控制：({SCOPE_VALUE})）"
REF_RE = re.compile(
    r"(" + REF_SLOT_ID_PATTERN + r")（顺序：([1-9]\d*)）· "
    r"([^；\n]+?\.(?i:png|jpe?g|webp))《([^》\n]+)》" + _SCOPE
)
# The same slot grammar, but the locator is a document entry instead of a file.
# A creator who generates in an external tool never has the file inside the
# project, and the copyable body only ever needed 顺序 and 用途 -- the path is a
# production input, not a prompt input. PLAN says "this picture does not exist
# here; attach it yourself in this order", which is a different claim from
# 「已有图片」 and from 「待补」.
PLAN_RE = re.compile(
    r"(" + PLAN_SLOT_ID_PATTERN + r")（顺序：([1-9]\d*)）· "
    r"((?:IMG|SHOT)-[A-Z0-9-]+)《([^》\n]+)》" + _SCOPE
)
MALFORMED_SLOT_ID_RE = re.compile(
    r"(?:(?i:ref|plan)-[A-Za-z0-9-]*[a-z][A-Za-z0-9-]*|(?:REF|PLAN)-[A-Z0-9-]{81,})（顺序："
)
# One picture takes one slot, and its 用途 names the slot's main job (a second
# job goes in 控制, per references/reference-roles.md). That single purpose is
# what makes a slot translatable into a provider role, so the vocabulary is
# closed rather than free prose.
REF_PURPOSES = (
    "外貌",
    "造型状态",
    "空间布局",
    "构图",
    "尺度",
    "效果",
    "起始帧",
    "结束帧",
    "主体",
    "风格",
)
# A character's voice travels on its own line, `- 参考音频：`, never inside
# 输入参考图: the picture slots number `@图片N`/`<Picture N>`/`图N` and the audio
# slots number `@音频N`/`<Audio N>`/`音频N`, each from 1, so mixing them in one
# field would renumber every picture after the first voice.
def _normalize_text(text: str) -> str:
    """Strip a leading UTF-8 BOM and normalize CRLF/CR line endings to LF."""
    if text.startswith("\ufeff"):
        text = text[1:]
    if "\r" in text:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text


def _emph_key(label: str) -> str:
    escaped = re.escape(label)
    return (
        rf"(?:\*\*\*{escaped}\*\*\*|___{escaped}___"
        rf"|\*\*{escaped}\*\*|__{escaped}__"
        rf"|\*{escaped}\*|_{escaped}_|{escaped})"
    )


def _emph_field_head(label: str) -> str:
    escaped = re.escape(label)
    ws = r"[ \t\u3000]*"
    return (
        rf"(?:{_emph_key(label)}{ws}[：:]"
        rf"|\*\*\*{escaped}{ws}[：:]{ws}\*\*\*"
        rf"|___{escaped}{ws}[：:]{ws}___"
        rf"|\*\*{escaped}{ws}[：:]{ws}\*\*"
        rf"|__{escaped}{ws}[：:]{ws}__"
        rf"|\*{escaped}{ws}[：:]{ws}\*"
        rf"|_{escaped}{ws}[：:]{ws}_)"
    )


_EMPH_MARKERS = ("***", "___", "**", "__", "*", "_")


def _strip_key_emphasis(key: str) -> str:
    stripped = re.sub(r"[ \t\u3000]*[：:]$", "", key.strip()).strip()
    peeled = False
    changed = True
    while changed:
        changed = False
        for marker in _EMPH_MARKERS:
            if (
                len(stripped) > 2 * len(marker)
                and stripped.startswith(marker)
                and stripped.endswith(marker)
            ):
                inner = stripped[len(marker) : -len(marker)]
                if marker[0] not in inner:
                    stripped = inner.strip()
                    peeled = True
                    changed = True
                    break
    if peeled:
        stripped = re.sub(r"[ \t\u3000]*[：:]$", "", stripped).strip()
    return stripped


_FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})([^\r\n]*)\r?$", re.MULTILINE)
_COPYABLE_BLOCK_RE = re.compile(
    r"^###[ \t\u3000]+(?:可复制提示词|首帧提示词|尾帧提示词)[ \t\u3000]*\r?$",
    re.MULTILINE,
)
_COPYABLE_END_RE = re.compile(r"^#{1,6}[ \t\u3000]+", re.MULTILINE)
_INLINE_TICK_RE = re.compile(r"`+")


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


def _scan_html_comments(
    text: str, *, preserve_copyable: bool = False
) -> tuple[str, bool]:
    """Strip HTML comments outside protected Markdown spans while keeping line numbers.

    Returns ``(stripped_text, has_unclosed_comment)``. Single-line backtick code
    spans, fenced code blocks, and (when ``preserve_copyable`` is True) copyable
    prompt blocks protect literal ``<!--`` from starting a comment.
    """
    text = _normalize_text(text)
    if "<!--" not in text:
        return text, False
    out: list[str] = []
    pos = 0
    length = len(text)
    unclosed = False
    while pos < length:
        comment_idx = text.find("<!--", pos)
        if comment_idx == -1:
            out.append(text[pos:])
            break
        candidates: list[tuple[int, str, object]] = []
        fence = _FENCE_OPEN_RE.search(text, pos)
        while (
            fence is not None
            and fence.start() <= comment_idx
            and fence.group(1)[0] == "`"
            and "`" in fence.group(2)
        ):
            fence = _FENCE_OPEN_RE.search(text, fence.end())
        if fence is not None and fence.start() <= comment_idx:
            candidates.append((fence.start(), "fence", fence))
        if preserve_copyable:
            copy_block = _COPYABLE_BLOCK_RE.search(text, pos)
            if copy_block is not None and copy_block.start() <= comment_idx:
                candidates.append((copy_block.start(), "copy", copy_block))
        tick = _INLINE_TICK_RE.search(text, pos)
        if tick is not None and tick.start() <= comment_idx:
            candidates.append((tick.start(), "tick", tick))
        if candidates:
            # At identical start offsets, block fences beat inline backtick runs.
            priority = {"fence": 0, "copy": 1, "tick": 2}
            candidates.sort(key=lambda item: (item[0], priority[item[1]]))
            kind = candidates[0][1]
            token = candidates[0][2]
            if kind == "fence":
                assert isinstance(token, re.Match)
                marker = token.group(1)
                after_open = text.find("\n", token.end())
                if after_open == -1:
                    protected_end = length
                else:
                    close_re = re.compile(
                        rf"^[ \t]{{0,3}}{re.escape(marker[0])}{{{len(marker)},}}[ \t]*\r?$",
                        re.MULTILINE,
                    )
                    close = close_re.search(text, after_open + 1)
                    protected_end = length if close is None else close.end()
                out.append(text[pos:protected_end])
                pos = protected_end
                continue
            if kind == "copy":
                assert isinstance(token, re.Match)
                protected_end = _copyable_protected_end(text, token.end())
                out.append(text[pos:protected_end])
                pos = protected_end
                continue
            assert isinstance(token, re.Match)
            run_len = len(token.group(0))
            line_end = text.find("\n", token.end())
            if line_end == -1:
                line_end = length
            close_tick_re = re.compile(rf"(?<!`){'`' * run_len}(?!`)")
            close_tick = close_tick_re.search(text, token.end(), line_end)
            if close_tick is not None:
                out.append(text[pos : close_tick.end()])
                pos = close_tick.end()
            else:
                out.append(text[pos : token.end()])
                pos = token.end()
            continue
        out.append(text[pos:comment_idx])
        close_comment = text.find("-->", comment_idx + 4)
        if close_comment == -1:
            out.append("\n" * text[comment_idx:].count("\n"))
            unclosed = True
            pos = length
            break
        comment_end = close_comment + 3
        out.append("\n" * text[comment_idx:comment_end].count("\n"))
        pos = comment_end
    return "".join(out), unclosed


def _strip_html_comments(text: str, *, preserve_copyable: bool = False) -> str:
    """Strip HTML comments outside Markdown fences while keeping line numbers."""
    stripped, _ = _scan_html_comments(text, preserve_copyable=preserve_copyable)
    return stripped


AUDIO_SUFFIXES = ("wav", "mp3", "m4a", "aac", "flac", "opus")
AUDIO_REF_RE = re.compile(
    r"(" + REF_SLOT_ID_PATTERN + r")（顺序：([1-9]\d*)）· "
    r"([^；\n]+?\.(?i:" + "|".join(AUDIO_SUFFIXES) + r"))《([^》\n]+)》"
    rf"（用途：({SCOPE_VALUE})；角色：({SCOPE_VALUE})；控制：({SCOPE_VALUE})；不得控制：({SCOPE_VALUE})）"
)
AUDIO_PURPOSE = "音色"
AUDIO_SYNTAX = (
    "REF-<槽位>（顺序：<n>）· <音频路径>《<名称>》"
    "（用途：音色；角色：<人物名>；控制：<范围>；不得控制：<范围>）"
)
# An audio file or 用途：音色 in a picture field is a voice binding written in
# the wrong place; the generic "broken REF syntax" would not say where it goes.
AUDIO_IN_IMAGE_FIELD_RE = re.compile(
    r"\.(?:" + "|".join(AUDIO_SUFFIXES) + r")《|用途：音色", re.IGNORECASE
)
# Where 《视觉设定.md》 records a character's accepted voice reference: one
# line under that 人物 entry, path first.
VOICE_RECORD_RE = re.compile(
    rf"^[ \t\u3000]*[-*+][ \t\u3000]*{_emph_field_head('声音参考')}[ \t\u3000]*(.*)$",
    re.MULTILINE,
)
# Same filename rule as the binding's locator (`[^；\n]+?`), so any path a
# 参考音频 slot may name can also be the recorded one -- spaces included.
VOICE_RECORD_PATH_RE = re.compile(
    r"([^（；\n]+?\.(?:" + "|".join(AUDIO_SUFFIXES) + r"))(?=（|$)", re.IGNORECASE
)
# Clock-like keys (`07:30`) never start an emphasised field name either.
_NOT_CLOCK_PREFIX = r"(?!\d{1,2}[:：]\d{2}(?:\D|$))"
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
# `EP001-SC001` is the documented shape, but a project that scopes ids by season
# writes `S01-EP001-SC001`. Both are one stable scene id, so the pattern takes
# any hyphenated prefix rather than exactly one segment.
SLOT_HEAD_RE = re.compile(
    r"(?:REF|PLAN)-[A-Za-z0-9][A-Za-z0-9-]*（顺序：", re.IGNORECASE
)
SCENE_ID_PATTERN = r"(?:[A-Za-z0-9]+-)+SC[0-9]+"
SCENE_HEADING_RE = re.compile(
    r"^##[ \t\u3000]+(" + SCENE_ID_PATTERN + r")" + ID_END, re.MULTILINE
)
FULL_SCENE_HEADING_RE = re.compile(
    r"^##[ \t\u3000]+(?P<scene>(?:[A-Za-z0-9]+-)*?EP(?:[0-9]{3}|[1-9][0-9]{3,})-SC(?:[0-9]{3}|[1-9][0-9]{3,}))"
    r"(?:[ \t\u3000]+|[ \t\u3000]*·[ \t\u3000]*)(?P<space>内外|内|外)"
    r"[ \t\u3000]*·[ \t\u3000]*(?P<location>[^·\r\n]+?)"
    r"[ \t\u3000]*·[ \t\u3000]*(?P<time>[^·\r\n]+?)[ \t\u3000]*\r?$",
    re.MULTILINE,
)
SCENE_LINE_CANDIDATE_RE = re.compile(
    r"^##(?![#])[^\r\n]*$", re.MULTILINE
)
BLOCKING_LINE_RE = re.compile(
    r"^#{2,4}[ \t\u3000]*场景站位(?![ \t\u3000]*$)[^\r\n]*$", re.MULTILINE
)
BLOCKING_HEADING_RE = re.compile(
    r"^##[ \t\u3000]+场景站位[ \t\u3000]*·[ \t\u3000]*("
    + SCENE_ID_PATTERN
    + r")[ \t\u3000]*·[ \t\u3000]*([^\r\n]+?)[ \t\u3000]*\r?$",
    re.MULTILINE,
)
SCENE_ID_RE = re.compile(SCENE_ID_PATTERN)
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
# The scene ids a 来源 field opens with: one id, or several joined by 、/，.
LEADING_SCENES_RE = LEADING_SOURCE_SCENES_RE
# A quoted span of the source line, 「…」, 『…』, “…” or "...".
QUOTE_RE = re.compile(r"「[^」]*」|『[^』]*』|“[^”]*”|\"[^\"]*\"")
# A scene the storyboard decided not to film. SHT-01 has always allowed the
# omission and always required a reason; without a place to write it the
# omission and an oversight look identical in the finished document.
UNFILMED_LINE_RE = re.compile(
    rf"^[ \t\u3000]*[-*+][ \t\u3000]*{_emph_field_head('未拍场次')}[ \t\u3000]*(.*)$",
    re.MULTILINE,
)
UNFILMED_ENTRY_RE = re.compile(
    r"(" + SCENE_ID_PATTERN + r")（理由：([^）\n]+)）"
)
EXPLICIT_TEXT_TO_VIDEO = "无（文生视频）"
VISUAL_CATEGORIES = ("人物", "造型", "地点", "道具")
# A malformed entry always tries to name something; a heading that is only the
# category word is a section divider ("## 人物"), and rejecting it left the
# document with no way to group entries at all.
VISUAL_SETTING_LINE_RE = re.compile(
    r"^#{2,4}[ \t　]*(?:"
    + "|".join(VISUAL_CATEGORIES)
    + r")(?![ \t　]*$)[^\n]*$",
    re.MULTILINE,
)
VISUAL_SETTING_HEADING_RE = re.compile(
    r"^##[ \t\u3000]+(" + "|".join(VISUAL_CATEGORIES) + r")" + TITLE_SEPARATOR
    + r"(.+?)[ \t\u3000]*$",
    re.MULTILINE,
)
# Any other `## <word> · <name>` heading, so an 出场设定 entry that fails to
# resolve can say "the entry is there, the section word is not one of the four"
# instead of blaming the storyboard for a `视觉设定.md` problem.
OTHER_SETTING_HEADING_RE = re.compile(
    r"^##[ \t\u3000]+([^\n·]+?)" + TITLE_SEPARATOR + r"(.+?)[ \t\u3000]*$", re.MULTILINE
)
# 提示词名称 is the one field the coverage check depends on, so — like a
# continuity lock — anything that looks like it has to parse rather than
# silently drop out.
# Anchored at the start of the line so a sentence that merely mentions the
# field is prose, not a malformed declaration.
SCREEN_NAME_LINE_RE = re.compile(
    r"^[ \t\u3000]*(?:[-+][ \t\u3000]*|\*[ \t\u3000]+)?[*_]*提示词名称[*_]*[ \t\u3000]*[：:][^\r\n]*$",
    re.MULTILINE,
)
SCREEN_NAME_RE = re.compile(
    rf"^[ \t\u3000]*[-*+][ \t\u3000]*{_emph_field_head('提示词名称')}[ \t\u3000]*(.+)$",
    re.MULTILINE,
)
ROLE_VOICE_LINE_RE = re.compile(
    r"^[ \t\u3000]*(?:[-+][ \t\u3000]*|\*[ \t\u3000]+)?[*_]*角色声线[*_]*[ \t\u3000]*[：:][^\r\n]*$",
    re.MULTILINE,
)
ROLE_VOICE_RE = re.compile(
    rf"^[ \t\u3000]*[-*+][ \t\u3000]*{_emph_field_head('角色声线')}[ \t\u3000]*(.+)$",
    re.MULTILINE,
)
VISUAL_BASIS_PREFIX = "《视觉设定.md》·"
VISUAL_BASIS_ENTRY_RE = re.compile(
    r"(" + "|".join(VISUAL_CATEGORIES) + r")「([^」\n]+)」（控制：([^）\n]+)）"
)
# A subject a keyframe names but does not show — an owner's abandoned bag, a
# name on a screen, a homonym of an entry name. SHT-22 excludes these from
# coverage, so the field needs a way to say so instead of forcing the creator
# to declare an absent subject as present.
OFFSCREEN_PREFIX = "；画外："
OFFSCREEN_ENTRY_RE = re.compile(
    r"(" + "|".join(VISUAL_CATEGORIES) + r")「([^」\n]+)」"
)
# A declared lock must never become a no-op. Anything that *looks* like a lock
# line -- any list marker, any leading whitespace -- is captured here and then
# has to parse, so a creator who indents the bullet under 外观特征 gets an error
# instead of silent non-enforcement.
IN_FRAME_SCOPE = "入画"
LOCK_LINE_RE = re.compile(
    r"^[ \t\u3000]*(?:[-+][ \t\u3000]*|\*[ \t\u3000]+|\*(?![ \t\u3000]))[*_]*连戏锁[*_]*[ \t\u3000]*[：:][^\r\n]*$",
    re.MULTILINE,
)
LOCK_RE = re.compile(
    rf"^[ \t\u3000]*[-*+][ \t\u3000]*{_emph_field_head('连戏锁')}[ \t\u3000]*(LOCK-[A-Z0-9-]+)《([^》\n]+)》"
    r"（镜头：([^；）\n]+)"
    r"(?:；图片提示词项：([^；）\n]+))?）"
    r"· 锁定词：(.+)$"
)


ID_HEADING_START_RE = re.compile(
    r"^##[ \t\u3000]+((?:IMG|SHOT|MOTION|GROUP|MUSIC)-[A-Z0-9-]*)([^\n]*)$", re.MULTILINE
)


def _glued_id_headings(document: str, name: str, errors: list[str]) -> None:
    """`## SHOT-EP001-001镜头 · …`: the ID runs into the title and is not read."""
    for match in ID_HEADING_START_RE.finditer(document):
        rest = match.group(2)
        if rest and rest[0] not in " \t\u3000·":
            errors.append(
                f"{name}: 标题里的 ID 后面要空一格或接 ·，否则读不出 ID: {_excerpt(match.group(0))}"
            )


def _sections(document: str, kind: str) -> dict[str, str]:
    """Each `## <kind>-...` entry, running up to the next second-level heading.

    The entry stops at *any* `## ` heading, not only the next entry of its own
    kind: a report or a delivery group written after the last shot would
    otherwise be read as that shot's fields.
    """
    document = _normalize_text(document)
    headings = [match.start() for match in ANY_SECTION_RE.finditer(document)]
    sections: dict[str, str] = {}
    for match in SECTION_RE.finditer(document):
        if not match.group(1).startswith(f"{kind}-"):
            continue
        end = next((start for start in headings if start > match.start()), None)
        sections.setdefault(match.group(1), document[match.start() : end])
    return sections


_PLAIN_KEY_CHARS = r"[^：:（()），,。；;\r\n]+?"
_STAR_KEY_CHARS = r"[^*：:（()），,。；;\r\n]+?"
_UNDER_KEY_CHARS = r"[^_：:（()），,。；;\r\n]+?"
_NOT_EMPH_CLOCK_PREFIX = (
    r"(?!\*{0,3}\d{1,2}[：:]\d{2}(?:\D|$)|_{0,3}\d{1,2}[：:]\d{2}(?:\D|$))"
)
FIELD_LINE_RE = re.compile(
    rf"^[ \t\u3000]*[-*+][ \t\u3000]+"
    rf"((?:"
    rf"\*\*\*{_NOT_CLOCK_PREFIX}{_STAR_KEY_CHARS}[ \t\u3000]*[：:][ \t\u3000]*\*\*\*"
    rf"|___{_NOT_CLOCK_PREFIX}{_UNDER_KEY_CHARS}[ \t\u3000]*[：:][ \t\u3000]*___"
    rf"|\*\*{_NOT_CLOCK_PREFIX}{_STAR_KEY_CHARS}[ \t\u3000]*[：:][ \t\u3000]*\*\*"
    rf"|__{_NOT_CLOCK_PREFIX}{_UNDER_KEY_CHARS}[ \t\u3000]*[：:][ \t\u3000]*__"
    rf"|\*{_NOT_CLOCK_PREFIX}{_STAR_KEY_CHARS}[ \t\u3000]*[：:][ \t\u3000]*\*"
    rf"|_{_NOT_CLOCK_PREFIX}{_UNDER_KEY_CHARS}[ \t\u3000]*[：:][ \t\u3000]*_"
    rf"|{_NOT_EMPH_CLOCK_PREFIX}{_PLAIN_KEY_CHARS}[ \t\u3000]*[：:]"
    rf"))[ \t\u3000]*(.+)$",
    re.MULTILINE,
)


# The fields this checker reads. A bullet that names one of them with a
# bracketed note in the key -- `- 输入参考图（首帧）：…` -- reads as that field
# to the creator, but FIELD_LINE_RE stops at the bracket and the line would
# silently drop out, leaving only "缺少输入参考图字段" to puzzle over. A
# bracketed key that is not one of these (a nested `- 林晚（OS）：…`) is prose.
READ_FIELDS = frozenset(
    {
        "来源", "时长", "输入参考图", "参考", "参考音频", "出场设定", "图片提示词项",
        "分镜", "生成方式", "开场画面", "成员",
    }
)
BRACKETED_KEY_LINE_RE = re.compile(
    r"^[ \t\u3000]*[-*+][ \t\u3000]+[*_]*([^：:（()\n*_ \t\u3000]+)[ \t\u3000]*"
    r"(?:（[^）\n]*）|\([^)\n]*\))[*_]*[ \t\u3000]*[：:][^\n]*$",
    re.MULTILINE,
)


def _fields(section: str, *, owner: str, errors: list[str]) -> dict[str, str]:
    section = _normalize_text(section)
    pairs = FIELD_LINE_RE.findall(section)
    for line in BRACKETED_KEY_LINE_RE.finditer(section):
        if line.group(1) in READ_FIELDS:
            errors.append(
                f"{owner}: 字段名「{line.group(1)}」后面不能带括注，这一行没有被读成字段，"
                "把括注移到冒号后面: " + _excerpt(line.group(0).strip())
            )
    fields: dict[str, str] = {}
    for key, value in pairs:
        # `- **参考**：…` is ordinary Markdown and reads as the same field to a
        # human. Taking the emphasis literally turned it into a different key,
        # so the author got "缺少参考字段" while looking straight at 参考.
        key = _strip_key_emphasis(key)
        if key in fields:
            errors.append(f"{owner}: 字段重复: {key}")
        fields[key] = value
    return fields


def _plain(value: str) -> str:
    return value.strip().rstrip("。")


def _contains_ref_token(value: str) -> bool:
    return "ref-" in value.casefold()


def _contains_plan_token(value: str) -> bool:
    return "plan-" in value.casefold()


def _contains_slot_token(value: str) -> bool:
    return _contains_ref_token(value) or _contains_plan_token(value)


# The empty and pending forms come from the shared `ref_slots` region, the
# same functions the production stage calls.
def _none_note(value: str) -> Optional[str]:
    return none_note(value)


def _is_none(value: str) -> bool:
    return none_note(value) is not None


def _is_explicit_text_to_video(value: str) -> bool:
    return is_text_to_video(value)


def _has_pending_references(value: str) -> bool:
    return has_pending_references(value)


def _is_no_external_reference(value: str) -> bool:
    return is_no_external_reference(value)


def _copyable_markers(section: str, heading: str) -> list[re.Match[str]]:
    """Every `### <heading>` line of ``section``; ``heading`` is literal text."""
    return list(
        re.finditer(
            rf"^###[ \t\u3000]+{re.escape(heading)}[ \t\u3000]*$", section, re.MULTILINE
        )
    )


def _copyable_prompt(
    section: str, heading: str = "可复制提示词"
) -> Optional[str]:
    section = _normalize_text(section)
    markers = _copyable_markers(section, heading)
    if len(markers) != 1:
        return None
    body = section[markers[0].end() :]
    following = _COPYABLE_END_RE.search(body)
    if following is not None:
        body = body[: following.start()]
    lines = [line for line in body.splitlines() if line.strip()]
    if not lines or any(not line.startswith(">") for line in lines):
        return None
    prompt = "\n".join(line[1:].lstrip() for line in lines).strip()
    return prompt or None


def _copyable_prompt_cause(
    section: str, heading: str = "可复制提示词"
) -> str:
    """Why `_copyable_prompt` returned None, as a suffix for the error.

    "缺少唯一且非空的可复制提示词" is true of four different documents and tells
    the author nothing about which one they wrote. The expensive case is a
    single stray line -- a separator, an HTML comment, a note -- inside an
    otherwise complete block: the prompt is visibly right there, so the message
    reads as a checker bug and the real line goes unlooked at.
    """

    section = _normalize_text(section)
    # Name the heading the author actually has to write, not this one's default:
    # the keyframe caller passes a different one, and pointing at the wrong
    # heading is worse than saying nothing.
    label = "### " + heading
    markers = _copyable_markers(section, heading)
    if not markers:
        return f"：没有 `{label}` 小节标题"
    if len(markers) > 1:
        return f"：`{label}` 出现了 {len(markers)} 次，只能有一个"
    body = section[markers[0].end() :]
    following = _COPYABLE_END_RE.search(body)
    if following is not None:
        body = body[: following.start()]
    lines = [line for line in body.splitlines() if line.strip()]
    if not lines:
        return f"：`{label}` 下面是空的"
    intruders = [line for line in lines if not line.startswith(">")]
    if intruders:
        return (
            "：小节内有不以 `>` 开头的行，整块因此不算引用块——"
            f"把它移到小节外，或删掉：{_excerpt(intruders[0])}"
        )
    return "：引用块里只有空白"


def _portable_path(value: str) -> bool:
    if not value or "\\" in value or re.match(r"^[A-Za-z]:", value):
        return False
    parts = value.split("/")
    return not PurePosixPath(value).is_absolute() and not any(
        part in {"", ".", ".."} for part in parts
    )


def _inside(path: Path, root: Path) -> bool:
    resolved = path.resolve()
    resolved_root = root.resolve()
    return resolved == resolved_root or resolved_root in resolved.parents


class EntryIndex(NamedTuple):
    """The document entries a `PLAN-...` locator is allowed to name."""

    # None when that document is not part of a partial check: its locators
    # cannot be resolved, so they are not reported as missing either.
    images: Optional[dict[str, str]]
    shots: Optional[frozenset[str]]


def _slot_matches(value: str) -> list[tuple[int, int, str, tuple[Any, ...]]]:
    """Every `REF-...` and `PLAN-...` slot in `value`, in written order.

    The two patterns cannot match the same span: a REF locator has to be an
    image path and a PLAN locator has to be an `IMG-`/`SHOT-` id.
    """
    found: list[tuple[int, int, str, tuple[Any, ...]]] = []
    for kind, pattern in (("REF", REF_RE), ("PLAN", PLAN_RE)):
        for match in pattern.finditer(value):
            found.append((match.start(), match.end(), kind, match.groups()))
    found.sort(key=lambda item: item[0])
    return found


def _references(
    value: str,
    owner: str,
    project_root: Optional[Path],
    errors: list[str],
    entries: Optional[EntryIndex] = None,
) -> frozenset[str]:
    """Validate one 输入参考图/参考 declaration; return the slot kinds it uses."""
    if _is_none(value):
        return frozenset()
    value = canonical_slot_punctuation(value)
    if AUDIO_IN_IMAGE_FIELD_RE.search(value):
        errors.append(
            f"{owner}: 输入参考图只收图片；角色音色参考写在《视频提示词.md》"
            "该 MOTION 的「- 参考音频：」行"
        )
        return frozenset()
    reference_value = strip_pending_suffix(value)
    matches = _slot_matches(reference_value)
    cursor = 0
    separators_are_valid = True
    for index, (start, end, _kind, _groups) in enumerate(matches):
        if reference_value[cursor:start] != ("" if index == 0 else "；"):
            separators_are_valid = False
        cursor = end
    trailing = reference_value[cursor:]
    # Counted as slot heads on the same text the slots were matched in. A bare
    # token count would read the `ref-` in a real path like
    # `输入/参考图/ref-许棠.png` as a second slot and reject a correct declaration.
    declared = len(SLOT_HEAD_RE.findall(reference_value))
    kinds = frozenset(item[2] for item in matches)
    if (
        len(matches) != declared
        or not matches
        or not separators_are_valid
        or trailing not in {"", "。"}
    ):
        # A gap list joined with ； reads as a fourth REF slot and would otherwise
        # be reported as broken REF syntax, whose obvious repair is deleting the
        # gap record -- the silent downgrade this contract exists to prevent.
        if "待补参考图" in value and not _has_pending_references(value):
            errors.append(
                f"{owner}: 待补参考图必须写在最后一个 REF 槽位之后，"
                "缺口之间只用、分隔"
            )
        elif MALFORMED_SLOT_ID_RE.search(reference_value):
            errors.append(
                f"{owner}: 槽位 ID 必须使用大写字母、数字与连字符且不超过 80 字符"
                "（REF-[A-Z0-9][A-Z0-9-]{0,79}）"
            )
        elif _contains_plan_token(value) and not _contains_ref_token(value):
            errors.append(f"{owner}: 输入参考图必须使用完整 PLAN 语法")
        else:
            errors.append(f"{owner}: 输入参考图必须使用完整 REF 语法")
        return kinds
    groups = [item[3] for item in matches]
    slot_kinds = [item[2] for item in matches]
    slots = [group[0] for group in groups]
    orders = [int(group[1]) for group in groups]
    locators = [group[2] for group in groups]
    purposes = [(group[4] or "").strip() for group in groups]
    # A declaration made only of PLAN slots is not a REF declaration, so its
    # diagnostics must not send the creator looking for a REF line.
    noun = "PLAN" if kinds == frozenset({"PLAN"}) else "REF"
    if len(slots) != len(set(slots)):
        errors.append(f"{owner}: {noun} 槽位重复")
    if len(orders) != len(set(orders)) or sorted(orders) != list(
        range(1, len(orders) + 1)
    ):
        errors.append(f"{owner}: {noun} 顺序必须唯一且从 1 连续编号")
    # One picture occupies one slot, except when a loop shot binds the exact
    # same frame as both 起始帧 and 结束帧.
    for locator in sorted(set(locators)):
        indices = [i for i, item in enumerate(locators) if item == locator]
        if len(indices) <= 1:
            continue
        if len(indices) == 2 and {purposes[i] for i in indices} == {"起始帧", "结束帧"}:
            continue
        item_noun = "PLAN" if all(slot_kinds[i] == "PLAN" for i in indices) else "REF"
        errors.append(
            f"{owner}: {item_noun} 同一张图只能占一个槽位: {locator}；"
            "保留它的主要用途作为该槽位的用途，把第二个作用写进「控制」"
        )
    for slot, purpose in zip(slots, purposes):
        if not purpose:
            errors.append(
                f"{owner}: {noun} 缺少用途: {slot}；用途只能是"
                f"{'、'.join(REF_PURPOSES)}其中一个"
            )
        elif purpose not in REF_PURPOSES:
            errors.append(
                f"{owner}: {noun} 用途不在允许集合内: {slot}（{purpose}）；"
                f"只能是{'、'.join(REF_PURPOSES)}"
            )
    for role in ("起始帧", "结束帧"):
        if purposes.count(role) > 1:
            errors.append(f"{owner}: 同一条目只能有一张{role}参考图")
    if "结束帧" in purposes and "起始帧" not in purposes:
        errors.append(f"{owner}: 绑定结束帧参考图时必须同时绑定起始帧")
    for index, (kind, group) in enumerate(zip(slot_kinds, groups)):
        slot, raw_locator, label = group[0], group[2], group[3]
        may_control, must_not_control = group[5], group[6]
        if kind == "REF":
            _check_project_file(raw_locator, owner, project_root, errors)
        else:
            _plan_locator(
                raw_locator, label, owner, slot, purposes[index], entries, errors
            )
        if not label.strip():
            errors.append(f"{owner}: {kind} 缺少名称: {slot}")
        if not may_control.strip() or not must_not_control.strip():
            errors.append(f"{owner}: {kind} 必须同时声明控制与不得控制: {slot}")
        allowed = set(_split_list(may_control))
        prohibited = set(_split_list(must_not_control))
        if "" in allowed or "" in prohibited or allowed & prohibited:
            errors.append(f"{owner}: {kind} 控制与不得控制范围冲突: {slot}")
    return kinds


def _check_project_file(
    locator: str, owner: str, project_root: Optional[Path], errors: list[str]
) -> None:
    """A REF locator names a readable file inside the project, or it is a defect.

    Without a project root (a reader that only has the documents' text) the
    path's shape is still checked; whether the file exists is not.
    """
    if not _portable_path(locator):
        errors.append(f"{owner}: REF 路径不是安全的项目相对路径: {locator}")
        return
    if project_root is None:
        return
    reference_path = project_root / locator
    if not _inside(reference_path, project_root):
        errors.append(f"{owner}: REF 路径越出项目根目录: {locator}")
    elif not reference_path.is_file():
        errors.append(f"{owner}: REF 文件不存在: {locator}")


def _valid_scene_heading_id(line: str) -> Optional[str]:
    match = FULL_SCENE_HEADING_RE.fullmatch(line)
    if match is None:
        return None
    if not match.group("location").strip() or not match.group("time").strip():
        return None
    return match.group("scene")


def screenplay_paragraphs(screenplay: str) -> tuple[set[str], list[str]]:
    """`人物：` names and in-scene paragraphs of 剧本.md, as the write skill splits them.

    Closed comments are stripped with line preservation, and an unclosed comment
    ends the parse; a heading sets or clears the scene (scene ids use
    FULL_SCENE_HEADING_RE); a paragraph runs until a blank line, a heading or a
    comment and counts only inside a scene. A `人物：` line counts before the
    first scene or right under a scene heading.
    """
    screenplay = _strip_html_comments(screenplay)
    cast: set[str] = set()
    paragraphs: list[str] = []
    scene: Optional[str] = None
    seen_first_scene = False
    at_scene_head = False
    lines = screenplay.splitlines()
    index = 0
    while index < len(lines):
        raw_line = lines[index]
        stripped = raw_line.strip()
        if not stripped:
            index += 1
            continue
        if stripped.startswith("<!--"):
            end = index
            while end < len(lines) and "-->" not in lines[end]:
                end += 1
            if end >= len(lines):
                break
            index = end + 1
            continue
        fence = fence_open(raw_line)
        if fence is not None:
            # A fenced example is not screenplay: skip it, so a sample
            # `人物：` inside it never becomes the cast (the estimate does the same).
            fence_char, fence_length = fence
            index += 1
            while index < len(lines) and not fence_close(lines[index], fence_char, fence_length):
                index += 1
            index += 1
            continue
        if stripped.startswith("#"):
            if re.match(r"^##(?![#])", stripped):
                seen_first_scene = True
                scene = _valid_scene_heading_id(stripped)
                at_scene_head = scene is not None
            else:
                if seen_first_scene:
                    scene = None
                    at_scene_head = False
            index += 1
            continue
        cast_line = CAST_LINE_RE.match(raw_line)
        if (not seen_first_scene or at_scene_head) and cast_line:
            cast |= parse_cast_speakers(cast_line.group("body"))
            index += 1
            continue
        was_before_first_scene = not seen_first_scene
        at_scene_head = False
        end = index
        while end + 1 < len(lines):
            next_raw = lines[end + 1]
            following = next_raw.strip()
            if not following or following.startswith(("#", "<!--")):
                break
            if fence_open(next_raw) is not None:
                break
            if was_before_first_scene and CAST_LINE_RE.match(next_raw):
                break
            end += 1
        paragraph = [line.strip() for line in lines[index : end + 1]]
        index = end + 1
        if scene is not None:
            paragraphs.append("\n".join(paragraph))
    return cast, paragraphs


def screenplay_speakers(cast: set[str], paragraphs: list[str]) -> frozenset[str]:
    """Who may speak with a plain colon: the declared cast, or the recurring names."""
    return frozenset(cast) if cast else discover_speakers(paragraphs)


def _screenplay_dialogue(screenplay: str) -> set[str]:
    """Every speaking character in 剧本.md, read with the shared dialogue grammar."""
    cast, paragraphs = screenplay_paragraphs(screenplay)
    active = screenplay_speakers(cast, paragraphs)
    speakers: set[str] = set()
    for paragraph in paragraphs:
        spoken = spoken_line(paragraph, active)
        if spoken is not None and spoken[1].group("text").strip():
            speakers.add(spoken[1].group("speaker"))
    return speakers


def _check_misplaced_voice_tags(screenplay: str, warnings: list[str]) -> None:
    """Warn on `[VO]` / `[OS]` written after the speaker instead of at line start."""
    _, paragraphs = screenplay_paragraphs(screenplay)
    for paragraph in paragraphs:
        tag = misplaced_voice_tag(paragraph)
        if tag is not None:
            warnings.append(
                f"剧本.md: [{tag}] 写在了说话者后面，这句会被当成动作、不按台词计时；"
                f"改成行首「[{tag}] 角色名（提示）：台词」: {_excerpt(paragraph.splitlines()[0])}"
            )


def _voice_records(visual: str, errors: list[str]) -> dict[str, str]:
    """Each 人物 entry's `- 声音参考：` value, keyed by the entry name."""
    visual = _normalize_text(visual)
    headings = list(re.finditer(r"^##[ \t\u3000]+[^\n]*$", visual, re.MULTILINE))
    records: dict[str, str] = {}
    for index, heading in enumerate(headings):
        entry = VISUAL_SETTING_HEADING_RE.match(heading.group(0))
        if entry is None or entry.group(1) != "人物":
            continue
        end = headings[index + 1].start() if index + 1 < len(headings) else None
        declared = VOICE_RECORD_RE.findall(visual[heading.end() : end])
        if len(declared) > 1:
            errors.append(f"视觉设定.md: 人物「{entry.group(2).strip()}」的声音参考重复，只能登记一条")
        elif declared:
            records[entry.group(2).strip()] = _plain(declared[0])
    return records


def _role_voices(visual: str, errors: list[str]) -> dict[str, str]:
    """Each 人物 entry's `- 角色声线：` value, keyed by the entry name."""
    visual = _normalize_text(visual)
    for line in ROLE_VOICE_LINE_RE.findall(visual):
        match = ROLE_VOICE_RE.match(line)
        if match is None or not _plain(match.group(1)):
            errors.append(
                "视觉设定.md: 角色声线必须写成 `- 角色声线：<声线说明>`: " + _excerpt(line)
            )
    headings = list(re.finditer(r"^##[ \t\u3000]+[^\n]*$", visual, re.MULTILINE))
    voices: dict[str, str] = {}
    for index, heading in enumerate(headings):
        entry = VISUAL_SETTING_HEADING_RE.match(heading.group(0))
        if entry is None or entry.group(1) != "人物":
            continue
        end = headings[index + 1].start() if index + 1 < len(headings) else None
        declared = ROLE_VOICE_RE.findall(visual[heading.end() : end])
        if len(declared) > 1:
            errors.append(f"视觉设定.md: 人物「{entry.group(2).strip()}」的角色声线重复，只能登记一条")
        elif declared:
            value = _plain(declared[0])
            if value:
                voices[entry.group(2).strip()] = value
    return voices


def _check_role_voices(
    visual_entries: list[VisualEntry],
    role_voices: dict[str, str],
    voices: "VoiceContext",
    errors: list[str],
) -> None:
    """When voice direction is declared, require it only on speaking characters."""
    if not (voices.has_visual and voices.has_screenplay) or not role_voices:
        return
    speaking = voices.dialogue
    for entry in visual_entries:
        if entry.category != "人物" or entry.name not in speaking:
            continue
        declared = role_voices.get(entry.name, "")
        if not declared or _is_none(declared):
            errors.append(
                f"视觉设定.md: 人物「{entry.name}」在《剧本.md》中有发声台词，缺少角色声线字段"
            )


class VoiceContext(NamedTuple):
    """What a MOTION's 参考音频 line is checked against."""

    characters: frozenset[str]
    records: dict[str, str]
    dialogue: set[str]
    # False when that document is not part of a partial check: the checks
    # that read it are skipped instead of reporting every name as unknown.
    has_visual: bool = True
    has_screenplay: bool = True


def _audio_references(
    value: str,
    owner: str,
    project_root: Optional[Path],
    errors: list[str],
    *,
    image_slots: list[str],
    voices: VoiceContext,
) -> None:
    """Validate one MOTION's 参考音频 line against the character it names."""
    if _is_none(value):
        return
    plain = canonical_slot_punctuation(value.strip())
    matches = list(AUDIO_REF_RE.finditer(plain))
    cursor = 0
    for index, match in enumerate(matches):
        if plain[cursor : match.start()] != ("" if index == 0 else "；"):
            matches = []
            break
        cursor = match.end()
    if not matches or plain[cursor:] not in {"", "。"}:
        if MALFORMED_SLOT_ID_RE.search(plain):
            errors.append(
                f"{owner}: 参考音频槽位 ID 必须使用大写字母、数字与连字符且不超过 80 字符"
                "（REF-[A-Z0-9][A-Z0-9-]{0,79}）"
            )
        else:
            errors.append(f"{owner}: 参考音频必须写成 {AUDIO_SYNTAX}，多条用；连接")
        return
    slots = [match.group(1) for match in matches]
    orders = sorted(int(match.group(2)) for match in matches)
    if len(set(slots)) != len(slots) or set(slots) & set(image_slots):
        errors.append(f"{owner}: 参考音频槽位重复，或与输入参考图的槽位重名")
    if orders != list(range(1, len(orders) + 1)):
        errors.append(f"{owner}: 参考音频顺序必须唯一且从 1 连续编号，与图片分开数")
    speakers = [match.group(6).strip() for match in matches]
    for name in sorted({name for name in speakers if speakers.count(name) > 1}):
        errors.append(f"{owner}: 人物「{name}」绑定了不止一条参考音频")
    for match in matches:
        slot, _, locator, label, purpose, _, may, must = match.groups()
        name = match.group(6).strip()
        _check_project_file(locator, owner, project_root, errors)
        if purpose.strip() != AUDIO_PURPOSE:
            errors.append(
                f"{owner}: 参考音频用途只能是{AUDIO_PURPOSE}: {slot}（{purpose.strip()}）"
            )
        if not label.strip():
            errors.append(f"{owner}: REF 缺少名称: {slot}")
        allowed = set(_split_list(may))
        prohibited = set(_split_list(must))
        if "" in allowed or "" in prohibited or allowed & prohibited:
            errors.append(f"{owner}: REF 控制与不得控制范围冲突: {slot}")
        if voices.has_visual and name not in voices.characters:
            errors.append(
                f"{owner}: 参考音频的角色不是《视觉设定.md》里的人物条目: {name}"
            )
            continue
        if not voices.has_visual:
            continue
        record = voices.records.get(name)
        recorded = VOICE_RECORD_PATH_RE.match(record.strip()) if record else None
        if record is None:
            errors.append(
                f"{owner}: 《视觉设定.md》人物「{name}」没有声音参考行；"
                "先在该人物条目下写「- 声音参考：<项目相对路径>（…）」"
            )
        elif recorded is None:
            errors.append(
                f"{owner}: 《视觉设定.md》人物「{name}」的声音参考还没有音频路径: "
                f"{_excerpt(record, 24)}"
            )
        elif recorded.group(1) != locator:
            errors.append(
                f"{owner}: 参考音频 {slot} 的路径 {locator} 与《视觉设定.md》"
                f"人物「{name}」登记的声音参考 {recorded.group(1)} 不一致"
            )


def _plan_locator(
    locator: str,
    label: str,
    owner: str,
    slot: str,
    purpose: str,
    entries: Optional[EntryIndex],
    errors: list[str],
) -> None:
    """A planned picture still has to name an entry that exists today.

    The picture itself is the creator's to supply, but what it depicts is
    already decided by an `IMG-...` board or a `SHOT-...` frozen keyframe. A
    locator that resolves to neither is a reference nobody can act on.
    """
    if entries is None:
        return
    if locator.startswith("IMG-"):
        if entries.images is None:
            return
        if locator not in entries.images:
            errors.append(f"{owner}: PLAN 指向不存在的 IMG 条目: {locator}")
        elif label != entries.images[locator]:
            errors.append(f"{owner}: PLAN 名称与 IMG 标题不一致: {slot}")
    elif locator.startswith("SHOT-"):
        if entries.shots is None:
            return
        if locator not in entries.shots:
            errors.append(f"{owner}: PLAN 指向不存在的 SHOT 条目: {locator}")
    else:
        errors.append(
            f"{owner}: PLAN 定位符只能是 IMG-... 或 SHOT-...: {locator}"
        )


def _excerpt(value: str, limit: int = 60) -> str:
    """A short, single-line quote of an offending line for a diagnostic."""
    collapsed = re.sub(r"\s+", " ", value).strip()
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 1] + "…"


def _unique(values: "Iterable[str]") -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result


class VisualEntry(NamedTuple):
    """One `视觉设定.md` entry plus its declared screen-name designators."""

    category: str
    name: str
    designators: list[str]
    has_screen_name: bool = False

    @property
    def key(self) -> tuple[str, str]:
        return (self.category, self.name)


def _visual_entries(
    document: str, errors: list[str], warnings: Optional[list[str]] = None
) -> list[VisualEntry]:
    """Parse the 人物/造型/地点/道具 entries of one `视觉设定.md`.

    A heading that *looks* like an entry but does not parse would silently drop
    out of the coverage check and then reappear as "出场设定 names an entry that
    does not exist", so it is rejected here where the cause is visible.
    """
    document = _normalize_text(document)
    for line in VISUAL_SETTING_LINE_RE.findall(document):
        if VISUAL_SETTING_HEADING_RE.match(line) is None:
            errors.append(
                "视觉设定.md: 条目标题必须写成 `## <人物|造型|地点|道具> · <名称>`: "
                + _excerpt(line)
            )
    for line in SCREEN_NAME_LINE_RE.findall(document):
        if SCREEN_NAME_RE.match(line) is None:
            errors.append(
                "视觉设定.md: 提示词名称必须写成 `- 提示词名称：<正文里的拼写>`: "
                + _excerpt(line)
            )
    any_headings = [match.start() for match in ANY_SECTION_RE.finditer(document)]
    headings = list(VISUAL_SETTING_HEADING_RE.finditer(document))
    entries: list[VisualEntry] = []
    seen: set[tuple[str, str]] = set()
    for heading in headings:
        end = next(
            (at for at in any_headings if at > heading.start()),
            len(document),
        )
        category, name = heading.group(1), heading.group(2).strip()
        if not name:
            errors.append(f"视觉设定.md: {category}条目缺少名称")
            continue
        if (category, name) in seen:
            errors.append(f"视觉设定.md: 条目重复: {category}「{name}」")
            continue
        seen.add((category, name))
        section_body = document[heading.end() : end]
        declared = SCREEN_NAME_RE.findall(section_body)
        if not declared:
            # No declaration: the entry's own name is the designator, which is
            # what a prompt body written in the project's own language calls it.
            designators = [name]
        elif all(_is_none(_plain(raw)) for raw in declared):
            # `提示词名称：无` is the deliberate opt-out for a name too common to
            # match reliably in prose (道具「手机」 against 手机店). It removes the
            # derived name too, otherwise the opt-out would do nothing.
            designators = []
        else:
            designators = []
            for raw in declared:
                value = _plain(raw)
                if _is_none(value):
                    continue
                for item in _split_list(value):
                    if item and item not in designators:
                        designators.append(item)
        # Only a *declared* designator earns this reminder. Whether a prompt body
        # really names the entry is the reviewer's call (the checker no longer
        # matches names in prose), so a one-character name is worth a look, not
        # a block.
        if declared and warnings is not None:
            for designator in designators:
                if len(designator.strip()) < 2:
                    warnings.append(
                        f"视觉设定.md: {category}「{name}」的提示词名称「{designator}」"
                        "只有一个字符，正文里容易和别的字混在一起；确认无误可以保留"
                    )
        entries.append(
            VisualEntry(
                category,
                name,
                designators,
                bool(declared),
            )
        )
    return entries


def _resolve_entry(
    key: tuple[str, str],
    known: set[tuple[str, str]],
    other_headings: dict[str, str],
    owner: str,
    errors: list[str],
) -> None:
    if key in known:
        return
    category, name = key
    section = other_headings.get(name)
    if section is not None:
        errors.append(
            f"{owner}: 《视觉设定.md》里有「{name}」，但它的分节词是「{section}」；"
            "条目标题必须写成 `## <人物|造型|地点|道具> · <名称>`"
        )
    else:
        errors.append(
            f"{owner}: 出场设定指向不存在的《视觉设定.md》条目: {category}「{name}」"
        )


def _visual_basis(
    value: str,
    owner: str,
    entries: list[VisualEntry],
    other_headings: dict[str, str],
    errors: list[str],
) -> None:
    """Validate one shot's 出场设定 and resolve it against `视觉设定.md`."""
    if _is_none(value):
        return
    plain = _plain(value)
    offscreen_raw = ""
    if OFFSCREEN_PREFIX in plain:
        plain, _, offscreen_raw = plain.partition(OFFSCREEN_PREFIX)
    prefixed = plain.startswith(VISUAL_BASIS_PREFIX)
    body = plain[len(VISUAL_BASIS_PREFIX) :] if prefixed else ""
    matches = list(VISUAL_BASIS_ENTRY_RE.finditer(body)) if prefixed else []
    cursor = 0
    separators_are_valid = True
    for index, match in enumerate(matches):
        # Repeating 《视觉设定.md》· before each entry says the same thing and
        # reads naturally; rejecting it would cost a round trip over nothing.
        separator = body[cursor : match.start()]
        allowed = (
            {""}
            if index == 0
            else {"；", "；" + VISUAL_BASIS_PREFIX}
        )
        if separator not in allowed:
            separators_are_valid = False
        cursor = match.end()
    if not prefixed or not matches or not separators_are_valid or body[cursor:]:
        errors.append(
            f"{owner}: 出场设定必须使用完整语法："
            "《视觉设定.md》·<人物|造型|地点|道具>「<名称>」（控制：<范围>），多项用；连接"
        )
        return
    known = {entry.key for entry in entries}
    declared: set[tuple[str, str]] = set()
    for match in matches:
        key = (match.group(1), match.group(2).strip())
        if key in declared:
            errors.append(f"{owner}: 出场设定条目重复: {key[0]}「{key[1]}」")
        declared.add(key)
        _resolve_entry(key, known, other_headings, owner, errors)
        if not match.group(3).strip():
            errors.append(f"{owner}: 出场设定缺少控制范围: {key[0]}「{key[1]}」")
    if offscreen_raw:
        offscreen_raw = offscreen_raw.replace(VISUAL_BASIS_PREFIX, "")
        remainder = OFFSCREEN_ENTRY_RE.sub("", offscreen_raw).strip("；、 ")
        offscreen_matches = list(OFFSCREEN_ENTRY_RE.finditer(offscreen_raw))
        if not offscreen_matches or remainder:
            errors.append(
                f"{owner}: 画外清单必须写成 `；画外：<人物|造型|地点|道具>「<名称>」`，多项用；连接"
            )
            return
        for match in offscreen_matches:
            key = (match.group(1), match.group(2).strip())
            if key in declared:
                errors.append(
                    f"{owner}: {key[0]}「{key[1]}」同时写进出场设定和画外清单"
                )
            _resolve_entry(key, known, other_headings, owner, errors)


class ContinuityLock(NamedTuple):
    """One declared cross-shot lock: the exact surface and where it applies."""

    lock_id: str
    surface: str
    shots: list[str]
    images: list[str]
    # The 人物/造型/地点/道具 entry the lock line sits under. `镜头：入画` scopes
    # the lock to every shot whose 出场设定 lists that entry, so the lock can
    # be written before any shot exists.
    entry: Optional[tuple[str, str]] = None


def _continuity_locks(document: str, errors: list[str]) -> list[ContinuityLock]:
    """Parse the declared continuity locks of one 视觉设定.md."""
    document = _normalize_text(document)
    locks: list[ContinuityLock] = []
    seen: set[str] = set()
    sections = [match.start() for match in ANY_SECTION_RE.finditer(document)]
    for found in LOCK_LINE_RE.finditer(document):
        line = found.group(0)
        # Only the section the line actually sits in owns it; a lock under a
        # report or note heading belongs to no entry.
        start = next((at for at in reversed(sections) if at < found.start()), None)
        owner = (
            VISUAL_SETTING_HEADING_RE.match(document, start) if start is not None else None
        )
        entry = (owner.group(1), owner.group(2).strip()) if owner else None
        match = LOCK_RE.match(line)
        if match is None:
            errors.append(
                "视觉设定.md: 连戏锁必须使用完整语法: " + _excerpt(line)
            )
            continue
        lock_id, label, scope, image_scope, surface = match.groups()
        if lock_id in seen:
            errors.append(f"{lock_id}: 连戏锁 ID 重复")
            continue
        seen.add(lock_id)
        if not label.strip():
            errors.append(f"{lock_id}: 连戏锁缺少名称")
        surface = _plain(surface)
        if not surface:
            errors.append(f"{lock_id}: 连戏锁缺少锁定词")
            continue
        shots = _unique(
            item for item in _split_list(_plain(scope)) if item
        )
        if not shots:
            errors.append(f"{lock_id}: 连戏锁缺少镜头范围")
            continue
        malformed = [
            item
            for item in shots
            if item not in ("全集", IN_FRAME_SCOPE) and not re.fullmatch(r"SHOT-[A-Z0-9-]+", item)
        ]
        if malformed:
            errors.append(
                f"{lock_id}: 连戏锁的镜头范围只能写入画、全集或 SHOT-... 列表: {'、'.join(malformed)}"
            )
            continue
        if "全集" in shots and len(shots) != 1:
            errors.append(f"{lock_id}: 连戏锁的镜头范围不能把全集与具体镜头混写")
            continue
        if IN_FRAME_SCOPE in shots and len(shots) != 1:
            errors.append(f"{lock_id}: 连戏锁的镜头范围写「入画」时不能再列其他镜头")
            continue
        if shots == [IN_FRAME_SCOPE] and entry is None:
            errors.append(
                f"{lock_id}: 镜头范围写「入画」的锁必须写在某个人物、造型、地点或道具条目下"
            )
            continue
        images: list[str] = []
        if image_scope is not None and not _is_none(image_scope):
            images = _unique(item for item in _split_list(_plain(image_scope)) if item)
            if any(not item.startswith("IMG-") for item in images):
                errors.append(f"{lock_id}: 连戏锁的图片提示词项必须使用 IMG-  ID")
                continue
        locks.append(ContinuityLock(lock_id, surface, shots, images, entry))
    return locks


def _infer_prompt_language(
    copyable_prompts: Iterable[Optional[str]],
    fallback_texts: Iterable[str] = (),
) -> str:
    unquoted_prompts = [
        QUOTE_RE.sub("", re.sub(r"<d>[\s\S]*?</d>", "", prompt))
        for prompt in copyable_prompts
        if prompt is not None and prompt.strip()
    ]
    if unquoted_prompts:
        combined = "\n".join(unquoted_prompts)
        cjk_count = len(re.findall(r"[\u3400-\u9fff]", combined))
        ascii_alpha_count = len(re.findall(r"[A-Za-z]", combined))
        if cjk_count > 0 and cjk_count * 3 >= ascii_alpha_count:
            return "zh-CN"
        return "en"
    for text in fallback_texts:
        if text and re.search(r"[\u3400-\u9fff]", text):
            return "zh-CN"
    return "en"


def _load_manifest_dict(project_root: Optional[Path]) -> Optional[dict[str, Any]]:
    if project_root is None:
        return None
    configuration = project_root / "short-drama.json"
    if not configuration.is_file():
        return None
    try:
        project = json.loads(configuration.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return project if isinstance(project, dict) else None


def _prompt_language(
    project_root: Optional[Path],
    *,
    family: str = "image",
    copyable_prompts: Iterable[Optional[str]] = (),
    fallback_texts: Iterable[str] = (),
) -> str:
    """The language a copyable prompt body is written in for ``family``.

    Reads `short-drama.json` when present (`format.prompt_language` for image
    and keyframe prompts; accepted `video_prompt_language` falling back to
    `format.prompt_language` for video prompts); otherwise infers `zh-CN` vs
    `en` from actual unquoted prompt text (or present Chinese documents before
    prompts exist) instead of blindly forcing `en`.
    """
    if project_root is None:
        return ""
    project = _load_manifest_dict(project_root)
    if project is None:
        return _infer_prompt_language(copyable_prompts, fallback_texts)
    formats = project.get("format")
    general = formats.get("prompt_language") if isinstance(formats, dict) else None
    general_lang = general if isinstance(general, str) and general else "en"
    if family == "video":
        authority = project.get("creator_authority")
        profile = (
            authority.get("production_profile") if isinstance(authority, dict) else None
        )
        if isinstance(profile, dict) and profile.get("status") == "accepted":
            choices = profile.get("choices")
            if isinstance(choices, dict):
                declared = choices.get("video_prompt_language")
                if isinstance(declared, str) and declared:
                    return declared
    return general_lang


def _check_language_designators(
    project_root: Optional[Path],
    *,
    entries: list[VisualEntry],
    warnings: list[str],
    has_image_family: bool = False,
    has_video_family: bool = False,
    image_prompts: Iterable[Optional[str]] = (),
    video_prompts: Iterable[Optional[str]] = (),
    copyable_prompts: Iterable[Optional[str]] = (),
    fallback_texts: Iterable[str] = (),
) -> None:
    """Emit soft warnings when a character lacks a cross-language prompt designator."""
    if project_root is None:
        # Without a project root the prompt language is unknown; validate_documents
        # promises to skip what needs the disk rather than guess a language.
        return
    project = _load_manifest_dict(project_root)
    active_languages: list[str] = []
    if project is not None:
        img_lang = _prompt_language(project_root, family="image")
        vid_lang = _prompt_language(project_root, family="video")
        if has_image_family:
            active_languages.append(img_lang)
        if has_video_family:
            active_languages.append(vid_lang)
        if not active_languages:
            active_languages.extend([img_lang, vid_lang])
    else:
        img_texts = [p for p in image_prompts if p is not None and p.strip()]
        vid_texts = [p for p in video_prompts if p is not None and p.strip()]
        legacy_texts = [p for p in copyable_prompts if p is not None and p.strip()]
        if img_texts:
            active_languages.append(_infer_prompt_language(img_texts))
        if vid_texts:
            active_languages.append(_infer_prompt_language(vid_texts))
        if not active_languages and legacy_texts:
            active_languages.append(_infer_prompt_language(legacy_texts))
        if not active_languages:
            active_languages.append(_infer_prompt_language((), fallback_texts))
    has_zh_prompt = any(lang.casefold().startswith("zh") for lang in active_languages)
    has_non_zh_prompt = any(
        not lang.casefold().startswith("zh") for lang in active_languages
    )
    for entry in entries:
        if entry.category != "人物":
            continue
        if not entry.has_screen_name and entry.designators == [entry.name]:
            name_has_zh = bool(re.search(r"[\u3400-\u9fff]", entry.name))
            if name_has_zh and has_non_zh_prompt:
                warnings.append(
                    f"视觉设定.md: 人物「{entry.name}」缺少提示词名称；"
                    "提示词正文不是中文时，写「提示词名称：<正文里的拼写>」，"
                    "正文从不点名时写「提示词名称：无」"
                )
            elif not name_has_zh and has_zh_prompt:
                warnings.append(
                    f"视觉设定.md: 人物「{entry.name}」缺少提示词名称；"
                    "提示词正文是中文时，写「提示词名称：<正文里的拼写>」，"
                    "正文从不点名时写「提示词名称：无」"
                )


DURATION_VALUE_RE = re.compile(
    r"(\d+(?:\.\d+)?)[ \t\u3000]*(?:s|S|秒)?(?:[ \t\u3000]*(?:（[^（）\n]*）|\([^()\n]*\)))?"
)


def _declared_seconds(value: str) -> Optional[float]:
    """The number of seconds a 时长 field declares: `4s`, `4 秒`, `4秒`, `4`.

    A bracketed note may follow (`4s（含半拍停顿）`). Any other spelling --
    `1分05秒`, `0:05`, `3-5s` -- returns None instead of the first number in
    it, so a formatting difference never becomes a duration conflict and a
    range never becomes its lower bound. `_unreadable_seconds` reports those.
    """
    match = DURATION_VALUE_RE.fullmatch(_plain(value or ""))
    return float(match.group(1)) if match else None


def _unreadable_seconds(value: str) -> bool:
    """A 时长 that names a number in a form the arithmetic cannot read.

    `待定` or `未知` carry no number and stay a pending duration; `1分05秒`
    does, so it is reported rather than silently dropped from the checks.
    """
    plain = _plain(value or "")
    return bool(re.search(r"\d", plain)) and _declared_seconds(plain) is None


def _duration_format_error(owner: str, value: str) -> str:
    return (
        f"{owner}: 时长读不出秒数: {_excerpt(_plain(value), 24)}；"
        "写成 `4s` 或 `4 秒`，可在后面括注说明，待定时写「待定」"
    )


MIN_SPEECH_RATE = 1e-3
SPEECH_RATE_WARN_RATIO = 1.35
_D_TAG_RE = re.compile(r"<d>([\s\S]*?)</d>", re.IGNORECASE)
_D_LANG_PREFIX_RE = re.compile(r"^\s*\[[^\]\r\n]{1,32}\]\s*")
_D_CONTROL_TAG_RE = re.compile(r"<(?:scenetrans|cutoff)\s*/?>", re.IGNORECASE)
_BRACE_SPEECH_RE = re.compile(r"\{([^{}\r\n]+)\}")
_BRACE_UNQUOTED_SPEECH_RE = re.compile(
    r"(?:说道|说|讲|喊|叫|问|答|回|念|读|(?<![写报知])道)[：:]\s*(\S[\s\S]*)$"
)
_CLAUSE_SPLIT_RE = re.compile(r"[。！？；.!?\n]")
_SPEECH_CUE_RE = re.compile(
    r"(?:说道|说着|说|讲道|讲|喊道|喊出|大喊|高喊|喊|叫道|叫|问道|追问|反问|喝问|问"
    r"|答道|抢答|回答|答|回道|喝道|骂道|怒骂|叹道|念道|念出|念|读出|低语|耳语|开口"
    r"|冷笑道|笑道|沉声道|低声道|厉声道|轻声道|怒道|(?<![写报知通轨跑走街楼渠频])道(?=[ \t\u3000]*[：:])"
    r"|吐出|吐字|叮嘱|宣布|打断|补刀|尖叫|旁白|心声|独白|台词|原话|配音|画外音)"
    r"|\b(?:say(?:s|ing)?|said|speak(?:s|ing)?|spoke|call(?:s|ed|ing)?"
    r"|answer(?:s|ed|ing)?|ask(?:s|ed|ing)?|repl(?:y|ies|ied|ying)"
    r"|shout(?:s|ed|ing)?|whisper(?:s|ed|ing)?|mutter(?:s|ed|ing)?"
    r"|yell(?:s|ed|ing)?|cr(?:y|ies|ied|ying)|exclaim(?:s|ed|ing)?"
    r"|snap(?:s|ped|ping)?|growl(?:s|ed|ing)?|hiss(?:es|ed|ing)?"
    r"|bark(?:s|ed|ing)?|murmur(?:s|ed|ing)?|voice[\s-]?over|narration|dialogue)\b",
    re.IGNORECASE,
)
_NON_SPEECH_QUOTE_CUE_RE = re.compile(
    r"(?:听到|听见|说到(?![ \t\u3000]*[：:])|写道|写着|写下|印着|刻着|标着|显示|字样|牌子|招牌|字幕|花字|画面文字"
    r"|\b(?:reads?|reading|written|display(?:s|ed|ing)?|sign|banner|caption|subtitle|overlay)\b)",
    re.IGNORECASE,
)
_QUOTE_MENTION_SUFFIX_RE = re.compile(r"^[ \t\u3000]*(?:二字|两字|三字|这(?:几|两|个)?字)")


def _positive_rate(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < MIN_SPEECH_RATE:
        return None
    return numeric


def _declared_speech_rates(
    project_root: Optional[Path],
) -> tuple[Optional[float], Optional[float]]:
    """Return declared (spoken_characters_per_second, spoken_words_per_second)."""
    project = _load_manifest_dict(project_root)
    if project is None:
        return None, None
    formats = project.get("format")
    pacing = formats.get("pacing") if isinstance(formats, dict) else None
    if not isinstance(pacing, dict):
        return None, None
    return (
        _positive_rate(pacing.get("spoken_characters_per_second")),
        _positive_rate(pacing.get("spoken_words_per_second")),
    )


def _extract_spoken_lines(prompt: str) -> list[str]:
    """Extract deterministic spoken dialogue spans from a copyable video prompt."""
    spoken: list[str] = []
    masked = prompt

    def _mask_d_tag(match: re.Match[str]) -> str:
        inner = _D_CONTROL_TAG_RE.sub("", _D_LANG_PREFIX_RE.sub("", match.group(1))).strip()
        if inner:
            spoken.append(inner)
        return " " * (match.end() - match.start())

    masked = _D_TAG_RE.sub(_mask_d_tag, masked)

    def _mask_brace_speech(match: re.Match[str]) -> str:
        inner = match.group(1)
        quotes = [q[1:-1].strip() for q in QUOTE_RE.findall(inner) if q[1:-1].strip()]
        if quotes:
            spoken.extend(quotes)
            return " " * (match.end() - match.start())
        unquoted = _BRACE_UNQUOTED_SPEECH_RE.search(inner)
        if unquoted is not None and unquoted.group(1).strip():
            spoken.append(unquoted.group(1).strip())
            return " " * (match.end() - match.start())
        return match.group(0)

    masked = _BRACE_SPEECH_RE.sub(_mask_brace_speech, masked)

    last_quote_end = 0
    for match in QUOTE_RE.finditer(masked):
        body = match.group(0)[1:-1].strip()
        prefix_window = masked[last_quote_end : match.start()]
        last_quote_end = match.end()
        if not body:
            continue
        if _QUOTE_MENTION_SUFFIX_RE.match(masked[match.end() :]):
            continue
        clause_breaks = list(_CLAUSE_SPLIT_RE.finditer(prefix_window))
        clause = prefix_window[clause_breaks[-1].end() :] if clause_breaks else prefix_window
        speech_matches = list(_SPEECH_CUE_RE.finditer(clause))
        if not speech_matches:
            continue
        last_speech_end = speech_matches[-1].end()
        non_speech_matches = list(_NON_SPEECH_QUOTE_CUE_RE.finditer(clause))
        if non_speech_matches and non_speech_matches[-1].end() >= last_speech_end:
            continue
        spoken.append(body)

    return spoken


def _check_motion_speech_rates(
    project_root: Optional[Path],
    *,
    motions: Mapping[str, str],
    motion_fields_by_id: Mapping[str, Mapping[str, str]],
    motion_prompts_by_id: Mapping[str, Optional[str]],
    shot_durations: Mapping[str, Optional[float]],
    warnings: list[str],
) -> None:
    """Emit soft warnings when a MOTION's spoken lines clearly overload its duration.

    Strictly arithmetic against the project's own declared format.pacing rates;
    never invents a default speaking rate and never blocks with a hard error.
    """
    char_rate, word_rate = _declared_speech_rates(project_root)
    if char_rate is None and word_rate is None:
        return
    for motion_id in motions:
        prompt = motion_prompts_by_id.get(motion_id)
        if not prompt:
            continue
        fields = motion_fields_by_id.get(motion_id, {})
        duration = _declared_seconds(_plain(fields.get("时长", "")))
        if duration is None:
            shot_id = _plain(fields.get("分镜", ""))
            duration = shot_durations.get(shot_id)
        if duration is None or duration <= 0:
            continue
        utterances = _extract_spoken_lines(prompt)
        if not utterances:
            continue
        voiced_chars = 0
        voiced_words = 0
        for line in utterances:
            chars_count, words_count = voiced_units(line)
            voiced_chars += chars_count
            voiced_words += words_count
        implied_seconds = 0.0
        unit_parts: list[str] = []
        rate_parts: list[str] = []
        if voiced_chars > 0 and char_rate is not None:
            implied_seconds += voiced_chars / char_rate
            unit_parts.append(f"{voiced_chars} 字")
            rate_parts.append(f"{char_rate:g} 字/秒")
        if voiced_words > 0 and word_rate is not None:
            implied_seconds += voiced_words / word_rate
            unit_parts.append(f"{voiced_words} 词")
            rate_parts.append(f"{word_rate:g} 词/秒")
        if implied_seconds <= 0 or not math.isfinite(implied_seconds):
            continue
        ratio = implied_seconds / duration
        if ratio > SPEECH_RATE_WARN_RATIO:
            warnings.append(
                f"{motion_id}: 本镜实读对白（{' + '.join(unit_parts)}）"
                f"按项目声明语速（{'、'.join(rate_parts)}）约需 {implied_seconds:.1f} 秒，"
                f"明显超出镜长 {duration:g} 秒（约 {ratio:.2f} 倍）；"
                "请复核是否需要加长镜长、拆镜或精简台词（VID-05）"
            )


def _check_continuity_locks(
    locks: list[ContinuityLock],
    *,
    shots: Optional[dict[str, str]],
    image_prompts: Optional[dict[str, Optional[str]]],
    errors: list[str],
) -> None:
    """Validate deterministic SHOT-/IMG- cross-references on declared locks.

    Whether free prompt prose semantically preserves a lock's visual detail
    belongs to semantic review (`short-drama-review`), not substring scanning.
    """
    for lock in locks:
        lock_id = lock.lock_id
        if shots is not None and lock.shots not in (["全集"], [IN_FRAME_SCOPE]):
            for shot_id in lock.shots:
                if shot_id not in shots:
                    errors.append(f"{lock_id}: 连戏锁指向不存在的镜头: {shot_id}")
        if image_prompts is not None:
            for image_id in lock.images:
                if image_id not in image_prompts:
                    errors.append(f"{lock_id}: 连戏锁指向不存在的 IMG 条目: {image_id}")


def _group_members(value: str) -> list[str]:
    """A GROUP's 成员 field exactly as written, repeats and typos included."""
    return [item for item in _split_list(_plain(value)) if item]

def _check_delivery_groups(
    groups: dict[str, str],
    *,
    video: str,
    motions: dict[str, str],
    motion_duration: dict[str, str],
    shot_order: Optional[list[str]],
    shot_scenes: dict[str, list[str]],
    errors: list[str],
    project_root: Optional[Path] = None,
    entries: Optional[EntryIndex] = None,
    motion_fields_by_id: Optional[Mapping[str, Mapping[str, str]]] = None,
    partial: bool = False,
    voices: Optional[VoiceContext] = None,
) -> dict[str, tuple[list[str], Optional[str], str]]:
    """Check the multi-shot delivery groups of 视频提示词.md (VID-13, VID-15)."""
    result: dict[str, tuple[list[str], Optional[str], str]] = {}
    owner_of: dict[str, str] = {}
    titled = dict(_titled_headings(video, "GROUP")[1])
    shot_of_motion = {
        motion_id: _plain(
            (
                motion_fields_by_id[motion_id]
                if motion_fields_by_id is not None and motion_id in motion_fields_by_id
                else _fields(body, owner=motion_id, errors=[])
            ).get("分镜", "")
        )
        for motion_id, body in motions.items()
    }
    for group_id, body in groups.items():
        if not titled.get(group_id, "").strip():
            errors.append(f"{group_id}: 合生分组标题必须写成 ## GROUP-... · <名称>")
        fields = _fields(body, owner=group_id, errors=errors)
        group_input = fields.get("输入参考图", "")
        if group_input:
            _references(group_input, group_id, project_root, errors, entries)
            pending = _has_pending_references(group_input)
            if not partial and pending:
                errors.append(f"{group_id}: 仍有待补参考图，不能生成最终视频提示词")
            elif (
                not pending
                and none_note(group_input) not in (None, "")
                and not is_text_to_video(group_input)
            ):
                # The same rule as a MOTION entry: a group either binds real
                # pictures or is text-to-video; 「无（由分镜承接）」 is neither.
                errors.append(
                    f"{group_id}: 分组输入参考图只能绑定真实参考图，或写「无」/「无（文生视频）」"
                )
        listed = _group_members(fields.get("成员", ""))
        members = _unique(listed)
        if len(members) != len(listed):
            errors.append(f"{group_id}: 成员重复；一次合生里每个镜头只出现一次")
        prompt = _copyable_prompt(body)
        if prompt is None:
            errors.append(
                f"{group_id}: 缺少唯一且非空的可复制提示词" + _copyable_prompt_cause(body)
            )
        unknown = [item for item in members if item not in motions]
        if "参考音频" in fields and voices is not None:
            _audio_references(
                fields["参考音频"],
                group_id,
                project_root,
                errors,
                image_slots=[
                    item[3][0]
                    for item in _slot_matches(
                        canonical_slot_punctuation(
                            strip_pending_suffix(group_input)
                        )
                    )
                ],
                voices=voices,
            )
        if not members:
            errors.append(f"{group_id}: 缺少成员字段")
            continue
        for item in unknown:
            errors.append(f"{group_id}: 成员不是已有的 MOTION 条目: {item}")
        for item in members:
            if item in owner_of:
                errors.append(f"{group_id}: {item} 已属于 {owner_of[item]}，一个镜头只能进一个合生分组")
            owner_of.setdefault(item, group_id)
        if unknown:
            continue
        member_shots = [shot_of_motion[item] for item in members]
        result[group_id] = (member_shots, prompt, group_input)
        seconds = [_declared_seconds(motion_duration.get(shot, "")) for shot in member_shots]
        known = [value for value in seconds if value is not None]
        for shot, value in zip(member_shots, seconds):
            if value is None:
                errors.append(f"{group_id}: 成员 {shot} 没有可解析的时长，无法核对分组时长")
        declared = _declared_seconds(_plain(fields.get("时长", "")))
        if declared is None:
            errors.append(f"{group_id}: 缺少可解析的时长")
        elif len(known) == len(seconds) and abs(declared - sum(known)) > 1e-6:
            errors.append(
                f"{group_id}: 分组时长 {declared:g} 秒不等于成员时长之和 {sum(known):g} 秒"
            )
        if shot_order is not None:
            positions = [shot_order.index(shot) for shot in member_shots if shot in shot_order]
            if len(positions) == len(member_shots) and positions != list(
                range(positions[0], positions[0] + len(positions))
            ):
                errors.append(f"{group_id}: 成员必须是分镜里按顺序相邻的镜头")
            scenes = {scene for shot in member_shots for scene in shot_scenes.get(shot, [])}
            if len(scenes) > 1:
                errors.append(
                    f"{group_id}: 合生分组不能跨场次: {'、'.join(sorted(scenes))}"
                )
    return result


def _storyboard_head(storyboard: str) -> str:
    """The part of 分镜.md that belongs to the episode rather than to a shot."""
    match = re.search(r"^##[ \t\u3000]+SHOT-", storyboard, re.MULTILINE)
    return storyboard if match is None else storyboard[: match.start()]


def _shot_sources(
    value: str, owner: str, scenes: "Optional[frozenset[str]]", errors: list[str]
) -> list[str]:
    """Resolve one shot's 来源 against the scene ids that exist in 剧本.md.

    ``scenes`` is None when 剧本.md is not part of a partial check; the ids are
    then taken as written.
    """
    plain = _plain(value)
    if not plain:
        errors.append(f"{owner}: 缺少来源字段")
        return []
    # The field opens with the scene id (or several joined by 、), then a short
    # quote or note. Only that opening list names scenes this shot carries: a
    # note such as 「紧接 EP001-SC001 的争吵」 or a quote that mentions another
    # scene is prose about the shot, not a second source.
    leading = LEADING_SCENES_RE.match(plain)
    if leading is None:
        errors.append(
            f"{owner}: 来源必须以《剧本.md》的场景 ID 开头: {_excerpt(plain, 24)}"
        )
        return []
    resolved = []
    for scene_id in _unique(SCENE_ID_RE.findall(leading.group(0))):
        if scenes is not None and scene_id not in scenes:
            errors.append(f"{owner}: 来源场景不在《剧本.md》中: {scene_id}")
        else:
            resolved.append(scene_id)
    return resolved


def _unfilmed_scenes(
    storyboard: str, scenes: "frozenset[str]", errors: list[str]
) -> dict[str, str]:
    """Scenes 分镜.md declares it deliberately does not film, with reasons."""
    head = _storyboard_head(storyboard)
    declared: dict[str, str] = {}
    # The line belongs to the episode, not to a shot. Placed inside a SHOT
    # section it would be read as that shot's field and quietly do nothing,
    # which looks exactly like forgetting to write it.
    if len(UNFILMED_LINE_RE.findall(storyboard)) != len(
        UNFILMED_LINE_RE.findall(head)
    ):
        errors.append("分镜.md: 未拍场次要写在第一个 SHOT 之前的正文开头")
    for value in UNFILMED_LINE_RE.findall(head):
        value = value.strip()
        entries = UNFILMED_ENTRY_RE.findall(value)
        remainder = UNFILMED_ENTRY_RE.sub("", value).strip("；;。 ")
        if not entries or remainder:
            errors.append(
                "分镜.md: 未拍场次必须写成 <场景 ID>（理由：……），多项用；分隔"
            )
            continue
        for scene_id, reason in entries:
            if not reason.strip():
                errors.append(f"分镜.md: 未拍场次缺少理由: {scene_id}")
            elif scene_id not in scenes:
                errors.append(f"分镜.md: 未拍场次不在《剧本.md》中: {scene_id}")
            else:
                declared[scene_id] = reason.strip()
    return declared


_SCAFFOLD_EMPTY_BULLET_RE = re.compile(r"^-\s*(?:制作形态|时代背景)\s*[：:]\s*$")


def _is_unfilled_scaffold(text: Optional[str]) -> bool:
    """True when a document contains only a scaffold title/comments and empty stub fields."""
    if text is None:
        return True
    normalized = _normalize_text(text)
    stripped, has_unclosed = _scan_html_comments(normalized, preserve_copyable=False)
    if has_unclosed:
        return False
    for raw in stripped.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("## "):
            return False
        if line.startswith("# "):
            continue
        if _SCAFFOLD_EMPTY_BULLET_RE.match(line):
            continue
        return False
    return True


def missing_documents(episode: Path, *, ignore_unfilled_scaffolds: bool = False) -> list[str]:
    """The creator documents an episode directory does not have yet."""
    missing: list[str] = []
    for name in REQUIRED_DOCUMENTS:
        path = episode / name
        if not path.is_file():
            missing.append(name)
        elif ignore_unfilled_scaffolds:
            try:
                content = path.read_text(encoding="utf-8")
            except OSError:
                continue
            if _is_unfilled_scaffold(content):
                missing.append(name)
    return missing


class ValidationResult(NamedTuple):
    """Structured outcome of validating one episode: blocking errors + soft warnings."""

    errors: list[str]
    warnings: list[str]


BOARD_SETTING_CATEGORIES = frozenset({"人物", "地点", "道具"})
_EPISODE_TOKEN_RE = re.compile(r"(?<![A-Za-z0-9])(EP[0-9]+)(?![A-Za-z0-9])")


def _infer_episode_dir(
    project_root: Optional[Path],
    episode_dir: Optional[Path],
    entry_ids: Iterable[str],
) -> Optional[Path]:
    if episode_dir is not None:
        return episode_dir
    if project_root is None:
        return None
    for entry_id in entry_ids:
        match = _EPISODE_TOKEN_RE.search(entry_id)
        if match is not None:
            candidate = project_root / "剧集" / match.group(1)
            if candidate.is_dir():
                return candidate
    return None


def _in_frame_board_subjects(basis_value: str) -> list[tuple[str, str]]:
    """In-frame 人物/地点/道具 entries parsed from a shot's 出场设定."""
    if not basis_value or _is_none(basis_value):
        return []
    plain = _plain(basis_value)
    if OFFSCREEN_PREFIX in plain:
        plain, _, _ = plain.partition(OFFSCREEN_PREFIX)
    if not plain.startswith(VISUAL_BASIS_PREFIX):
        return []
    body = plain[len(VISUAL_BASIS_PREFIX) :]
    items: list[tuple[str, str]] = []
    for match in VISUAL_BASIS_ENTRY_RE.finditer(body):
        category, name = match.group(1), match.group(2).strip()
        if category in BOARD_SETTING_CATEGORIES and name:
            items.append((category, name))
    return items


def _find_term_pos(term: str, text: str) -> Optional[int]:
    """Return earliest match offset of `term` in `text`, or None."""
    token = term.strip()
    if len(token) < 2 or not text:
        return None
    if token.isascii():
        match = re.search(
            rf"(?<![A-Za-z0-9]){re.escape(token)}(?![A-Za-z0-9])",
            text,
            re.IGNORECASE,
        )
        return match.start() if match is not None else None
    pos = text.casefold().find(token.casefold())
    return pos if pos >= 0 else None


def _entry_board_terms(entry: VisualEntry) -> list[str]:
    terms: list[str] = [entry.name]
    if "/" in entry.name:
        for part in entry.name.split("/"):
            stripped = part.strip()
            if len(stripped) >= 2:
                terms.append(stripped)
    terms.extend(entry.designators)
    return _unique(term.strip() for term in terms if len(term.strip()) >= 2)


def _earliest_subject_in_text(
    text: str,
    candidates: list[tuple[tuple[str, str], list[str]]],
) -> Optional[tuple[str, str]]:
    """Pick the single setting entry appearing earliest in `text` (longest match breaks ties)."""
    best_rank: Optional[tuple[int, int, int]] = None
    best_key: Optional[tuple[str, str]] = None
    for order, (key, terms) in enumerate(candidates):
        for term in terms:
            pos = _find_term_pos(term, text)
            if pos is None:
                continue
            rank = (pos, -len(term), order)
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best_key = key
    return best_key


def _resolve_board_primary_subjects(
    image_headings: Mapping[str, str],
    image_purposes: Mapping[str, str],
    visual_entries: Iterable[VisualEntry],
) -> dict[str, tuple[str, str]]:
    """Determine at most one primary 人物/地点/道具 subject per IMG board.

    Prefers the earliest-appearing setting entry (including screen-name
    designators) in the board's heading title; only if the title names none,
    falls back to the earliest-appearing entry in `- 用途：`.
    """
    candidates = [
        (entry.key, _entry_board_terms(entry))
        for entry in visual_entries
        if entry.category in BOARD_SETTING_CATEGORIES
    ]
    if not candidates:
        return {}
    subjects: dict[str, tuple[str, str]] = {}
    for img_id, title in image_headings.items():
        primary = _earliest_subject_in_text(title, candidates)
        if primary is None:
            primary = _earliest_subject_in_text(image_purposes.get(img_id, ""), candidates)
        if primary is not None:
            subjects[img_id] = primary
    return subjects


def _matching_board_ids_for_shot(
    in_frame_subjects: list[tuple[str, str]],
    *,
    shot_image_prompt_ids: list[str],
    image_headings: Mapping[str, str],
    board_primary_subjects: Mapping[str, tuple[str, str]],
    locks: Iterable[ContinuityLock],
) -> list[str]:
    if not in_frame_subjects or not image_headings:
        return []
    subject_set = set(in_frame_subjects)
    matched: set[str] = set()
    for img_id in shot_image_prompt_ids:
        if img_id in image_headings:
            matched.add(img_id)
    for lock in locks:
        if lock.entry in subject_set:
            for img_id in lock.images:
                if img_id in image_headings:
                    matched.add(img_id)
    for img_id in image_headings:
        if img_id in matched:
            continue
        primary = board_primary_subjects.get(img_id)
        if primary is not None and primary in subject_set:
            matched.add(img_id)
    return [img_id for img_id in image_headings if img_id in matched]


def _warn_unattached_boards_for_shot(
    *,
    shot_id: str,
    shot_input: str,
    basis_value: str,
    shot_image_prompt_ids: list[str],
    image_headings: Mapping[str, str],
    board_primary_subjects: Mapping[str, tuple[str, str]],
    locks: Iterable[ContinuityLock],
    warnings: list[str],
) -> None:
    """Soft warning (a): existing IMG boards for in-frame subjects not attached in 输入参考图."""
    if (
        not shot_input
        or not image_headings
        or _is_explicit_text_to_video(shot_input)
        or _has_pending_references(shot_input)
        or "待补参考图" in shot_input
        or _is_none(shot_input)
    ):
        return
    in_frame = _in_frame_board_subjects(basis_value)
    if not in_frame:
        return
    slots = _slot_matches(canonical_slot_punctuation(strip_pending_suffix(shot_input)))
    if not slots:
        return
    # Any REF slot or any PLAN slot pointing outside this shot (e.g., an IMG board
    # or another shot's keyframe) means this shot is not bare self-SHOT only.
    if any(
        kind == "REF" or (kind == "PLAN" and groups[2] != shot_id)
        for _start, _end, kind, groups in slots
    ):
        return
    matched_boards = _matching_board_ids_for_shot(
        in_frame,
        shot_image_prompt_ids=shot_image_prompt_ids,
        image_headings=image_headings,
        board_primary_subjects=board_primary_subjects,
        locks=locks,
    )
    if not matched_boards:
        return
    warnings.append(
        f"{shot_id}: 入画出场设定在《图片提示词.md》已有对应设定板（{'、'.join(matched_boards)}），"
        "但输入参考图只挂了指向本镜首帧的槽位，出首帧时不会带入这些板子；"
        "请核对是否在输入参考图补挂 PLAN-...（或已落盘的 REF-...），"
        "确认不垫板时改写「无（文生视频）」"
    )


def _warn_rendered_plan_boards(
    *,
    owner: str,
    input_value: str,
    rendered_boards: Mapping[str, str],
    warnings: list[str],
) -> None:
    """Soft warning (b): PLAN-... points to an IMG-... that already has an image file on disk."""
    if not input_value or not rendered_boards or _is_none(input_value):
        return
    slots = _slot_matches(canonical_slot_punctuation(strip_pending_suffix(input_value)))
    for _start, _end, kind, groups in slots:
        if kind != "PLAN":
            continue
        slot_id, locator = groups[0], groups[2]
        if locator.startswith("IMG-") and locator in rendered_boards:
            warnings.append(
                f"{owner}: {slot_id} 指向的 {locator} 已在项目内有落盘图片（{rendered_boards[locator]}），"
                "投产时会跳过 PLAN 槽位；如需带入该设定板，请将其改绑为 REF-... 槽位"
            )


def validate_episode_with_warnings(
    episode: Path, project_root: Optional[Path] = None, *, partial: bool = False
) -> ValidationResult:
    """Return blocking contract errors and soft warnings for ``episode``.

    By default all five documents are required. ``partial`` checks only the
    documents that exist: rules that need a missing document are skipped, never
    reported as passing or failing.
    """
    episode = episode.resolve()
    texts = {
        name: (episode / name).read_text(encoding="utf-8")
        for name in REQUIRED_DOCUMENTS
        if (episode / name).is_file()
    }
    return validate_documents_with_warnings(
        texts,
        (project_root or episode.parent.parent).resolve(),
        partial=partial,
        episode_dir=episode,
    )


def validate_episode(
    episode: Path, project_root: Optional[Path] = None, *, partial: bool = False
) -> list[str]:
    """Return all blocking deterministic contract errors for ``episode``."""
    return validate_episode_with_warnings(episode, project_root, partial=partial).errors


def collect_warnings(
    texts: "Mapping[str, Optional[str]]",
    project_root: Optional[Path],
    *,
    partial: bool = False,
    episode_dir: Optional[Path] = None,
) -> list[str]:
    """Return only the non-blocking soft warnings for ``texts``."""
    return validate_documents_with_warnings(
        texts, project_root, partial=partial, episode_dir=episode_dir
    ).warnings


def validate_documents(
    texts: "Mapping[str, Optional[str]]",
    project_root: Optional[Path],
    *,
    partial: bool = False,
) -> list[str]:
    """Return only blocking deterministic contract errors for ``texts``."""
    return validate_documents_with_warnings(texts, project_root, partial=partial).errors


def validate_documents_with_warnings(
    texts: "Mapping[str, Optional[str]]",
    project_root: Optional[Path],
    *,
    partial: bool = False,
    episode_dir: Optional[Path] = None,
) -> ValidationResult:
    """Validate document text in hand, returning blocking errors and soft warnings.

    A missing or None entry is a missing document. ``project_root`` None skips
    only what needs the disk: whether a REF file exists, and the project's
    prompt language.
    """
    errors: list[str] = []
    warnings: list[str] = []
    missing = [name for name in REQUIRED_DOCUMENTS if texts.get(name) is None]
    if missing and not partial:
        return ValidationResult([f"缺少创作文档: {', '.join(missing)}"], [])
    present = frozenset(REQUIRED_DOCUMENTS) - frozenset(missing)
    if partial:
        present = frozenset(
            name for name in present if not _is_unfilled_scaffold(texts.get(name))
        )
    if not present:
        # A partial check before any document exists has nothing to fail on;
        # the CLI says so instead of reporting an error the creator cannot fix.
        return ValidationResult([], [])

    def read(name: str, *, preserve_copyable: bool = False) -> str:
        raw = _normalize_text(texts.get(name) or "")
        stripped, has_unclosed = _scan_html_comments(
            raw, preserve_copyable=preserve_copyable
        )
        if name in present and has_unclosed:
            errors.append(f"{name}: 存在未闭合的 HTML 注释（缺少 `-->`）")
        return stripped

    has_screenplay = "剧本.md" in present
    has_visual = "视觉设定.md" in present
    has_images = "图片提示词.md" in present
    has_storyboard = "分镜.md" in present
    has_video = "视频提示词.md" in present
    images = read("图片提示词.md", preserve_copyable=True)
    storyboard = read("分镜.md", preserve_copyable=True)
    video = read("视频提示词.md", preserve_copyable=True)
    visual = read("视觉设定.md")
    screenplay = read("剧本.md")
    if has_screenplay:
        for candidate_line in SCENE_LINE_CANDIDATE_RE.findall(screenplay):
            if _valid_scene_heading_id(candidate_line) is None:
                errors.append(
                    "剧本.md: 场景标题必须写成 ## <场景 ID> 内|外|内外 · 地点 · 时间: "
                    + _excerpt(candidate_line)
                )
    scene_headings = [
        match.group("scene")
        for match in FULL_SCENE_HEADING_RE.finditer(screenplay)
        if match.group("location").strip() and match.group("time").strip()
    ]
    scenes = frozenset(scene_headings)
    known_scenes = scenes if has_screenplay else None
    if has_screenplay and not scenes:
        errors.append(
            "剧本.md: 没有可解析的场景标题；场景标题写成 ## <场景 ID> 内|外|内外 · 地点 · 时间"
        )
    if len(scene_headings) != len(scenes):
        errors.append("剧本.md: 场景 ID 重复")
    if has_storyboard:
        for blocking_line in BLOCKING_LINE_RE.findall(storyboard):
            matched_blocking = BLOCKING_HEADING_RE.fullmatch(blocking_line)
            if matched_blocking is None or not matched_blocking.group(2).strip():
                errors.append(
                    "分镜.md: 场景站位标题必须写成 ## 场景站位 · <场景 ID> · <地点名>: "
                    + _excerpt(blocking_line)
                )
            elif known_scenes is not None and matched_blocking.group(1) not in known_scenes:
                errors.append(
                    f"分镜.md: 场景站位场景不在《剧本.md》中: {matched_blocking.group(1)}"
                )
    unfilmed = (
        _unfilmed_scenes(storyboard, scenes, errors)
        if has_storyboard and has_screenplay
        else {}
    )
    claimed_scenes: set[str] = set()
    shot_scene_map: dict[str, list[str]] = {}
    locks = _continuity_locks(visual, errors)
    visual_entries = _visual_entries(visual, errors, warnings)
    role_voices = _role_voices(visual, errors)
    voices = VoiceContext(
        characters=frozenset(
            entry.name for entry in visual_entries if entry.category == "人物"
        ),
        records=_voice_records(visual, errors),
        dialogue=_screenplay_dialogue(screenplay),
        has_visual=has_visual,
        has_screenplay=has_screenplay,
    )
    _check_role_voices(visual_entries, role_voices, voices, errors)
    if has_screenplay:
        _check_misplaced_voice_tags(screenplay, warnings)
    other_headings = {
        match.group(2).strip(): match.group(1).strip()
        for match in OTHER_SETTING_HEADING_RE.finditer(visual)
        if match.group(1).strip() not in VISUAL_CATEGORIES
        and not match.group(1).strip().startswith("MUSIC-")
    }
    shots = _sections(storyboard, "SHOT")
    all_image_headings, image_pairs = _titled_headings(images, "IMG")
    image_headings = dict(image_pairs)
    # A planned picture names the board or keyframe that already decides what it
    # depicts, so both indexes have to exist before any declaration is read.
    entries = EntryIndex(
        images=image_headings if has_images else None,
        shots=frozenset(shots) if has_storyboard else None,
    )
    if len(image_pairs) != len(all_image_headings):
        errors.append("图片提示词.md: IMG 标题必须写成 ## IMG-... · <名称>")
    if len(image_pairs) != len(image_headings) or len(all_image_headings) != len(
        set(all_image_headings)
    ):
        errors.append("图片提示词.md: IMG 标题 ID 重复")
    image_prompts: dict[str, Optional[str]] = {}
    image_purposes: dict[str, str] = {}
    for image_id, body in _sections(images, "IMG").items():
        img_fields = _fields(body, owner=image_id, errors=errors)
        image_purposes[image_id] = img_fields.get("用途", "")
        reference_value = img_fields.get("参考", "")
        if not reference_value:
            errors.append(f"{image_id}: 缺少参考字段")
        elif _has_pending_references(reference_value) or "待补参考图" in reference_value:
            errors.append(f"{image_id}: 图片提示词参考不能留有待补参考图")
        elif _contains_plan_token(reference_value):
            errors.append(
                f"{image_id}: 图片提示词参考只能使用真实图片 REF 槽位或无外部参考，不能使用 PLAN 槽位"
            )
        elif _is_no_external_reference(reference_value):
            pass
        elif _contains_ref_token(reference_value):
            _references(
                reference_value, image_id, project_root, errors, entries
            )
        else:
            errors.append(
                f"{image_id}: 参考必须声明无外部参考或使用完整 REF 语法"
            )
        image_prompt = _copyable_prompt(body)
        image_prompts[image_id] = image_prompt
        if image_prompt is None:
            errors.append(
                f"{image_id}: 缺少唯一且非空的可复制提示词"
                + _copyable_prompt_cause(body)
            )

    motions = _sections(video, "MOTION")
    for name, document in (
        ("图片提示词.md", images),
        ("分镜.md", storyboard),
        ("视频提示词.md", video),
    ):
        _glued_id_headings(document, name, errors)
    shot_ids, named_shots = _titled_headings(storyboard, "SHOT")
    motion_ids, named_motions = _titled_headings(video, "MOTION")
    if len(shot_ids) != len(set(shot_ids)):
        errors.append("分镜.md: SHOT 标题 ID 重复")
    if len(motion_ids) != len(set(motion_ids)):
        errors.append("视频提示词.md: MOTION 标题 ID 重复")
    group_ids = _titled_headings(video, "GROUP")[0]
    if len(group_ids) != len(set(group_ids)):
        errors.append("视频提示词.md: GROUP 标题 ID 重复")
    music_ids, named_music = _titled_headings(video, "MUSIC")
    if len(music_ids) != len(set(music_ids)):
        errors.append("视频提示词.md: MUSIC 标题 ID 重复")
    if len(named_music) != len(music_ids):
        errors.append("视频提示词.md: MUSIC 标题必须写成 ## MUSIC-... · <名称>")
    for music_id, body in _sections(video, "MUSIC").items():
        _fields(body, owner=music_id, errors=errors)
        if _copyable_markers(body, "可复制提示词") and _copyable_prompt(body) is None:
            errors.append(
                f"{music_id}: 缺少唯一且非空的可复制提示词"
                + _copyable_prompt_cause(body)
            )
    if len(named_shots) != len(shot_ids):
        errors.append("分镜.md: SHOT 标题必须写成 ## SHOT-... · <名称>")
    if len(named_motions) != len(motion_ids):
        errors.append("视频提示词.md: MOTION 标题必须写成 ## MOTION-... · <名称>")
    if has_storyboard and not shots:
        errors.append("分镜.md: 没有 SHOT 条目")
    if has_video and not motions:
        errors.append("视频提示词.md: 没有 MOTION 条目")

    motion_by_shot: dict[str, tuple[str, str, Optional[str]]] = {}
    motion_duration: dict[str, str] = {}
    motion_fields_by_id: dict[str, dict[str, str]] = {}
    motion_prompts_by_id: dict[str, Optional[str]] = {}
    motion_prompts_list: list[Optional[str]] = []
    for motion_id, body in motions.items():
        fields = _fields(body, owner=motion_id, errors=errors)
        motion_fields_by_id[motion_id] = fields
        shot_id = _plain(fields.get("分镜", ""))
        motion_duration[shot_id] = _plain(fields.get("时长", ""))
        if _unreadable_seconds(fields.get("时长", "")):
            errors.append(_duration_format_error(motion_id, fields["时长"]))
        copyable_prompt = _copyable_prompt(body)
        motion_prompts_by_id[motion_id] = copyable_prompt
        motion_prompts_list.append(copyable_prompt)
        if not shot_id:
            errors.append(f"{motion_id}: 缺少分镜字段")
        elif shot_id in motion_by_shot:
            errors.append(f"{motion_id}: 分镜 {shot_id} 被多个 MOTION 引用")
        else:
            motion_by_shot[shot_id] = (motion_id, body, copyable_prompt)
        if motion_id.removeprefix("MOTION-") != shot_id.removeprefix("SHOT-"):
            errors.append(f"{motion_id}: ID 必须与分镜 {shot_id} 一一对应")
        if copyable_prompt is None:
            errors.append(
                f"{motion_id}: 缺少唯一且非空的可复制提示词"
                + _copyable_prompt_cause(body)
            )

    if has_storyboard and has_video and set(motion_by_shot) != set(shots):
        errors.append("分镜.md/视频提示词.md: SHOT 与 MOTION 未一一对应")

    board_primary_subjects = (
        _resolve_board_primary_subjects(image_headings, image_purposes, visual_entries)
        if has_images and has_visual
        else {}
    )
    resolved_episode_dir = _infer_episode_dir(
        project_root,
        episode_dir,
        (*shot_ids, *motion_ids, *scene_headings),
    )
    rendered_boards = (
        find_rendered_board_images(resolved_episode_dir, project_root)
        if resolved_episode_dir is not None and project_root is not None
        else {}
    )

    def check_motion(
        motion_id: str,
        motion_body: str,
        upstream_input: str,
    ) -> None:
        """MOTION rules evaluated against the MOTION's own 输入参考图."""
        motion_fields = motion_fields_by_id.get(motion_id)
        if motion_fields is None:
            motion_fields = _fields(motion_body, owner=motion_id, errors=errors)
        motion_input = motion_fields.get("输入参考图", "")
        if not motion_input:
            errors.append(f"{motion_id}: 缺少输入参考图字段")
        else:
            before_motion_ref_errors = len(errors)
            _references(motion_input, motion_id, project_root, errors, entries)
            if len(errors) == before_motion_ref_errors:
                _warn_rendered_plan_boards(
                    owner=motion_id,
                    input_value=motion_input,
                    rendered_boards=rendered_boards,
                    warnings=warnings,
                )
        if "参考音频" in motion_fields:
            _audio_references(
                motion_fields["参考音频"],
                motion_id,
                project_root,
                errors,
                image_slots=[
                    item[3][0]
                    for item in _slot_matches(
                        canonical_slot_punctuation(
                            strip_pending_suffix(motion_input)
                        )
                    )
                ],
                voices=voices,
            )

        governing_input = motion_input or upstream_input
        if _has_pending_references(motion_input) or _has_pending_references(upstream_input):
            errors.append(f"{motion_id}: 仍有待补参考图，不能生成最终视频提示词")

        sends_pictures = bool(governing_input) and not _is_none(governing_input)
        expected_mode = "图生视频" if sends_pictures else "文生视频"
        if _plain(motion_fields.get("生成方式", "")) != expected_mode:
            errors.append(f"{motion_id}: 生成方式应为{expected_mode}")
        anchor = _plain(motion_fields.get("开场画面", ""))
        if not sends_pictures:
            if governing_input and not _is_explicit_text_to_video(governing_input):
                errors.append(
                    f"{motion_id}: 无真实输入参考图时不能擅自改成文生视频；"
                    "请先绑定已有图片、列出待补图片，或写「输入参考图：无」"
                )
            if not anchor or anchor == "无":
                errors.append(f"{motion_id}: 文生视频缺少开场画面")

    collected_keyframes: list[Optional[str]] = []
    shot_durations: dict[str, Optional[float]] = {}
    for shot_id, shot_body in shots.items():
        fields = _fields(shot_body, owner=shot_id, errors=errors)
        source_value = fields.get("来源", "")
        shot_scenes = _shot_sources(source_value, shot_id, known_scenes, errors)
        claimed_scenes.update(shot_scenes)
        shot_scene_map[shot_id] = shot_scenes
        shot_seconds = _declared_seconds(_plain(fields.get("时长", "")))
        if _unreadable_seconds(fields.get("时长", "")):
            errors.append(_duration_format_error(shot_id, fields["时长"]))
        shot_durations[shot_id] = shot_seconds
        motion_seconds = _declared_seconds(motion_duration.get(shot_id, ""))
        if (
            shot_seconds is not None
            and motion_seconds is not None
            and shot_seconds != motion_seconds
        ):
            errors.append(
                f"{shot_id}: 分镜时长 {shot_seconds:g} 秒与视频提示词 "
                f"{motion_seconds:g} 秒不一致；视频提示词时长必须与分镜一致"
            )
        image_value = fields.get("图片提示词项", "")
        shot_image_prompt_ids: list[str] = []
        if image_value and not _is_none(image_value):
            image_refs = IMG_RE.findall(image_value)
            image_remainder = IMG_RE.sub("", image_value).strip("；。 ")
            if (
                len(image_refs) != len(re.findall(r"\bIMG-[A-Z0-9-]+\b", image_value))
                or image_remainder
            ):
                errors.append(f"{shot_id}: 图片提示词项语法不完整")
            for image_id, label, _ in image_refs:
                shot_image_prompt_ids.append(image_id)
                if not has_images:
                    continue
                if image_id not in image_headings:
                    errors.append(f"{shot_id}: IMG 标题不存在: {image_id}")
                elif label != image_headings[image_id]:
                    errors.append(f"{shot_id}: IMG 名称与标题不一致: {image_id}")

        shot_input = fields.get("输入参考图", "")
        shot_input_valid = False
        if not shot_input:
            errors.append(f"{shot_id}: 缺少输入参考图字段")
        else:
            before_shot_ref_errors = len(errors)
            _references(shot_input, shot_id, project_root, errors, entries)
            shot_input_valid = len(errors) == before_shot_ref_errors
        if "参考音频" in fields:
            errors.append(
                f"{shot_id}: 参考音频写在《视频提示词.md》的 MOTION 条目里，分镜不登记"
            )

        basis_value = fields.get("出场设定", "")
        if not basis_value:
            errors.append(f"{shot_id}: 缺少出场设定字段")
        elif has_visual:
            _visual_basis(
                basis_value, shot_id, visual_entries, other_headings, errors
            )
        if shot_input_valid:
            if has_images:
                _warn_unattached_boards_for_shot(
                    shot_id=shot_id,
                    shot_input=shot_input,
                    basis_value=basis_value,
                    shot_image_prompt_ids=shot_image_prompt_ids,
                    image_headings=image_headings,
                    board_primary_subjects=board_primary_subjects,
                    locks=locks,
                    warnings=warnings,
                )
            _warn_rendered_plan_boards(
                owner=shot_id,
                input_value=shot_input,
                rendered_boards=rendered_boards,
                warnings=warnings,
            )
        keyframe = _copyable_prompt(shot_body, heading="首帧提示词")
        collected_keyframes.append(keyframe)
        if keyframe is None:
            errors.append(
                f"{shot_id}: 缺少唯一且非空的首帧提示词"
                + _copyable_prompt_cause(shot_body, heading="首帧提示词")
            )
        if _copyable_markers(shot_body, "尾帧提示词"):
            closing = _copyable_prompt(shot_body, heading="尾帧提示词")
            collected_keyframes.append(closing)
            if closing is None:
                errors.append(
                    f"{shot_id}: 尾帧提示词不是唯一且非空的可复制正文"
                    + _copyable_prompt_cause(shot_body, heading="尾帧提示词")
                )

        motion = motion_by_shot.get(shot_id)
        if not motion:
            continue
        motion_id, motion_body, _copyable_prompt_unused = motion
        check_motion(motion_id, motion_body, shot_input)

    if not has_storyboard:
        for motion_id, motion_body in motions.items():
            own_input = motion_fields_by_id[motion_id].get("输入参考图", "")
            check_motion(motion_id, motion_body, own_input)

    for scene_id in scene_headings if has_storyboard else ():
        if scene_id in claimed_scenes or scene_id in unfilmed:
            continue
        errors.append(
            f"分镜.md: 场景 {scene_id} 没有对应镜头；"
            "要拍就写进某一镜的来源，不拍就写进未拍场次并给出理由"
        )
    for scene_id in sorted(set(unfilmed) & claimed_scenes):
        errors.append(f"分镜.md: 场景 {scene_id} 既有对应镜头又记为未拍")

    group_members = _check_delivery_groups(
        _sections(video, "GROUP"),
        video=video,
        motions=motions,
        motion_duration=motion_duration,
        shot_order=list(shots) if has_storyboard else None,
        shot_scenes=shot_scene_map,
        errors=errors,
        project_root=project_root,
        entries=entries,
        motion_fields_by_id=motion_fields_by_id,
        partial=partial,
        voices=voices,
    )
    for group_id, (_, _, group_input) in group_members.items():
        _warn_rendered_plan_boards(
            owner=group_id,
            input_value=group_input,
            rendered_boards=rendered_boards,
            warnings=warnings,
        )

    image_family_prompts: list[Optional[str]] = [
        *(image_prompts.values() if has_images else ()),
        *collected_keyframes,
    ]
    video_family_prompts: list[Optional[str]] = [
        *motion_prompts_list,
        *(info[1] for info in group_members.values()),
    ]
    _check_language_designators(
        project_root,
        entries=visual_entries,
        warnings=warnings,
        has_image_family=has_images or has_storyboard,
        has_video_family=has_video,
        image_prompts=image_family_prompts,
        video_prompts=video_family_prompts,
        fallback_texts=(visual if has_visual else "", screenplay if has_screenplay else ""),
    )
    if has_video:
        _check_motion_speech_rates(
            project_root,
            motions=motions,
            motion_fields_by_id=motion_fields_by_id,
            motion_prompts_by_id=motion_prompts_by_id,
            shot_durations=shot_durations,
            warnings=warnings,
        )
    _check_continuity_locks(
        locks,
        shots=shots if has_storyboard else None,
        image_prompts=image_prompts if has_images else None,
        errors=errors,
    )
    return ValidationResult(errors, warnings)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("episode", type=Path, help="包含五份 Markdown 的剧集目录")
    parser.add_argument("--project-root", type=Path, help="用于解析 REF 项目相对路径")
    parser.add_argument(
        "--partial",
        action="store_true",
        help="只核对已有的文档；缺少的文档相关规则跳过，不算通过也不算失败",
    )
    args = parser.parse_args()
    # 诊断与剧集路径都是中文。stdout 重定向时 Windows 用 ANSI 代码页，默认的
    # strict 处理器会在打印这一步抛错；stderr 早就是 backslashreplace，这里让
    # stdout 用同一个处理器：能编码就照常显示中文，不能编码才退成转义。
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(errors="backslashreplace")
    result = validate_episode_with_warnings(
        args.episode, args.project_root, partial=args.partial
    )
    for warning in result.warnings:
        print(f"WARNING: {warning}")
    if result.errors:
        for error in result.errors:
            print(f"ERROR: {error}")
        return 1
    missing = (
        missing_documents(args.episode, ignore_unfilled_scaffolds=True)
        if args.partial
        else []
    )
    if len(missing) == len(REQUIRED_DOCUMENTS):
        print(f"OK（局部）: {args.episode}；还没有创作文档，没有可核对的内容")
    elif missing:
        print(f"OK（局部）: {args.episode}；未核对与这些文档相关的规则: {', '.join(missing)}")
    else:
        print(f"OK: {args.episode}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
