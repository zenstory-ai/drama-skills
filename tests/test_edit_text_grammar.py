"""Cut-list text grammar: what edit_tool reads as timing, text and delivery spec.

Each case is an input a creator or an input method really produces, checked
against what `check` reports or what the parser returns.
"""

import importlib.util
import re
import tempfile
import unittest
import unittest.mock
from pathlib import Path


SUITE = Path(__file__).resolve().parents[1]
SCRIPT = SUITE / "skills/short-drama-edit/scripts/edit_tool.py"
SPEC = importlib.util.spec_from_file_location("edit_text_grammar", SCRIPT)
assert SPEC and SPEC.loader
edit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(edit)


SCREENPLAY = """# EP001 · 夜班交接

## EP001-SC001 内 · 接待台 · 夜

[画面文字] 现金十万

林晚：你**真的**要走？

周明：3.5-5 折，最后一天。
"""

STORYBOARD = """# EP001 分镜

## SHOT-EP001-001 · 接待台入镜
- 来源：EP001-SC001
"""

VIDEO_PROMPTS = """# EP001 视频提示词

## MOTION-EP001-001 · 接待台对话
- 分镜：SHOT-EP001-001
"""

HEAD = (
    "# EP001 剪辑单\n\n"
    "- 成片目标时长：3.00 秒\n"
    "- 画幅与帧率：1080×1920 · 24fps\n"
    "- 交付响度：-16 LUFS\n\n"
    "## CUT-EP001-001 · 开场\n\n"
    "- 来源：MOTION-EP001-001 · 制作成果/video/001.mp4\n"
    "- 入点：0.00\n- 出点：3.00\n- 时长：3.00\n"
    "- 取舍：入点=抬头；出点=落座\n"
    "- 声音：保留原声\n"
)


def write_episode(root: Path, cut_list: str) -> Path:
    episode = root / "剧集" / "EP001"
    (episode / "制作成果" / "video").mkdir(parents=True)
    (episode / "制作成果" / "video" / "001.mp4").write_bytes(b"")
    (episode / "剧本.md").write_text(SCREENPLAY, encoding="utf-8")
    (episode / "分镜.md").write_text(STORYBOARD, encoding="utf-8")
    (episode / "视频提示词.md").write_text(VIDEO_PROMPTS, encoding="utf-8")
    (episode / "剪辑单.md").write_text(cut_list, encoding="utf-8")
    return episode


def check(cut_list: str) -> tuple[list[str], list[str], list]:
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        episode = write_episode(root, cut_list)
        delivery, cuts, unused = edit.parse_cut_list(episode / "剪辑单.md")
        findings, notices = edit._inspect_cuts(
            episode, cuts, root, probe=False, unused=unused, delivery=delivery
        )
        return findings, notices, cuts


SYMBOL_SCREENPLAY = SCREENPLAY + "\n[画面文字] ✓\n\n[画面文字] 下一站 → 终点 😀\n\n林晚：好啊～\n"


class SymbolFidelityTests(unittest.TestCase):
    """Symbols are content; only punctuation, spacing and the dialogue tilde are not."""

    def run_with(self, line: str) -> list[str]:
        with unittest.mock.patch(f"{__name__}.SCREENPLAY", SYMBOL_SCREENPLAY):
            return check(HEAD + line + "\n")[0]

    def test_symbol_only_and_emoji_screen_text_match_the_screenplay(self) -> None:
        for line in (
            "- 画面文字：0.2-2.0 系统面板 ✓",
            "- 画面文字：0.2-2.0 系统面板 下一站→终点😀",
        ):
            with self.subTest(line=line):
                self.assertFalse([item for item in self.run_with(line) if "画面文字在" in item])

    def test_a_different_symbol_is_still_refused(self) -> None:
        for line in ("- 画面文字：0.2-2.0 系统面板 ✗", "- 画面文字：0.2-2.0 系统面板 下一站←终点"):
            with self.subTest(line=line):
                self.assertTrue([item for item in self.run_with(line) if "画面文字在" in item])

    def test_the_dialogue_tilde_does_not_decide_a_match(self) -> None:
        for line in ("- 字幕：好啊", "- 字幕：好啊~", "- 字幕：好啊～"):
            with self.subTest(line=line):
                self.assertFalse([item for item in self.run_with(line) if "找不到原文" in item])


class SubtitleFidelityTests(unittest.TestCase):
    def test_punctuation_width_and_emphasis_do_not_decide_a_verbatim_match(self) -> None:
        for line in ("- 字幕：你真的要走？", "- 字幕：你真的要走?", "- 字幕：你**真的**要走?"):
            with self.subTest(line=line):
                findings, _, _ = check(HEAD + line + "\n")
                self.assertFalse(
                    [item for item in findings if "找不到原文" in item], findings
                )

    def test_an_invented_line_is_still_refused(self) -> None:
        findings, _, _ = check(HEAD + "- 字幕：你真的要留下？\n")
        self.assertTrue(any("找不到原文" in item for item in findings), findings)

    def test_a_line_opening_with_a_price_range_is_dialogue_not_timing(self) -> None:
        findings, notices, cuts = check(HEAD + "- 字幕：3.5-5 折，最后一天。\n")
        self.assertEqual(cuts[0].subtitles[0][0], None)
        self.assertEqual(cuts[0].subtitles[0][2], "3.5-5 折，最后一天。")
        self.assertFalse([item for item in findings if "找不到原文" in item], findings)
        self.assertTrue(any("以数字区间开头" in item for item in notices), notices)

    def test_inline_timing_still_parses_when_both_ends_are_decimals(self) -> None:
        _, _, cuts = check(HEAD + "- 字幕：0.20-1.40 你真的要走？\n")
        self.assertEqual(cuts[0].subtitles[0][:3], (0.2, 1.4, "你真的要走？"))


class RangeGrammarTests(unittest.TestCase):
    def test_every_input_method_dash_separates_a_window(self) -> None:
        for dash in ("-", "–", "—", "－", "−", "~", "～"):
            with self.subTest(dash=dash):
                found = edit.SUBTITLE_WINDOW.match(f"1.0{dash}2.5")
                self.assertIsNotNone(found)
                self.assertEqual(found.groups(), ("1.0", "2.5"))

    def test_a_malformed_screen_text_time_is_reported_not_crashed_on(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            episode = write_episode(
                Path(directory), HEAD + "- 画面文字：1..5-2 字卡 现金十万\n"
            )
            with self.assertRaises(edit.EditError):
                edit.parse_cut_list(episode / "剪辑单.md")


class ScreenTextFidelityTests(unittest.TestCase):
    def test_numeral_form_must_still_match_the_screenplay(self) -> None:
        findings, _, _ = check(HEAD + "- 画面文字：0.2-2.0 字卡 现金十万\n")
        self.assertFalse([item for item in findings if "画面文字在" in item], findings)
        findings, _, _ = check(HEAD + "- 画面文字：0.2-2.0 字卡 现金 10 万\n")
        self.assertTrue(any("画面文字在" in item for item in findings), findings)


class FieldNameTests(unittest.TestCase):
    """A misspelt field must not vanish without a word."""

    def test_a_numbered_single_field_is_refused_and_other_unknown_names_are_noticed(self) -> None:
        for name in ("环境声 1", "原声2", "字幕时间 1"):
            with self.subTest(name=name):
                findings, notices, _ = check(HEAD + f"- {name}：无\n")
                self.assertTrue(any(f"「{name}」" in item for item in findings), findings)
                self.assertFalse([item for item in notices if "不认识" in item])
        findings, notices, _ = check(HEAD + "- 音乐：0 a.wav\n- 原音：静音\n")
        self.assertEqual([item for item in findings if "音乐" in item or "原音" in item], [])
        (notice,) = [item for item in notices if "不认识" in item]
        self.assertIn("「音乐」（CUT-EP001-001）", notice)
        self.assertIn("「原音」", notice)

    def test_numbered_remarks_do_not_stop_a_render(self) -> None:
        plain = check(HEAD)[:2]
        noted = check(HEAD + "- 声音 1：对白保留原声\n- 声音 2：关门声外部补\n- 取舍 1：看手\n")[:2]
        self.assertEqual([len(items) for items in noted], [len(items) for items in plain], noted)

    def test_an_unknown_delivery_field_is_noticed_but_a_note_after_the_cuts_is_not(self) -> None:
        listed = HEAD.replace("- 交付响度", "- 响度：-14 LUFS\n- 交付响度")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            episode = write_episode(root, listed + "\n## 备忘\n\n- 待办：听一遍\n")
            delivery, cuts, _ = edit.parse_cut_list(episode / "剪辑单.md")
            self.assertEqual(delivery.unknown_fields, ("响度",))
            notices = edit.collect_notices(episode, cuts, root, delivery=delivery)
        self.assertEqual(len([item for item in notices if "「响度」" in item]), 1, notices)

    def test_every_documented_field_is_known(self) -> None:
        skill = SCRIPT.parents[1]
        delivery, cuts, _ = edit.parse_cut_list(skill / "assets/剪辑单.md")
        self.assertEqual((delivery.unknown_fields, [cut.unknown_fields for cut in cuts]),
                         ((), [()] * len(cuts)))
        spec = (skill / "references/format-spec.md").read_text(encoding="utf-8")
        documented = {
            name.replace(" N", " 1")
            for row in spec.splitlines() if row.startswith("| `- ")
            for name in re.findall(r"`- ([^`：]+)：`", row.split("|")[1])
        }
        self.assertIn("环境声", documented)
        for name in documented:
            with self.subTest(name=name):
                self.assertTrue(name in edit.SINGLE_FIELDS
                                or any(pattern.match(name) for pattern, _ in edit.NUMBERED_FIELDS))


class SubtitleBreakTests(unittest.TestCase):
    def notices(self, *lines: str, size: tuple[int, int] = (1080, 1920)) -> list[str]:
        cuts = [
            edit.Cut(f"CUT-{at}", "段", "MOTION-1", "1.mp4", 0.0, 3.0, 3.0,
                     ((None, None, line, ()),), {}, 1)
            for at, line in enumerate(lines, start=1)
        ]
        return edit._subtitle_break_notices(cuts, size)

    def test_only_lines_cut_by_length_are_listed_together(self) -> None:
        (notice,) = self.notices(
            "周末我叫人把货单一起给你送过去",
            "货单给你送过去了，你明天记得签一下字。",
            "你把货单给谁了？我明天要用的！",
            "I will have the delivery note sent over to your warehouse tomorrow morning",
            "昨天夜里去仓库搬货的人根本不是他",
        )
        self.assertEqual(notice.count(" / "), 2, notice)
        self.assertIn("（CUT-1）", notice)
        self.assertIn("（CUT-5）", notice)

    def test_a_wide_frame_holds_the_same_line_whole(self) -> None:
        self.assertEqual(self.notices("周末我叫人把货单一起给你送过去", size=(1920, 1080)), [])

    def test_check_reports_it_without_blocking(self) -> None:
        line = "你真的要走我现在就把所有的东西都还给你"
        with unittest.mock.patch(f"{__name__}.SCREENPLAY", SCREENPLAY + f"\n林晚：{line}\n"):
            findings, notices, _ = check(HEAD + f"- 字幕：{line}\n")
        self.assertFalse([item for item in findings if line[:4] in item], findings)
        self.assertEqual(len([item for item in notices if " / " in item]), 1, notices)


class DeliverySpecTests(unittest.TestCase):
    def delivery(self, field: str):
        lines = [
            "- 成片目标时长：90 秒",
            "- 画幅与帧率：1080×1920 · 24fps",
            "- 交付响度：-16 LUFS",
        ]
        name = field.split("：", 1)[0]
        lines = [line for line in lines if not line.startswith(name)] + [field]
        return edit._parse_delivery(lines)

    def test_target_duration_reads_minutes_and_clock_time(self) -> None:
        for text, seconds in (("1分30秒", 90.0), ("1:30", 90.0), ("约 90 秒", 90.0), ("6.00 秒", 6.0)):
            with self.subTest(text=text):
                self.assertEqual(self.delivery(f"- 成片目标时长：{text}").target_seconds, seconds)

    def test_unreadable_values_are_reported_instead_of_guessed(self) -> None:
        for field in (
            "- 成片目标时长：3-5 分钟",
            "- 画幅与帧率：竖屏高清",
            "- 交付响度：标准响度",
            "- 颗粒：轻微",
        ):
            with self.subTest(field=field), self.assertRaises(edit.EditError):
                self.delivery(field)

    def test_a_unicode_minus_keeps_loudness_negative(self) -> None:
        self.assertEqual(self.delivery("- 交付响度：−14 LUFS").loudness_lufs, -14.0)
        with self.assertRaises(edit.EditError):
            self.delivery("- 交付响度：14 LUFS")

    def test_frame_rate_reads_a_chinese_unit(self) -> None:
        self.assertEqual(self.delivery("- 画幅与帧率：1080×1920 30帧").fps, 30.0)


class SpeakerAndScriptTests(unittest.TestCase):
    def test_system_voice_is_a_name_ending_in_system(self) -> None:
        for speaker, expected in (
            ("系统", True),
            ("签到系统", True),
            ("AI SYSTEM", True),
            ("系统管理员老王", False),
            ("Systematic", False),
        ):
            with self.subTest(speaker=speaker):
                self.assertEqual(edit._is_system_speaker(speaker), expected)

    def test_word_spaced_scripts_wrap_on_words(self) -> None:
        self.assertTrue(edit._is_latin_subtitle("Привет, как твои дела сегодня"))
        self.assertTrue(edit._is_latin_subtitle("Hello there"))
        self.assertFalse(edit._is_latin_subtitle("你好 world"))
        self.assertFalse(edit._is_latin_subtitle("こんにちは"))


if __name__ == "__main__":
    unittest.main()
