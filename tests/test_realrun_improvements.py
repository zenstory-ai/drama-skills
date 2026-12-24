"""Regressions distilled from end-to-end 16:9 production runs."""

from __future__ import annotations

import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


edit = _load("realrun_edit_tool", "skills/short-drama-edit/scripts/edit_tool.py")
duration = _load("realrun_duration_estimate", "skills/short-drama-write/scripts/duration_estimate.py")
checker = _load("realrun_creator_check", "skills/short-drama/scripts/creator_markdown_check.py")
project_tool = _load("realrun_project_tool", "skills/short-drama/scripts/project_tool.py")


class RealrunEditImprovementsTests(unittest.TestCase):
    def test_landscape_subtitle_limit_prevents_mid_word_cjk_chop(self) -> None:
        # 13 visible chars: portrait (12) splits it, landscape (22) keeps it intact.
        line = "你为什么拿着奖杯送给别人？"
        self.assertEqual(
            edit._split_display(line, limit=edit.SUBTITLE_MAX_VISIBLE_LANDSCAPE),
            [line],
        )

    def test_sentence_boundary_does_not_glue_vocative_to_previous_question(self) -> None:
        line = "准备了三年的决赛？林晚秋　你怕是早就不想上场了吧"
        pieces = edit._split_display(line, limit=12)
        self.assertEqual(pieces[0], "准备了三年的决赛？")
        self.assertTrue(pieces[1].startswith("林晚秋"))

    def test_short_cries_share_a_cue_instead_of_flickering(self) -> None:
        for line, pieces in {
            "不！不！不！我绝对不同意这门亲事！": ["不！不！不！", "我绝对不同意这门亲事！"],
            "妈！妈！你醒醒啊！别丢下我！": ["妈！妈！你醒醒啊！", "别丢下我！"],
            "谁？谁在那里？给我出来说清楚！": ["谁？谁在那里？", "给我出来说清楚！"],
            # The clause after the cry goes on past a comma.
            "不！我不去，你别逼我，我死也不会回去的。": ["不！我不去　你别逼我", "我死也不会回去的"],
            "什么？！你说他，他今天不回来了吗？": ["什么？！你说他", "他今天不回来了吗？"],
            # A cry at the end stays with the words before it when it fits.
            "你给我站住别动，你到底走不走？走！": ["你给我站住别动", "你到底走不走？走！"],
            # A closing quote belongs to the cry it closes.
            "“滚！”“滚！”他把所有人都赶出了门外。": ["“滚！”“滚！”", "他把所有人都赶出了门外"],
        }.items():
            with self.subTest(line=line):
                cues = edit._display_cues([(0.0, 3.0, line, ())], cjk_limit=12)
                self.assertEqual([cue.text for cue in cues], pieces)
                self.assertFalse(edit._breaks_inside_phrase(edit._display_line(line), pieces))

    def test_a_vocative_after_a_quoted_or_doubled_question_opens_the_next_cue(self) -> None:
        for question in ("准备了三年的决赛？！", "“准备三年的决赛？”"):
            with self.subTest(question=question):
                pieces = edit._split_display(question + "林晚秋　你怕是早就不想上场了吧", limit=22)
                self.assertEqual(pieces, [question, "林晚秋　你怕是早就不想上场了吧"])

    def test_the_frame_limit_is_for_cjk_and_english_keeps_its_own(self) -> None:
        english = "You knew exactly who threw me out of this house, and you never said a word."
        mixed = "你把那份 contract 交给他了？我说过谁都不许碰它，你听见没有"
        for limit in (12, 22):
            with self.subTest(limit=limit):
                self.assertEqual(
                    [cue.text for cue in edit._display_cues([(0.0, 4.0, english, ())], cjk_limit=limit)],
                    ["You knew exactly who threw me out of", "this house, and you never said a word"],
                )
                # One Chinese character is enough for the frame's own limit.
                pieces = [cue.text for cue in edit._display_cues([(0.0, 4.0, mixed, ())], cjk_limit=limit)]
                self.assertGreater(len(pieces), 1)
                self.assertTrue(all(edit._visible(piece) <= limit for piece in pieces), pieces)

    def test_landscape_caption_uses_minimalist_cinema_side_bars(self) -> None:
        layers = [
            {
                "start": 0.2,
                "end": 2.4,
                "style": "caption",
                "items": [{"text": "海棠剧院排练大厅", "rarity": None}],
                "countdown": None,
            },
            {
                "start": 2.6,
                "end": 5.2,
                "style": "caption",
                "items": [
                    {"text": "周以南", "rarity": None},
                    {"text": "兼职夜班司机", "rarity": None},
                ],
                "countdown": None,
            },
            {
                "start": 5.4,
                "end": 7.8,
                "style": "caption",
                "items": [
                    {"text": "林晚秋", "rarity": None},
                    {"text": "周以南女友", "rarity": None},
                ],
                "countdown": None,
            },
        ]
        ass = edit._build_screen_text_ass(layers, 1280, 720)
        self.assertIn("Style: 字卡竖", ass)
        self.assertIn("Style: 字卡右", ass)
        self.assertIn("Style: 字卡左", ass)
        self.assertIn("海\\N棠\\N剧\\N院\\N排\\N练\\N大\\N厅", ass)
        self.assertIn("周以南", ass)
        self.assertIn("林晚秋", ass)
        # Portrait keeps the original top-centered 字卡 style.
        portrait_ass = edit._build_screen_text_ass(layers[:1], 720, 1280)
        self.assertIn("Style: 字卡,", portrait_ass)
        self.assertNotIn("Style: 字卡竖", portrait_ass)

    def test_macos_font_resolver_falls_back_to_pingfang_when_noto_missing(self) -> None:
        with (
            patch.object(edit.sys, "platform", "darwin"),
            patch.object(
                edit.Path,
                "is_dir",
                return_value=False,
            ),
            patch.object(
                edit.Path,
                "is_file",
                autospec=True,
                side_effect=lambda p: str(p).endswith("PingFang.ttc"),
            ),
        ):
            self.assertEqual(edit._resolve_subtitle_font(), "PingFang SC")


class DurationEstimateLineLocationTests(unittest.TestCase):
    def test_missing_block_separator_exposes_line_numbers(self) -> None:
        screenplay = (
            "# EP001 测试\n\n"
            "## EP001-SC001 内 · 礼堂 · 日\n\n"
            "[画面文字] 林晚秋｜周以南女友\n"
            "[画面文字] 顾望山｜剧团团长\n"
        ).encode("utf-8")
        blocks, review = duration.parse_script_blocks(screenplay)
        result = duration.estimate(screenplay, blocks, None, review=review)
        incomplete = result.get("incomplete")
        self.assertIsNotNone(incomplete)
        assert incomplete is not None
        self.assertIn("missing_block_separator", incomplete["issue_codes"])
        issues = incomplete.get("issues") or []
        self.assertTrue(issues)
        self.assertEqual(issues[0]["issue_code"], "missing_block_separator")
        self.assertEqual(issues[0]["line_start"], 5)
        self.assertEqual(issues[0]["line_end"], 6)


class PartialCheckUnfilledScaffoldTests(unittest.TestCase):
    def test_partial_check_skips_unfilled_scaffold_skeletons_while_full_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            episode = root / "剧集/EP001"
            shutil.copytree(ROOT / "examples/creator-first/EP001", episode)
            # Replace 视频提示词.md with the exact unfilled skeleton scaffold-episode creates.
            skeletons = project_tool._episode_skeletons("EP001", title=None)
            (episode / "视频提示词.md").write_text(skeletons["视频提示词.md"], encoding="utf-8")

            self.assertEqual(checker.validate_episode(episode, root, partial=True), [])
            self.assertIn(
                "视频提示词.md",
                checker.missing_documents(episode, ignore_unfilled_scaffolds=True),
            )
            full_errors = checker.validate_episode(episode, root, partial=False)
            self.assertTrue(any("视频提示词.md" in err for err in full_errors), full_errors)


if __name__ == "__main__":
    unittest.main()
