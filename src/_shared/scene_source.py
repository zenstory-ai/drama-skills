"""The scene ids a 分镜.md `来源` field names, vendored into standalone skill scripts.

Source of truth for `tools/sync_shared.py`. Do not import this module directly
from `skills/*/scripts/*.py` (skills must remain self-contained standalone
units); instead run `python3 tools/sync_shared.py --write` to sync the marked
region into each consumer script.
"""

from __future__ import annotations

import re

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
