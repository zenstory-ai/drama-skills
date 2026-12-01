"""Time-range grammar of the cut list, vendored into standalone skill scripts.

Source of truth for `tools/sync_shared.py`. Do not import this module directly
from `skills/*/scripts/*.py` (skills must remain self-contained standalone
units); instead run `python3 tools/sync_shared.py --write` to sync the marked
region into each consumer script.
"""

from __future__ import annotations

# BEGIN SHARED: time_range
# A time range in 剪辑单.md: any dash an input method produces (`-–—－−~～`)
# separates the two seconds, and each side is one plain decimal -- `2`, `0.5`
# or `.5` -- so `1..5` is refused instead of crashing float().
RANGE_DASH = r"[-–—－−~～]"
SECONDS = r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)"
# END SHARED: time_range
