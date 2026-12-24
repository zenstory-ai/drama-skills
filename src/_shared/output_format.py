"""Which field sets a gateway model's output format, vendored into standalone skill scripts.

Source of truth for `tools/sync_shared.py`. Do not import this module directly
from `skills/*/scripts/*.py` (skills must remain self-contained standalone
units); instead run `python3 tools/sync_shared.py --write` to sync the marked
region into each consumer script.
"""

from __future__ import annotations

# BEGIN SHARED: output_format
# HiAPI models whose returned file type is known: the input field that selects
# it, and the value for each file type. None means the default already returns
# that type. A name ending in `/` or `-` is a prefix; any other is exact. An
# `@route` with fields of its own is listed with its suffix, any other route
# reads like the plain ID. A model that is not listed gets nothing derived and
# `prepare` says so.
_PNG_JPEG: dict[str, str | None] = {"png": "png", "jpeg": "jpeg"}
_PNG_JPEG_WEBP: dict[str, str | None] = {**_PNG_JPEG, "webp": "webp"}
_MP4_MOV: dict[str, str | None] = {"mp4": None, "mov": "mov"}
_ELEVEN: dict[str, str | None] = {"mp3": None, "opus": "opus_48000_128"}
OUTPUT_FORMAT_RULES: dict[str, tuple[str, dict[str, str | None]]] = {
    "gpt-image-2.5-flare@pro": ("output_format", _PNG_JPEG_WEBP),
    "gpt-image-2.5-sunburst@pro": ("output_format", _PNG_JPEG_WEBP),
    "gpt-image-2.6-": ("output_format", _PNG_JPEG_WEBP),
    "nano-banana-3": ("output_format", _PNG_JPEG_WEBP),
    "seedream-5.5": ("output_format", _PNG_JPEG),
    "hunyuan-image-3.0/": ("output_format", _PNG_JPEG),
    "qwen-image-3.0/": ("output_format", _PNG_JPEG),
    "qwen-image-3.0-pro/": ("output_format", _PNG_JPEG),
    "seedance-2.5/": ("output_format", _MP4_MOV),
    "seedance-2.5-flash/": ("output_format", _MP4_MOV),
    "seedance-2.6/": ("output_format", _MP4_MOV),
    "seedance-2.6-flash/": ("output_format", _MP4_MOV),
    "minimax-music-1.5": ("audio_format", {"mp3": "mp3", "wav": "wav"}),
    "minimax-music-2.6": ("audio_format", {"mp3": "mp3", "wav": "wav"}),
    "eleven-v4": ("output_format", _ELEVEN),
    "eleven-v4-turbo": ("output_format", _ELEVEN),
    "qwen-audio-3.0-": ("format", {"mp3": "mp3", "wav": "wav", "opus": "opus"}),
}


def routed_model_id(model: str, route: object) -> str:
    """The lower-case ID with its `@route`, whether the route is in the ID or beside it."""
    name = model.strip().casefold()
    beside = route.strip().casefold() if isinstance(route, str) else ""
    return name if "@" in name or beside in {"", "default"} else f"{name}@{beside}"


def output_format_rule(model: str) -> tuple[str, dict[str, str | None]] | None:
    """The `(field, {file type: value})` rule of one model ID, or None when unknown."""
    name = model.casefold()
    exact = OUTPUT_FORMAT_RULES.get(name)
    if exact is not None:
        return exact
    name = name.split("@", 1)[0]
    for key, rule in OUTPUT_FORMAT_RULES.items():
        if name == key or (key.endswith(("/", "-")) and name.startswith(key)):
            return rule
    return None


def output_file_type(path: str) -> str:
    """`a/b.JPG` -> `jpeg`: the file type a target path asks for."""
    suffix = path.rsplit(".", 1)[-1].casefold()
    return "jpeg" if suffix == "jpg" else suffix
# END SHARED: output_format
