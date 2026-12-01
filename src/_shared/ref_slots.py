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
_SLOT_SCOPE_KEY_RE = re.compile(r"[ \t]*[；;]?[ \t]*(用途|角色|不得控制|控制)[ \t]*[：:][ \t]*")
_SLOT_JOIN_RE = re.compile(r"[ \t]*[；;][ \t]*(?=(?:REF|PLAN)-[A-Za-z0-9])", re.IGNORECASE)


def canonical_slot_punctuation(value: str) -> str:
    """`REF-A(顺序:1)・ a.png 《名》(控制:脸; 不得控制:衣服)` -> the fullwidth form."""

    def head(match: re.Match[str]) -> str:
        return f"{match.group(1)}（顺序：{match.group(2)}）· "

    def scope(match: re.Match[str]) -> str:
        inner = match.group(2).strip(" \t")
        keys = list(_SLOT_SCOPE_KEY_RE.finditer(inner))
        if not keys or keys[0].start() != 0:
            return match.group(0)
        parts = []
        for index, key in enumerate(keys):
            end = keys[index + 1].start() if index + 1 < len(keys) else len(inner)
            text = inner[key.end():end].strip(" \t")
            parts.append(key.group(1) + "：" + text)
        return f"《{match.group(1)}》（{'；'.join(parts)}）"

    value = _SLOT_HEAD_PUNCTUATION_RE.sub(head, value)
    value = _SLOT_SCOPE_PUNCTUATION_RE.sub(scope, value)
    return _SLOT_JOIN_RE.sub("；", value)
# END SHARED: ref_slots
