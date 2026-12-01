"""One grammar, four readers: the checker, production, the dashboard and the edit tool.

Every case feeds the same text to each reader that parses it and asserts they
reach the same verdict. A reader that accepts what another rejects lets a
document pass one stage and fail the next.
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from typing import Any

SUITE = Path(__file__).resolve().parents[1]
EXAMPLE = SUITE / "examples/creator-first/EP001"


def _load(module_name: str, relative_path: str) -> Any:
    spec = importlib.util.spec_from_file_location(module_name, SUITE / relative_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


check = _load("grammar_check", "skills/short-drama/scripts/creator_markdown_check.py")
views = _load("grammar_views", "skills/short-drama/scripts/creator_views.py")
production = _load("grammar_production", "skills/short-drama-produce/scripts/production_tool.py")
edit = _load("grammar_edit", "skills/short-drama-edit/scripts/edit_tool.py")

SCOPE = "用途：外貌；控制：脸；不得控制：衣服"


def checker_accepts(value: str) -> bool:
    errors: list[str] = []
    check._references(value, "SHOT-X", None, errors)
    return not errors


def production_accepts(value: str) -> bool:
    try:
        production._markdown_reference_bindings_with_purpose(
            f"## SHOT-X · x\n- 输入参考图：{value}\n", field_name="输入参考图"
        )
    except ValueError:
        return False
    return True


class ReferenceDeclarationTests(unittest.TestCase):
    CASES = (
        ("fullwidth", f"REF-A（顺序：1）· 输入/a.png《a》（{SCOPE}）", True),
        ("halfwidth", "REF-A(顺序:1)· 输入/a.png《a》(用途:外貌; 控制:脸; 不得控制:衣服)", True),
        ("compact", f"REF-A（顺序：1）·输入/a.png《a》（{SCOPE}）", True),
        ("loose", f"REF-A （顺序：1） ・ 输入/a.png 《a》 （{SCOPE}）", True),
        (
            "two slots",
            f"REF-A（顺序：1）· 输入/a.png《a》（{SCOPE}）; REF-B(顺序:2)· 输入/b.png《b》（{SCOPE}）",
            True,
        ),
        ("no 不得控制", "REF-A（顺序：1）· 输入/a.png《a》（用途：外貌；控制：脸）", False),
        ("no name", f"REF-A（顺序：1）· 输入/a.png（{SCOPE}）", False),
        ("not an image", f"REF-A（顺序：1）· 输入/a.gif《a》（{SCOPE}）", False),
        ("lowercase id", f"ref-a（顺序：1）· 输入/a.png《a》（{SCOPE}）", False),
        ("no order", f"REF-A · 输入/a.png《a》（{SCOPE}）", False),
        (
            "key word inside a value",
            "REF-A（顺序：1）· 输入/a.png《a》（用途：外貌；控制：角色：林晚的脸型；不得控制：衣服）",
            True,
        ),
        (
            "key words inside a halfwidth value",
            "REF-A(顺序:1)·输入/a.png《a》(用途:外貌; 控制:用途说明里的控制感; 不得控制:衣服)",
            True,
        ),
    )

    def test_checker_and_production_reach_the_same_verdict(self) -> None:
        for label, value, accepted in self.CASES:
            with self.subTest(case=label):
                self.assertEqual(
                    (checker_accepts(value), production_accepts(value)),
                    (accepted, accepted),
                    value,
                )

    def test_the_dashboard_shows_every_slot_the_checker_accepts(self) -> None:
        for label, value, accepted in self.CASES:
            if not accepted:
                continue
            with self.subTest(case=label):
                self.assertEqual(len(views._slots(value)), value.count("REF-"), value)

    def test_value_text_is_never_rewritten(self) -> None:
        value = "REF-A(顺序:1)· 输入/a.png《a》(用途:外貌; 控制:角色：林晚的脸型; 不得控制:衣服)"
        self.assertEqual(
            check.canonical_slot_punctuation(value),
            "REF-A（顺序：1）· 输入/a.png《a》（用途：外貌；控制：角色：林晚的脸型；不得控制：衣服）",
        )
        binding = production._markdown_reference_bindings(
            f"## SHOT-X · x\n- 输入参考图：{value}\n", field_name="输入参考图"
        )[0]
        self.assertEqual(binding["may_control"], ["角色：林晚的脸型"])


class NestedScopeNoteTests(unittest.TestCase):
    """A scope value may carry its own note, in either bracket width, for every slot kind."""

    IMAGE = (
        ("halfwidth note in 控制", "REF-A(顺序:1)· 输入/a.png《a》(用途:外貌; 控制:脸型(不含妆容); 不得控制:衣服)", True),
        ("fullwidth note in 不得控制", "REF-A（顺序：1）· 输入/a.png《a》（用途：外貌；控制：脸型(不含妆容)；不得控制：衣服（含外套））", True),
        ("separator inside a note", "REF-A（顺序：1）· 输入/a.png《a》（用途：外貌；控制：脸型(不含妆容; 发型)；不得控制：衣服）", True),
        ("unbalanced note", "REF-A（顺序：1）· 输入/a.png《a》（用途：外貌；控制：脸型(不含妆容；不得控制：衣服）", False),
        ("note nested twice", "REF-A（顺序：1）· 输入/a.png《a》（用途：外貌；控制：脸型(不含(妆容))；不得控制：衣服）", False),
    )
    PLAN = (
        ("plan with notes", "PLAN-B(顺序:1)· IMG-X《x》(用途:外貌; 控制:脸型(不含妆容); 不得控制:衣服（含外套）)", True),
        ("plan without scope fields", "PLAN-B（顺序：1）· IMG-X《x》（随便）", False),
    )
    AUDIO = (
        ("audio with notes", "REF-V(顺序:1)· 声音/a.wav《声》(用途:音色; 角色:林晚; 控制:音色(不含口音); 不得控制:台词（逐字）)", True),
        ("audio unbalanced", "REF-V（顺序：1）· 声音/a.wav《声》（用途：音色；角色：林晚；控制：音色(不含口音；不得控制：台词）", False),
    )

    def test_image_slots_agree_and_keep_the_note(self) -> None:
        for label, value, accepted in self.IMAGE:
            with self.subTest(case=label):
                self.assertEqual((checker_accepts(value), production_accepts(value)), (accepted, accepted))
                if accepted:
                    binding = production._markdown_reference_bindings(
                        f"## SHOT-X · x\n- 输入参考图：{value}\n", field_name="输入参考图"
                    )[0]
                    self.assertTrue(binding["may_control"][0].startswith("脸型(不含妆容"), binding)
                    self.assertEqual(len(views._slots(value)), 1)

    def test_plan_slots_agree(self) -> None:
        for label, value, accepted in self.PLAN:
            with self.subTest(case=label):
                errors: list[str] = []
                check._references(value, "SHOT-X", None, errors)
                try:
                    production._markdown_reference_bindings_with_purpose(
                        f"## SHOT-X · x\n- 输入参考图：{value}\n",
                        field_name="输入参考图",
                        creator_supplied_ok=True,
                    )
                    produced = True
                except ValueError:
                    produced = False
                self.assertEqual((not errors, produced), (accepted, accepted), errors)
                self.assertEqual(len(views._slots(value)) == 1, accepted)

    def test_audio_slots_agree_and_keep_the_note(self) -> None:
        for label, value, accepted in self.AUDIO:
            with self.subTest(case=label):
                checked = check.AUDIO_REF_RE.fullmatch(check.canonical_slot_punctuation(value))
                try:
                    bindings = production._markdown_audio_bindings(
                        f"## MOTION-X · x\n- 参考音频：{value}\n"
                    )
                except ValueError:
                    bindings = None
                self.assertEqual((checked is not None, bindings is not None), (accepted, accepted))
                if accepted:
                    self.assertEqual(checked.group(7), "音色(不含口音)")
                    self.assertIn("音色(不含口音)", str(bindings))


class EmptyAndPendingReferenceTests(unittest.TestCase):
    def test_text_to_video_reads_in_either_bracket_width(self) -> None:
        for value in ("无（文生视频）", "无(文生视频)", "无"):
            with self.subTest(value=value):
                self.assertTrue(check._is_explicit_text_to_video(value))
                self.assertEqual(
                    production._markdown_reference_bindings_with_purpose(
                        f"## MOTION-X · x\n- 输入参考图：{value}\n", field_name="输入参考图"
                    ),
                    [],
                )

    def test_pending_references_read_in_either_bracket_width(self) -> None:
        for value in ("无（待补参考图：许棠人物图）", "无(待补参考图：许棠人物图)"):
            with self.subTest(value=value):
                self.assertTrue(check._has_pending_references(value))
                with self.assertRaises(ValueError):
                    production._markdown_reference_bindings_with_purpose(
                        f"## MOTION-X · x\n- 输入参考图：{value}\n", field_name="输入参考图"
                    )

    def test_a_halfwidth_pending_group_stays_out_of_the_copy_queue(self) -> None:
        texts = {name: (EXAMPLE / name).read_text(encoding="utf-8") for name in check.REQUIRED_DOCUMENTS}
        video = texts["视频提示词.md"] + (
            "\n## GROUP-EP001-01 · 茶杯到双人\n"
            "- 成员：MOTION-EP001-001、MOTION-EP001-002\n"
            "- 时长：7s\n"
            "- 输入参考图：无(待补参考图：江晨人物图)\n\n"
            "### 可复制提示词\n> 镜头1：……\n"
        )
        texts["视频提示词.md"] = video
        errors = check.validate_documents(texts, None)
        self.assertTrue(
            any(e.startswith("GROUP-EP001-01:") and "待补参考图" in e for e in errors), errors
        )
        problems: list[str] = []
        self.assertEqual(views.usable_groups(video, problems, texts), [])


class NoneMarkerTests(unittest.TestCase):
    """`无` and its notes, read by the checker, production and the dashboard."""

    EMPTY = (
        ("无", True), ("无。", True), ("无（文生视频）", True), ("无(文生视频)", True),
        ("无（许棠人物图（IMG-X））", True), ("无（a）（b）", False), ("无()", False),
        ("无（REF-A）", False), ("无人机", False),
    )

    def test_empty_values_agree(self) -> None:
        for value, empty in self.EMPTY:
            with self.subTest(value=value):
                self.assertEqual(
                    (check._is_none(value), production._is_empty_input_reference(value)),
                    (empty, empty),
                )
                shown = views._ref_state(value, views._slots(value))
                self.assertEqual(shown in {"t2v", "pending"}, empty)

    def test_no_external_reference_agrees(self) -> None:
        for value in ("无外部参考", "无外部参考（风格自由）", "无;自由发挥", "无（只用文字）"):
            with self.subTest(value=value):
                self.assertTrue(check._is_no_external_reference(value) or check._is_none(value))
                self.assertEqual(
                    production._markdown_reference_bindings_with_purpose(
                        f"## IMG-X · x\n- 参考：{value}\n", field_name="参考"
                    ),
                    [],
                )


class HeadingTests(unittest.TestCase):
    def test_a_title_without_a_space_before_the_dot_is_found_by_every_reader(self) -> None:
        document = "## MOTION-EP001-001·攥紧的茶杯\n- 分镜：SHOT-EP001-001\n"
        ids, titled = check._titled_headings(document, "MOTION")
        self.assertEqual((ids, titled), (["MOTION-EP001-001"], [("MOTION-EP001-001", "攥紧的茶杯")]))
        self.assertIn("分镜", production._markdown_section(document, "MOTION-EP001-001"))
        with self.assertRaises(ValueError):
            production._markdown_section(
                "## MOTION-EP001-0010·另一镜\n", "MOTION-EP001-001"
            )


class EditHeadingTests(unittest.TestCase):
    def test_the_edit_tool_reads_titles_without_a_space_before_the_dot(self) -> None:
        for pattern, line, entry in (
            (edit.SHOT_HEADING, "## SHOT-EP001-001·攥紧的茶杯", "SHOT-EP001-001"),
            (edit.MOTION_HEADING, "## MOTION-EP001-001·攥紧的茶杯", "MOTION-EP001-001"),
            (edit.GROUP_HEADING, "## GROUP-EP001-01·合生", "GROUP-EP001-01"),
            (edit.IMAGE_HEADING, "## IMG-A·人物板", "IMG-A"),
        ):
            with self.subTest(line=line):
                self.assertEqual(pattern.match(line).group(1), entry)
                self.assertIn(entry, check._titled_headings(line, entry.split("-")[0])[0])


class DeliverySpecTests(unittest.TestCase):
    LINES = (
        ("- 成片目标时长：1分30秒", "target", 90.0),
        ("- 成片目标时长：1:30", "target", 90.0),
        ("- 交付响度：−14 LUFS", "lufs", -14.0),
        ("- 画幅与帧率：9:16 · 1080×1920 · 30帧", "fps", 30.0),
        ("- 颗粒：3", "grain", 3.0),
    )

    def test_edit_tool_and_dashboard_read_the_same_values(self) -> None:
        keys = {"target": "target_seconds", "lufs": "loudness_lufs", "fps": "fps", "grain": "grain"}
        for line, key, expected in self.LINES:
            with self.subTest(line=line):
                self.assertEqual(getattr(edit._parse_delivery([line]), keys[key]), expected)
                self.assertEqual(views._delivery([line])[key], expected)

    def test_a_value_the_edit_tool_refuses_is_left_blank(self) -> None:
        for line, key in (("- 成片目标时长：一分半", "target"), ("- 交付响度：+14 LUFS", "lufs")):
            with self.subTest(line=line):
                with self.assertRaises(edit.EditError):
                    edit._parse_delivery([line])
                self.assertIsNone(views._delivery([line])[key])

    def test_shot_matching_defaults_agree(self) -> None:
        self.assertTrue(edit._parse_delivery([]).shot_match)
        self.assertTrue(views._delivery([])["shot_match"])
        self.assertFalse(edit._parse_delivery(["- 接镜匹配：无"]).shot_match)
        self.assertFalse(views._delivery(["- 接镜匹配：无"])["shot_match"])


class CutSecondsTests(unittest.TestCase):
    def test_cut_seconds_agree(self) -> None:
        for raw, expected in (("3", 3.0), ("3.00", 3.0), (".5", 0.5), ("nan", None), ("inf", None), ("1_0", None)):
            with self.subTest(raw=raw):
                self.assertEqual(views._seconds(raw), expected)
                if expected is None:
                    with self.assertRaises(edit.EditError):
                        edit._seconds(raw, field="时长", line=1)
                else:
                    self.assertEqual(edit._seconds(raw, field="时长", line=1), expected)


class InlineSubtitleTests(unittest.TestCase):
    def test_unnumbered_subtitle_timing_agrees(self) -> None:
        for value, window, text in (
            ("0.20-1.50 你好", (0.2, 1.5), "你好"),
            ("3-5 天内交货", (None, None), "3-5 天内交货"),
            ("3.5-5 折，最后一天", (None, None), "3.5-5 折，最后一天"),
        ):
            with self.subTest(value=value):
                burned = edit._parse_subtitles({"字幕": (value, 3)}, cut_id="CUT-1", line=1)[0]
                shown = views._subtitles({"字幕": value})[0]
                self.assertEqual((burned[0], burned[1], burned[2]), (*window, text))
                self.assertEqual((shown["s"], shown["e"], shown["text"]), (*window, text))


class TimeRangeTests(unittest.TestCase):
    def test_views_and_edit_tool_read_the_same_seconds(self) -> None:
        for line, expected in (
            (".5-2 字卡 三天后", (".5", "2")),
            ("0.5～2 字卡 三天后", ("0.5", "2")),
            ("1..5-2 字卡 三天后", None),
            ("0.5.1-2 字卡 三天后", None),
        ):
            with self.subTest(line=line):
                shown = views.SCREEN_TEXT_RE.match(line)
                burned = edit.SCREEN_TEXT.match(line)
                self.assertEqual(shown.groups()[:2] if shown else None, expected)
                self.assertEqual(burned.groups()[:2] if burned else None, expected)


if __name__ == "__main__":
    unittest.main()
