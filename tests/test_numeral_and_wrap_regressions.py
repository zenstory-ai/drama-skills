"""Chinese numerals, chapter references and subtitle wrapping after the regex review."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from typing import Any

SUITE = Path(__file__).resolve().parents[1]


def _load(module_name: str, relative_path: str) -> Any:
    spec = importlib.util.spec_from_file_location(module_name, SUITE / relative_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


intake = _load("regressions_intake", "skills/short-drama-develop/scripts/episode_intake.py")
breakdown = _load("regressions_breakdown", "skills/short-drama-breakdown/scripts/breakdown_tool.py")
edit = _load("regressions_edit", "skills/short-drama-edit/scripts/edit_tool.py")


class PositionalNumeralTests(unittest.TestCase):
    def test_episode_and_chapter_numbers_read_positional_numerals(self) -> None:
        self.assertEqual(breakdown._episode_with_source("剧名_第一〇五集"), (105, False))
        self.assertEqual(breakdown._episode_with_source("剧名_第一百零五集"), (105, False))
        self.assertEqual(intake._extract_chapter_refs("第一〇五章"), (False, [105]))
        self.assertEqual(intake._extract_chapter_refs("第三章至第五章"), (False, [3, 4, 5]))


class ChapterReferenceTests(unittest.TestCase):
    def test_numbers_written_straight_before_zhang_are_chapters(self) -> None:
        self.assertEqual(intake._extract_chapter_refs("1章、999章"), (False, [1, 999]))

    def test_annotation_numbers_are_not_chapters(self) -> None:
        self.assertEqual(intake._extract_chapter_refs("第3章（2024年版回忆）"), (False, [3]))


class SubtitleWrapTests(unittest.TestCase):
    def test_unspaced_scripts_keep_the_bounded_character_split(self) -> None:
        for line in (
            "สวัสดีครับวันนี้อากาศดีมากเลยนะครับเพื่อน",
            "ສະບາຍດີວັນນີ້ອາກາດດີຫຼາຍເລີຍນະ",
            "សួស្តីថ្ងៃនេះអាកាសធាតុល្អណាស់មិត្ត",
            "မင်္ဂလာပါဒီနေ့ရာသီဥတုကောင်းလှပါတယ်",
        ):
            with self.subTest(line=line):
                self.assertFalse(edit._is_latin_subtitle(line))
                pieces = edit._split_display(line)
                self.assertGreater(len(pieces), 1)
                self.assertTrue(
                    all(edit._visible(piece) <= edit.SUBTITLE_MAX_VISIBLE for piece in pieces), pieces
                )

    def test_spaced_scripts_wrap_on_words(self) -> None:
        line = "Привет мир это тестовая строка для переноса субтитров на экране сегодня"
        self.assertTrue(edit._is_latin_subtitle(line))
        pieces = edit._split_display(line)
        self.assertEqual(" ".join(pieces), line)
        self.assertTrue(all(len(piece) <= edit.SUBTITLE_MAX_LATIN for piece in pieces), pieces)

    def test_no_latin_line_runs_past_the_limit(self) -> None:
        for text in ("Supercalifragilisticexpialidocious" * 3, "a " + "x" * 90 + " b"):
            with self.subTest(text=text):
                pieces = edit._split_display(text, 20)
                self.assertTrue(all(len(piece) <= 20 for piece in pieces), pieces)


if __name__ == "__main__":
    unittest.main()
