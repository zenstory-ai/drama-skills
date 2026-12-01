"""Canonical punctuation of reference-slot declarations, vendored into standalone skill scripts.

Source of truth for `tools/sync_shared.py`. Do not import this module directly
from `skills/*/scripts/*.py` (skills must remain self-contained standalone
units); instead run `python3 tools/sync_shared.py --write` to sync the marked
region into each consumer script.
"""

from __future__ import annotations

import re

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
_SLOT_SCOPE_PUNCTUATION_RE = re.compile(r"[ \t]*《([^》\n]*)》[ \t]*[（(]([^（）()\n]*)[）)]")
# A scope key is recognised only where a field starts: at the opening of the
# bracket or right after a ；/; separator. A key word inside a value --
# `控制：角色：林晚的脸型` -- is value text and is never rewritten.
_SLOT_SCOPE_KEYS = r"(用途|角色|不得控制|控制)[ \t]*[：:][ \t]*"
_SLOT_SCOPE_FIRST_KEY_RE = re.compile(_SLOT_SCOPE_KEYS)
_SLOT_SCOPE_NEXT_KEY_RE = re.compile(r"[ \t]*[；;][ \t]*" + _SLOT_SCOPE_KEYS)
_SLOT_JOIN_RE = re.compile(r"[ \t]*[；;][ \t]*(?=(?:REF|PLAN)-[A-Za-z0-9])", re.IGNORECASE)


def canonical_slot_punctuation(value: str) -> str:
    """`REF-A(顺序:1)・ a.png 《名》(控制:脸; 不得控制:衣服)` -> the fullwidth form."""

    def head(match: re.Match[str]) -> str:
        return f"{match.group(1)}（顺序：{match.group(2)}）· "

    def scope(match: re.Match[str]) -> str:
        inner = match.group(2).strip(" \t")
        key = _SLOT_SCOPE_FIRST_KEY_RE.match(inner)
        if key is None:
            return match.group(0)
        parts = []
        while key is not None:
            following = _SLOT_SCOPE_NEXT_KEY_RE.search(inner, key.end())
            end = following.start() if following is not None else len(inner)
            parts.append(key.group(1) + "：" + inner[key.end():end].strip(" \t"))
            key = following
        return f"《{match.group(1)}》（{'；'.join(parts)}）"

    value = _SLOT_HEAD_PUNCTUATION_RE.sub(head, value)
    value = _SLOT_SCOPE_PUNCTUATION_RE.sub(scope, value)
    return _SLOT_JOIN_RE.sub("；", value)

# The empty and pending forms of 输入参考图 / 参考. Every reader asks these
# same questions, so `无(文生视频)` or `无(待补参考图：…)` cannot be text-to-video
# for one stage and a broken declaration for the next.
_NONE_BRACKETS = {"（": "）", "(": ")"}
_PENDING_SUFFIX_RE = re.compile(r"[；;][ \t]*待补参考图[：:][^；;。\n]+。?$")
_NO_EXTERNAL_RE = re.compile(r"无(?:外部参考)?(?:（[^）\n]+）|\([^)\n]+\))?(?:[；;][^\n]*)?。?")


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
    return _PENDING_SUFFIX_RE.sub("", value.strip())


def is_no_external_reference(value: str) -> bool:
    """An image prompt's 参考 that sends no picture: `无`, `无外部参考`, a note, a remark."""
    stripped = value.strip()
    return (
        not _mentions_slot(stripped)
        and "待补参考图" not in stripped
        and bool(_NO_EXTERNAL_RE.fullmatch(stripped))
    )
# END SHARED: ref_slots
