"""Delivery-spec field grammar of 剪辑单.md, vendored into standalone skill scripts.

Source of truth for `tools/sync_shared.py`. Do not import this module directly
from `skills/*/scripts/*.py` (skills must remain self-contained standalone
units); instead run `python3 tools/sync_shared.py --write` to sync the marked
region into each consumer script.
"""

from __future__ import annotations

import re
from typing import Any

# BEGIN SHARED: delivery_spec
# The 交付规格 lines of 剪辑单.md, read the same way by the edit tool (which
# renders from them and refuses what it cannot read) and the dashboard (which
# shows them and leaves an unreadable value blank). Each reader raises
# ValueError with the creator-facing reason; the caller decides what to do.
GRAIN_LIMIT = 20.0
LOUDNESS_RANGE_LUFS = (-70.0, -5.0)
TRUE_PEAK_RANGE_DBTP = (-9.0, 0.0)
END_FADE_LIMIT = 5.0
_MINUS_SIGNS = str.maketrans({"−": "-", "－": "-", "﹣": "-", "＋": "+"})
_SPEC_SECONDS = re.compile(r"(?:约|大约)?\s*([0-9]+(?:\.[0-9]+)?)\s*(?:s|秒|sec)?", re.I)
_SPEC_MINUTES = re.compile(
    r"(?:约|大约)?\s*([0-9]+)\s*(?:分钟?|min)\s*(?:([0-9]+(?:\.[0-9]+)?)\s*(?:s|秒)?)?", re.I
)
_SPEC_CLOCK = re.compile(r"(?:约|大约)?\s*([0-9]+)[:：]([0-5][0-9](?:\.[0-9]+)?)")
_SPEC_NUMBER = r"[+-]?[0-9]+(?:\.[0-9]+)?"
# A unit is followed by anything but another Latin letter: `-1 dBTP上限` reads,
# `\b` would not (a CJK character is a word character to `re`). A `± 1`
# tolerance after the target is allowed and not used.
_UNIT_END = r"(?![A-Za-z])"
_TOLERANCE = r"(?:\s*±\s*[0-9]+(?:\.[0-9]+)?)?"


def strip_parentheticals(value: str) -> str:
    """The text outside （…） / (…) notes, nested brackets included."""
    out: list[str] = []
    depth = 0
    for ch in value:
        if ch in {"（", "("}:
            depth += 1
        elif ch in {"）", ")"} and depth > 0:
            depth -= 1
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def spec_value(value: str) -> str:
    """A delivery value with its notes removed and every minus sign made ASCII."""
    return strip_parentheticals(value).translate(_MINUS_SIGNS).strip()


def clip_sound_text(value: str) -> str:
    """A cut's 「原声」 without its （…） remarks and closing 。; 「保留原声」 is 「保留」.

    A remark that states a setting stays, so 「保留（增益：-6）」 is refused, not
    played at full level.
    """
    setting = r"(?:增益|提前|延后)\s*[：:]?\s*(?:大?约)?\s*[+-]?\.?[0-9]"
    text, bare = value.translate(_MINUS_SIGNS), spec_value(value)
    if len(re.findall(setting, text)) != len(re.findall(setting, bare)):
        return text.strip()
    bare = bare.rstrip("；;。 　")
    return "保留" if bare == "保留原声" else bare


def parse_spec_seconds(value: str) -> float:
    """`90`, `90 秒`, `约 90s`, `1分30秒`, `1:30` -> seconds; anything else is refused."""
    text = spec_value(value)
    found = _SPEC_SECONDS.fullmatch(text)
    if found:
        return float(found.group(1))
    found = _SPEC_MINUTES.fullmatch(text)
    if found:
        return int(found.group(1)) * 60 + float(found.group(2) or 0)
    found = _SPEC_CLOCK.fullmatch(text)
    if found:
        return int(found.group(1)) * 60 + float(found.group(2))
    raise ValueError(
        f"看不懂成片目标时长「{value.strip()}」；写成秒数（如 90 秒）、分秒（如 1分30秒）或 1:30"
    )


def _search_first(pattern: str, texts: tuple[str, ...]) -> re.Match[str] | None:
    for text in texts:
        found = re.search(pattern, text, re.I)
        if found:
            return found
    return None


def read_delivery_field(name: str, value: str) -> dict[str, Any]:
    """What one 交付规格 field sets: keys among target / lufs / true_peak / burn /
    grain / shot_match / end_fade / frame / fps. An unrelated field sets nothing."""
    if name == "成片目标时长":
        return {"target": parse_spec_seconds(value)}
    if name == "交付响度":
        value = value.translate(_MINUS_SIGNS)
        # Body text first: a number in a （…） note is a remark, not the target.
        texts = (strip_parentheticals(value), value)
        found: dict[str, Any] = {}
        peak = _search_first(rf"({_SPEC_NUMBER}){_TOLERANCE}\s*dBTP{_UNIT_END}", texts)
        if peak:
            parsed_peak = float(peak.group(1))
            low, high = TRUE_PEAK_RANGE_DBTP
            if not low <= parsed_peak <= high:
                raise ValueError(
                    f"交付响度的真峰 {parsed_peak:g} dBTP 超出允许范围（{low:g} 到 {high:g} dBTP）"
                )
            found["true_peak"] = parsed_peak
        lufs = _search_first(rf"({_SPEC_NUMBER}){_TOLERANCE}\s*LUFS{_UNIT_END}", texts)
        if lufs:
            loudness = float(lufs.group(1))
        else:
            outside = re.sub(
                rf"{_SPEC_NUMBER}{_TOLERANCE}\s*dBTP{_UNIT_END}", " ", texts[0], flags=re.I
            )
            bare = re.search(_SPEC_NUMBER, outside)
            if bare is None:
                raise ValueError(f"看不懂交付响度「{value.strip()}」；写成如 -16 LUFS")
            loudness = float(bare.group(0))
        low, high = LOUDNESS_RANGE_LUFS
        if not low <= loudness <= high:
            raise ValueError(
                f"交付响度 {loudness:g} LUFS 超出 {low:g} 到 {high:g} LUFS；检查负号是否写对"
            )
        found["lufs"] = loudness
        return found
    if name == "字幕":
        return {"burn": spec_value(value) != "无" and "不烧" not in value}
    if name == "颗粒":
        if spec_value(value) in {"无", "不加"}:
            return {"grain": None}
        amount_text = re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", spec_value(value))
        if amount_text is None:
            raise ValueError(f"看不懂颗粒「{value.strip()}」；写 0–{GRAIN_LIMIT:g} 的数字或「无」")
        amount = float(amount_text.group(0))
        if not 0.0 <= amount <= GRAIN_LIMIT:
            raise ValueError(
                f"颗粒 {amount} 超出 0–{GRAIN_LIMIT:g}；这一档以上不再像胶片，像信号故障"
            )
        return {"grain": amount or None}
    if name == "片尾淡出":
        stated = spec_value(value).rstrip("。 　")
        if stated in {"无", "不加", "不淡出"}:
            return {"end_fade": None}
        try:
            fade = parse_spec_seconds(stated)
        except ValueError:
            raise ValueError(f"看不懂片尾淡出「{value.strip()}」；写秒数（如 0.80 秒）或「无」") from None
        if not 0.0 <= fade <= END_FADE_LIMIT:
            raise ValueError(f"片尾淡出 {fade:g} 秒超出 0–{END_FADE_LIMIT:g} 秒")
        return {"end_fade": fade or None}
    if name == "接镜匹配":
        switch = re.split(r"[，,。；;\s]", spec_value(value), maxsplit=1)[0]
        if switch in {"无", "关", "关闭", "关掉", "不开", "不做", "不用", "不需要"}:
            return {"shot_match": False}
        if switch in {"开", "开启", "启用", "是", "做", "默认", "默认开启", "自动", "自动接镜"}:
            return {"shot_match": True}
        raise ValueError(f"看不懂接镜匹配「{value.strip()}」；关闭写「无」，开启写「开」或不写这一行")
    if name == "画幅与帧率":
        result: dict[str, Any] = {}
        size = re.search(r"([0-9]{2,5})\s*[×xX*]\s*([0-9]{2,5})", value)
        if size:
            width, height = int(size.group(1)), int(size.group(2))
            if width <= 0 or height <= 0:
                raise ValueError(f"画幅「{size.group(0)}」的宽高必须大于 0")
            result["frame"] = (width, height)
        rate = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(?:fps|帧)", value, re.I)
        if rate:
            fps = float(rate.group(1))
            if fps <= 0:
                raise ValueError(f"帧率「{rate.group(0)}」必须大于 0")
            result["fps"] = fps
        if not result:
            raise ValueError(f"看不懂画幅与帧率「{value.strip()}」；写成如 1080×1920 · 24fps")
        return result
    return {}
# END SHARED: delivery_spec
