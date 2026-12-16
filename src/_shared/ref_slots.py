"""Canonical punctuation of reference-slot declarations, vendored into standalone skill scripts.

Source of truth for `tools/sync_shared.py`. Do not import this module directly
from `skills/*/scripts/*.py` (skills must remain self-contained standalone
units); instead run `python3 tools/sync_shared.py --write` to sync the marked
region into each consumer script.
"""

from __future__ import annotations

import re
from pathlib import Path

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
