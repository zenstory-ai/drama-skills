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
        line = "你为什么穿着婚纱嫁给别人？"
        self.assertEqual(
            edit._split_display(line, limit=edit.SUBTITLE_MAX_VISIBLE_LANDSCAPE),
            [line],
        )

    def test_sentence_boundary_does_not_glue_vocative_to_previous_question(self) -> None:
        line = "筹备了半年的婚礼？宋知夏　你怕是早就移情别恋了吧"
        pieces = edit._split_display(line, limit=12)
        self.assertEqual(pieces[0], "筹备了半年的婚礼？")
        self.assertTrue(pieces[1].startswith("宋知夏"))

    def test_landscape_caption_uses_minimalist_cinema_side_bars(self) -> None:
        layers = [
            {
                "start": 0.2,
                "end": 2.4,
                "style": "caption",
                "items": [{"text": "星澜酒店婚礼礼堂", "rarity": None}],
                "countdown": None,
            },
            {
                "start": 2.6,
                "end": 5.2,
                "style": "caption",
                "items": [
                    {"text": "曲长歌", "rarity": None},
                    {"text": "兼职婚礼司仪", "rarity": None},
                ],
                "countdown": None,
            },
            {
                "start": 5.4,
                "end": 7.8,
                "style": "caption",
                "items": [
                    {"text": "宋知夏", "rarity": None},
                    {"text": "曲长歌女友", "rarity": None},
                ],
                "countdown": None,
            },
        ]
        ass = edit._build_screen_text_ass(layers, 1280, 720)
        self.assertIn("Style: 字卡竖", ass)
        self.assertIn("Style: 字卡右", ass)
        self.assertIn("Style: 字卡左", ass)
        self.assertIn("星\\N澜\\N酒\\N店\\N婚\\N礼\\N礼\\N堂", ass)
        self.assertIn("曲长歌", ass)
        self.assertIn("宋知夏", ass)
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
            "[画面文字] 宋知夏｜曲长歌女友\n"
            "[画面文字] 陈念北｜豪门新郎\n"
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
