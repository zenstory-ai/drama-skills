#!/usr/bin/env python3
"""Prepare and execute explicitly confirmed short-drama media jobs.

A configured adapter receives one bounded JSON job on stdin and returns local
output files on stdout. The adapter is launched without a shell and only after
a confirmation bound to the exact job and current project inputs. Optional
provider adapters can ship with this skill, but credentials and adapter config
remain outside creator projects.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO

MINIMUM_PYTHON = (3, 9)
if sys.version_info < MINIMUM_PYTHON:
    raise SystemExit(
        "short-drama-produce needs Python {}.{} or newer".format(*MINIMUM_PYTHON)
    )

PROJECT_FILE = "short-drama.json"
PRODUCTION_ROOT = Path(".short-drama/production")
JOB_SCHEMA = "1.0"
JOB_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}")
MAX_JOB_BYTES = 256 * 1024
MAX_RUN_RECORD_BYTES = 256 * 1024
MAX_ADAPTER_RESPONSE_BYTES = 1024 * 1024
MAX_OUTPUT_BYTES = 512 * 1024 * 1024
MAX_INPUT_BYTES = 50 * 1024 * 1024
MAX_TOTAL_INPUT_BYTES = 200 * 1024 * 1024
MAX_TIMEOUT_SECONDS = 3600
PUBLIC_ERROR_CATEGORIES = {
    "authentication",
    "configuration",
    "contract",
    "invalid_request",
    "network",
    "permission",
    "provider_response",
    "rate_limit",
    "server",
    "timeout",
}
PUBLIC_ERROR_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,199}")
MODEL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,199}")
REFERENCE_NOTE = (
    "内置接口可能在提示词末尾补一段参考说明，逐项写明每份素材叫什么、控制什么、不得控制什么，"
    "内容就是这里列出的参考绑定；正文已逐项写出接口要求的素材编号时不补"
)
MODEL_NOT_IN_JOB = "由运行环境决定，本预览看不到"
# Model names of the built-in direct adapters, which always ask for the target's
# own file type. A gateway ID carries a `/` or an `@`.
DIRECT_FORMAT_MODEL_RE = re.compile(r"(?:gpt-image|music-|speech-)[^/@]*", re.IGNORECASE)
DURATION_FIELD_RE = re.compile(
    r"(\d+(?:\.\d+)?)[ \t\u3000]*(?:s|秒)?(?:[ \t\u3000]*(?:（[^（）\n]*）|\([^()\n]*\)))?",
    re.IGNORECASE,
)
ALLOWED_JOB_KEYS = {
    "schema_version",
    "job_id",
    "modality",
    "adapter",
    "prompt",
    "source",
    "source_entry",
    "references",
    "reference_bindings",
    "outputs",
    "parameters",
    "overwrite",
}
STORED_EXECUTION_KEYS = ALLOWED_JOB_KEYS | {"inputs"}
STORED_JOB_KEYS = STORED_EXECUTION_KEYS | {"fingerprint", "prepared_at"}
LEGACY_STORED_EXECUTION_KEYS = STORED_EXECUTION_KEYS - {
    "source_entry",
    "reference_bindings",
}
LEGACY_STORED_JOB_KEYS = LEGACY_STORED_EXECUTION_KEYS | {
    "fingerprint",
    "prepared_at",
}
SECRET_KEYS = {
    "authorization",
    "credential",
    "credentials",
    "password",
    "secret",
    "token",
    "access_token",
    "api_key",
    "apikey",
}
MEDIA_EXTENSIONS = {
    "image": {".png", ".jpg", ".jpeg", ".webp"},
    "video": {".mp4", ".mov", ".webm"},
    "tts": {".wav", ".mp3", ".m4a", ".aac", ".flac", ".opus"},
    "music": {".wav", ".mp3", ".m4a", ".aac", ".flac", ".opus"},
}
MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
    ".opus": "audio/ogg",
}
CREATOR_SOURCE_NAMES = {
    "图片提示词.md": "image",
    "视频提示词.md": "video",
    # A shot's frozen keyframe is a producible image and lives nowhere else, so
    # without this the start frame a video job wants to bind has no stage that
    # can render it.
    "分镜.md": "image",
}
# Which H2 IDs a creator source may select, and where that entry keeps its
# copyable body.
CREATOR_SOURCE_ENTRIES: dict[str, tuple[str | tuple[str, ...], str, str]] = {
    "图片提示词.md": ("IMG-", "可复制提示词", "参考"),
    "视频提示词.md": (("MOTION-", "GROUP-"), "可复制提示词", "输入参考图"),
    "分镜.md": ("SHOT-", "首帧提示词", "输入参考图"),
}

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


REF_SLOT_RE = re.compile(r"REF-[A-Z0-9][A-Z0-9-]{0,79}")
# A slot head, not a bare substring: a real reference file may legitimately be
# named `plan-sheet.png`, and that is not a creator-supplied declaration.
# Slot punctuation is read in either width, with any spacing around the
# separator dot: `（顺序：1）· `, `(顺序:1)·`, `（顺序：1）・ ` are one slot head.
_SLOT_ORDER = r"[（(]顺序[：:][ \t]*([1-9]\d*)[ \t]*[）)][ \t]*[·・][ \t]*"
PLAN_SLOT_HEAD_RE = re.compile(r"PLAN-[A-Za-z0-9][A-Za-z0-9-]{0,79}[（(]顺序[：:]")
# Slot ids are uppercase in every reader; the head above stays case-blind only
# so a lowercase PLAN slot is still recognised as one and refused.
# Scopes are read on canonical punctuation (`canonical_slot_punctuation` runs
# first) with the checker's SCOPE_VALUE, so a value may carry its own note --
# `控制：脸型(不含妆容)` -- and both readers accept the same declarations.
_SLOT_SCOPE = (
    rf"（(?:用途：({SCOPE_VALUE})；)?控制：({SCOPE_VALUE})；不得控制：({SCOPE_VALUE})）"
)
PLAN_SLOT_RE = re.compile(
    r"(?P<slot_id>PLAN-[A-Z0-9][A-Z0-9-]{0,79})" + _SLOT_ORDER
    + r"(?P<locator>(?:IMG|SHOT)-[A-Z0-9-]+)《[^》\n]+》" + _SLOT_SCOPE
)
SOURCE_ENTRY_RE = re.compile(r"[A-Z][A-Z0-9-]{1,99}")
REFERENCE_SUFFIX_RE = r"(?:png|jpe?g|webp)"
# 用途 is the creator-facing question "what does this picture decide here"; the
# job's own `role` is its production translation. The segment is optional so a
# declaration written before that field existed still prepares, and so the
# creator-side diagnostic stays with creator_markdown_check.py.
REFERENCE_LINE_WITH_PURPOSE_RE = re.compile(
    r"((?-i:REF-[A-Z0-9][A-Z0-9-]{0,79}))" + _SLOT_ORDER
    + rf"([^；\n]+?\.{REFERENCE_SUFFIX_RE})《([^》\n]+)》" + _SLOT_SCOPE,
    re.IGNORECASE,
)
BUILTIN_AUDIO_CAPABLE_PROVIDERS = frozenset({"seedance", "minimax-h3", "scenepond"})
BUILTIN_DEFAULT_VIDEO_ROLES = frozenset(
    {
        "first_frame",
        "last_frame",
        "reference_image",
        "reference_video",
        "reference_audio",
    }
)

# A MOTION's `- 参考音频：` line: the speaking character's accepted voice. It
# compiles to role `reference_audio` after the picture bindings, so the audio
# 顺序 stays the provider's own audio numbering (`@音频N`, `<Audio N>`).
AUDIO_REFERENCE_ROLE = "reference_audio"
AUDIO_REFERENCE_LINE_RE = re.compile(
    r"((?-i:REF-[A-Z0-9][A-Z0-9-]{0,79}))" + _SLOT_ORDER
    + r"([^；\n]+?\.(?:wav|mp3|m4a|aac|flac|opus))《([^》\n]+)》"
    + rf"（用途：音色；角色：({SCOPE_VALUE})；控制：({SCOPE_VALUE})；不得控制：({SCOPE_VALUE})）",
    re.IGNORECASE,
)


def _slot_problem(clause: str) -> str:
    """Name the first part of a reference slot that does not read, for the error."""

    text = clause.strip()
    if not re.match(r"(?:REF|PLAN)-[A-Za-z0-9]", text):
        return "slot must start with REF-... or PLAN-..."
    if not re.search(r"[（(]顺序[：:][ \t]*[1-9]\d*[ \t]*[）)]", text):
        return "missing （顺序：N）"
    if not re.search(r"[）)][ \t]*[·・]", text):
        return "missing · between （顺序：N） and the file"
    if text.startswith(("REF-", "ref-")) and not re.search(
        r"\.(?:png|jpe?g|webp|wav|mp3|m4a|aac|flac|opus)[ \t]*《", text, re.IGNORECASE
    ):
        return "file path must end in a supported image or audio extension before 《名称》"
    if not re.search(r"《[^》\n]+》", text):
        return "missing 《名称》"
    if not re.search(r"控制[：:]", text) or not re.search(r"不得控制[：:]", text):
        return "missing （控制：…；不得控制：…）"
    return "slot punctuation does not match （用途：…；控制：…；不得控制：…）"


def _audio_slot_problem(value: str) -> str:
    """Name what is wrong with the first 参考音频 slot that does not read.

    Slots are split with the bracket-aware splitter, so a slot's own
    `；角色：…；控制：…` never cuts it short; 用途 must be 音色, as the checker
    requires.
    """

    try:
        clauses = _split_slot_clauses(value)
    except ValueError:
        return _slot_problem(value)
    for clause in clauses:
        if AUDIO_REFERENCE_LINE_RE.fullmatch(clause.strip()):
            continue
        if re.search(r"用途[：:]", clause) and not re.search(r"用途[：:][ \t]*音色[ \t]*[；;]", clause):
            return "audio slot 用途 must be 音色"
        return _slot_problem(clause)
    return _slot_problem(value)


class ConfirmationRequiredError(RuntimeError):
    """The exact current job has not been explicitly confirmed."""


class AdapterError(RuntimeError):
    """A configured media adapter failed or broke its output contract."""

    def __init__(
        self, message: str, *, public_error: Mapping[str, Any] | None = None
    ) -> None:
        super().__init__(message)
        self.public_error = dict(public_error) if public_error is not None else None


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def find_project(start: Path) -> Path:
    candidate = start.expanduser().resolve()
    if candidate.is_file():
        candidate = candidate.parent
    for directory in (candidate, *candidate.parents):
        if (directory / PROJECT_FILE).is_file():
            return directory
    raise FileNotFoundError(f"no {PROJECT_FILE} found from {start}")


def _relative_path(value: object, *, output: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError("project paths must be strings")
    raw = value.replace("\\", "/")
    pure = PurePosixPath(raw)
    if not raw or pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
        raise ValueError(f"unsafe project-relative path: {value}")
    if pure.parts[0].casefold() == ".short-drama" or pure.name.casefold() == PROJECT_FILE:
        raise ValueError(f"operational project path is not allowed: {value}")
    if output:
        parts = pure.parts
        top_level_production = len(parts) >= 2 and parts[0].casefold() == "production"
        episode_production = (
            len(parts) >= 4
            and parts[0] in {"剧集", "episodes"}
            and re.fullmatch(r"EP\d{3,}", parts[1], re.IGNORECASE) is not None
            and parts[2] in {"制作成果", "production"}
        )
        if not top_level_production and not episode_production:
            raise ValueError(
                "media outputs must use top-level production/ or "
                "剧集|episodes/<EP>/制作成果|production/"
            )
    return pure.as_posix()


def _project_file(root: Path, relative: str, *, create_parent: bool = False) -> Path:
    target = root / relative
    current = root
    for part in PurePosixPath(relative).parts[:-1]:
        current /= part
        if current.exists() and (current.is_symlink() or not current.is_dir()):
            raise ValueError(f"unsafe project directory: {part}")
        if create_parent and not current.exists():
            current.mkdir()
    if target.exists() and (target.is_symlink() or not target.is_file()):
        raise ValueError(f"unsafe project file: {relative}")
    if not target.parent.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"path escapes project root: {relative}")
    return target


def _is_link_or_reparse(details: os.stat_result) -> bool:
    attributes = getattr(details, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return stat.S_ISLNK(details.st_mode) or bool(attributes & reparse_flag)


@contextlib.contextmanager
def _open_project_input(root: Path, relative: str) -> Iterator[BinaryIO]:
    """Open one regular project input without following path components on POSIX."""
    parts = PurePosixPath(relative).parts
    if not parts:
        raise ValueError("job input path is empty")
    if os.name != "nt" and os.open in os.supports_dir_fd:
        directory_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        directory_fd = os.open(root, directory_flags)
        file_fd: int | None = None
        try:
            for part in parts[:-1]:
                next_fd = os.open(
                    part,
                    directory_flags | nofollow,
                    dir_fd=directory_fd,
                )
                os.close(directory_fd)
                directory_fd = next_fd
            file_fd = os.open(
                parts[-1], os.O_RDONLY | nofollow, dir_fd=directory_fd
            )
            details = os.fstat(file_fd)
            if not stat.S_ISREG(details.st_mode):
                raise ValueError(f"job input is not a regular file: {relative}")
            with os.fdopen(file_fd, "rb", closefd=True) as handle:
                file_fd = None
                yield handle
        except FileNotFoundError as exc:
            raise FileNotFoundError(f"job input is missing: {relative}") from exc
        except OSError as exc:
            raise ValueError(f"unsafe job input path: {relative}") from exc
        finally:
            if file_fd is not None:
                os.close(file_fd)
            os.close(directory_fd)
        return

    # Windows lacks portable openat/O_NOFOLLOW support. Reject reparse/symlink
    # components, pin the final file handle, and verify its identity before use.
    path = root
    for part in parts:
        path /= part
        try:
            details = path.lstat()
        except FileNotFoundError as exc:
            raise FileNotFoundError(f"job input is missing: {relative}") from exc
        if _is_link_or_reparse(details):
            raise ValueError(f"unsafe job input path: {relative}")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError(f"job input escapes project root: {relative}")
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode):
        raise ValueError(f"job input is not a regular file: {relative}")
    with path.open("rb") as handle:
        opened = os.fstat(handle.fileno())
        if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise ValueError(f"job input changed while opening: {relative}")
        yield handle


def _hash_project_file_with_size(root: Path, relative: str) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with _open_project_input(root, relative) as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            size += len(chunk)
            if size > MAX_INPUT_BYTES:
                raise ValueError(f"job input exceeds the size limit: {relative}")
            digest.update(chunk)
    return digest.hexdigest(), size


def _read_project_input_bytes(root: Path, relative: str) -> bytes:
    chunks: list[bytes] = []
    size = 0
    with _open_project_input(root, relative) as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            size += len(chunk)
            if size > MAX_INPUT_BYTES:
                raise ValueError(f"job input exceeds the size limit: {relative}")
            chunks.append(chunk)
    return b"".join(chunks)


def _normalize_newlines(text: str) -> str:
    if text.startswith("\ufeff"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _read_project_markdown_text(root: Path, relative: str) -> str:
    if PurePosixPath(relative).suffix.casefold() != ".md":
        raise ValueError("source_entry requires a Markdown source")
    raw = _read_project_input_bytes(root, relative)
    return _normalize_newlines(raw.decode("utf-8"))


def _hash_job_input_with_size(
    root: Path,
    relative: str,
    *,
    source: str | None,
    source_entry: str | None,
) -> tuple[str, int]:
    if (
        source is not None
        and source_entry is not None
        and relative == source
        and PurePosixPath(relative).suffix.casefold() == ".md"
    ):
        raw = _read_project_input_bytes(root, relative)
        document = _normalize_newlines(raw.decode("utf-8"))
        section = _markdown_section(document, source_entry)
        return sha256_bytes(section.strip().encode("utf-8")), len(raw)
    return _hash_project_file_with_size(root, relative)


def _hash_job_input(
    root: Path,
    relative: str,
    *,
    source: str | None,
    source_entry: str | None,
) -> str:
    digest, _ = _hash_job_input_with_size(
        root, relative, source=source, source_entry=source_entry
    )
    return digest


def _snapshot_inputs(
    root: Path, job: Mapping[str, Any], snapshot_root: Path
) -> None:
    inputs = job.get("inputs")
    if not isinstance(inputs, Mapping):
        raise ConfirmationRequiredError("stored job inputs are invalid")
    source_raw = job.get("source")
    source = str(source_raw) if isinstance(source_raw, str) else None
    entry_raw = job.get("source_entry")
    source_entry = str(entry_raw) if isinstance(entry_raw, str) else None
    total = 0
    for relative_value, expected_value in inputs.items():
        relative = _relative_path(relative_value)
        if not isinstance(expected_value, str) or re.fullmatch(
            r"[0-9a-f]{64}", expected_value
        ) is None:
            raise ConfirmationRequiredError("stored job input hash is invalid")
        target = snapshot_root.joinpath(*PurePosixPath(relative).parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256()
        chunks: list[bytes] | None = (
            []
            if (
                source is not None
                and source_entry is not None
                and relative == source
                and PurePosixPath(relative).suffix.casefold() == ".md"
            )
            else None
        )
        size = 0
        try:
            with _open_project_input(root, relative) as incoming, target.open(
                "xb"
            ) as outgoing:
                for chunk in iter(lambda: incoming.read(1024 * 1024), b""):
                    size += len(chunk)
                    total += len(chunk)
                    if size > MAX_INPUT_BYTES or total > MAX_TOTAL_INPUT_BYTES:
                        raise ConfirmationRequiredError(
                            "job inputs exceed the production size limit"
                        )
                    if chunks is not None:
                        chunks.append(chunk)
                    else:
                        digest.update(chunk)
                    outgoing.write(chunk)
            if chunks is not None:
                assert source_entry is not None
                section = _markdown_section(
                    _normalize_newlines(b"".join(chunks).decode("utf-8")),
                    source_entry,
                )
                actual_digest = sha256_bytes(section.strip().encode("utf-8"))
            else:
                actual_digest = digest.hexdigest()
        except (FileNotFoundError, OSError, UnicodeError, ValueError) as exc:
            raise ConfirmationRequiredError(
                "job inputs changed; prepare and confirm again"
            ) from exc
        if actual_digest != expected_value:
            raise ConfirmationRequiredError(
                "job inputs changed; prepare and confirm again"
            )


def _canonical(document: object) -> bytes:
    return json.dumps(
        document, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _check_metadata_parts(parts: tuple[str, ...]) -> None:
    if any(
        not part
        or part in {".", ".."}
        or "/" in part
        or "\\" in part
        for part in parts
    ):
        raise ValueError("production metadata path is invalid")


@contextlib.contextmanager
def _metadata_directory(
    root: Path, parts: tuple[str, ...], *, create: bool
) -> Iterator[tuple[Path, int | None]]:
    """Pin one metadata directory without following project-controlled parents."""
    root = root.resolve()
    _check_metadata_parts(parts)
    all_parts = (".short-drama", "production", *parts)
    directory = root.joinpath(*all_parts)
    if os.name != "nt" and os.open in os.supports_dir_fd:
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
        nofollow = getattr(os, "O_NOFOLLOW", 0)
        directory_fd = os.open(root, flags)
        try:
            try:
                for part in all_parts:
                    try:
                        next_fd = os.open(
                            part, flags | nofollow, dir_fd=directory_fd
                        )
                    except FileNotFoundError:
                        if not create:
                            raise
                        with contextlib.suppress(FileExistsError):
                            os.mkdir(part, mode=0o700, dir_fd=directory_fd)
                        next_fd = os.open(
                            part, flags | nofollow, dir_fd=directory_fd
                        )
                    details = os.fstat(next_fd)
                    if not stat.S_ISDIR(details.st_mode):
                        os.close(next_fd)
                        raise ValueError("production metadata directory is unsafe")
                    os.close(directory_fd)
                    directory_fd = next_fd
            except FileNotFoundError:
                raise
            except OSError as exc:
                raise ValueError("production metadata directory is unsafe") from exc
            yield directory, directory_fd
        finally:
            os.close(directory_fd)
        return

    current = root
    for part in all_parts:
        current /= part
        try:
            details = current.lstat()
        except FileNotFoundError:
            if not create:
                raise
            with contextlib.suppress(FileExistsError):
                current.mkdir(mode=0o700)
            details = current.lstat()
        if _is_link_or_reparse(details) or not stat.S_ISDIR(details.st_mode):
            raise ValueError("production metadata directory is unsafe")
    if not current.resolve().is_relative_to(root.resolve()):
        raise ValueError("production metadata directory escapes the project")
    yield current, None


def _metadata_atomic_json(
    root: Path, directory_parts: tuple[str, ...], name: str, document: Mapping[str, Any]
) -> None:
    _check_metadata_parts((name,))
    content = _canonical(document) + b"\n"
    temporary_name = f".{name}.{uuid.uuid4().hex}.tmp"
    with _metadata_directory(root, directory_parts, create=True) as (
        directory,
        directory_fd,
    ):
        if directory_fd is not None:
            descriptor = -1
            try:
                descriptor = os.open(
                    temporary_name,
                    os.O_WRONLY
                    | os.O_CREAT
                    | os.O_EXCL
                    | getattr(os, "O_NOFOLLOW", 0),
                    0o600,
                    dir_fd=directory_fd,
                )
                with os.fdopen(descriptor, "wb", closefd=True) as handle:
                    descriptor = -1
                    handle.write(content)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(
                    temporary_name,
                    name,
                    src_dir_fd=directory_fd,
                    dst_dir_fd=directory_fd,
                )
                os.fsync(directory_fd)
            finally:
                if descriptor >= 0:
                    os.close(descriptor)
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(temporary_name, dir_fd=directory_fd)
            return

        before = directory.lstat()
        temporary = directory / temporary_name
        try:
            with temporary.open("xb") as handle:
                opened = os.fstat(handle.fileno())
                if not stat.S_ISREG(opened.st_mode):
                    raise ValueError("production metadata file is unsafe")
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            after = directory.lstat()
            if (
                _is_link_or_reparse(after)
                or not stat.S_ISDIR(after.st_mode)
                or (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino)
            ):
                raise ValueError("production metadata directory changed")
            os.replace(temporary, directory / name)
        finally:
            with contextlib.suppress(FileNotFoundError):
                temporary.unlink()


def _metadata_read_json(
    root: Path, directory_parts: tuple[str, ...], name: str, *, maximum: int
) -> object:
    _check_metadata_parts((name,))
    with _metadata_directory(root, directory_parts, create=False) as (
        directory,
        directory_fd,
    ):
        if directory_fd is not None:
            descriptor = os.open(
                name,
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=directory_fd,
            )
            with os.fdopen(descriptor, "rb", closefd=True) as handle:
                details = os.fstat(handle.fileno())
                if not stat.S_ISREG(details.st_mode) or details.st_size > maximum:
                    raise ValueError("production metadata file is unsafe")
                raw = handle.read(maximum + 1)
        else:
            path = directory / name
            before = path.lstat()
            if (
                _is_link_or_reparse(before)
                or not stat.S_ISREG(before.st_mode)
                or before.st_size > maximum
            ):
                raise ValueError("production metadata file is unsafe")
            with path.open("rb") as handle:
                opened = os.fstat(handle.fileno())
                if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                    raise ValueError("production metadata file changed while opening")
                raw = handle.read(maximum + 1)
        if len(raw) > maximum:
            raise ValueError("production metadata file is too large")
        return json.loads(raw.decode("utf-8"))


def _metadata_unlink(
    root: Path, directory_parts: tuple[str, ...], name: str
) -> None:
    _check_metadata_parts((name,))
    with _metadata_directory(root, directory_parts, create=False) as (
        directory,
        directory_fd,
    ):
        if directory_fd is not None:
            os.unlink(name, dir_fd=directory_fd)
        else:
            path = directory / name
            details = path.lstat()
            if _is_link_or_reparse(details) or not stat.S_ISREG(details.st_mode):
                raise ValueError("production metadata file is unsafe")
            path.unlink()


def _metadata_json_names(root: Path, directory_parts: tuple[str, ...]) -> list[str]:
    try:
        with _metadata_directory(root, directory_parts, create=False) as (
            directory,
            directory_fd,
        ):
            names = os.listdir(directory_fd if directory_fd is not None else directory)
    except FileNotFoundError:
        return []
    return sorted(
        name
        for name in names
        if isinstance(name, str)
        and name.endswith(".json")
        and "/" not in name
        and "\\" not in name
    )


@contextlib.contextmanager
def _project_lock(root: Path) -> Iterator[None]:
    with _metadata_directory(root, (), create=True) as (directory, directory_fd):
        if directory_fd is not None:
            descriptor = os.open(
                "lock",
                os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
                0o600,
                dir_fd=directory_fd,
            )
            details = os.fstat(descriptor)
            if not stat.S_ISREG(details.st_mode):
                os.close(descriptor)
                raise ValueError("production lock is unsafe")
            handle_context = os.fdopen(descriptor, "a+b", closefd=True)
        else:
            lock_path = directory / "lock"
            before: os.stat_result | None
            try:
                before = lock_path.lstat()
            except FileNotFoundError:
                before = None
            else:
                if _is_link_or_reparse(before) or not stat.S_ISREG(before.st_mode):
                    raise ValueError("production lock is unsafe")
            handle_context = lock_path.open("a+b")
            opened = os.fstat(handle_context.fileno())
            after = lock_path.lstat()
            if (
                not stat.S_ISREG(opened.st_mode)
                or _is_link_or_reparse(after)
                or not stat.S_ISREG(after.st_mode)
                or (opened.st_dev, opened.st_ino) != (after.st_dev, after.st_ino)
                or (
                    before is not None
                    and (before.st_dev, before.st_ino)
                    != (opened.st_dev, opened.st_ino)
                )
            ):
                handle_context.close()
                raise ValueError("production lock changed while opening")
        with handle_context as handle:
            if os.name == "nt":
                import msvcrt

                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"0")
                    handle.flush()
                handle.seek(0)
                locking = getattr(msvcrt, "locking")  # noqa: B009
                lock = getattr(msvcrt, "LK_LOCK")  # noqa: B009
                unlock = getattr(msvcrt, "LK_UNLCK")  # noqa: B009
                locking(handle.fileno(), lock, 1)
                try:
                    yield
                finally:
                    handle.seek(0)
                    locking(handle.fileno(), unlock, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _job_key(job_id: str) -> str:
    return sha256_bytes(job_id.encode("utf-8"))[:24]


def _job_path(root: Path, job_id: str) -> Path:
    return root / PRODUCTION_ROOT / "jobs" / f"{_job_key(job_id)}.json"


def _confirmation_path(root: Path, job_id: str) -> Path:
    return root / PRODUCTION_ROOT / "confirmations" / f"{_job_key(job_id)}.json"


def _contains_secret_key(value: object) -> bool:
    if isinstance(value, Mapping):
        return any(
            str(key).casefold() in SECRET_KEYS or _contains_secret_key(child)
            for key, child in value.items()
        )
    if isinstance(value, list):
        return any(_contains_secret_key(child) for child in value)
    return False


def _string_list(value: object, *, label: str, limit: int = 32) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{label} must be a string list")
    if len(value) > limit:
        raise ValueError(f"{label} has too many entries")
    return list(value)


def _scope_list(value: object, *, label: str) -> list[str]:
    items = _string_list(value, label=label, limit=32)
    if not items or any(not item.strip() or len(item) > 200 for item in items):
        raise ValueError(f"{label} must contain non-empty bounded text")
    normalized = [item.strip() for item in items]
    folded = [item.casefold() for item in normalized]
    if len(folded) != len(set(folded)):
        raise ValueError(f"{label} must not contain duplicates")
    return normalized


def _canonical_creator_source_modality(source: str | None) -> str | None:
    if source is None:
        return None
    path = PurePosixPath(source)
    if (
        len(path.parts) != 3
        or path.parts[0] not in {"剧集", "episodes"}
        or not path.parts[1]
    ):
        return None
    return CREATOR_SOURCE_NAMES.get(path.name)


def _normalize_reference_bindings(value: object) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 16:
        raise ValueError("reference_bindings must be a list of at most sixteen entries")
    normalized: list[dict[str, Any]] = []
    for index, binding in enumerate(value, 1):
        label = f"reference_bindings[{index}]"
        if not isinstance(binding, Mapping) or set(binding) - {"character"} != {
            "slot_id",
            "order",
            "path",
            "label",
            "role",
            "may_control",
            "must_not_control",
        }:
            raise ValueError(f"{label} fields are invalid")
        slot_id = binding.get("slot_id")
        order = binding.get("order")
        raw_label = binding.get("label")
        role = binding.get("role")
        if not isinstance(slot_id, str) or REF_SLOT_RE.fullmatch(slot_id) is None:
            raise ValueError(f"{label} slot_id is invalid")
        if not isinstance(order, int) or isinstance(order, bool) or order < 1:
            raise ValueError(f"{label} order is invalid")
        if (
            not isinstance(raw_label, str)
            or not raw_label.strip()
            or len(raw_label) > 200
        ):
            raise ValueError(f"{label} label must be non-empty bounded text")
        if not isinstance(role, str) or not role.strip() or len(role) > 80:
            raise ValueError(f"{label} role is invalid")
        character = binding.get("character")
        if "character" in binding and (
            role != AUDIO_REFERENCE_ROLE or not isinstance(character, str)
            or not character.strip() or len(character) > 200
        ):
            raise ValueError(f"{label} character is invalid")
        may_control = _scope_list(
            binding.get("may_control"), label=f"{label}.may_control"
        )
        must_not_control = _scope_list(
            binding.get("must_not_control"), label=f"{label}.must_not_control"
        )
        if {item.casefold() for item in may_control} & {
            item.casefold() for item in must_not_control
        }:
            raise ValueError(f"{label} control scopes must not overlap")
        normalized.append(
            {
                "slot_id": slot_id,
                "order": order,
                "path": _relative_path(binding.get("path")),
                "label": raw_label.strip(),
                "role": role.strip(),
                **({"character": character.strip()} if isinstance(character, str) else {}),
                "may_control": may_control,
                "must_not_control": must_not_control,
            }
        )
    normalized.sort(key=lambda item: int(item["order"]))
    slots = [str(item["slot_id"]) for item in normalized]
    orders = [int(item["order"]) for item in normalized]
    path_roles = [(str(item["path"]), str(item["role"])) for item in normalized]
    if len(slots) != len(set(slots)):
        raise ValueError("reference binding slot_ids must be unique")
    if orders != list(range(1, len(orders) + 1)):
        raise ValueError("reference binding order must be unique and contiguous from 1")
    if len(path_roles) != len(set(path_roles)):
        raise ValueError("reference binding (path, role) pairs must be unique")
    return normalized


_FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})([^\r\n]*)\r?$", re.MULTILINE)
_INLINE_CODE_RE = re.compile(r"(?<!`)(`+)(?!`)([^\r\n]*?)(?<!`)\1(?!`)")
_COPYABLE_BLOCK_RE = re.compile(
    r"^###[ \t\u3000]+(?:可复制提示词|首帧提示词|尾帧提示词)[ \t\u3000]*\r?$",
    re.MULTILINE,
)
_COPYABLE_END_RE = re.compile(r"^#{1,6}[ \t\u3000]+", re.MULTILINE)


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
    last_quote_end: int | None = None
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


def _strip_html_comments(text: str, *, preserve_copyable: bool = False) -> str:
    """Strip HTML comments outside Markdown code spans/fences while keeping line numbers."""
    if "<!--" not in text:
        return text
    out: list[str] = []
    pos = 0
    length = len(text)
    while pos < length:
        comment_open = text.find("<!--", pos)
        if comment_open == -1:
            out.append(text[pos:])
            break
        protected_start: int | None = None
        protected_end: int | None = None

        fence = _FENCE_OPEN_RE.search(text, pos)
        while (
            fence is not None
            and fence.start() < comment_open
            and fence.group(1)[0] == "`"
            and "`" in fence.group(2)
        ):
            fence = _FENCE_OPEN_RE.search(text, fence.end())
        if fence is not None and fence.start() < comment_open:
            marker = fence.group(1)
            after_open = text.find("\n", fence.end())
            if after_open == -1:
                protected_start, protected_end = fence.start(), length
            else:
                close_re = re.compile(
                    rf"^[ \t]{{0,3}}{re.escape(marker[0])}{{{len(marker)},}}[ \t]*\r?$",
                    re.MULTILINE,
                )
                close = close_re.search(text, after_open + 1)
                protected_start = fence.start()
                protected_end = length if close is None else close.end()

        if preserve_copyable:
            copy_block = _COPYABLE_BLOCK_RE.search(text, pos)
            if (
                copy_block is not None
                and copy_block.start() < comment_open
                and (protected_start is None or copy_block.start() < protected_start)
            ):
                protected_start = copy_block.start()
                protected_end = _copyable_protected_end(text, copy_block.end())

        inline_code = _INLINE_CODE_RE.search(text, pos)
        if (
            inline_code is not None
            and inline_code.start() < comment_open
            and (protected_start is None or inline_code.start() < protected_start)
        ):
            protected_start = inline_code.start()
            protected_end = inline_code.end()

        if protected_start is not None and protected_end is not None:
            out.append(text[pos:protected_end])
            pos = protected_end
            continue

        out.append(text[pos:comment_open])
        comment_close = text.find("-->", comment_open + 4)
        if comment_close == -1:
            out.append("\n" * text[comment_open:].count("\n"))
            pos = length
            break
        comment_end = comment_close + 3
        out.append("\n" * text[comment_open:comment_end].count("\n"))
        pos = comment_end
    return "".join(out)


def _strip_field_emphasis(key: str) -> str:
    cleaned = key.strip()
    while True:
        for marker in ("**", "__", "*", "_"):
            if (
                len(cleaned) > 2 * len(marker)
                and cleaned.startswith(marker)
                and cleaned.endswith(marker)
            ):
                inner = cleaned[len(marker) : -len(marker)].strip()
                if inner and marker not in inner:
                    cleaned = inner
                    break
        else:
            return cleaned


def _markdown_section(document: str, source_entry: str) -> str:
    document = _strip_html_comments(
        _normalize_newlines(document), preserve_copyable=True
    )
    heading = re.compile(
        rf"^##[ \t\u3000]+{re.escape(source_entry)}(?:[ \t\u3000]*·.*)?[ \t\u3000]*$",
        re.MULTILINE,
    )
    matches = list(heading.finditer(document))
    if not matches:
        raise ValueError(f"source entry is missing from Markdown: {source_entry}")
    if len(matches) != 1:
        raise ValueError(f"source entry is duplicated in Markdown: {source_entry}")
    match = matches[0]
    next_heading = re.search(r"^##[ \t\u3000]+", document[match.end() :], re.MULTILINE)
    end = match.end() + next_heading.start() if next_heading is not None else len(document)
    return document[match.start() : end]


def _copyable_prompt(
    section: str, heading: str = "可复制提示词"
) -> str:
    section = _normalize_newlines(section)
    markers = list(
        re.finditer(
            rf"^###[ \t\u3000]+{re.escape(heading)}[ \t\u3000]*$",
            section,
            re.MULTILINE,
        )
    )
    if not markers:
        raise ValueError("source entry has no copyable prompt")
    if len(markers) != 1:
        raise ValueError("source entry has duplicate copyable prompts")
    marker = markers[0]
    body = section[marker.end() :]
    following = re.search(r"^#{1,6}[ \t\u3000]+", body, re.MULTILINE)
    if following is not None:
        body = body[: following.start()]
    body_lines = [line for line in body.splitlines() if line.strip()]
    if any(not line.startswith(">") for line in body_lines):
        raise ValueError("source entry copyable prompt contains unquoted content")
    lines = [line[1:].lstrip() for line in body_lines]
    if not lines or not "\n".join(lines).strip():
        raise ValueError("source entry copyable prompt is empty")
    return "\n".join(lines).strip()


def _scope_items(value: str) -> list[str]:
    return [item.strip() for item in re.split(r"[、,，]", value) if item.strip()]


def _contains_ref_token(value: str) -> bool:
    return (
        re.search(r"(?<![A-Za-z0-9-])ref-[A-Za-z0-9]", value, re.IGNORECASE)
        is not None
    )


def _contains_plan_token(value: str) -> bool:
    return "plan-" in value.casefold()


def _split_slot_clauses(value: str) -> list[str]:
    trimmed = value[:-1] if value.endswith("。") else value
    if not trimmed:
        raise ValueError("source entry input-reference declaration is invalid")
    clauses: list[str] = []
    start = 0
    paren_depth = 0
    quote_depth = 0
    for idx, ch in enumerate(trimmed):
        if ch in "（(":
            paren_depth += 1
        elif ch in "）)":
            paren_depth -= 1
            if paren_depth < 0:
                raise ValueError("source entry input-reference declaration is invalid")
        elif ch == "《":
            quote_depth += 1
        elif ch == "》":
            quote_depth -= 1
            if quote_depth < 0:
                raise ValueError("source entry input-reference declaration is invalid")
        elif ch in "；;" and paren_depth == 0 and quote_depth == 0:
            clause = trimmed[start:idx]
            if not clause:
                raise ValueError("source entry input-reference declaration is invalid")
            clauses.append(clause)
            start = idx + 1
    if paren_depth != 0 or quote_depth != 0:
        raise ValueError("source entry input-reference declaration is invalid")
    tail = trimmed[start:]
    if not tail:
        raise ValueError("source entry input-reference declaration is invalid")
    clauses.append(tail)
    return clauses


def _leading_emphasis_markers(text: str) -> tuple[list[str], str]:
    markers: list[str] = []
    remaining = text
    while True:
        for marker in ("**", "__", "*", "_"):
            if remaining.startswith(marker):
                markers.append(marker)
                remaining = remaining[len(marker) :]
                break
        else:
            return markers, remaining


def _unwrap_field_key_value(raw_key: str, raw_value: str) -> tuple[str, str]:
    """Normalize bullet field keys/values whether emphasis wraps the colon or not.

    Supports `- 字段：值`, `- **字段**：值`, `- **字段：** 值`, `* *字段*: 值`,
    and nested emphasis without stripping emphasis that belongs to the value.
    """
    key = _strip_field_emphasis(raw_key)
    value = raw_value
    markers, inner = _leading_emphasis_markers(key)
    inner = inner.strip()
    if markers and inner:
        closing = "".join(reversed(markers))
        stripped_value = value.lstrip(" \t\u3000")
        if stripped_value.startswith(closing) and not any(marker in inner for marker in markers):
            key = inner
            value = stripped_value[len(closing) :]
    return _strip_field_emphasis(key), value.strip()


def _field_values(section: str, field_name: str) -> list[str]:
    """Every value of one `- 字段：值` field, read the way the creator checker reads it.

    `- **参考音频**：…`, `- **参考音频：** …`, and `* *输入参考图*: …` are the same
    fields to a human and to creator_markdown_check.py; reading them any other way
    here would let a bold-colon variant silently drop a reference image or voice
    binding (especially on `GROUP-*` where `输入参考图` is optional).
    """
    values: list[str] = []
    for raw_key, raw_value in re.findall(
        r"^[ \t\u3000]*[-*+][ \t\u3000]+([^：:\n]+)[：:](.+)$",
        section,
        re.MULTILINE,
    ):
        key, value = _unwrap_field_key_value(raw_key, raw_value)
        if key == field_name:
            values.append(value)
    return values


def _is_empty_input_reference(value: str) -> bool:
    """`无` or `无（备注）` in either bracket width (the shared `none_note`)."""
    return none_note(value) is not None


def _markdown_reference_bindings_with_purpose(
    section: str,
    *,
    field_name: str,
    creator_supplied_ok: bool = False,
    allow_missing: bool = False,
) -> list[tuple[dict[str, Any], str | None]]:
    lines = _field_values(section, field_name)
    if not lines:
        if allow_missing:
            return []
        raise ValueError(f"source entry has no {field_name} declaration")
    if len(lines) != 1:
        raise ValueError(f"source entry has duplicate {field_name} declarations")
    value = canonical_slot_punctuation(lines[0].strip())
    if field_name == "输入参考图":
        if creator_supplied_ok:
            value = strip_pending_suffix(value)
            if none_note(value) is not None:
                return []
        else:
            if is_text_to_video(value):
                return []
            if has_pending_references(value) or none_note(value) is not None:
                raise ValueError(
                    "source entry 输入参考图 has pending or unsubmittable references "
                    f"({value}); bind real REF-... files or write 无 / 无（文生视频） "
                    "before producing"
                )
    if field_name == "参考":
        if "待补参考图" in value or has_pending_references(value):
            raise ValueError(
                "source entry 参考 has pending or unsubmittable references "
                f"({value}); bind real REF-... files or write 无 before producing"
            )
        if none_note(value) is not None or is_no_external_reference(value):
            return []
    # A `PLAN-...` slot is a picture the creator attaches in their own tool, so
    # this suite has no file to send. The rendering job that draws a shot's own
    # start frame is unaffected -- it works from the frozen keyframe text, the
    # way it already does for 「待补参考图」 -- so only the job that would have
    # sent these pictures as model inputs refuses. Matched as a slot head rather
    # than a bare substring, or a real file named `plan-sheet.png` would refuse.
    clauses = _split_slot_clauses(value)
    had_plan_slots = False
    parsed: list[tuple[dict[str, Any], str | None]] = []
    for clause in clauses:
        if PLAN_SLOT_HEAD_RE.search(clause):
            if not creator_supplied_ok:
                raise ValueError(
                    "source entry declares creator-supplied references (PLAN-...); "
                    "bind the real files as REF-... before producing"
                )
            if PLAN_SLOT_RE.fullmatch(clause.strip()) is None:
                raise ValueError(
                    "source entry input-reference declaration is invalid: "
                    + _slot_problem(clause)
                )
            had_plan_slots = True
            continue
        match = REFERENCE_LINE_WITH_PURPOSE_RE.fullmatch(clause.strip())
        if match is None:
            raise ValueError(
                "source entry input-reference declaration is invalid: "
                + _slot_problem(clause)
            )
        parsed.append(
            (
                {
                    "slot_id": match.group(1),
                    "order": int(match.group(2)),
                    "path": _relative_path(match.group(3)),
                    "label": match.group(4).strip(),
                    "may_control": _scope_items(match.group(6)),
                    "must_not_control": _scope_items(match.group(7)),
                },
                match.group(5),
            )
        )
    if not parsed:
        if had_plan_slots:
            return []
        raise ValueError("source entry input-reference declaration is invalid")
    if creator_supplied_ok and had_plan_slots:
        original_orders = [int(binding["order"]) for binding, _ in parsed]
        if len(original_orders) != len(set(original_orders)):
            raise ValueError("reference binding order must be unique and contiguous from 1")
        parsed.sort(key=lambda item: int(item[0]["order"]))
        parsed = [
            ({**binding, "order": index}, purpose)
            for index, (binding, purpose) in enumerate(parsed, start=1)
        ]
    return parsed


def _markdown_reference_bindings(
    section: str,
    *,
    field_name: str,
    creator_supplied_ok: bool = False,
    allow_missing: bool = False,
) -> list[dict[str, Any]]:
    return [
        binding
        for binding, _ in _markdown_reference_bindings_with_purpose(
            section,
            field_name=field_name,
            creator_supplied_ok=creator_supplied_ok,
            allow_missing=allow_missing,
        )
    ]


def _markdown_audio_bindings(section: str) -> list[dict[str, Any]]:
    """The MOTION/GROUP 参考音频 slots in audio order; empty when there is none."""
    lines = _field_values(section, "参考音频")
    if not lines:
        return []
    if len(lines) != 1:
        raise ValueError("source entry has duplicate 参考音频 declarations")
    value = canonical_slot_punctuation(lines[0].strip())
    if (
        not _contains_ref_token(value)
        and not PLAN_SLOT_HEAD_RE.search(value)
        and _is_empty_input_reference(value)
    ):
        return []
    matches = list(AUDIO_REFERENCE_LINE_RE.finditer(value))
    cursor = 0
    for index, match in enumerate(matches):
        gap = value[cursor : match.start()]
        if (gap.strip() if index == 0 else gap.strip(" \t")) not in (
            {""} if index == 0 else {"；", ";"}
        ):
            matches = []
            break
        cursor = match.end()
    if not matches or value[cursor:].strip() not in {"", "。"}:
        raise ValueError(
            "source entry 参考音频 declaration is invalid: " + _audio_slot_problem(value)
        )
    bindings = sorted(
        (
            {
                "slot_id": match.group(1),
                "order": int(match.group(2)),
                "path": _relative_path(match.group(3)),
                "label": match.group(4).strip(),
                "character": match.group(5).strip(),
                "may_control": _scope_items(match.group(6)),
                "must_not_control": _scope_items(match.group(7)),
            }
            for match in matches
        ),
        key=lambda binding: binding["order"],
    )
    if [binding["order"] for binding in bindings] != list(range(1, len(bindings) + 1)):
        raise ValueError("source entry 参考音频 order must be contiguous from 1")
    return bindings


def _purpose_to_provider_role(purpose: str | None) -> str:
    if purpose is None:
        return "reference_image"
    cleaned = purpose.strip()
    folded = cleaned.casefold()
    if cleaned in {"起始帧", "首帧"} or folded in {"first_frame", "start_frame"}:
        return "first_frame"
    if cleaned in {"结束帧", "尾帧"} or folded in {"last_frame", "end_frame"}:
        return "last_frame"
    return "reference_image"


def _extract_markdown_source_defaults(
    root: Path, *, source: str, source_entry: str
) -> tuple[str, list[dict[str, Any]]]:
    source_name = PurePosixPath(_relative_path(source)).name
    document = _read_project_markdown_text(root, source)
    section = _markdown_section(document, source_entry)
    if source_entry.startswith("MUSIC-"):
        return _copyable_prompt(section, "可复制提示词"), []
    _, heading, field_name = CREATOR_SOURCE_ENTRIES[source_name]
    extracted_prompt = _copyable_prompt(section, heading)
    creator_supplied_ok = source_name == "分镜.md"
    declared_pictures = _markdown_reference_bindings_with_purpose(
        section,
        field_name=field_name,
        creator_supplied_ok=creator_supplied_ok,
        allow_missing=source_entry.startswith("GROUP-"),
    )
    picture_bindings = [
        {
            **binding,
            "role": _purpose_to_provider_role(purpose),
        }
        for binding, purpose in declared_pictures
    ]
    audio = (
        _markdown_audio_bindings(section)
        if source_name == "视频提示词.md"
        else []
    )
    audio_bindings = [
        {
            **binding,
            "order": len(picture_bindings) + int(binding["order"]),
            "role": AUDIO_REFERENCE_ROLE,
        }
        for binding in audio
    ]
    return extracted_prompt, picture_bindings + audio_bindings


def _verify_markdown_source(
    root: Path,
    *,
    source: str,
    source_entry: str,
    prompt: str,
    bindings: list[dict[str, Any]],
) -> None:
    source_name = PurePosixPath(_relative_path(source)).name
    document = _read_project_markdown_text(root, source)
    section = _markdown_section(document, source_entry)
    if source_entry.startswith("MUSIC-"):
        if _copyable_prompt(section, "可复制提示词") != _normalize_newlines(prompt).strip():
            raise ValueError("job prompt does not match the selected source entry")
        if bindings:
            raise ValueError("job reference bindings do not match the selected source entry")
        return
    _, heading, field_name = CREATOR_SOURCE_ENTRIES[source_name]
    if _copyable_prompt(section, heading) != _normalize_newlines(prompt).strip():
        raise ValueError("job prompt does not match the selected source entry")
    declared = _markdown_reference_bindings(
        section,
        field_name=field_name,
        # 分镜.md is the entry that renders a shot's own start frame. Its
        # reference field records creative intent, not this job's inputs.
        creator_supplied_ok=source_name == "分镜.md",
        allow_missing=source_entry.startswith("GROUP-"),
    )
    # Voices follow the pictures, so neither numbering moves the other. A
    # declared voice missing from the job fails here instead of being dropped
    # on the way to the provider.
    audio = (
        _markdown_audio_bindings(section)
        if source_name == "视频提示词.md"
        else []
    )
    declared = declared + [
        {**binding, "order": len(declared) + binding["order"]} for binding in audio
    ]
    audio_slots = {binding["slot_id"] for binding in audio}
    for binding in bindings:
        if (binding["slot_id"] in audio_slots) != (
            binding["role"] == AUDIO_REFERENCE_ROLE
        ):
            raise ValueError(
                "a 参考音频 slot binds role reference_audio, and only it does"
            )
    comparable = [
        {key: binding[key] for key in (
            "slot_id",
            "order",
            "path",
            "label",
            "may_control",
            "must_not_control",
        )}
        for binding in bindings
    ]
    for binding, comparison in zip(bindings, comparable):
        if "character" in binding:
            comparison["character"] = binding["character"]
    if declared != comparable:
        raise ValueError("job reference bindings do not match the selected source entry")


def _normalize_job(root: Path, raw: object) -> dict[str, Any]:
    if not isinstance(raw, Mapping) or set(raw) - ALLOWED_JOB_KEYS:
        raise ValueError("job contains unsupported fields")
    if raw.get("schema_version", JOB_SCHEMA) != JOB_SCHEMA:
        raise ValueError("unsupported job schema")
    job_id = raw.get("job_id")
    if not isinstance(job_id, str) or JOB_ID_RE.fullmatch(job_id) is None:
        raise ValueError("job_id must be a portable 1-80 character identifier")
    modality = raw.get("modality")
    if modality not in MEDIA_EXTENSIONS:
        raise ValueError("modality must be image, video, tts, or music")
    adapter = raw.get("adapter")
    if not isinstance(adapter, str) or JOB_ID_RE.fullmatch(adapter) is None:
        raise ValueError("adapter must be a portable profile name")
    source_raw = raw.get("source")
    source = _relative_path(source_raw) if source_raw is not None else None
    source_entry = raw.get("source_entry")
    if source_entry is not None and (
        not isinstance(source_entry, str)
        or SOURCE_ENTRY_RE.fullmatch(source_entry) is None
    ):
        raise ValueError("source_entry must be a visible uppercase Markdown entry ID")
    if source_entry is not None and source is None:
        raise ValueError("source_entry requires source")
    creator_source_modality = _canonical_creator_source_modality(source)
    if creator_source_modality == modality and source_entry is None:
        raise ValueError("creator Markdown source requires source_entry")
    if creator_source_modality is not None and modality != creator_source_modality and not (
        creator_source_modality == "video" and modality == "music"
    ):
        raise ValueError("creator Markdown source does not match the job modality")
    expected_entry_prefix: str | tuple[str, ...] | None
    if modality == "music":
        expected_entry_prefix = "MUSIC-"
    elif (
        source is not None
        and PurePosixPath(source).name in CREATOR_SOURCE_ENTRIES
        and creator_source_modality == modality
    ):
        expected_entry_prefix = CREATOR_SOURCE_ENTRIES[PurePosixPath(source).name][0]
    else:
        expected_entry_prefix = None
    if source_entry is not None:
        if modality == "music":
            if source is None or PurePosixPath(source).suffix.casefold() != ".md":
                raise ValueError("source_entry requires a Markdown source")
        elif creator_source_modality != modality:
            raise ValueError("source_entry requires the canonical creator Markdown path")
        if expected_entry_prefix is None or not source_entry.startswith(
            expected_entry_prefix
        ):
            raise ValueError("source_entry does not match the job modality")
    extracted_prompt: str | None = None
    extracted_bindings: list[dict[str, Any]] | None = None
    if source_entry is not None and (
        raw.get("prompt") is None or raw.get("reference_bindings") is None
    ):
        extracted_prompt, extracted_bindings = _extract_markdown_source_defaults(
            root, source=str(source), source_entry=source_entry
        )
    prompt = raw.get("prompt") if raw.get("prompt") is not None else extracted_prompt
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 100_000:
        raise ValueError("prompt must be non-empty and at most 100000 characters")
    references_supplied = "references" in raw
    supplied_references = [
        _relative_path(path)
        for path in _string_list(raw.get("references", []), label="references", limit=16)
    ]
    raw_bindings = (
        raw.get("reference_bindings")
        if raw.get("reference_bindings") is not None
        else extracted_bindings
    )
    reference_bindings = _normalize_reference_bindings(raw_bindings)
    binding_references = [str(binding["path"]) for binding in reference_bindings]
    dedup_binding_references = list(dict.fromkeys(binding_references))
    if (
        references_supplied
        and (reference_bindings or source_entry is not None)
        and supplied_references not in (binding_references, dedup_binding_references)
    ):
        raise ValueError("references must match reference_bindings order")
    if not reference_bindings and len(set(supplied_references)) != len(supplied_references):
        raise ValueError("source and references must be unique")
    references = binding_references if reference_bindings else supplied_references
    if source_entry is not None:
        _verify_markdown_source(
            root,
            source=str(source),
            source_entry=source_entry,
            prompt=prompt,
            bindings=reference_bindings,
        )
    outputs = [
        _relative_path(path, output=True)
        for path in _string_list(raw.get("outputs"), label="outputs", limit=16)
    ]
    if not outputs or len(set(outputs)) != len(outputs):
        raise ValueError("outputs must contain unique target paths")
    for output_path in outputs:
        if PurePosixPath(output_path).suffix.casefold() not in MEDIA_EXTENSIONS[str(modality)]:
            raise ValueError(f"output extension does not match {modality}: {output_path}")
        _project_file(root, output_path)
    parameters = raw.get("parameters", {})
    if not isinstance(parameters, Mapping):
        raise ValueError("parameters must be an object")
    if _contains_secret_key(parameters):
        raise ValueError("job parameters must not contain credentials or secrets")
    if len(_canonical(parameters)) > 64 * 1024:
        raise ValueError("job parameters are too large")
    if source is not None and source in references:
        raise ValueError("source and references must be unique")
    unique_input_paths = ([source] if source is not None else []) + list(
        dict.fromkeys(references)
    )
    input_hashes: dict[str, str] = {}
    total_input_bytes = 0
    for path in unique_input_paths:
        digest, size = _hash_job_input_with_size(
            root, path, source=source, source_entry=source_entry
        )
        total_input_bytes += size
        if total_input_bytes > MAX_TOTAL_INPUT_BYTES:
            raise ValueError("job inputs exceed the production size limit")
        input_hashes[path] = digest
    execution = {
        "schema_version": JOB_SCHEMA,
        "job_id": job_id,
        "modality": modality,
        "adapter": adapter,
        "prompt": prompt,
        "source": source,
        "source_entry": source_entry,
        "references": references,
        "reference_bindings": reference_bindings,
        "outputs": outputs,
        "parameters": dict(parameters),
        "overwrite": raw.get("overwrite", False),
        "inputs": input_hashes,
    }
    if not isinstance(execution["overwrite"], bool):
        raise ValueError("overwrite must be a boolean")
    execution["fingerprint"] = sha256_bytes(_canonical(execution))
    execution["prepared_at"] = utc_now()
    return execution


def prepare_job(root: Path, job_file: Path) -> dict[str, Any]:
    root = find_project(root)
    if job_file.stat().st_size > MAX_JOB_BYTES:
        raise ValueError("job file is too large")
    raw = json.loads(job_file.read_text(encoding="utf-8"))
    job = _normalize_job(root, raw)
    with _project_lock(root):
        if _active_run(root, str(job["job_id"])) is not None:
            raise RuntimeError("this job is already running")
        job_name = f"{_job_key(str(job['job_id']))}.json"
        _metadata_atomic_json(root, ("jobs",), job_name, job)
        with contextlib.suppress(FileNotFoundError):
            _metadata_unlink(root, ("confirmations",), job_name)
    return _preview(job, warnings=_preview_warnings(root, job))


def _validate_stored_job(
    root: Path, document: object, *, expected_job_id: str | None = None
) -> dict[str, Any]:
    root = root.resolve()
    if not isinstance(document, dict):
        raise ValueError("stored job fields are invalid")
    stored_keys = set(document)
    legacy = stored_keys == LEGACY_STORED_JOB_KEYS
    if not legacy and stored_keys != STORED_JOB_KEYS:
        raise ValueError("stored job fields are invalid")
    original = document
    document = dict(document)
    if legacy:
        document["source_entry"] = None
        document["reference_bindings"] = []
    job_id = document.get("job_id")
    if (
        not isinstance(job_id, str)
        or JOB_ID_RE.fullmatch(job_id) is None
        or (expected_job_id is not None and job_id != expected_job_id)
    ):
        raise ValueError("stored job id is invalid")
    if document.get("schema_version") != JOB_SCHEMA:
        raise ValueError("stored job schema is invalid")
    modality = document.get("modality")
    if modality not in MEDIA_EXTENSIONS:
        raise ValueError("stored job modality is invalid")
    adapter = document.get("adapter")
    if not isinstance(adapter, str) or JOB_ID_RE.fullmatch(adapter) is None:
        raise ValueError("stored job adapter is invalid")
    prompt = document.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 100_000:
        raise ValueError("stored job prompt is invalid")
    source = document.get("source")
    if source is not None and _relative_path(source) != source:
        raise ValueError("stored job source is invalid")
    source_entry = document.get("source_entry")
    if source_entry is not None and (
        not isinstance(source_entry, str)
        or SOURCE_ENTRY_RE.fullmatch(source_entry) is None
        or source is None
    ):
        raise ValueError("stored job source entry is invalid")
    fallback_entry_prefixes: dict[str, str | tuple[str, ...]] = {
        "image": "IMG-",
        "video": ("MOTION-", "GROUP-"),
        "music": "MUSIC-",
    }
    expected_entry_prefix: str | tuple[str, ...] | None
    if modality == "music":
        expected_entry_prefix = "MUSIC-"
    elif source is not None and PurePosixPath(str(source)).name in CREATOR_SOURCE_ENTRIES:
        expected_entry_prefix = CREATOR_SOURCE_ENTRIES[PurePosixPath(str(source)).name][0]
    else:
        expected_entry_prefix = fallback_entry_prefixes.get(str(modality))
    if source_entry is not None and (
        expected_entry_prefix is None
        or not source_entry.startswith(expected_entry_prefix)
    ):
        raise ValueError("stored job source entry has the wrong modality")
    creator_source_modality = _canonical_creator_source_modality(
        str(source) if source is not None else None
    )
    if not legacy and creator_source_modality == modality and source_entry is None:
        raise ValueError("stored creator Markdown job has no source entry")
    if creator_source_modality is not None and modality != creator_source_modality and not (
        creator_source_modality == "video" and modality == "music"
    ):
        raise ValueError("stored creator Markdown source has the wrong modality")
    if source_entry is not None:
        if modality == "music":
            if source is None or PurePosixPath(str(source)).suffix.casefold() != ".md":
                raise ValueError("stored job creator source path is invalid")
        elif creator_source_modality != modality:
            raise ValueError("stored job creator source path is invalid")
    references = _string_list(
        document.get("references"), label="stored references", limit=16
    )
    if any(_relative_path(reference) != reference for reference in references):
        raise ValueError("stored job references are invalid")
    reference_bindings = _normalize_reference_bindings(
        document.get("reference_bindings")
    )
    binding_references = [binding["path"] for binding in reference_bindings]
    if (
        source_entry is not None or reference_bindings
    ) and binding_references != references:
        raise ValueError("stored job references do not match reference bindings")
    outputs = _string_list(document.get("outputs"), label="stored outputs", limit=16)
    if not outputs or len(outputs) != len(set(outputs)):
        raise ValueError("stored job outputs are invalid")
    for output in outputs:
        if _relative_path(output, output=True) != output:
            raise ValueError("stored job output is invalid")
        if PurePosixPath(output).suffix.casefold() not in MEDIA_EXTENSIONS[str(modality)]:
            raise ValueError("stored job output extension is invalid")
        _project_file(root, output)
    parameters = document.get("parameters")
    if (
        not isinstance(parameters, Mapping)
        or _contains_secret_key(parameters)
        or len(_canonical(parameters)) > 64 * 1024
    ):
        raise ValueError("stored job parameters are invalid")
    if not isinstance(document.get("overwrite"), bool):
        raise ValueError("stored job overwrite flag is invalid")
    if source is not None and source in references:
        raise ValueError("stored job inputs are duplicated")
    if not reference_bindings and len(references) != len(set(references)):
        raise ValueError("stored job inputs are duplicated")
    unique_input_paths = ([source] if source is not None else []) + list(
        dict.fromkeys(references)
    )
    inputs = document.get("inputs")
    if not isinstance(inputs, Mapping) or set(inputs) != set(unique_input_paths):
        raise ValueError("stored job input hashes are invalid")
    if any(
        not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None
        for digest in inputs.values()
    ):
        raise ValueError("stored job input hash is invalid")
    fingerprint = document.get("fingerprint")
    execution_keys = (
        LEGACY_STORED_EXECUTION_KEYS if legacy else STORED_EXECUTION_KEYS
    )
    execution = {key: original[key] for key in execution_keys}
    if (
        not isinstance(fingerprint, str)
        or re.fullmatch(r"[0-9a-f]{64}", fingerprint) is None
        or sha256_bytes(_canonical(execution)) != fingerprint
    ):
        raise ValueError("stored job fingerprint is invalid")
    _parse_run_timestamp(document.get("prepared_at"), label="prepared_at")
    return document


def _read_job(root: Path, job_id: str) -> dict[str, Any]:
    if JOB_ID_RE.fullmatch(job_id) is None:
        raise ValueError("invalid job_id")
    document = _metadata_read_json(
        root,
        ("jobs",),
        f"{_job_key(job_id)}.json",
        maximum=MAX_JOB_BYTES,
    )
    return _validate_stored_job(root, document, expected_job_id=job_id)


def _plan_img_slots_in_section(section: str) -> list[tuple[str, str]]:
    """Return `(slot_id, img_id)` for `PLAN-...` slots pointing to `IMG-...` in a section."""
    lines = _field_values(section, "输入参考图")
    if len(lines) != 1:
        return []
    value = strip_pending_suffix(canonical_slot_punctuation(lines[0].strip()))
    if none_note(value) is not None:
        return []
    try:
        clauses = _split_slot_clauses(value)
    except ValueError:
        return []
    slots: list[tuple[str, str]] = []
    for clause in clauses:
        match = PLAN_SLOT_RE.fullmatch(clause.strip())
        if match is None:
            continue
        locator = match.group("locator")
        if locator.startswith("IMG-"):
            slots.append((match.group("slot_id"), locator))
    return slots


def _rendered_board_images_for_source(root: Path, source: str) -> dict[str, str]:
    """Return `IMG-... -> relative_path` for board images already rendered for `source`'s episode."""
    source_path = _project_file(root, source)
    rendered = find_rendered_board_images(source_path.parent, root)
    image_source = PurePosixPath(source).parent.joinpath("图片提示词.md").as_posix()
    for name in _metadata_json_names(root, ("jobs",)):
        try:
            document = _metadata_read_json(root, ("jobs",), name, maximum=MAX_JOB_BYTES)
            stored = _validate_stored_job(root, document)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        entry = stored.get("source_entry")
        if (
            stored.get("modality") != "image"
            or stored.get("source") != image_source
            or not isinstance(entry, str)
            or not entry.startswith("IMG-")
            or entry in rendered
        ):
            continue
        try:
            history = _read_run_history(root, str(stored["job_id"]))
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        for run in reversed(history):
            if run.get("status") != "succeeded":
                continue
            outputs = run.get("outputs")
            if not isinstance(outputs, list):
                continue
            for item in outputs:
                if not isinstance(item, Mapping):
                    continue
                out_path = item.get("path")
                if not isinstance(out_path, str):
                    continue
                try:
                    candidate = _project_file(root, out_path)
                except ValueError:
                    continue
                if not candidate.is_symlink() and candidate.is_file():
                    rendered[entry] = out_path
                    break
            if entry in rendered:
                break
    return rendered


def _job_parameter(job: Mapping[str, Any], *names: str) -> Any:
    """The first of `names` the job sets, at the top level or in `parameters.input`."""
    params = job.get("parameters")
    if not isinstance(params, Mapping):
        return None
    nested = params.get("input")
    for scope in (params, nested if isinstance(nested, Mapping) else {}):
        for name in names:
            if scope.get(name) is not None:
                return scope[name]
    return None


def _job_model(job: Mapping[str, Any]) -> str | None:
    params = job.get("parameters")
    model = params.get("model") if isinstance(params, Mapping) else None
    return model.strip() if isinstance(model, str) and model.strip() else None


def _has_role(job: Mapping[str, Any], *roles: str) -> bool:
    return any(
        binding.get("role") in roles for binding in job.get("reference_bindings") or []
    )


def _project_choices(root: Path) -> tuple[object, Mapping[str, Any]]:
    """The project's frame ratio and its accepted production profile, as far as readable."""
    try:
        project = json.loads(_read_project_input_bytes(root, PROJECT_FILE))
    except (OSError, ValueError):
        return None, {}
    if not isinstance(project, Mapping):
        return None, {}
    frame = project.get("format")
    authority = project.get("creator_authority")
    profile = (
        authority.get("production_profile") if isinstance(authority, Mapping) else None
    )
    choices = (
        profile.get("choices")
        if isinstance(profile, Mapping) and profile.get("status") == "accepted"
        else None
    )
    return (
        frame.get("aspect_ratio") if isinstance(frame, Mapping) else None,
        choices if isinstance(choices, Mapping) else {},
    )


def _fixed_ratio(value: object) -> float | None:
    """`9:16` or `1088x1920` as width / height; None for `adaptive`, `2K` and the like."""
    match = (
        re.fullmatch(r"\s*(\d+)\s*[:xX×*]\s*(\d+)\s*", value)
        if isinstance(value, str)
        else None
    )
    if match is None or not int(match.group(1)) or not int(match.group(2)):
        return None
    return int(match.group(1)) / int(match.group(2))


def _entry_seconds(root: Path, job: Mapping[str, Any]) -> float | None:
    """The one `- 时长：` the job's source entry declares, when it reads as seconds."""
    source, entry = job.get("source"), job.get("source_entry")
    if not isinstance(source, str) or not isinstance(entry, str):
        return None
    try:
        section = _markdown_section(_read_project_markdown_text(root, source), entry)
    except (OSError, ValueError):
        return None
    values = _field_values(section, "时长")
    match = DURATION_FIELD_RE.fullmatch(values[0].strip()) if len(values) == 1 else None
    return float(match.group(1)) if match else None


def _spec_warnings(root: Path, job: Mapping[str, Any]) -> list[dict[str, str]]:
    """What the creator cannot see, or would not expect, in the job about to be paid for."""
    found: list[tuple[str, str]] = []
    modality = job.get("modality")
    project_ratio, choices = _project_choices(root)
    model = _job_model(job)
    routed_model = routed_model_id(model or "", _job_parameter(job, "route"))
    if model is None:
        target = choices.get("target_video_model")
        found.append(
            (
                "model_from_environment",
                "任务单没写型号，实际用哪个型号由运行环境决定，本预览看不到。"
                + (
                    f"本项目按 {target} 写提示词；"
                    if modality == "video" and isinstance(target, str)
                    else ""
                )
                + "请核对环境里设的型号，或写进 parameters.model 再确认",
            )
        )
    elif (
        _job_parameter(job, "output_format", "audio_format", "format") is None
        and output_format_rule(routed_model) is None
        and DIRECT_FORMAT_MODEL_RE.fullmatch(routed_model) is None
        and not (modality == "video" and str(job["outputs"][0]).casefold().endswith(".mp4"))
    ):
        found.append(
            (
                "output_format_unknown",
                f"不清楚 {model} 默认返回什么格式。返回的格式和输出文件"
                f" {PurePosixPath(str(job['outputs'][0])).suffix} 对不上时，"
                "付了钱也取不回来：先查该型号的说明，能指定格式就写进参数",
            )
        )
    if modality == "video":
        duration = _job_parameter(job, "duration")
        declared = _entry_seconds(root, job)
        if duration is None:
            found.append(
                (
                    "duration_unset",
                    "任务单没写时长 duration，出片秒数由接口默认值决定"
                    + (
                        f"；提示词条目写的是 {declared:g} 秒"
                        if declared is not None
                        else ""
                    ),
                )
            )
        elif (
            declared is not None
            and isinstance(duration, (int, float))
            and duration not in (-1, declared)
        ):
            found.append(
                (
                    "duration_mismatch",
                    f"任务单要 {duration:g} 秒，提示词条目写的是 {declared:g} 秒；"
                    "短了会丢台词和反应停顿，请核对",
                )
            )
        sound_off = _job_parameter(job, "generate_audio", "audio", "sound") is False
        if sound_off and _has_role(job, AUDIO_REFERENCE_ROLE):
            found.append(
                ("sound_mismatch", "任务挂了角色音色参考，却关掉了声音，出来的片子没有对白")
            )
        elif sound_off and choices.get("audio_generation") == "same_pass":
            found.append(
                ("sound_mismatch", "本项目定的是音画同出，这条任务却关掉了声音，出来的是无声片")
            )
    # A character or scene board is free to use another frame than the film; a
    # shot's own keyframe is not. A start frame decides the frame by itself.
    if (modality == "video" and not _has_role(job, "first_frame", "start_frame")) or (
        modality == "image" and str(job.get("source_entry") or "").startswith("SHOT-")
    ):
        frame = _job_parameter(job, "ratio", "aspect_ratio", "size")
        width, height = _job_parameter(job, "width"), _job_parameter(job, "height")
        if width is not None and height is not None:
            frame = f"{width}x{height}"
        wanted, asked = _fixed_ratio(project_ratio), _fixed_ratio(frame)
        # Pixel sizes are rounded to the provider's step, so 1088x1920 is 9:16.
        if wanted and asked and abs(asked / wanted - 1) > 0.02:
            found.append(
                (
                    "frame_mismatch",
                    f"任务单的画幅是 {frame}，本项目是 {project_ratio}；"
                    "画幅不合的片子剪辑前要另行裁切或重出",
                )
            )
    if (
        modality == "tts"
        and _job_parameter(job, "voice_id", "voice", "dialogue_turns", "dialogue") is None
        and not _has_role(job, AUDIO_REFERENCE_ROLE)
    ):
        found.append(
            (
                "voice_unset",
                "这条配音没写用哪个声线，接口可能用默认声线念；请按《视觉设定.md》登记的声线填写",
            )
        )
    return [
        {"code": code, "severity": "warning", "message": message}
        for code, message in found
    ]


def _preview_warnings(root: Path, job: Mapping[str, Any]) -> list[dict[str, str]]:
    """Soft-gate advisory reminders for the Agent/creator to inspect before confirming."""
    warnings: list[dict[str, str]] = []
    if job.get("overwrite") is True:
        existing = [
            str(output)
            for output in job.get("outputs", [])
            if _project_file(root, str(output)).exists()
        ]
        if existing:
            warnings.append(
                {
                    "code": "overwrite_existing_output",
                    "severity": "warning",
                    "message": (
                        "target output already exists and overwrite is true: "
                        + ", ".join(existing)
                        + "; verify before confirming"
                    ),
                }
            )
    job_id = str(job["job_id"])
    waiting = _uncollected_provider_runs(root, job, _read_run_history(root, job_id))
    if waiting:
        numbers = "、".join(handle for _, handle in waiting)
        warnings.append(
            {
                "code": "uncollected_provider_job",
                "severity": "warning",
                "message": (
                    f"这条任务之前已经付费提交过（编号 {numbers}），成品还没取回："
                    f"先运行 collect --job-id {job_id} 取回，再决定要不要重新付费"
                ),
            }
        )
    source = job.get("source")
    if (
        job.get("modality") == "music"
        and isinstance(source, str)
        and _canonical_creator_source_modality(source) == "video"
        and job.get("source_entry") is None
    ):
        warnings.append(
            {
                "code": "music_whole_file_hash",
                "severity": "warning",
                "message": (
                    "music job omits source_entry on 视频提示词.md; editing any video "
                    "shot will invalidate confirmation. Use a ## MUSIC-... source_entry "
                    "for entry-level hash stability"
                ),
            }
        )
    params = job.get("parameters")
    if (
        job.get("modality") in {"image", "video"}
        and job.get("reference_bindings")
        and isinstance(params, Mapping)
        and "prompt_language" not in params
    ):
        warnings.append(
            {
                "code": "missing_prompt_language",
                "severity": "warning",
                "message": (
                    "parameters.prompt_language is unset with reference_bindings; "
                    "built-in adapters default reference contract wording to 'en'"
                ),
            }
        )
    source_entry = job.get("source_entry")
    if (
        job.get("modality") == "image"
        and isinstance(source, str)
        and PurePosixPath(source).name == "分镜.md"
        and isinstance(source_entry, str)
        and source_entry.startswith("SHOT-")
    ):
        try:
            document = _read_project_markdown_text(root, source)
            section = _markdown_section(document, source_entry)
            plan_img_slots = _plan_img_slots_in_section(section)
        except (OSError, ValueError):
            plan_img_slots = []
        if plan_img_slots:
            rendered_boards = _rendered_board_images_for_source(root, source)
            ready = [
                f"{slot_id} -> {img_id} ({rendered_boards[img_id]})"
                for slot_id, img_id in plan_img_slots
                if img_id in rendered_boards
            ]
            if ready:
                warnings.append(
                    {
                        "code": "plan_board_image_exists",
                        "severity": "warning",
                        "message": (
                            f"{source_entry} declares PLAN slot(s) pointing to IMG board(s) "
                            f"with rendered image(s) already on disk ({', '.join(ready)}); "
                            "PLAN slots are skipped when rendering SHOT keyframes — "
                            "rebind them to REF-... in 分镜.md via short-drama-storyboard "
                            "if the model should receive those board references"
                        ),
                    }
                )
    return warnings + _spec_warnings(root, job)


def _preview(
    job: Mapping[str, Any],
    *,
    warnings: Sequence[Mapping[str, str]] = (),
) -> dict[str, Any]:
    confirmation = f"CONFIRM {job['job_id']} {str(job['fingerprint'])[:12]}"
    preview: dict[str, Any] = {
        "job_id": job["job_id"],
        "modality": job["modality"],
        "adapter": job["adapter"],
        "model": _job_model(job) or MODEL_NOT_IN_JOB,
        "count": len(job["outputs"]),
        "prompt": job["prompt"],
        "source": job["source"],
        "source_entry": job["source_entry"],
        "references": job["references"],
        "reference_bindings": job["reference_bindings"],
        "outputs": job["outputs"],
        "parameters": job["parameters"],
        "overwrite": job["overwrite"],
        "confirmation": confirmation,
        "state": "needs_confirmation",
        "warnings": [dict(item) for item in warnings],
    }
    if job["reference_bindings"] and job["modality"] != "tts":
        preview["prompt_note"] = REFERENCE_NOTE
    return preview


def confirm_job(root: Path, *, job_id: str, confirmation: str) -> dict[str, Any]:
    root = find_project(root)
    with _project_lock(root):
        if _active_run(root, job_id) is not None:
            raise RuntimeError("this job is already running")
        job = _read_job(root, job_id)
        expected = _preview(job)["confirmation"]
        if confirmation != expected:
            raise ConfirmationRequiredError("confirmation does not match the exact current job")
        receipt = {
            "schema_version": JOB_SCHEMA,
            "job_id": job_id,
            "fingerprint": job["fingerprint"],
            "confirmed_at": utc_now(),
            "consumed_at": None,
            "run_id": None,
        }
        _metadata_atomic_json(
            root, ("confirmations",), f"{_job_key(job_id)}.json", receipt
        )
    return {"job_id": job_id, "state": "confirmed"}


def _inputs_current(root: Path, job: Mapping[str, Any]) -> bool:
    inputs = job.get("inputs")
    if not isinstance(inputs, Mapping):
        return False
    source_raw = job.get("source")
    source = str(source_raw) if isinstance(source_raw, str) else None
    entry_raw = job.get("source_entry")
    source_entry = str(entry_raw) if isinstance(entry_raw, str) else None
    try:
        return all(
            _hash_job_input(root, str(path), source=source, source_entry=source_entry)
            == digest
            for path, digest in inputs.items()
        )
    except (FileNotFoundError, OSError, UnicodeError, ValueError):
        return False


def _is_builtin_audio_capable_command(command: Sequence[str]) -> bool:
    for index, part in enumerate(command):
        if PurePosixPath(part.replace("\\", "/")).name == "provider_adapters.py":
            return any(
                arg in BUILTIN_AUDIO_CAPABLE_PROVIDERS for arg in command[index + 1 :]
            )
    return False


def _adapter_command_warnings(command: Sequence[str]) -> list[dict[str, str]]:
    """Advisory soft-gate check for unpinned floating remote package runners."""
    if not command:
        return []
    launcher = PurePosixPath(command[0].replace("\\", "/")).name.casefold()
    if launcher not in {"uvx", "uvx.exe", "pipx", "pipx.exe", "npx", "npx.exe"}:
        return []
    args = list(command[1:])
    if launcher.startswith(("uvx", "pipx")):
        pinned = any("==" in arg for arg in args)
        floating_latest = any(arg.casefold().endswith("@latest") for arg in args)
    else:
        pinned = any(re.search(r"@\d+\.\d+", arg) is not None for arg in args)
        floating_latest = any(arg.casefold().endswith("@latest") for arg in args)
    if pinned and not floating_latest:
        return []
    return [
        {
            "code": "unpinned_remote_adapter",
            "severity": "warning",
            "message": (
                f"adapter command uses {command[0]} without an exact pinned version; "
                "pin an exact version (e.g. drama-providers==X.Y.Z) or use an explicit "
                "local script path before supplying real paid API keys"
            ),
        }
    ]


def _load_adapter(
    config_path: Path, profile: str, root: Path
) -> tuple[list[str], int, frozenset[str] | None, bool]:
    resolved = config_path.expanduser().resolve()
    if resolved.is_relative_to(root.resolve()):
        raise ValueError("adapter config must live outside the project")
    document = json.loads(resolved.read_text(encoding="utf-8"))
    adapters = document.get("adapters") if isinstance(document, Mapping) else None
    selected = adapters.get(profile) if isinstance(adapters, Mapping) else None
    if not isinstance(selected, Mapping) or set(selected) - {
        "command",
        "timeout_seconds",
        "reference_roles",
        "audio_capable",
    }:
        raise ValueError(f"adapter profile is missing or invalid: {profile}")
    command = _string_list(selected.get("command"), label="adapter command", limit=32)
    if not command or any(not part for part in command):
        raise ValueError("adapter command must be a non-empty argv list")
    timeout = selected.get("timeout_seconds", 300)
    if not isinstance(timeout, int) or isinstance(timeout, bool) or not 1 <= timeout <= MAX_TIMEOUT_SECONDS:
        raise ValueError(f"adapter timeout must be 1-{MAX_TIMEOUT_SECONDS} seconds")
    roles = selected.get("reference_roles")
    raw_audio_capable = selected.get("audio_capable")
    if raw_audio_capable is not None and not isinstance(raw_audio_capable, bool):
        raise ValueError("adapter audio_capable must be a boolean")
    declared: frozenset[str] | None
    audio_capable: bool
    if roles is not None:
        declared = frozenset(_string_list(roles, label="adapter reference_roles"))
        if raw_audio_capable is False and AUDIO_REFERENCE_ROLE in declared:
            raise ValueError(
                "adapter profile conflict: audio_capable is false but "
                "reference_roles includes reference_audio"
            )
        if raw_audio_capable is True:
            declared = declared | {AUDIO_REFERENCE_ROLE}
        audio_capable = AUDIO_REFERENCE_ROLE in declared
    elif raw_audio_capable is not None:
        # Explicit capability flag takes precedence over any script-name heuristic.
        declared = None
        audio_capable = raw_audio_capable
    elif _is_builtin_audio_capable_command(command):
        # v1.x backward-compatibility fallback for built-in provider_adapters.py profiles.
        declared = BUILTIN_DEFAULT_VIDEO_ROLES
        audio_capable = True
    else:
        declared = None
        audio_capable = False
    return command, timeout, declared, audio_capable


def _require_adapter_roles(
    job: Mapping[str, Any],
    declared: frozenset[str] | None,
    *,
    audio_capable: bool = False,
) -> None:
    """Refuse, before anything is submitted, a role the target model cannot take.

    A profile may list the `reference_roles` its configured model accepts, or set
    `audio_capable: true` when it accepts `reference_audio` without enumerating
    an allowlist of visual roles. A voice reference always needs an explicit
    capability declaration (or the v1.x built-in fallback): a model without the
    input can drop it without an error, and the drift is only heard in the take.
    """
    unsupported = sorted(
        {
            str(binding["role"])
            for binding in job.get("reference_bindings", [])
            if (declared is not None and binding["role"] not in declared)
            or (
                declared is None
                and binding["role"] == AUDIO_REFERENCE_ROLE
                and not audio_capable
            )
        }
    )
    if unsupported:
        raise ValueError(
            f"adapter profile {job['adapter']} does not declare reference_roles "
            + ", ".join(unsupported)
            + "; nothing was submitted. Declare reference_roles (or audio_capable: true "
            "for reference_audio) only if this profile's model accepts them, or remove "
            "the binding (参考音频) from the source entry"
        )


def _generic_adapter_error(
    profile: str,
    *,
    category: str,
    code: str,
    retryable: bool,
) -> dict[str, Any]:
    return {
        "provider": profile,
        "category": category,
        "code": code,
        "retryable": retryable,
    }


# BEGIN SHARED: error_detail
# A provider's error text is shown only when it carries no location or secret:
# no URL, no absolute path (`/etc/passwd`, `~/x`, a drive letter, a UNC share),
# no bearer token, API key or credential assignment. A slash inside ordinary
# text (`9/16`, `10/min`, `HTTP/1.1`) is not a path and stays.
_UNSAFE_DETAIL_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9+.-]*://"
    r"|(?<![\w./\\-])~?/[^\s/]"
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


def _safe_error_detail(value: object) -> str | None:
    return safe_error_detail(value)


BUILTIN_PROVIDER_SUBCOMMANDS = frozenset(
    {
        "seedance",
        "openai-image",
        "gpt-image-2",
        "minimax-music",
        "minimax-h3",
        "minimax-speech",
        "hiapi",
        "scenepond",
    }
)


def _command_provider_tokens(command: Sequence[str]) -> set[str]:
    tokens: set[str] = set()
    for index, part in enumerate(command):
        if part == "--provider" and index + 1 < len(command):
            candidate = command[index + 1]
            if PUBLIC_ERROR_TOKEN_RE.fullmatch(candidate) is not None:
                tokens.add(candidate)
        elif part.startswith("--provider="):
            candidate = part.split("=", 1)[1]
            if PUBLIC_ERROR_TOKEN_RE.fullmatch(candidate) is not None:
                tokens.add(candidate)
        elif PurePosixPath(part.replace("\\", "/")).name in {
            "provider_adapters.py",
            "drama-providers",
            "drama-providers.exe",
        }:
            for arg in command[index + 1 :]:
                if arg in BUILTIN_PROVIDER_SUBCOMMANDS:
                    tokens.add(arg)
    return tokens


def _parse_public_adapter_error(
    raw: bytes,
    *,
    profile: str,
    returncode: int,
    command: Sequence[str] = (),
) -> dict[str, Any]:
    fallback = _generic_adapter_error(
        profile,
        category="provider_response",
        code=f"adapter_exit_{returncode}",
        retryable=False,
    )
    if len(raw) > MAX_ADAPTER_RESPONSE_BYTES:
        return fallback
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError):
        return fallback
    error = document.get("error") if isinstance(document, Mapping) else None
    if not isinstance(error, Mapping) or set(error) - {
        "provider",
        "category",
        "code",
        "http_status",
        "request_id",
        "retryable",
        "submitted",
        "detail",
        "task_finished",
    }:
        return fallback
    provider = error.get("provider")
    category = error.get("category")
    code = error.get("code")
    retryable = error.get("retryable")
    accepted_providers = {profile} | _command_provider_tokens(command)
    if (
        not isinstance(provider, str)
        or provider not in accepted_providers
        or category not in PUBLIC_ERROR_CATEGORIES
        or not isinstance(code, str)
        or PUBLIC_ERROR_TOKEN_RE.fullmatch(code) is None
        or not isinstance(retryable, bool)
    ):
        return fallback
    result: dict[str, Any] = {
        "provider": profile,
        "category": category,
        "code": code,
        "retryable": retryable,
    }
    status = error.get("http_status")
    if status is not None:
        if not isinstance(status, int) or isinstance(status, bool) or not 100 <= status <= 599:
            return fallback
        result["http_status"] = status
    request_id = error.get("request_id")
    if request_id is not None:
        if (
            not isinstance(request_id, str)
            or PUBLIC_ERROR_TOKEN_RE.fullmatch(request_id) is None
        ):
            return fallback
        result["request_id"] = request_id
    submitted = error.get("submitted")
    if submitted is not None:
        if not isinstance(submitted, bool):
            return fallback
        result["submitted"] = submitted
    detail = error.get("detail")
    if detail is not None:
        if not isinstance(detail, str):
            return fallback
        safe_detail = _safe_error_detail(detail)
        if safe_detail is not None:
            result["detail"] = safe_detail
    task_finished = error.get("task_finished")
    if task_finished is not None:
        if not isinstance(task_finished, bool):
            return fallback
        result["task_finished"] = task_finished
    return result


def _provider_ended_task(public_error: object) -> bool:
    """True when the provider said the task failed for good: nothing is left to collect."""
    return isinstance(public_error, Mapping) and public_error.get("task_finished") is True


def _ended_task_message(provider_job_id: str, public_error: Mapping[str, Any]) -> str:
    reason = str(public_error.get("detail") or public_error.get("code")).rstrip("。.")
    return (
        f"任务已提交（编号 {provider_job_id}），平台判定生成失败：{reason}。"
        "没有成品可取，处理原因后再重新确认"
    )


FAILURE_REASONS = {
    "authentication": "平台不认这把密钥",
    "configuration": "本机配置有问题",
    "invalid_request": "平台没有接受这次请求",
    "network": "网络中断",
    "permission": "平台拒绝了这次访问",
    "rate_limit": "请求太频繁",
    "server": "平台服务出错",
    "timeout": "等待超时",
}


def _failure_reason(public_error: Mapping[str, Any]) -> str:
    """What went wrong, for the creator; a missing detail falls back to the code."""
    label = FAILURE_REASONS.get(str(public_error.get("category")), "平台返回的内容用不了")
    return f"{label}：{public_error.get('detail') or public_error.get('code')}"


def _confirmation_note(consumes_confirmation: bool) -> str:
    return (
        "confirmation was consumed"
        if consumes_confirmation
        else "confirmation was not required"
    )


def _run_adapter(
    command: list[str],
    timeout: int,
    payload: Mapping[str, Any],
    root: Path,
    *,
    consumes_confirmation: bool = True,
) -> dict[str, Any]:
    note = _confirmation_note(consumes_confirmation)
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        try:
            completed = subprocess.run(
                command,
                input=_canonical(payload),
                stdout=stdout,
                stderr=stderr,
                cwd=root,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise AdapterError(
                f"adapter timed out; {note}",
                public_error=_generic_adapter_error(
                    str(payload["adapter"]),
                    category="timeout",
                    code="adapter_timeout",
                    retryable=True,
                ),
            ) from exc
        except OSError as exc:
            raise AdapterError(
                f"adapter could not be started; {note}",
                public_error=_generic_adapter_error(
                    str(payload["adapter"]),
                    category="configuration",
                    code="adapter_start_failed",
                    retryable=False,
                ),
            ) from exc
        if completed.returncode != 0:
            size = stdout.tell()
            stdout.seek(0)
            raw_error = stdout.read(MAX_ADAPTER_RESPONSE_BYTES + 1)
            public_error = _parse_public_adapter_error(
                raw_error if size <= MAX_ADAPTER_RESPONSE_BYTES else b"",
                profile=str(payload["adapter"]),
                returncode=completed.returncode,
                command=command,
            )
            raise AdapterError(
                f"adapter exited with code {completed.returncode}; {note}",
                public_error=public_error,
            )
        size = stdout.tell()
        if size > MAX_ADAPTER_RESPONSE_BYTES:
            raise AdapterError(f"adapter response is too large; {note}")
        stdout.seek(0)
        try:
            response = json.loads(stdout.read().decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise AdapterError(f"adapter returned invalid JSON; {note}") from exc
    if not isinstance(response, dict):
        raise AdapterError(f"adapter response must be an object; {note}")
    return response


def _validate_adapter_outputs(
    job: Mapping[str, Any],
    response: Mapping[str, Any],
    output_root: Path,
    *,
    consumes_confirmation: bool = True,
) -> list[tuple[str, Path]]:
    note = _confirmation_note(consumes_confirmation)
    entries = response.get("outputs")
    if not isinstance(entries, list) or not all(isinstance(entry, Mapping) for entry in entries):
        raise AdapterError(f"adapter outputs are invalid; {note}")
    result: list[tuple[str, Path]] = []
    for entry in entries:
        if set(entry) != {"target", "source"}:
            raise AdapterError(f"adapter output fields are invalid; {note}")
        target = entry.get("target")
        source = entry.get("source")
        if not isinstance(target, str) or not isinstance(source, str):
            raise AdapterError(f"adapter output paths are invalid; {note}")
        path = Path(source)
        if not path.is_absolute() or path.parent != output_root or path.name in {"", ".", ".."}:
            raise AdapterError(
                f"adapter output must use the run staging directory; {note}"
            )
        result.append((target, path))
    expected = list(job["outputs"])
    if [target for target, _ in result] != expected:
        raise AdapterError(f"adapter outputs do not match the confirmed targets; {note}")
    return result


def _stage_output_to_temporary(
    source: Path,
    target: Path,
    *,
    consumes_confirmation: bool = True,
) -> tuple[Path, str, int]:
    note = _confirmation_note(consumes_confirmation)
    temporary = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    target.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    size = 0
    descriptor = -1
    succeeded = False
    try:
        try:
            before = source.lstat()
        except OSError as exc:
            raise AdapterError(
                f"adapter output file is missing; {note}"
            ) from exc
        if _is_link_or_reparse(before) or not stat.S_ISREG(before.st_mode):
            raise AdapterError(f"adapter output file is unsafe; {note}")
        descriptor = os.open(source, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode)
            or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
        ):
            raise AdapterError(f"adapter output changed while opening; {note}")
        if opened.st_size > MAX_OUTPUT_BYTES:
            raise AdapterError(f"adapter output file is too large; {note}")
        with os.fdopen(descriptor, "rb", closefd=True) as incoming, temporary.open(
            "xb"
        ) as outgoing:
            descriptor = -1
            for chunk in iter(lambda: incoming.read(1024 * 1024), b""):
                size += len(chunk)
                if size > MAX_OUTPUT_BYTES:
                    raise AdapterError("adapter output exceeded the size limit")
                digest.update(chunk)
                outgoing.write(chunk)
            outgoing.flush()
            os.fsync(outgoing.fileno())
        succeeded = True
        return temporary, digest.hexdigest(), size
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        if not succeeded:
            with contextlib.suppress(FileNotFoundError):
                temporary.unlink()


def _link_without_following(temporary: Path, target: Path) -> None:
    if os.link in os.supports_follow_symlinks:
        os.link(temporary, target, follow_symlinks=False)
    else:
        os.link(temporary, target)


def _commit_outputs(
    root: Path,
    adapter_outputs: Sequence[tuple[str, Path]],
    *,
    overwrite: bool,
    consumes_confirmation: bool = True,
    exists_error_prefix: str = "output appeared while production was running",
) -> list[dict[str, Any]]:
    if not overwrite:
        for target_name, _ in adapter_outputs:
            target = _project_file(root, target_name)
            if target.exists():
                raise FileExistsError(f"{exists_error_prefix}: {target_name}")
    staged: list[tuple[str, Path, Path, str, int]] = []
    try:
        for target_name, source in adapter_outputs:
            target = _project_file(root, target_name, create_parent=True)
            temporary, digest, size = _stage_output_to_temporary(
                source, target, consumes_confirmation=consumes_confirmation
            )
            staged.append((target_name, temporary, target, digest, size))
        if overwrite:
            for _, temporary, target, _, _ in staged:
                os.replace(temporary, target)
        else:
            linked: list[Path] = []
            try:
                for target_name, temporary, target, _, _ in staged:
                    try:
                        _link_without_following(temporary, target)
                    except FileExistsError as exc:
                        raise FileExistsError(
                            f"{exists_error_prefix}: {target_name}"
                        ) from exc
                    linked.append(target)
                    temporary.unlink()
            except Exception:
                for created in linked:
                    with contextlib.suppress(FileNotFoundError):
                        created.unlink()
                raise
    finally:
        for _, temporary, _, _, _ in staged:
            with contextlib.suppress(FileNotFoundError):
                temporary.unlink()
    return [
        {
            "path": target_name,
            "media_type": MEDIA_TYPES[PurePosixPath(target_name).suffix.casefold()],
            "bytes": size,
            "sha256": digest,
        }
        for target_name, _, _, digest, size in staged
    ]


def _latest_run(root: Path, job_id: str) -> dict[str, Any] | None:
    history = _read_run_history(root, job_id)
    return history[-1] if history else None


def _parse_run_timestamp(value: object, *, label: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ValueError(f"production run {label} is invalid")
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"production run {label} is invalid") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"production run {label} is invalid")
    return parsed.astimezone(timezone.utc)


def _completed_run_order(run: Mapping[str, Any]) -> tuple[datetime, str]:
    return (
        _parse_run_timestamp(run.get("finished_at"), label="finished_at"),
        str(run["run_id"]),
    )


def _read_run_history(root: Path, job_id: str) -> list[dict[str, Any]]:
    directory_parts = ("runs", _job_key(job_id))
    history: list[dict[str, Any]] = []
    for name in _metadata_json_names(root, directory_parts):
        document = _metadata_read_json(
            root, directory_parts, name, maximum=MAX_RUN_RECORD_BYTES
        )
        if (
            not isinstance(document, dict)
            or document.get("job_id") != job_id
            or not isinstance(document.get("run_id"), str)
            or document.get("status") not in {"running", "succeeded", "failed"}
            or not isinstance(document.get("fingerprint"), str)
            or re.fullmatch(r"[0-9a-f]{64}", str(document.get("fingerprint"))) is None
        ):
            raise ValueError("production run record is invalid")
        if "provider_job_id" in document and document["provider_job_id"] is not None:
            pjid = document["provider_job_id"]
            if (
                not isinstance(pjid, str)
                or PUBLIC_ERROR_TOKEN_RE.fullmatch(pjid) is None
            ):
                raise ValueError("production run provider_job_id is invalid")
        started_at = _parse_run_timestamp(
            document.get("started_at"), label="started_at"
        )
        finished_at = document.get("finished_at")
        if document["status"] == "running":
            if finished_at is not None:
                raise ValueError("running production run has finished_at")
        else:
            completed_at = _parse_run_timestamp(finished_at, label="finished_at")
            if completed_at < started_at:
                raise ValueError("production run finished before it started")
        history.append(document)
    # Completed runs are ordered by completion because that is when their
    # terminal state and output claim become authoritative. Any unresolved
    # running attempt sorts last so status cannot hide it behind a later start.
    history.sort(
        key=lambda run: (
            run["status"] == "running",
            (
                _parse_run_timestamp(run.get("started_at"), label="started_at")
                if run["status"] == "running"
                else _completed_run_order(run)[0]
            ),
            str(run["run_id"]),
        )
    )
    return history


def _active_run(root: Path, job_id: str) -> dict[str, Any] | None:
    running = [
        run for run in _read_run_history(root, job_id) if run["status"] == "running"
    ]
    return running[-1] if running else None


def _read_handle_document(root: Path, job_id: str, run_id: str) -> Mapping[str, Any]:
    try:
        document = _metadata_read_json(
            root, ("handles", _job_key(job_id)), f"{run_id}.json",
            maximum=MAX_RUN_RECORD_BYTES,
        )
    except (FileNotFoundError, ValueError, json.JSONDecodeError):
        return {}
    return document if isinstance(document, Mapping) else {}


def _submitted_model(*candidates: object) -> str | None:
    """The first model ID an adapter reported for the request it really sent.

    Evidence only: an unreadable value is dropped, never a reason to fail a
    generation that is already paid for.
    """
    for value in candidates:
        if isinstance(value, str) and MODEL_ID_RE.fullmatch(value) is not None:
            return value
    return None


def _read_provider_handle(root: Path, job_id: str, run_id: str) -> str | None:
    """The provider job id an adapter recorded before it started polling.

    A video task is billed the moment it is submitted, not when it is collected.
    If the adapter is then interrupted — killed, disconnected, the machine
    sleeps — the run record would otherwise say `running` with no way back to a
    task that is alive and already paid for, and the only move left is to submit
    (and pay) again. The adapter writes the id here as soon as it has one, into
    project metadata rather than the attempt's temporary directory, so it
    outlives the process that created it.
    """

    value = _read_handle_document(root, job_id, run_id).get("provider_job_id")
    if isinstance(value, str) and PUBLIC_ERROR_TOKEN_RE.fullmatch(value) is not None:
        return value
    return None


def _uncollected_provider_runs(
    root: Path, job: Mapping[str, Any], history: Sequence[dict[str, Any]]
) -> list[tuple[dict[str, Any], str]]:
    """Attempts at this exact job whose paid task may still have a file to fetch.

    In history order. An attempt is settled by a later success, or by the
    provider ending its task (`collected`).
    """
    waiting: list[tuple[dict[str, Any], str]] = []
    for run in history:
        if run["fingerprint"] != job["fingerprint"]:
            continue
        if run["status"] == "succeeded":
            waiting = []
            continue
        if run.get("collected") is True:
            continue
        handle = run.get("provider_job_id") or _read_provider_handle(
            root, str(job["job_id"]), str(run["run_id"])
        )
        if handle:
            waiting.append((run, str(handle)))
    return waiting


def _collect_was_answered(run: Mapping[str, Any]) -> bool:
    """True when an earlier `collect` reached the provider and still got no file."""
    error = run.get("error")
    answer = error.get("adapter_error") if isinstance(error, Mapping) else None
    return isinstance(answer, Mapping) and answer.get("submitted") is not False


def _handle_metadata_path(root: Path, job_id: str, run_id: str) -> Path:
    return root / PRODUCTION_ROOT / "handles" / _job_key(job_id) / f"{run_id}.json"


def _write_run(root: Path, job_id: str, run: Mapping[str, Any]) -> None:
    _metadata_atomic_json(
        root,
        ("runs", _job_key(job_id)),
        f"{run['run_id']}.json",
        run,
    )


def run_job(root: Path, *, job_id: str, adapter_config: Path) -> dict[str, Any]:
    root = find_project(root)
    with tempfile.TemporaryDirectory(prefix="short-drama-inputs-") as directory:
        attempt_root = Path(directory)
        snapshot_root = attempt_root / "inputs"
        output_root = attempt_root / "outputs"
        snapshot_root.mkdir()
        output_root.mkdir()
        with _project_lock(root):
            if _active_run(root, job_id) is not None:
                raise RuntimeError("this job is already running")
            job = _read_job(root, job_id)
            command, timeout, roles, audio_capable = _load_adapter(
                adapter_config, str(job["adapter"]), root
            )
            _require_adapter_roles(job, roles, audio_capable=audio_capable)
            command_warnings = _adapter_command_warnings(command)
            try:
                receipt = _metadata_read_json(
                    root,
                    ("confirmations",),
                    f"{_job_key(job_id)}.json",
                    maximum=MAX_RUN_RECORD_BYTES,
                )
            except FileNotFoundError as exc:
                raise ConfirmationRequiredError("job needs explicit confirmation") from exc
            if (
                not isinstance(receipt, dict)
                or receipt.get("fingerprint") != job.get("fingerprint")
                or receipt.get("consumed_at") is not None
            ):
                raise ConfirmationRequiredError("job needs a new explicit confirmation")
            for output in job["outputs"]:
                target = _project_file(root, output)
                if target.exists() and not job["overwrite"]:
                    raise FileExistsError(f"output exists and overwrite is false: {output}")
            # Pin every confirmed input into a private immutable snapshot before
            # consuming confirmation. Provider adapters never reopen live project paths.
            _snapshot_inputs(root, job, snapshot_root)
            run_id = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
            receipt["consumed_at"] = utc_now()
            receipt["run_id"] = run_id
            _metadata_atomic_json(
                root,
                ("confirmations",),
                f"{_job_key(job_id)}.json",
                receipt,
            )
            run = {
                "schema_version": JOB_SCHEMA,
                "run_id": run_id,
                "job_id": job_id,
                "fingerprint": job["fingerprint"],
                "modality": job["modality"],
                "adapter": job["adapter"],
                "status": "running",
                "started_at": utc_now(),
                "finished_at": None,
                "outputs": [],
            }
            _write_run(root, job_id, run)

        payload = {key: job[key] for key in ALLOWED_JOB_KEYS if key in job}
        payload.update(
            {
                "run_id": run_id,
                "project_root": str(snapshot_root),
                "output_root": str(output_root),
                # Where to record the provider job id the instant it exists, so
                # an interrupted attempt can be collected instead of re-billed.
                "handle_path": str(_handle_metadata_path(root, job_id, run_id)),
            }
        )
        try:
            response = _run_adapter(command, timeout, payload, root)
            adapter_outputs = _validate_adapter_outputs(job, response, output_root)
            raw_provider_job_id = response.get("provider_job_id")
            if raw_provider_job_id is not None and (
                not isinstance(raw_provider_job_id, str)
                or PUBLIC_ERROR_TOKEN_RE.fullmatch(raw_provider_job_id) is None
            ):
                raise AdapterError(
                    "adapter provider_job_id is invalid; confirmation was consumed"
                )
            with _project_lock(root):
                if _run_status(root, job_id, run_id) == "succeeded":
                    # `collect` reached the same provider task first and its
                    # outputs are already in the project. Leave that record
                    # and its files alone rather than replacing a collected attempt.
                    raise RuntimeError(
                        "这次尝试已经被 collect 取回并标为成功；本次运行不覆盖它"
                    )
                written = _commit_outputs(
                    root,
                    adapter_outputs,
                    overwrite=bool(job["overwrite"]),
                    consumes_confirmation=True,
                    exists_error_prefix="output appeared while production was running",
                )
                run["status"] = "succeeded"
                run["finished_at"] = utc_now()
                run["outputs"] = written
                provider_job_id = raw_provider_job_id or _read_provider_handle(
                    root, job_id, run_id
                )
                if (
                    isinstance(provider_job_id, str)
                    and PUBLIC_ERROR_TOKEN_RE.fullmatch(provider_job_id) is not None
                ):
                    run["provider_job_id"] = provider_job_id
                model = _submitted_model(
                    response.get("model"),
                    _read_handle_document(root, job_id, run_id).get("model"),
                )
                if model is not None:
                    run["model"] = model
                _write_run(root, job_id, run)
        except Exception as exc:
            already_succeeded = False
            unsubmitted_preflight = False
            orphan: str | None = None
            public_error = (
                exc.public_error
                if isinstance(exc, AdapterError) and exc.public_error is not None
                else None
            )
            with _project_lock(root):
                if _run_status(root, job_id, run_id) == "succeeded":
                    already_succeeded = True
                else:
                    orphan = _read_provider_handle(root, job_id, run_id)
                    unsubmitted_preflight = (
                        orphan is None
                        and public_error is not None
                        and "http_status" not in public_error
                        and (
                            public_error.get("submitted") is False
                            or public_error.get("code") == "adapter_start_failed"
                        )
                    )
                    if unsubmitted_preflight:
                        with contextlib.suppress(FileNotFoundError):
                            _metadata_unlink(
                                root, ("runs", _job_key(job_id)), f"{run_id}.json"
                            )
                        receipt["consumed_at"] = None
                        receipt["run_id"] = None
                        _metadata_atomic_json(
                            root,
                            ("confirmations",),
                            f"{_job_key(job_id)}.json",
                            receipt,
                        )
                    else:
                        run["status"] = "failed"
                        run["finished_at"] = utc_now()
                        if public_error is not None:
                            run["error"] = public_error
                        # A timeout or a killed adapter does not cancel the provider's
                        # task. Carry the handle onto the failed record so `audit` can
                        # say "collect this" instead of the creator paying twice.
                        if orphan is not None:
                            run["provider_job_id"] = orphan
                            model = _submitted_model(
                                _read_handle_document(root, job_id, run_id).get("model")
                            )
                            if model is not None:
                                run["model"] = model
                            # Already settled, the way a failed `collect` settles it.
                            if _provider_ended_task(public_error):
                                run["collected"] = True
                        _write_run(root, job_id, run)
            if not already_succeeded and unsubmitted_preflight:
                detail = public_error.get("detail") if public_error else None
                reason = f": {detail}" if isinstance(detail, str) and detail else ""
                raise AdapterError(
                    "adapter preflight failed before remote submission; "
                    f"confirmation remains valid{reason}",
                    public_error=public_error,
                ) from exc
            if orphan is not None and isinstance(exc, AdapterError):
                if public_error is not None and _provider_ended_task(public_error):
                    raise AdapterError(
                        _ended_task_message(orphan, public_error),
                        public_error=public_error,
                    ) from exc
                reason = f"；{_failure_reason(public_error)}" if public_error else ""
                raise AdapterError(
                    f"任务已提交（编号 {orphan}），成品可能已经生成：先运行 collect 取回，"
                    f"不要重新确认付费（{exc}{reason}）",
                    public_error=public_error,
                ) from exc
            raise
    result: dict[str, Any] = {
        "job_id": job_id,
        "run_id": run_id,
        "state": "succeeded",
        "outputs": run["outputs"],
    }
    if "model" in run:
        result["model"] = run["model"]
    if command_warnings:
        result["warnings"] = command_warnings
    return result


def _run_status(root: Path, job_id: str, run_id: str) -> str | None:
    """The status one attempt currently has on disk, re-read rather than cached."""

    for run in _read_run_history(root, job_id):
        if str(run.get("run_id")) == run_id:
            status = run.get("status")
            return status if isinstance(status, str) else None
    return None


def collect_job(root: Path, *, job_id: str, adapter_config: Path) -> dict[str, Any]:
    """Collect an already-submitted task's result without submitting a new one.

    This is deliberately outside the confirmation gate. The gate exists to stop
    an unintended charge; collecting costs nothing, because the charge already
    happened when the task was submitted. Requiring a fresh confirmation here
    would mean the cheapest way out of an interrupted attempt is to pay again,
    which is exactly the outcome the gate is meant to prevent.
    """

    root = find_project(root)
    with tempfile.TemporaryDirectory(prefix="short-drama-collect-") as directory:
        output_root = Path(directory) / "outputs"
        output_root.mkdir(parents=True)
        with _project_lock(root):
            job = _read_job(root, job_id)
            command, timeout, _, _ = _load_adapter(
                adapter_config, str(job["adapter"]), root
            )
            waiting = _uncollected_provider_runs(
                root, job, _read_run_history(root, job_id)
            )
            if not waiting:
                raise RuntimeError(
                    "no unfinished attempt of this job carries a provider job id; "
                    "there is nothing to collect"
                )
            if not job["overwrite"]:
                for output in job["outputs"]:
                    target = _project_file(root, output)
                    if target.exists():
                        raise FileExistsError(
                            f"output exists and overwrite is false: {output}"
                        )
            # The newest task first. One the provider already failed to hand over
            # goes to the back, so it cannot stand in front of an earlier one.
            fresh = [item for item in waiting if not _collect_was_answered(item[0])]
            run, provider_job_id = fresh[-1] if fresh else waiting[0]

        payload = {key: job[key] for key in ALLOWED_JOB_KEYS if key in job}
        payload.update(
            {
                "run_id": str(run["run_id"]),
                "output_root": str(output_root),
                "collect_provider_job_id": provider_job_id,
            }
        )
        try:
            response = _run_adapter(
                command, timeout, payload, root, consumes_confirmation=False
            )
        except AdapterError as exc:
            ended = _provider_ended_task(exc.public_error)
            if isinstance(exc.public_error, dict) and (
                ended or exc.public_error.get("retryable") is False
            ):
                # The attempt is over either way, but only the provider's own
                # verdict settles the task. A missing key, a refused query or a
                # broken download says nothing about a task already paid for.
                with _project_lock(root):
                    if _run_status(root, job_id, str(run["run_id"])) in {
                        "running",
                        "failed",
                    }:
                        failed_run = dict(run)
                        failed_run["status"] = "failed"
                        failed_run["finished_at"] = utc_now()
                        failed_run["provider_job_id"] = provider_job_id
                        if ended:
                            failed_run["collected"] = True
                        failed_run["error"] = {
                            "message": str(exc),
                            "adapter_error": exc.public_error,
                        }
                        _write_run(root, job_id, failed_run)
            if ended and exc.public_error is not None:
                raise AdapterError(
                    _ended_task_message(provider_job_id, exc.public_error),
                    public_error=exc.public_error,
                ) from exc
            reason = _failure_reason(exc.public_error) if exc.public_error else str(exc)
            raise AdapterError(
                f"这次没有取回任务 {provider_job_id}（{reason}）。平台没有说它失败，"
                "处理好原因后再运行 collect，不要重新确认付费",
                public_error=exc.public_error,
            ) from exc
        adapter_outputs = _validate_adapter_outputs(
            job, response, output_root, consumes_confirmation=False
        )
        raw_provider_job_id = response.get("provider_job_id")
        if raw_provider_job_id is not None and (
            not isinstance(raw_provider_job_id, str)
            or PUBLIC_ERROR_TOKEN_RE.fullmatch(raw_provider_job_id) is None
        ):
            raise AdapterError(
                "adapter provider_job_id is invalid; confirmation was not required"
            )
        with _project_lock(root):
            # A live `run_job` on the same provider task is indistinguishable
            # from a dead one — both sit at `running`. Re-read before writing,
            # or two writers race onto the same bytes and one record is lost.
            if _run_status(root, job_id, str(run["run_id"])) == "succeeded":
                raise RuntimeError(
                    "这次尝试在取回期间已经自己完成了，产物已经落进项目；"
                    "没有覆盖它——先看 status，确认无误就不需要再做别的"
                )
            written = _commit_outputs(
                root,
                adapter_outputs,
                overwrite=bool(job["overwrite"]),
                consumes_confirmation=False,
                exists_error_prefix="output exists and overwrite is false",
            )
            collected = dict(run)
            collected["status"] = "succeeded"
            collected["finished_at"] = utc_now()
            collected["outputs"] = written
            collected["provider_job_id"] = provider_job_id
            collected["collected"] = True
            model = _submitted_model(
                run.get("model"),
                _read_handle_document(root, job_id, str(run["run_id"])).get("model"),
                response.get("model"),
            )
            if model is not None:
                collected["model"] = model
            collected.pop("error", None)
            _write_run(root, job_id, collected)
    return {
        "job_id": job_id,
        "run_id": str(run["run_id"]),
        "state": "succeeded",
        "collected": True,
        "provider_job_id": provider_job_id,
        "outputs": written,
    }


def job_status(root: Path, *, job_id: str) -> dict[str, Any]:
    root = find_project(root)
    job = _read_job(root, job_id)
    latest = _latest_run(root, job_id)
    if latest and latest.get("status") == "running":
        state = "running"
    elif not _inputs_current(root, job):
        state = "needs_reconfirmation"
    else:
        try:
            receipt = _metadata_read_json(
                root,
                ("confirmations",),
                f"{_job_key(job_id)}.json",
                maximum=MAX_RUN_RECORD_BYTES,
            )
        except FileNotFoundError:
            receipt = None
        if (
            isinstance(receipt, Mapping)
            and receipt.get("consumed_at") is None
            and receipt.get("fingerprint") == job.get("fingerprint")
        ):
            state = "confirmed"
        elif (
            latest
            and latest.get("fingerprint") == job.get("fingerprint")
            and latest.get("status") in {"succeeded", "failed"}
        ):
            state = str(latest["status"])
        else:
            state = "needs_confirmation"
    return {
        "job_id": job_id,
        "modality": job["modality"],
        "adapter": job["adapter"],
        "outputs": job["outputs"],
        "state": state,
        "latest_run": latest,
    }


def _hash_production_output(root: Path, relative: str) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with _open_project_input(root, relative) as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            size += len(chunk)
            if size > MAX_OUTPUT_BYTES:
                raise ValueError("production output exceeds the size limit")
            digest.update(chunk)
    return digest.hexdigest(), size


def _validated_succeeded_outputs(
    job: Mapping[str, Any], run: Mapping[str, Any]
) -> list[tuple[str, str, int]]:
    expected = job.get("outputs")
    entries = run.get("outputs")
    if (
        not isinstance(expected, list)
        or not isinstance(entries, list)
        or len(entries) != len(expected)
    ):
        raise ValueError("succeeded outputs do not match the current job")
    validated: list[tuple[str, str, int]] = []
    # ``zip(strict=True)`` needs 3.10; the suite's floor is 3.9, so the length
    # agreement is asserted directly rather than by the zip flag.
    if len(expected) != len(entries):
        raise ValueError("expected %d outputs, got %d" % (len(expected), len(entries)))
    for expected_path, output in zip(expected, entries):
        if not isinstance(output, Mapping) or set(output) != {
            "path",
            "media_type",
            "bytes",
            "sha256",
        }:
            raise ValueError("succeeded output record fields are invalid")
        output_path = output.get("path")
        digest = output.get("sha256")
        size = output.get("bytes")
        media_type = output.get("media_type")
        if (
            not isinstance(expected_path, str)
            or output_path != expected_path
            or not isinstance(digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", digest) is None
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
            or media_type
            != MEDIA_TYPES.get(PurePosixPath(expected_path).suffix.casefold())
        ):
            raise ValueError("succeeded output record is invalid")
        validated.append((output_path, digest, size))
    return validated


def audit_project(root: Path) -> dict[str, Any]:
    """Reconcile local attempt history and current output bytes, not media quality."""
    root = find_project(root)
    jobs: list[dict[str, Any]] = []
    problems: list[dict[str, Any]] = []
    for name in _metadata_json_names(root, ("jobs",)):
        try:
            document = _metadata_read_json(
                root, ("jobs",), name, maximum=MAX_JOB_BYTES
            )
            job = _validate_stored_job(root, document)
            job_id = job["job_id"]
            if not isinstance(job_id, str) or name != f"{_job_key(job_id)}.json":
                raise ValueError("stored job is invalid")
            jobs.append(job)
        except (OSError, ValueError, json.JSONDecodeError):
            problems.append(
                {
                    "code": "invalid_job_record",
                    "record": name,
                    "action": "repair_production_metadata",
                }
            )

    attempts_total = 0
    attempts_succeeded = 0
    attempts_failed = 0
    attempts_running = 0
    attempts_superseded = 0
    repeated_content = 0
    recovered_jobs = 0
    running_jobs = 0
    terminal_failed_jobs = 0
    retryable_terminal_failed_jobs = 0
    current_output_claims: dict[
        str, tuple[tuple[datetime, str], str, int, str, str]
    ] = {}

    for job in jobs:
        job_id = str(job["job_id"])
        try:
            history = _read_run_history(root, job_id)
        except (OSError, ValueError, json.JSONDecodeError):
            problems.append(
                {
                    "code": "invalid_run_history",
                    "job_id": job_id,
                    "action": "repair_production_metadata",
                }
            )
            continue
        attempts_total += len(history)
        completed = [run for run in history if run["status"] != "running"]
        running = [run for run in history if run["status"] == "running"]
        current = [
            run for run in history if run["fingerprint"] == job["fingerprint"]
        ]
        current_completed = [run for run in current if run["status"] != "running"]
        current_running = [run for run in current if run["status"] == "running"]
        attempts_succeeded += sum(run["status"] == "succeeded" for run in completed)
        attempts_failed += sum(run["status"] == "failed" for run in completed)
        attempts_running += len(running)
        attempts_superseded += len(history) - len(current)
        succeeded_indexes = [
            index
            for index, run in enumerate(current_completed)
            if run["status"] == "succeeded"
        ]
        failed_indexes = [
            index
            for index, run in enumerate(current_completed)
            if run["status"] == "failed"
        ]
        for run, handle in _uncollected_provider_runs(root, job, history):
            problems.append(
                {
                    "code": "orphaned_provider_job",
                    "job_id": job_id,
                    "run_id": run["run_id"],
                    "provider_job_id": handle,
                    "action": "collect_before_retry",
                    # A live attempt and a dead one both sit at `running`, so
                    # this finding cannot tell them apart. Collecting is still
                    # the right first move — it is the only one that costs
                    # nothing — and it refuses safely if the attempt finished.
                    "note": "status 为 running 时它可能仍在正常轮询；collect 会先确认再写",
                }
            )
        if running:
            running_jobs += 1
            for run in running:
                problems.append(
                    {
                        "code": "running_attempt",
                        "job_id": job_id,
                        "run_id": str(run["run_id"]),
                        "action": "wait_or_investigate_running_attempt",
                    }
                )
        fingerprints = [
            str(run.get("fingerprint"))
            for run in history
            if isinstance(run.get("fingerprint"), str)
        ]
        repeated_content += len(fingerprints) - len(set(fingerprints))
        if succeeded_indexes and failed_indexes and min(failed_indexes) < max(succeeded_indexes):
            recovered_jobs += 1
        if (
            not current_running
            and current_completed
            and current_completed[-1]["status"] == "failed"
        ):
            terminal_failed_jobs += 1
            error = current_completed[-1].get("error")
            adapter_error = (
                error.get("adapter_error") if isinstance(error, Mapping) else None
            )
            retryable = isinstance(error, Mapping) and (
                error.get("retryable") is True
                or (
                    isinstance(adapter_error, Mapping)
                    and adapter_error.get("retryable") is True
                )
            )
            if retryable:
                retryable_terminal_failed_jobs += 1
            problems.append(
                {
                    "code": (
                        "terminal_retryable_failure" if retryable else "terminal_failure"
                    ),
                    "job_id": job_id,
                    "run_id": current_completed[-1]["run_id"],
                    "action": (
                        "inspect_then_reconfirm_retry" if retryable else "inspect_failure"
                    ),
                }
            )
        for run in current:
            if run["status"] != "succeeded":
                continue
            try:
                outputs = _validated_succeeded_outputs(job, run)
            except ValueError:
                problems.append(
                    {
                        "code": "invalid_succeeded_output_record",
                        "job_id": job_id,
                        "run_id": str(run["run_id"]),
                        "action": "repair_production_metadata",
                    }
                )
                continue
            for output_path, digest, size in outputs:
                run_id = str(run["run_id"])
                claim_order = _completed_run_order(run)
                claim = current_output_claims.get(output_path)
                if claim is None or claim_order > claim[0]:
                    current_output_claims[output_path] = (
                        claim_order,
                        digest,
                        size,
                        job_id,
                        run_id,
                    )

        if not _inputs_current(root, job):
            problems.append(
                {
                    "code": "job_inputs_changed",
                    "job_id": job_id,
                    "action": "prepare_and_confirm_again",
                }
            )

    output_verified = 0
    output_missing = 0
    output_modified = 0
    for relative, (
        _claim_order,
        expected_digest,
        expected_size,
        job_id,
        run_id,
    ) in sorted(current_output_claims.items()):
        try:
            safe_relative = _relative_path(relative, output=True)
            digest, size = _hash_production_output(root, safe_relative)
        except (FileNotFoundError, OSError, ValueError):
            output_missing += 1
            problems.append(
                {
                    "code": "output_missing_or_unsafe",
                    "job_id": job_id,
                    "run_id": run_id,
                    "path": relative,
                    "action": "restore_or_reproduce_output",
                }
            )
            continue
        if digest != expected_digest or size != expected_size:
            output_modified += 1
            problems.append(
                {
                    "code": "output_digest_mismatch",
                    "job_id": job_id,
                    "run_id": run_id,
                    "path": relative,
                    "action": "review_current_bytes_or_reproduce_output",
                }
            )
        else:
            output_verified += 1

    return {
        "status": "attention" if problems else "pass",
        "scope": "operational_evidence_only",
        "quality_verdict": "not_assessed",
        "jobs": {
            "total": len(jobs),
            "running": running_jobs,
            "recovered": recovered_jobs,
            "terminal_failed": terminal_failed_jobs,
            "retryable_terminal_failed": retryable_terminal_failed_jobs,
        },
        "attempts": {
            "total": attempts_total,
            "succeeded": attempts_succeeded,
            "failed": attempts_failed,
            "running": attempts_running,
            "superseded": attempts_superseded,
            "repeated_content": repeated_content,
        },
        "outputs": {
            "claimed_current": len(current_output_claims),
            "verified": output_verified,
            "missing": output_missing,
            "modified": output_modified,
        },
        "problems": problems,
    }


def _job_spec_summary(job: Mapping[str, Any]) -> dict[str, Any]:
    params = job.get("parameters", {})
    summary: dict[str, Any] = {
        "job_id": job["job_id"],
        "modality": job["modality"],
        "adapter": job["adapter"],
        "model": _job_model(job) or MODEL_NOT_IN_JOB,
        "source_entry": job["source_entry"],
        "count": len(job["outputs"]),
        "outputs": list(job["outputs"]),
        "overwrite": job["overwrite"],
        "confirmation": f"CONFIRM {job['job_id']} {str(job['fingerprint'])[:12]}",
    }
    if isinstance(params, Mapping):
        for key in ("duration", "ratio", "resolution", "size", "width", "height"):
            if key in params:
                summary[key] = params[key]
        # Everything the code confirms, `input` included: a field left out here
        # is one the creator pays for without having seen it.
        summary["parameters"] = dict(params)
    if job["modality"] == "video":
        unset = [
            key for key in ("duration", "resolution") if _job_parameter(job, key) is None
        ]
        if unset:
            summary["left_to_provider_default"] = unset
    if job["reference_bindings"]:
        summary["references"] = [
            {
                key: binding[key]
                for key in ("label", "role", "character", "path")
                if key in binding
            }
            for binding in job["reference_bindings"]
        ]
    elif job["references"]:
        summary["references"] = [{"path": path} for path in job["references"]]
    return summary


def prepare_batch(
    root: Path,
    job_files: Sequence[Path],
    *,
    batch_id: str | None = None,
) -> dict[str, Any]:
    root = find_project(root)
    if not job_files or len(job_files) > 256:
        raise ValueError("prepare-batch requires between 1 and 256 job files")
    jobs: list[dict[str, Any]] = []
    seen_job_ids: set[str] = set()
    seen_outputs: set[str] = set()
    for job_file in job_files:
        if job_file.stat().st_size > MAX_JOB_BYTES:
            raise ValueError(f"job file is too large: {job_file.name}")
        raw = json.loads(job_file.read_text(encoding="utf-8"))
        job = _normalize_job(root, raw)
        jid = str(job["job_id"])
        if jid in seen_job_ids:
            raise ValueError(f"duplicate job_id in batch: {jid}")
        seen_job_ids.add(jid)
        for output in job["outputs"]:
            if output in seen_outputs:
                raise ValueError(f"duplicate output path across batch jobs: {output}")
            seen_outputs.add(str(output))
        jobs.append(job)

    batch_fingerprint = sha256_bytes(
        _canonical(
            [{"job_id": job["job_id"], "fingerprint": job["fingerprint"]} for job in jobs]
        )
    )
    resolved_batch_id = batch_id or f"batch-{batch_fingerprint[:12]}"
    if JOB_ID_RE.fullmatch(resolved_batch_id) is None:
        raise ValueError("batch_id must be a portable 1-80 character identifier")

    with _project_lock(root):
        for job in jobs:
            if _active_run(root, str(job["job_id"])) is not None:
                raise RuntimeError(f"job is already running: {job['job_id']}")
        for job in jobs:
            job_name = f"{_job_key(str(job['job_id']))}.json"
            _metadata_atomic_json(root, ("jobs",), job_name, job)
            with contextlib.suppress(FileNotFoundError):
                _metadata_unlink(root, ("confirmations",), job_name)
        batch_doc = {
            "schema_version": JOB_SCHEMA,
            "batch_id": resolved_batch_id,
            "job_ids": [str(job["job_id"]) for job in jobs],
            "job_fingerprints": {
                str(job["job_id"]): str(job["fingerprint"]) for job in jobs
            },
            "fingerprint": batch_fingerprint,
            "prepared_at": utc_now(),
        }
        _metadata_atomic_json(
            root,
            ("batches",),
            f"{_job_key(resolved_batch_id)}.json",
            batch_doc,
        )

    all_outputs = [str(output) for job in jobs for output in job["outputs"]]
    adapters = sorted({str(job["adapter"]) for job in jobs})
    batch_warnings: list[dict[str, str]] = [
        {"job_id": str(job["job_id"]), **warning}
        for job in jobs
        for warning in _preview_warnings(root, job)
    ]
    result = {
        "batch_id": resolved_batch_id,
        "job_count": len(jobs),
        "output_count": len(all_outputs),
        "adapters": adapters,
        "models": sorted({_job_model(job) or MODEL_NOT_IN_JOB for job in jobs}),
        "jobs": [_job_spec_summary(job) for job in jobs],
        "outputs": all_outputs,
        "confirmation": f"CONFIRM BATCH {resolved_batch_id} {batch_fingerprint[:12]}",
        "state": "needs_confirmation",
        "warnings": batch_warnings,
    }
    if any(job["reference_bindings"] and job["modality"] != "tts" for job in jobs):
        result["prompt_note"] = REFERENCE_NOTE
    return result


def _read_batch(root: Path, batch_id: str) -> dict[str, Any]:
    if JOB_ID_RE.fullmatch(batch_id) is None:
        raise ValueError("invalid batch_id")
    document = _metadata_read_json(
        root,
        ("batches",),
        f"{_job_key(batch_id)}.json",
        maximum=MAX_JOB_BYTES,
    )
    if (
        not isinstance(document, dict)
        or document.get("schema_version") != JOB_SCHEMA
        or document.get("batch_id") != batch_id
        or not isinstance(document.get("job_ids"), list)
        or not document["job_ids"]
        or not isinstance(document.get("job_fingerprints"), Mapping)
        or not isinstance(document.get("fingerprint"), str)
    ):
        raise ValueError("stored batch record is invalid")
    return document


def confirm_batch(
    root: Path, *, confirmation: str, batch_id: str | None = None
) -> dict[str, Any]:
    root = find_project(root)
    parts = confirmation.strip().split()
    if len(parts) != 4 or parts[0] != "CONFIRM" or parts[1] != "BATCH":
        raise ConfirmationRequiredError(
            "batch confirmation must use 'CONFIRM BATCH <batch_id> <code>'"
        )
    parsed_batch_id = parts[2]
    if batch_id is not None and batch_id != parsed_batch_id:
        raise ConfirmationRequiredError("batch_id does not match confirmation token")
    with _project_lock(root):
        try:
            batch = _read_batch(root, parsed_batch_id)
        except FileNotFoundError as exc:
            raise ConfirmationRequiredError("batch is not prepared") from exc
        expected = f"CONFIRM BATCH {parsed_batch_id} {str(batch['fingerprint'])[:12]}"
        if confirmation.strip() != expected:
            raise ConfirmationRequiredError(
                "confirmation does not match the exact current batch"
            )
        verified_jobs: list[dict[str, Any]] = []
        for jid in batch["job_ids"]:
            job_id = str(jid)
            if _active_run(root, job_id) is not None:
                raise RuntimeError(f"job is already running: {job_id}")
            job = _read_job(root, job_id)
            if job["fingerprint"] != batch["job_fingerprints"].get(job_id):
                raise ConfirmationRequiredError(
                    f"job changed after prepare-batch: {job_id}"
                )
            if not _inputs_current(root, job):
                raise ConfirmationRequiredError(
                    f"job inputs changed after prepare-batch: {job_id}"
                )
            verified_jobs.append(job)
        now = utc_now()
        for job in verified_jobs:
            job_id = str(job["job_id"])
            receipt = {
                "schema_version": JOB_SCHEMA,
                "job_id": job_id,
                "fingerprint": job["fingerprint"],
                "batch_id": parsed_batch_id,
                "confirmed_at": now,
                "consumed_at": None,
                "run_id": None,
            }
            _metadata_atomic_json(
                root, ("confirmations",), f"{_job_key(job_id)}.json", receipt
            )
    return {
        "batch_id": parsed_batch_id,
        "job_ids": [str(job["job_id"]) for job in verified_jobs],
        "job_count": len(verified_jobs),
        "state": "confirmed",
    }


def _reusable_batch_succeeded_run(
    root: Path, job: Mapping[str, Any]
) -> dict[str, Any] | None:
    latest = _latest_run(root, str(job["job_id"]))
    if (
        latest is None
        or latest.get("status") != "succeeded"
        or latest.get("fingerprint") != job.get("fingerprint")
        or not _inputs_current(root, job)
    ):
        return None
    try:
        validated = _validated_succeeded_outputs(job, latest)
        for output_path, expected_digest, expected_size in validated:
            safe_relative = _relative_path(output_path, output=True)
            digest, size = _hash_production_output(root, safe_relative)
            if digest != expected_digest or size != expected_size:
                return None
    except (FileNotFoundError, OSError, ValueError):
        return None
    return latest


def batch_status(root: Path, *, batch_id: str) -> dict[str, Any]:
    root = find_project(root)
    batch = _read_batch(root, batch_id)
    expected_fps = batch.get("job_fingerprints", {})
    jobs_list: list[dict[str, Any]] = []
    for raw_jid in batch["job_ids"]:
        jid = str(raw_jid)
        item = dict(job_status(root, job_id=jid))
        job = _read_job(root, jid)
        if (
            item["state"] != "running"
            and job.get("fingerprint") != expected_fps.get(jid)
        ):
            item["state"] = "needs_reconfirmation"
        jobs_list.append(item)
    states = [str(item["state"]) for item in jobs_list]
    counts: dict[str, int] = {}
    for st in states:
        counts[st] = counts.get(st, 0) + 1
    if "running" in counts:
        state = "running"
    elif "needs_reconfirmation" in counts:
        state = "needs_reconfirmation"
    elif all(st == "succeeded" for st in states):
        state = "succeeded"
    elif "failed" in counts:
        state = "failed"
    elif all(st in {"confirmed", "succeeded"} for st in states):
        state = "confirmed"
    else:
        state = "needs_confirmation"
    return {
        "batch_id": batch_id,
        "job_count": len(jobs_list),
        "state": state,
        "counts": counts,
        "jobs": jobs_list,
    }


def run_batch(
    root: Path,
    *,
    adapter_config: Path,
    batch_id: str | None = None,
    job_ids: Sequence[str] | None = None,
    stop_on_error: bool = True,
) -> dict[str, Any]:
    root = find_project(root)
    if (batch_id is None) == (job_ids is None):
        raise ValueError("specify exactly one of batch_id or job_ids")
    reusable_runs: dict[str, dict[str, Any]] = {}
    with _project_lock(root):
        batch: dict[str, Any] | None = None
        if batch_id is not None:
            batch = _read_batch(root, batch_id)
            targets = [str(item) for item in batch["job_ids"]]
        else:
            assert job_ids is not None
            if not job_ids:
                raise ValueError("job_ids must be non-empty")
            targets = [str(item) for item in job_ids]
        seen_jobs: set[str] = set()
        for job_id in targets:
            if job_id in seen_jobs:
                raise ValueError(f"duplicate job_id in batch: {job_id}")
            seen_jobs.add(job_id)
        seen_outputs: set[str] = set()
        for job_id in targets:
            if _active_run(root, job_id) is not None:
                raise RuntimeError(f"job is already running: {job_id}")
            job = _read_job(root, job_id)
            if batch is not None:
                expected_fp = batch.get("job_fingerprints", {}).get(job_id)
                if expected_fp != job.get("fingerprint"):
                    raise ConfirmationRequiredError(
                        f"batch_inputs_changed: job {job_id} changed since prepare-batch; "
                        "prepare and confirm again"
                    )
            _, _, roles, audio_capable = _load_adapter(
                adapter_config, str(job["adapter"]), root
            )
            _require_adapter_roles(job, roles, audio_capable=audio_capable)
            if not _inputs_current(root, job):
                raise ConfirmationRequiredError(
                    f"job inputs changed; prepare and confirm again: {job_id}"
                )
            reusable = (
                _reusable_batch_succeeded_run(root, job)
                if batch is not None
                else None
            )
            if reusable is not None:
                reusable_runs[job_id] = reusable
                for output in job["outputs"]:
                    if output in seen_outputs:
                        raise ValueError(
                            f"duplicate output path across batch jobs: {output}"
                        )
                    seen_outputs.add(output)
                continue
            try:
                receipt = _metadata_read_json(
                    root,
                    ("confirmations",),
                    f"{_job_key(job_id)}.json",
                    maximum=MAX_RUN_RECORD_BYTES,
                )
            except FileNotFoundError as exc:
                raise ConfirmationRequiredError(
                    f"job needs explicit confirmation: {job_id}"
                ) from exc
            if (
                not isinstance(receipt, dict)
                or receipt.get("fingerprint") != job.get("fingerprint")
                or receipt.get("consumed_at") is not None
            ):
                raise ConfirmationRequiredError(
                    f"job needs a new explicit confirmation: {job_id}"
                )
            for output in job["outputs"]:
                if output in seen_outputs:
                    raise ValueError(
                        f"duplicate output path across batch jobs: {output}"
                    )
                seen_outputs.add(output)
                target = _project_file(root, output)
                if target.exists() and not job["overwrite"]:
                    raise FileExistsError(
                        f"output exists and overwrite is false: {output}"
                    )

    succeeded: list[dict[str, Any]] = []
    skipped: list[str] = []
    failed: list[dict[str, Any]] = []
    for index, job_id in enumerate(targets):
        if job_id in reusable_runs:
            prior = reusable_runs[job_id]
            with _project_lock(root):
                try:
                    receipt = _metadata_read_json(
                        root,
                        ("confirmations",),
                        f"{_job_key(job_id)}.json",
                        maximum=MAX_RUN_RECORD_BYTES,
                    )
                except FileNotFoundError:
                    receipt = None
                if (
                    isinstance(receipt, dict)
                    and receipt.get("consumed_at") is None
                    and receipt.get("fingerprint") == prior.get("fingerprint")
                ):
                    receipt["consumed_at"] = utc_now()
                    receipt["run_id"] = str(prior["run_id"])
                    _metadata_atomic_json(
                        root,
                        ("confirmations",),
                        f"{_job_key(job_id)}.json",
                        receipt,
                    )
            skipped.append(job_id)
            succeeded.append(
                {
                    "job_id": job_id,
                    "run_id": str(prior["run_id"]),
                    "state": "succeeded",
                    "skipped": True,
                    "outputs": prior["outputs"],
                }
            )
            continue
        try:
            succeeded.append(
                run_job(root, job_id=job_id, adapter_config=adapter_config)
            )
        except Exception as exc:
            entry: dict[str, Any] = {"job_id": job_id, "error": str(exc)}
            if isinstance(exc, AdapterError) and exc.public_error is not None:
                entry["public_error"] = exc.public_error
            failed.append(entry)
            if stop_on_error:
                remaining = targets[index + 1 :]
                return {
                    "batch_id": batch_id,
                    "state": "failed",
                    "succeeded": succeeded,
                    "skipped": skipped,
                    "failed": failed,
                    "remaining": remaining,
                }
    return {
        "batch_id": batch_id,
        "state": "failed" if failed else "succeeded",
        "succeeded": succeeded,
        "skipped": skipped,
        "failed": failed,
        "remaining": [],
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run confirmed short-drama media jobs.")
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", help="Validate and preview a media job.")
    prepare.add_argument("project")
    prepare.add_argument("--job", required=True)
    prepare_batch_cmd = commands.add_parser(
        "prepare-batch", help="Validate and preview a batch of media jobs."
    )
    prepare_batch_cmd.add_argument("project")
    prepare_batch_cmd.add_argument("--jobs", nargs="+", required=True)
    prepare_batch_cmd.add_argument("--batch-id")
    confirm = commands.add_parser(
        "confirm", help="Confirm an exact prepared job or prepared batch."
    )
    confirm.add_argument("project")
    confirm.add_argument("--job-id")
    confirm.add_argument("--batch-id")
    confirm.add_argument("--confirmation", required=True)
    confirm_batch_cmd = commands.add_parser(
        "confirm-batch", help="Confirm an exact prepared batch."
    )
    confirm_batch_cmd.add_argument("project")
    confirm_batch_cmd.add_argument("--batch-id")
    confirm_batch_cmd.add_argument("--confirmation", required=True)
    run = commands.add_parser("run", help="Execute a confirmed job through an adapter.")
    run.add_argument("project")
    run.add_argument("--job-id", required=True)
    run.add_argument("--adapter-config", required=True)
    run_batch_cmd = commands.add_parser(
        "run-batch", help="Execute a confirmed batch of jobs sequentially."
    )
    run_batch_cmd.add_argument("project")
    run_batch_cmd.add_argument("--batch-id")
    run_batch_cmd.add_argument("--job-ids", nargs="+")
    run_batch_cmd.add_argument("--adapter-config", required=True)
    run_batch_cmd.add_argument("--continue-on-error", action="store_true")
    collect = commands.add_parser(
        "collect",
        help="Fetch the result of an already-submitted provider task without paying again.",
    )
    collect.add_argument("project")
    collect.add_argument("--job-id", required=True)
    collect.add_argument("--adapter-config", required=True)
    status = commands.add_parser("status", help="Show one media job or batch state.")
    status.add_argument("project")
    status_target = status.add_mutually_exclusive_group(required=True)
    status_target.add_argument("--job-id")
    status_target.add_argument("--batch-id")
    audit = commands.add_parser(
        "audit", help="Reconcile attempt history and current output bytes."
    )
    audit.add_argument("project")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "prepare":
            result = prepare_job(Path(args.project), Path(args.job))
        elif args.command == "prepare-batch":
            result = prepare_batch(
                Path(args.project),
                [Path(item) for item in args.jobs],
                batch_id=args.batch_id,
            )
        elif args.command == "confirm":
            if args.batch_id or args.confirmation.strip().startswith("CONFIRM BATCH "):
                if args.job_id:
                    raise ValueError("cannot combine --job-id with batch confirmation")
                result = confirm_batch(
                    Path(args.project),
                    confirmation=args.confirmation,
                    batch_id=args.batch_id,
                )
            else:
                if not args.job_id:
                    raise ValueError("--job-id is required when confirming a single job")
                result = confirm_job(
                    Path(args.project),
                    job_id=args.job_id,
                    confirmation=args.confirmation,
                )
        elif args.command == "confirm-batch":
            result = confirm_batch(
                Path(args.project),
                confirmation=args.confirmation,
                batch_id=args.batch_id,
            )
        elif args.command == "run":
            result = run_job(
                Path(args.project),
                job_id=args.job_id,
                adapter_config=Path(args.adapter_config),
            )
        elif args.command == "run-batch":
            result = run_batch(
                Path(args.project),
                adapter_config=Path(args.adapter_config),
                batch_id=args.batch_id,
                job_ids=args.job_ids,
                stop_on_error=not args.continue_on_error,
            )
            print(json.dumps(result, ensure_ascii=True, sort_keys=True))
            return 0 if result["state"] == "succeeded" else 2
        elif args.command == "collect":
            result = collect_job(
                Path(args.project),
                job_id=args.job_id,
                adapter_config=Path(args.adapter_config),
            )
        elif args.command == "status":
            if args.batch_id:
                result = batch_status(Path(args.project), batch_id=args.batch_id)
            else:
                result = job_status(Path(args.project), job_id=args.job_id)
        else:
            result = audit_project(Path(args.project))
        print(json.dumps(result, ensure_ascii=True, sort_keys=True))
        return 0
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
