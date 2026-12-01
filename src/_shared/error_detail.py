"""Which provider error text may be shown, vendored into standalone skill scripts.

Source of truth for `tools/sync_shared.py`. Do not import this module directly
from `skills/*/scripts/*.py` (skills must remain self-contained standalone
units); instead run `python3 tools/sync_shared.py --write` to sync the marked
region into each consumer script.
"""

from __future__ import annotations

import re

# BEGIN SHARED: error_detail
# A provider's error text is shown only when it carries no location or secret:
# no URL, no absolute path (`/etc/passwd`, `~/x`, a drive letter, a UNC share),
# no bearer token, API key or credential assignment. A slash inside ordinary
# text (`9/16`, `10/min`, `HTTP/1.1`) is not a path and stays.
_UNSAFE_DETAIL_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9+.-]*://"
    r"|(?:^|(?<=[\s\"'(\[<=,:：（「]))~?/[^\s/]"
    r"|\b[A-Za-z]:[\\/]"
    r"|\\\\[^\s\\]+\\"
    r"|\bbearer\s+\S+|\bsk-[A-Za-z0-9_-]{8,}"
    r"|\b(?:authorization|password|passwd|secret|api[_-]?key|access[_-]?token)\s*[:=]",
    re.IGNORECASE,
)


def safe_error_detail(value: object) -> str | None:
    """One short line of provider error text, or None when it may not be shown."""
    if not isinstance(value, str):
        return None
    collapsed = " ".join(value.split())
    if not collapsed or len(collapsed) > 160:
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in collapsed):
        return None
    if _UNSAFE_DETAIL_RE.search(collapsed):
        return None
    return collapsed
# END SHARED: error_detail
