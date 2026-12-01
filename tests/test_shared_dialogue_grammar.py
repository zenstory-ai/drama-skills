"""The four readers of 剧本.md dialogue agree on who speaks and how much.

The write skill's estimate, the cross-document checker, the dashboard and the
edit tool all vendor the same grammar from `src/_shared/dialogue.py`. Each case
is a small screenplay; every reader must name the same speakers, and the counts
the dashboard shows must equal what the estimate reports.
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from types import ModuleType

SUITE = Path(__file__).resolve().parents[1]


def _load(name: str, relative: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, SUITE / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


estimate = _load("dialogue_grammar_estimate", "skills/short-drama-write/scripts/duration_estimate.py")
checker = _load("dialogue_grammar_checker", "skills/short-drama/scripts/creator_markdown_check.py")
views = _load("dialogue_grammar_views", "skills/short-drama/scripts/creator_views.py")
edit = _load("dialogue_grammar_edit", "skills/short-drama-edit/scripts/edit_tool.py")

HEAD = "# EP001 · 测试\n\n"
SCENE = "## EP001-SC001 内 · 客厅 · 夜\n\n"

# (label, cast line or "", scene paragraphs, expected speakers)
CASES = (
    ("full-width colon, no cast", "", ["林晚：你真的要走？"], {"林晚"}),
    ("indented with an ideographic space", "", ["　林晚：你好。"], {"林晚"}),
    (
        "colon-led action under a declared cast",
        "人物：林晚",
        ["林晚：走吧。", "第二格：一只手把杯子推过去。"],
        {"林晚"},
    ),
    ("one-off half-width colon, undeclared", "", ["Elena: Stay back."], set()),
    ("half-width colon, declared", "人物：Elena", ["Elena: Stay back."], {"Elena"}),
    ("half-width colon, recurring", "", ["Agent K: Go.", "Agent K: Now."], {"Agent K"}),
    ("[VO] with a half-width colon", "", ["[VO] 系统: 任务完成。"], {"系统"}),
    ("[OS] with a cue", "", ["[OS] 船员（隔着门喊）：关窗！"], {"船员"}),
    ("a clock is not a speaker", "", ["07:30 闹钟响起。"], set()),
    ("a URL is not a speaker", "", ["https://example.com 是她留下的地址。"], set()),
    ("two lines without a blank line between", "人物：林晚、陈默", ["林晚：走吧。\n陈默：好。"], set()),
)


def _screenplay(cast: str, paragraphs: list[str]) -> str:
    return HEAD + (f"{cast}\n\n" if cast else "") + SCENE + "\n\n".join(paragraphs) + "\n"


def _estimate_speakers(text: str) -> set[str]:
    blocks, _review = estimate.parse_script_blocks(text.encode("utf-8"))
    return {
        block["speaker"]
        for block in blocks
        if block["kind"] == "dialogue"
        or (block["kind"] == "production_tag" and block.get("tag") in {"VO", "OS"})
    }


def _view_speakers(text: str) -> set[str]:
    script = views.parse_screenplay(text)
    return {
        block["who"]
        for scene in script["scenes"]
        for block in scene["blocks"]
        if block["k"] == "line"
    }


class SpeakerAgreementTests(unittest.TestCase):
    def test_every_reader_names_the_same_speakers(self) -> None:
        for label, cast, paragraphs, expected in CASES:
            text = _screenplay(cast, paragraphs)
            with self.subTest(case=label):
                self.assertEqual(_estimate_speakers(text), expected, "estimate")
                self.assertEqual(checker._screenplay_dialogue(text), expected, "checker")
                self.assertEqual(_view_speakers(text), expected, "dashboard")

    def test_a_fenced_example_cast_is_not_the_cast(self) -> None:
        text = (
            HEAD
            + "```text\n人物：示例\n```\n\n"
            + SCENE
            + "林晚：走吧。\n"
        )
        self.assertEqual(_estimate_speakers(text), {"林晚"})
        self.assertEqual(checker._screenplay_dialogue(text), {"林晚"})
        self.assertEqual(_view_speakers(text), {"林晚"})

    def test_the_dashboard_count_is_the_estimates_dialogue_characters(self) -> None:
        for label, cast, paragraphs, _expected in CASES:
            text = _screenplay(cast, paragraphs)
            blocks, _review = estimate.parse_script_blocks(text.encode("utf-8"))
            counts = estimate.measure(
                text.encode("utf-8"), [dict(block, record_type="block") for block in blocks]
            )
            with self.subTest(case=label):
                self.assertEqual(
                    views.voice_share(views.parse_screenplay(text))["spoken"],
                    counts["dialogue_characters"],
                )

    def test_the_edit_tool_colours_the_same_voice_lines(self) -> None:
        text = _screenplay(
            "人物：林晚",
            ["林晚：你真的要走？", "[VO] 签到系统: 任务完成。", "[VO] 林晚（心声）：别回头。"],
        )
        self.assertEqual(edit._line_kind("你真的要走？", text), "line")
        self.assertEqual(edit._line_kind("任务完成。", text), "system")
        self.assertEqual(edit._line_kind("别回头。", text), "vo")


class VoicedUnitTests(unittest.TestCase):
    def test_pricing_and_display_counts_are_the_same_functions_everywhere(self) -> None:
        for line in ("你好，世界！", "Pay $100 now.", "（压低声音）你走", "Hello​ world.", "24/7"):
            with self.subTest(line=line):
                self.assertEqual(checker.voiced_units(line), estimate._voiced_units(line))
                self.assertEqual(views.spoken_characters(line), estimate._spoken_characters(line))

    def test_punctuation_is_silent_for_pricing_but_shown_on_the_page(self) -> None:
        self.assertEqual(checker.voiced_units("你好，世界！"), (4, 0))
        self.assertEqual(views.spoken_characters("你好，世界！"), 6)


if __name__ == "__main__":
    unittest.main()
