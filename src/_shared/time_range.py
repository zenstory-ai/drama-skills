"""Time-range grammar of the cut list, vendored into standalone skill scripts.

Source of truth for `tools/sync_shared.py`. Do not import this module directly
from `skills/*/scripts/*.py` (skills must remain self-contained standalone
units); instead run `python3 tools/sync_shared.py --write` to sync the marked
region into each consumer script.
"""

from __future__ import annotations

import re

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
