import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from typing import Any

SUITE = Path(__file__).resolve().parents[1]
SCRIPT = SUITE / "skills/short-drama-novel-analyze/scripts/novel_index.py"
SPEC = importlib.util.spec_from_file_location("short_drama_novel_index", SCRIPT)
assert SPEC and SPEC.loader
novel_index = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(novel_index)


def prose(lines: int = 30) -> str:
    return "\n".join("正文内容这一行大约二十来个字符。" for _ in range(lines))


def chapters(numbers: list[str], title: str = "标题", unit: str = "章") -> str:
    return "\n\n".join(f"第{number}{unit} {title}\n{prose()}" for number in numbers)


def build_from(text: str) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "book.txt"
        source.write_text(text, encoding="utf-8")
        return novel_index.build_index(source)


def index_and_verify(
    text: str, edit: Any = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "book.txt"
        source.write_text(text, encoding="utf-8")
        document = novel_index.build_index(source)
        written = edit(dict(document)) if edit else document
        index_path = Path(directory) / "index.json"
        index_path.write_text(json.dumps(written, ensure_ascii=False), encoding="utf-8")
        return document, novel_index.verify_index(index_path, source)


class ChineseNumeralTests(unittest.TestCase):
    def test_reads_the_forms_serialized_fiction_actually_uses(self) -> None:
        cases = {
            "一": 1,
            "十": 10,
            "十五": 15,
            "二十三": 23,
            "一百零三": 103,
            "两百": 200,
            "两百零三": 203,
            "一千零一": 1001,
            "一千二百三十四": 1234,
            "123": 123,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(novel_index.chinese_to_int(text), expected)

    def test_unreadable_numeral_is_reported_not_raised(self) -> None:
        # A crash here would leave the creator with no boundary table at all,
        # rather than a table with one flagged row.
        self.assertIsNone(novel_index.chinese_to_int("甲"))
        self.assertIsNone(novel_index.chinese_to_int(""))


class ChapterIndexTests(unittest.TestCase):
    def test_plain_source_indexes_every_chapter(self) -> None:
        index = build_from(chapters(["一", "二", "三", "四", "五", "六"]) + "\n")
        self.assertEqual(index["schema_version"], "1.0.0")
        self.assertEqual(index["chapter_count"], 6)
        self.assertEqual(index["contents_entries_dropped"], 0)
        self.assertEqual(index["problems"], [])
        self.assertEqual(
            [chapter["source_number"] for chapter in index["chapters"]],
            [1, 2, 3, 4, 5, 6],
        )

    def test_leading_contents_block_is_dropped(self) -> None:
        numbers = ["一", "二", "三", "四", "五", "六"]
        contents = "\n".join(f"第{number}章 目录条目" for number in numbers)
        index = build_from(contents + "\n\n" + chapters(numbers) + "\n")
        self.assertEqual(index["contents_entries_dropped"], 6)
        self.assertEqual(index["chapter_count"], 6)
        # Every surviving chapter must carry real prose; a contents entry would
        # slice to a body of almost nothing and be reported as a problem.
        self.assertEqual(index["problems"], [])
        for chapter in index["chapters"]:
            self.assertGreater(chapter["char_count"], 100)

    def test_multi_volume_restart_is_flagged_not_dropped(self) -> None:
        # Each volume restarting at 第一章 is a legal structure. Treating the
        # first volume as a contents block would delete a sixth of the book.
        text = chapters(["一", "二", "三"]) + "\n\n" + chapters(["一", "二", "三"])
        index = build_from(text + "\n")
        self.assertEqual(index["chapter_count"], 6)
        self.assertEqual(index["contents_entries_dropped"], 0)
        self.assertTrue(index["volume_numbering_restarts"])
        self.assertEqual(index["volume_count"], 2)
        self.assertEqual(index["problems"], [])

    def test_dense_opening_that_is_not_a_contents_block_survives(self) -> None:
        # Short opening chapters whose numbers never reappear are story, not an
        # index, so density alone must not delete them.
        dense = "\n".join(f"第{number}章 短章" for number in ["一", "二", "三"])
        index = build_from(dense + "\n\n" + chapters(["四", "五", "六"]) + "\n")
        self.assertEqual(index["contents_entries_dropped"], 0)
        self.assertEqual(index["chapter_count"], 6)
        self.assertEqual(index["problems"], [])
        self.assertTrue(
            any("almost no body text" in warning for warning in index["warnings"]),
            index["warnings"],
        )

    def test_numbering_jump_is_reported(self) -> None:
        index = build_from(chapters(["一", "二", "五"]) + "\n")
        self.assertEqual(index["problems"], [])
        self.assertTrue(
            any("jumps" in warning for warning in index["warnings"]),
            index["warnings"],
        )

    def test_source_with_no_heading_reports_rather_than_inventing_spans(self) -> None:
        index = build_from(prose() + "\n")
        self.assertEqual(index["chapter_count"], 0)
        self.assertTrue(index["problems"])

    def test_utf8_bom_does_not_hide_the_first_chapter(self) -> None:
        index = build_from("\ufeff" + chapters(["一", "二", "三"]) + "\n")
        self.assertEqual(
            [chapter["source_number"] for chapter in index["chapters"]], [1, 2, 3]
        )
        self.assertEqual(index["chapters"][0]["line_start"], 1)
        self.assertEqual(index["problems"], [])


class NumberingValidationScopeTests(unittest.TestCase):
    """A numbering restart must not switch off validation for the whole book."""

    def test_stray_duplicate_does_not_hide_a_later_gap(self) -> None:
        # Regression: treating any repeated number as a multi-volume book
        # skipped every numbering check, so this 15-chapter hole came back
        # unreported. Both duplicate and gap surface in warnings with exit 0.
        index = build_from(chapters(["一", "二", "二", "三", "四", "二十"]) + "\n")
        self.assertEqual(index["problems"], [])
        self.assertTrue(
            any("duplicate chapter number 2" in warning for warning in index["warnings"]),
            index["warnings"],
        )
        self.assertTrue(
            any("jumps from 4 to 20" in warning for warning in index["warnings"]),
            index["warnings"],
        )

    def test_restart_too_short_to_be_a_volume_is_reported(self) -> None:
        index = build_from(chapters(["一", "二", "一", "二", "三", "四"]) + "\n")
        self.assertEqual(index["problems"], [])
        self.assertTrue(
            any("restarts after only" in warning for warning in index["warnings"]),
            index["warnings"],
        )

    def test_gap_inside_a_real_volume_is_still_reported(self) -> None:
        first = chapters(["一", "二", "三"])
        second = chapters(["一", "二", "九"])
        index = build_from(first + "\n\n" + second + "\n")
        self.assertTrue(index["volume_numbering_restarts"])
        self.assertEqual(index["problems"], [])
        self.assertTrue(
            any("volume 2" in warning for warning in index["warnings"]),
            index["warnings"],
        )


class TextBeforeFirstChapterTests(unittest.TestCase):
    """Prose ahead of the first heading must not drop out of the index silently."""

    PROLOGUE = "楔子\n" + prose(40)

    def test_prologue_before_the_first_chapter_is_reported(self) -> None:
        # Regression: the prologue belonged to no chapter, yet index returned no
        # problems and verify passed, so every later stage skipped it.
        index, verified = index_and_verify(
            self.PROLOGUE + "\n\n" + chapters(["一", "二", "三"]) + "\n"
        )
        self.assertFalse(verified["verified"], verified)
        self.assertTrue(index["problems"], index["problems"])
        self.assertGreater(index["text_before_first_chapter"], 500)

    def test_hand_written_prologue_row_covers_the_prologue(self) -> None:
        def cover_prologue(document: dict[str, Any]) -> dict[str, Any]:
            rows = [dict(row) for row in document["chapters"]]
            prologue = {
                "sequence": 1,
                "source_number": None,
                "title": "楔子",
                "line_start": 1,
                "line_end": rows[0]["line_start"] - 1,
            }
            for row in rows:
                row["sequence"] += 1
            document["chapters"] = [prologue, *rows]
            document["chapter_count"] = len(document["chapters"])
            return document

        _, verified = index_and_verify(
            self.PROLOGUE + "\n\n" + chapters(["一", "二", "三"]) + "\n",
            cover_prologue,
        )
        self.assertTrue(verified["verified"], verified)

    def test_book_blurb_before_the_first_chapter_is_not_a_problem(self) -> None:
        blurb = (
            "书名：示例长篇\n作者：示例作者\n\n内容简介：\n"
            + "落魄的少年在旧城里捡到一封信，从此卷进一场延续三代的恩怨。" * 4
            + "\n"
        )
        index, verified = index_and_verify(
            blurb + "\n" + chapters(["一", "二", "三"]) + "\n"
        )
        self.assertEqual(index["problems"], [])
        self.assertTrue(verified["verified"], verified)

    def test_contents_block_before_the_first_chapter_is_not_a_problem(self) -> None:
        numbers = ["一", "二", "三", "四", "五", "六"]
        contents = "目录\n" + "\n".join(f"第{number}章 目录条目" for number in numbers)
        index, verified = index_and_verify(
            contents + "\n\n" + chapters(numbers) + "\n"
        )
        self.assertEqual(index["contents_entries_dropped"], 6)
        self.assertEqual(index["problems"], [])
        self.assertTrue(verified["verified"], verified)

    def test_ignore_preamble_skips_long_metadata_header_with_warning_and_verifies(
        self,
    ) -> None:
        metadata_header = (
            "# 导出原著示例\n\n"
            "## 元数据\n"
            "- 书名：长风渡口\n"
            "- 作者：合成作者\n\n"
            "## 原著简介\n"
            + ("这是一段超过五百字的平台简介与标签导读内容，用来交代时代背景与主要看点。" * 20)
            + "\n---\n\n"
        )
        source_text = metadata_header + chapters(["一", "二", "三"]) + "\n"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "book.md"
            index_path = root / "_index.json"
            source.write_text(source_text, encoding="utf-8")

            # Without --ignore-preamble, default safety still blocks unindexed text > 500 chars.
            default_exit = novel_index.main(["index", str(source), "--out", str(index_path)])
            self.assertEqual(default_exit, 1)

            # With --ignore-preamble, index succeeds with exit 0 and records a soft warning.
            ignored_exit = novel_index.main(
                ["index", str(source), "--ignore-preamble", "--out", str(index_path)]
            )
            self.assertEqual(ignored_exit, 0)
            document = json.loads(index_path.read_text(encoding="utf-8"))
            self.assertTrue(document["preamble_ignored"])
            self.assertEqual(document["problems"], [])
            self.assertEqual(document["chapter_count"], 3)
            self.assertGreater(document["text_before_first_chapter"], 500)
            self.assertTrue(
                any("preamble" in warning for warning in document["warnings"]),
                document["warnings"],
            )

            # verify respects preamble_ignored persisted in the index and exits 0.
            self.assertEqual(
                novel_index.main(["verify", str(index_path), str(source)]), 0
            )
            verified = novel_index.verify_index(index_path, source)
            self.assertTrue(verified["verified"], verified)
            self.assertTrue(
                any("preamble" in warning for warning in verified["warnings"]),
                verified["warnings"],
            )

            # Editing the source still invalidates verify even when preamble_ignored is true.
            source.write_text(source_text + "新增一行。\n", encoding="utf-8")
            self.assertEqual(
                novel_index.main(["verify", str(index_path), str(source)]), 1
            )

    def test_ignore_preamble_does_not_mask_missing_chapters(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "no-chapters.txt"
            source.write_text(prose(40) + "\n", encoding="utf-8")
            index = novel_index.build_index(source, ignore_preamble=True)
            self.assertEqual(index["chapter_count"], 0)
            self.assertTrue(index["problems"])
            self.assertEqual(
                novel_index.main(["index", str(source), "--ignore-preamble"]), 1
            )


class ChapterUnitTests(unittest.TestCase):
    """Subsections must not be promoted to chapters."""

    def test_subsection_headings_are_not_counted_as_chapters(self) -> None:
        # Regression: 第一节 matched the chapter pattern, produced a duplicate
        # source_number, and the duplicate then disabled every numbering check —
        # so a wrong chapter table was reported as clean.
        text = (
            f"第一章 标题\n{prose()}\n\n第一节 小节\n{prose()}\n\n"
            f"第二章 标题\n{prose()}\n\n第二节 小节\n{prose()}\n"
        )
        index = build_from(text)
        self.assertEqual(index["chapter_unit"], "章")
        self.assertEqual(index["chapter_count"], 2)
        self.assertEqual(
            [chapter["source_number"] for chapter in index["chapters"]], [1, 2]
        )
        self.assertEqual(index["ignored_heading_units"], {"节": 2})
        self.assertEqual(index["problems"], [])

    def test_a_book_numbered_in_jie_still_indexes(self) -> None:
        index = build_from(chapters(["一", "二", "三"], unit="节") + "\n")
        self.assertEqual(index["chapter_unit"], "节")
        self.assertEqual(index["chapter_count"], 3)
        self.assertEqual(index["problems"], [])

    def test_markdown_heading_prefixes_and_episodic_units_index_cleanly(self) -> None:
        for unit in ("集", "话", "話", "幕"):
            with self.subTest(unit=unit):
                text = (
                    f"# 第1{unit} 开局\n{prose()}\n\n"
                    f"## 第2{unit} 升温\n{prose()}\n\n"
                    f"###### 第 3 {unit} 反转\n{prose()}\n"
                )
                index, verified = index_and_verify(text)
                self.assertEqual(index["chapter_unit"], unit)
                self.assertEqual(index["chapter_count"], 3)
                self.assertEqual(
                    [row["title"] for row in index["chapters"]],
                    ["开局", "升温", "反转"],
                )
                self.assertEqual(index["problems"], [])
                self.assertEqual(index["warnings"], [])
                self.assertTrue(verified["verified"], verified)



class VerifyTests(unittest.TestCase):
    def test_spans_reconstruct_the_source_exactly(self) -> None:
        text = chapters(["一", "二", "三"]) + "\n"
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "book.txt"
            source.write_text(text, encoding="utf-8")
            index_path = Path(directory) / "index.json"
            index_path.write_text(
                json.dumps(novel_index.build_index(source), ensure_ascii=False),
                encoding="utf-8",
            )
            self.assertTrue(novel_index.verify_index(index_path, source)["verified"])

            # A source edited after indexing must invalidate the index, because
            # every span and every citation built on it now points elsewhere.
            source.write_text("插入一行\n" + text, encoding="utf-8")
            result = novel_index.verify_index(index_path, source)
            self.assertFalse(result["verified"])
            self.assertTrue(result["problems"])

    def test_same_line_count_source_edits_invalidate_the_index(self) -> None:
        original = (
            f"第一章 雨夜\n{prose()}\n\n"
            f"第二章 破局\n{prose()}\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "book.txt"
            source.write_text(original, encoding="utf-8")
            index_path = root / "index.json"
            index_path.write_text(
                json.dumps(novel_index.build_index(source), ensure_ascii=False),
                encoding="utf-8",
            )

            edits = {
                "char_count_change": original.replace("正文内容", "扩充后的正文内容", 1),
                "heading_change_same_length": original.replace("第一章 雨夜", "第一章 晴天", 1),
                "boundary_shift_same_total_chars": (
                    f"第一章 雨夜\n{prose()}甲乙\n\n"
                    f"第二章 破局\n{prose()[:-2]}\n"
                ),
            }
            for label, mutated in edits.items():
                with self.subTest(edit=label):
                    self.assertEqual(
                        len(mutated.split("\n")), len(original.split("\n"))
                    )
                    source.write_text(mutated, encoding="utf-8")
                    result = novel_index.verify_index(index_path, source)
                    self.assertFalse(result["verified"], result)
                    self.assertTrue(result["problems"])

            # A minimal hand-written index omitting char_count/heading remains valid.
            source.write_text(original, encoding="utf-8")
            line_total = len(original.split("\n"))
            minimal = {
                "source": {"artifact": "book.txt"},
                "chapter_count": 1,
                "chapters": [{"sequence": 1, "line_start": 1, "line_end": line_total}],
            }
            minimal_path = root / "minimal.json"
            minimal_path.write_text(json.dumps(minimal), encoding="utf-8")
            self.assertTrue(novel_index.verify_index(minimal_path, source)["verified"])

    def test_hand_written_index_reports_instead_of_crashing(self) -> None:
        # The workflow tells creators to write spans by hand when a source has
        # no headings, so a hand-written row is an expected input.
        # Regression: it raised KeyError, which reads as a broken tool.
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "book.txt"
            source.write_text(prose() + "\n", encoding="utf-8")
            document = novel_index.build_index(source)
            document["chapters"] = [
                {"sequence": 1, "line_start": 1, "line_end": 15, "title": "手写"}
            ]
            index_path = Path(directory) / "index.json"
            index_path.write_text(
                json.dumps(document, ensure_ascii=False), encoding="utf-8"
            )
            # The regression is the crash, so the assertion is that it reports.
            result = novel_index.verify_index(index_path, source)
            self.assertFalse(result["verified"])
            self.assertTrue(result["problems"])

    def test_span_outside_the_source_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "book.txt"
            source.write_text(prose(5) + "\n", encoding="utf-8")
            document = novel_index.build_index(source)
            document["chapters"] = [
                {
                    "sequence": 1,
                    "line_start": 1,
                    "line_end": 9999,
                }
            ]
            index_path = Path(directory) / "index.json"
            index_path.write_text(
                json.dumps(document, ensure_ascii=False), encoding="utf-8"
            )
            result = novel_index.verify_index(index_path, source)
            self.assertFalse(result["verified"])
            self.assertTrue(
                any("outside the source" in problem for problem in result["problems"]),
                result["problems"],
            )

    def test_manual_index_rejects_malformed_or_non_covering_rows(self) -> None:
        text = chapters(["一", "二"]) + "\n"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "book.txt"
            source.write_text(text, encoding="utf-8")
            document = novel_index.build_index(source)
            first = dict(document["chapters"][0])
            second = dict(document["chapters"][1])
            cases = {
                "string_line": [first | {"line_start": "1"}, second],
                "boolean_sequence": [first | {"sequence": True}, second],
                "duplicate_span": [first, second | {
                    "line_start": first["line_start"],
                    "line_end": first["line_end"],
                }],
                "gap": [first, second | {"line_start": second["line_start"] + 1}],
            }
            for name, rows in cases.items():
                with self.subTest(name=name):
                    candidate = dict(document)
                    candidate["chapters"] = rows
                    candidate["chapter_count"] = len(rows)
                    index_path = root / f"{name}.json"
                    index_path.write_text(json.dumps(candidate), encoding="utf-8")
                    result = novel_index.verify_index(index_path, source)
                    self.assertFalse(result["verified"], result)
                    self.assertTrue(result["problems"])

            count_mismatch = dict(document)
            count_mismatch["chapter_count"] = 99
            index_path = root / "count.json"
            index_path.write_text(json.dumps(count_mismatch), encoding="utf-8")
            self.assertFalse(novel_index.verify_index(index_path, source)["verified"])


    def test_duplicate_source_number_is_reported(self) -> None:
        def duplicate_second(document: dict[str, Any]) -> dict[str, Any]:
            rows = [dict(row) for row in document["chapters"]]
            rows[1]["source_number"] = rows[0]["source_number"]
            document["chapters"] = rows
            return document

        _, verified = index_and_verify(
            chapters(["一", "二", "三"]) + "\n", duplicate_second
        )
        self.assertTrue(verified["verified"], verified)
        self.assertEqual(verified["problems"], [])
        self.assertTrue(
            any("duplicate" in warning for warning in verified["warnings"]),
            verified["warnings"],
        )

    def test_unnumbered_rows_and_volume_restarts_are_not_duplicates(self) -> None:
        def unnumber(document: dict[str, Any]) -> dict[str, Any]:
            rows = [dict(row) for row in document["chapters"]]
            for row in rows[:2]:
                row["source_number"] = None
            document["chapters"] = rows
            return document

        volumes = chapters(["一", "二", "三"]) + "\n\n" + chapters(["一", "二", "三"])
        for name, edit in {"volumes": None, "unnumbered": unnumber}.items():
            with self.subTest(name=name):
                _, verified = index_and_verify(volumes + "\n", edit)
                self.assertTrue(verified["verified"], verified)

class SampleTests(unittest.TestCase):
    def _index_of(self, directory: Path, count: int) -> Path:
        source = directory / "book.txt"
        source.write_text(
            chapters([str(number) for number in range(1, count + 1)]) + "\n",
            encoding="utf-8",
        )
        index_path = directory / "index.json"
        index_path.write_text(
            json.dumps(novel_index.build_index(source), ensure_ascii=False),
            encoding="utf-8",
        )
        return index_path

    def test_sample_spans_the_whole_book_not_just_the_opening(self) -> None:
        # The triage answers "is this worth adapting", and that lives in the
        # spine, not in the first chapters.
        with tempfile.TemporaryDirectory() as directory:
            index_path = self._index_of(Path(directory), 100)
            result = novel_index.sample_chapters(index_path, count=10)
            sequences = [chapter["sequence"] for chapter in result["sampled"]]
            self.assertEqual(sequences[0], 1)
            self.assertEqual(sequences[-1], 100)
            self.assertGreater(max(sequences) - min(sequences), 50)

    def test_sample_is_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            index_path = self._index_of(Path(directory), 60)
            first = novel_index.sample_chapters(index_path, count=8)
            second = novel_index.sample_chapters(index_path, count=8)
            self.assertEqual(first, second)

    def test_sample_reports_its_own_coverage(self) -> None:
        # A triage that does not state how little it read is indistinguishable
        # from a full pass.
        with tempfile.TemporaryDirectory() as directory:
            index_path = self._index_of(Path(directory), 200)
            result = novel_index.sample_chapters(index_path, count=12)
            self.assertEqual(result["total_chapters"], 200)
            self.assertEqual(result["sampled_count"], 12)
            self.assertEqual(result["coverage_ratio"], 0.06)

    def test_sample_never_exceeds_the_book(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            index_path = self._index_of(Path(directory), 4)
            result = novel_index.sample_chapters(index_path, count=12)
            self.assertEqual(result["sampled_count"], 4)
            self.assertEqual(result["coverage_ratio"], 1.0)


class CoverageTests(unittest.TestCase):
    def _prepare(self, directory: Path, count: int) -> tuple[Path, Path]:
        source = directory / "book.txt"
        source.write_text(
            chapters([str(number) for number in range(1, count + 1)]) + "\n",
            encoding="utf-8",
        )
        index_path = directory / "index.json"
        index_path.write_text(
            json.dumps(novel_index.build_index(source), ensure_ascii=False),
            encoding="utf-8",
        )
        analysis = directory / "章节"
        analysis.mkdir()
        return index_path, analysis

    def test_missing_chapter_blocks_completion(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            index_path, analysis = self._prepare(Path(directory), 4)
            for sequence in (1, 2, 4):
                (analysis / f"ch-{sequence}-extract.md").write_text("x", encoding="utf-8")

            result = novel_index.coverage(index_path, analysis)
            self.assertEqual(result["missing"], [3])
            self.assertFalse(result["complete"])
            self.assertEqual(result["present"], 3)

    def test_complete_coverage_reports_clean(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            index_path, analysis = self._prepare(Path(directory), 2)
            for sequence in (1, 2):
                (analysis / f"ch-{sequence}-extract.md").write_text("x", encoding="utf-8")

            result = novel_index.coverage(index_path, analysis)
            self.assertTrue(result["complete"])
            self.assertEqual(result["missing"], [])

    def test_another_stage_output_does_not_satisfy_this_gate(self) -> None:
        # Regression: the gate matched the first number in any .md filename, so
        # a triage read-through of chapters 1-3 counted as their extraction and
        # the book was reported complete with three chapters never extracted.
        with tempfile.TemporaryDirectory() as directory:
            index_path, analysis = self._prepare(Path(directory), 5)
            for sequence in (1, 2, 3):
                (analysis / f"ch-{sequence}-triage.md").write_text("x", encoding="utf-8")
            for sequence in (4, 5):
                (analysis / f"ch-{sequence}-extract.md").write_text("x", encoding="utf-8")

            result = novel_index.coverage(index_path, analysis)
            self.assertEqual(result["missing"], [1, 2, 3])
            self.assertFalse(result["complete"])

    def test_a_drifted_filename_is_named_not_silently_missing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            index_path, analysis = self._prepare(Path(directory), 2)
            (analysis / "ch-1-extract.md").write_text("x", encoding="utf-8")
            (analysis / "ch-2 extract.md").write_text("x", encoding="utf-8")

            result = novel_index.coverage(index_path, analysis)
            self.assertEqual(result["missing"], [2])
            self.assertEqual(result["unmatched_files"], ["ch-2 extract.md"])

    def test_stage_is_selectable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            index_path, analysis = self._prepare(Path(directory), 2)
            for sequence in (1, 2):
                (analysis / f"ch-{sequence}-triage.md").write_text("x", encoding="utf-8")

            result = novel_index.coverage(index_path, analysis, stage="triage")
            self.assertTrue(result["complete"])

    def test_unmatched_file_blocks_completion_even_when_all_expected_chapters_exist(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            index_path, analysis = self._prepare(Path(directory), 2)
            for sequence in (1, 2):
                (analysis / f"ch-{sequence}-extract.md").write_text("x", encoding="utf-8")
            (analysis / "ch-2-typo.md").write_text("x", encoding="utf-8")

            result = novel_index.coverage(index_path, analysis)
            self.assertEqual(result["missing"], [])
            self.assertEqual(result["unmatched_files"], ["ch-2-typo.md"])
            self.assertFalse(result["complete"])

    def test_range_filters_expected_chapters_and_cli_flags_match(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            index_path, analysis = self._prepare(Path(directory), 5)
            for sequence in (1, 2, 3):
                (analysis / f"ch-{sequence}-extract.md").write_text("x", encoding="utf-8")

            scoped = novel_index.coverage(index_path, analysis, start=2, end=3)
            self.assertTrue(scoped["complete"])
            self.assertEqual(scoped["expected"], 2)
            self.assertEqual(scoped["present"], 2)
            self.assertEqual(scoped["missing"], [])
            self.assertEqual(scoped["unexpected"], [])
            self.assertEqual(scoped["range"], [2, 3])

            incomplete = novel_index.coverage(index_path, analysis, start=2, end=4)
            self.assertFalse(incomplete["complete"])
            self.assertEqual(incomplete["missing"], [4])

            self.assertEqual(
                novel_index.main(
                    ["coverage", str(index_path), str(analysis), "--start", "1", "--end", "3"]
                ),
                0,
            )

    def test_sibling_stage_files_are_ignored_and_inverted_range_fails_cleanly(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            index_path, analysis = self._prepare(Path(directory), 3)
            for sequence in (1, 2, 3):
                (analysis / f"ch-{sequence}-extract.md").write_text("x", encoding="utf-8")
            # Triage notes sit in the same directory alongside extract files.
            (analysis / "ch-1-triage.md").write_text("x", encoding="utf-8")
            (analysis / "ch-3-triage.md").write_text("x", encoding="utf-8")

            extract_cov = novel_index.coverage(index_path, analysis, stage="extract")
            self.assertTrue(extract_cov["complete"])
            self.assertEqual(extract_cov["unmatched_files"], [])
            self.assertEqual(extract_cov["missing"], [])

            triage_cov = novel_index.coverage(
                index_path, analysis, stage="triage", start=1, end=1
            )
            self.assertTrue(triage_cov["complete"])
            self.assertEqual(triage_cov["unmatched_files"], [])

            # Unknown suffixes still surface as unmatched drift.
            (analysis / "ch-2-typo.md").write_text("x", encoding="utf-8")
            drifted = novel_index.coverage(index_path, analysis, stage="extract")
            self.assertFalse(drifted["complete"])
            self.assertEqual(drifted["unmatched_files"], ["ch-2-typo.md"])

            with self.assertRaises(ValueError):
                novel_index.coverage(index_path, analysis, start=3, end=1)

            completed = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(SCRIPT),
                    "coverage",
                    str(index_path),
                    str(analysis),
                    "--start",
                    "3",
                    "--end",
                    "1",
                ],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(completed.returncode, 1)
            self.assertNotIn("Traceback", completed.stderr)
            self.assertIn("start", completed.stderr)
            self.assertEqual(
                novel_index.main(
                    ["coverage", str(index_path), str(analysis), "--start", "1", "--end", "4"]
                ),
                1,
            )

    def test_empty_index_or_missing_analysis_dir_is_not_complete(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            empty_index = root / "empty.json"
            empty_index.write_text(
                json.dumps({"chapters": []}, ensure_ascii=False), encoding="utf-8"
            )
            analysis = root / "chapters"
            analysis.mkdir()
            self.assertFalse(novel_index.coverage(empty_index, analysis)["complete"])
            self.assertEqual(
                novel_index.main(["coverage", str(empty_index), str(analysis)]), 1
            )

            chapters_root = root / "with_chapters"
            chapters_root.mkdir()
            index_path, _ = self._prepare(chapters_root, 2)
            missing_dir = root / "does_not_exist"
            self.assertFalse(novel_index.coverage(index_path, missing_dir)["complete"])
            self.assertEqual(
                novel_index.main(["coverage", str(index_path), str(missing_dir)]), 1
            )


class CommandLineTests(unittest.TestCase):
    """The CLI is what the workflow actually runs, so its defaults are tested.

    Regression: the coverage stage marker was spelled once in the function
    signature and once in the argparse flag. They drifted, and every chapter
    came back missing while the extraction files sat right there — invisible to
    tests that call the function directly.
    """

    def _book(self, directory: Path, count: int) -> tuple[Path, Path]:
        source = directory / "book.txt"
        source.write_text(
            chapters([str(number) for number in range(1, count + 1)]) + "\n",
            encoding="utf-8",
        )
        index_path = directory / "_index.json"
        self.assertEqual(
            novel_index.main(["index", str(source), "--out", str(index_path)]), 0
        )
        return source, index_path

    def test_coverage_flag_default_matches_the_function_default(self) -> None:
        # Exercised through main() rather than by reading the parser, so the
        # assertion covers the path the workflow actually runs.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, index_path = self._book(root, 3)
            analysis = root / "chapters"
            analysis.mkdir()
            for sequence in (1, 2, 3):
                (analysis / f"ch-{sequence}-extract.md").write_text(
                    "x", encoding="utf-8"
                )
            self.assertEqual(
                novel_index.main(["coverage", str(index_path), str(analysis)]), 0
            )

    def test_index_creates_the_documented_output_directory(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "输入" / "原著.txt"
            source.parent.mkdir()
            source.write_text(chapters(["一", "二", "三"]) + "\n", encoding="utf-8")
            index_path = root / "项目开发/source-analysis/_work/_index.next.json"

            self.assertEqual(
                novel_index.main(["index", str(source), "--out", str(index_path)]), 0
            )
            self.assertTrue(index_path.is_file())

    def test_cli_json_is_safe_on_legacy_ascii_code_pages(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "输入 小说.txt"
            source.write_text(chapters(["一", "二", "三"]) + "\n", encoding="utf-8")
            index_path = root / "项目 开发/_index.json"
            environment = os.environ.copy()
            environment["PYTHONIOENCODING"] = "ascii"

            completed = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "index",
                    str(source),
                    "--out",
                    str(index_path),
                ],
                check=False,
                capture_output=True,
                text=True,
                env=environment,
            )

            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(json.loads(completed.stdout)["chapter_count"], 3)
            self.assertTrue(index_path.is_file())

    def test_index_replace_failure_preserves_the_previous_index(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "book.txt"
            source.write_text(chapters(["一", "二", "三"]) + "\n", encoding="utf-8")
            index_path = root / "_index.json"
            index_path.write_text("previous index\n", encoding="utf-8")

            with (
                mock.patch.object(novel_index.os, "replace", side_effect=OSError("disk")),
                self.assertRaises(OSError),
            ):
                novel_index.main(["index", str(source), "--out", str(index_path)])

            self.assertEqual(index_path.read_text(encoding="utf-8"), "previous index\n")
            self.assertEqual(list(root.glob("._index.json.*.tmp")), [])

    def test_index_exits_nonzero_when_it_has_problems(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "book.txt"
            source.write_text(prose() + "\n", encoding="utf-8")
            index_path = root / "_index.json"
            self.assertEqual(
                novel_index.main(["index", str(source), "--out", str(index_path)]), 1
            )

    def test_author_gap_duplicate_and_short_chapter_emit_warnings_with_exit_zero(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "book.txt"
            source.write_text(
                "第一章 卷首语\n短短几个字。\n\n"
                + f"第二章 正文甲\n{prose()}\n\n"
                + f"第二章 正文乙\n{prose()}\n\n"
                + f"第五章 跳号章\n{prose()}\n",
                encoding="utf-8",
            )
            index_path = root / "_index.json"
            self.assertEqual(
                novel_index.main(["index", str(source), "--out", str(index_path)]), 0
            )
            document = json.loads(index_path.read_text(encoding="utf-8"))
            self.assertEqual(document["problems"], [])
            self.assertTrue(any("almost no body text" in w for w in document["warnings"]))
            self.assertTrue(any("duplicate chapter number 2" in w for w in document["warnings"]))
            self.assertTrue(any("jumps from 2 to 5" in w for w in document["warnings"]))

            self.assertEqual(
                novel_index.main(["verify", str(index_path), str(source)]), 0
            )
            verified = novel_index.verify_index(index_path, source)
            self.assertTrue(verified["verified"])
            self.assertEqual(verified["problems"], [])
            self.assertEqual(len(verified["warnings"]), 3)

            # Corrupting sequence or line continuity still fails verify with exit 1.
            tampered = dict(document)
            tampered_rows = [dict(row) for row in document["chapters"]]
            tampered_rows[1]["sequence"] = 9
            tampered["chapters"] = tampered_rows
            bad_index = root / "_bad_seq.json"
            bad_index.write_text(json.dumps(tampered), encoding="utf-8")
            self.assertEqual(
                novel_index.main(["verify", str(bad_index), str(source)]), 1
            )

    def test_verify_and_sample_run_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source, index_path = self._book(root, 20)
            self.assertEqual(
                novel_index.main(["verify", str(index_path), str(source)]), 0
            )
            self.assertEqual(
                novel_index.main(["sample", str(index_path), "--count", "5"]), 0
            )



class HeadingLineTests(unittest.TestCase):
    """A chapter heading is a short standalone line, not any line that opens
    with a chapter number."""

    def test_prose_opening_with_a_chapter_number_is_not_a_boundary(self) -> None:
        # Regression: a paragraph like 「第三章说过的那件事……」 matched the
        # heading pattern, so the index gained a chapter whose span starts
        # mid-scene, and every citation after it pointed one boundary off.
        body = "第三章说过的那件事，此刻才显出分量。" + "他把旧信重新摊开，逐字读了一遍。" * 3
        index = build_from(chapters(["一", "二"]) + "\n\n" + body + "\n")
        self.assertEqual(index["chapter_count"], 2)
        self.assertEqual(index["long_heading_lines_skipped"], 1)
        self.assertEqual(index["problems"], [])

    def test_a_genuinely_long_chapter_title_still_indexes(self) -> None:
        long_title = "第一章 我在都市当无敌战神的那些年（上）"
        index = build_from(f"{long_title}\n{prose()}\n\n第二章 标题\n{prose()}\n")
        self.assertEqual(index["chapter_count"], 2)
        self.assertEqual(index["long_heading_lines_skipped"], 0)


class RoundThreeEdgeCaseTests(unittest.TestCase):
    def test_positional_digits_and_strict_unit_order_in_chinese_numerals(self) -> None:
        valid = {
            "零": 0,
            "〇": 0,
            "一零八": 108,
            "一〇八": 108,
            "两零八": 208,
            "一二三": 123,
            "一百〇三": 103,
            "一千零十五": 1015,
        }
        for numeral, expected in valid.items():
            with self.subTest(numeral=numeral):
                self.assertEqual(novel_index.chinese_to_int(numeral), expected)

        for malformed in (
            "十十",
            "一百百",
            "十百",
            "一二百",
            "一百零",
            "零百",
            "一百二",
            "一两三",
            "二十零三",
            "一百零二十",
        ):
            with self.subTest(malformed=malformed):
                self.assertIsNone(novel_index.chinese_to_int(malformed))

        doc = build_from(
            f"第一零八章 夜渡\n{prose()}\n\n第一〇九章 破晓\n{prose()}\n\n第一一零章 归途\n{prose()}\n"
        )
        self.assertEqual([c["source_number"] for c in doc["chapters"]], [108, 109, 110])
        self.assertEqual(doc["problems"], [])

    def test_non_utf8_source_reports_clear_conversion_error_without_traceback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gbk_source = root / "gbk_book.txt"
            gbk_source.write_bytes("第一章 雨夜\n正文内容\n".encode("gb18030"))
            completed = subprocess.run(
                [sys.executable, "-B", str(SCRIPT), "index", str(gbk_source)],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(completed.returncode, 1)
            self.assertNotIn("Traceback", completed.stderr)
            self.assertIn("UTF-8", completed.stderr)

    def test_verify_surfaces_stale_or_invalid_top_level_problems(self) -> None:
        text = chapters(["一", "二"]) + "\n"
        _, warned = index_and_verify(
            text,
            lambda doc: {**doc, "problems": ["leftover manual note"]},
        )
        self.assertTrue(warned["verified"], warned)
        self.assertTrue(
            any("top-level problems" in item for item in warned["warnings"]),
            warned["warnings"],
        )

        _, invalid = index_and_verify(
            text,
            lambda doc: {**doc, "problems": "not-a-list"},
        )
        self.assertFalse(invalid["verified"], invalid)
        self.assertTrue(
            any("problems field must be a list" in item for item in invalid["problems"]),
            invalid["problems"],
        )


class EnglishChapterHeadingTests(unittest.TestCase):
    def _en_prose(self, lines: int = 8) -> str:
        return "\n".join(
            "Mara walks across the wet courtyard and checks the locked gate before dawn."
            for _ in range(lines)
        )

    def test_english_arabic_word_and_roman_chapter_headings_index_cleanly(self) -> None:
        text = (
            f"Chapter 1\n{self._en_prose()}\n\n"
            f"Chapter 02: The Arrival\n{self._en_prose()}\n\n"
            f"CHAPTER THREE\n{self._en_prose()}\n\n"
            f"## Chapter IV - The Trap\n{self._en_prose()}\n\n"
            f"Chapter 5. The Deal\n{self._en_prose()}\n\n"
            f"### Chapter Six — Endgame\n{self._en_prose()}\n"
        )
        index, verified = index_and_verify(text)
        self.assertEqual(index["chapter_unit"], "Chapter")
        self.assertEqual(index["chapter_count"], 6)
        self.assertEqual(
            [row["source_number"] for row in index["chapters"]],
            [1, 2, 3, 4, 5, 6],
        )
        self.assertEqual(
            [row["title"] for row in index["chapters"]],
            ["", "The Arrival", "", "The Trap", "The Deal", "Endgame"],
        )
        self.assertEqual(index["problems"], [])
        self.assertEqual(index["warnings"], [])
        self.assertTrue(verified["verified"], verified)

    def test_english_number_parsers_handle_compound_words_and_roman_numerals(self) -> None:
        word_cases = {
            "One": 1,
            "TWENTY-THREE": 23,
            "Twenty Three": 23,
            "One Hundred": 100,
            "One Hundred and Two": 102,
            "Two Hundred Thirty-Four": 234,
            "One Thousand and Five": 1005,
        }
        for raw, expected in word_cases.items():
            with self.subTest(word=raw):
                self.assertEqual(novel_index.english_number_to_int(raw), expected)
                self.assertEqual(novel_index.parse_chapter_number(raw), expected)

        for bad_word in ("", "one two", "twenty thirty", "and five", "five and", "hundred"):
            with self.subTest(bad_word=bad_word):
                self.assertIsNone(novel_index.english_number_to_int(bad_word))

        roman_cases = {"I": 1, "IV": 4, "IX": 9, "XII": 12, "XIV": 14, "XLII": 42, "MCMXCIX": 1999}
        for raw, expected in roman_cases.items():
            with self.subTest(roman=raw):
                self.assertEqual(novel_index.roman_to_int(raw), expected)
                self.assertEqual(novel_index.parse_chapter_number(raw), expected)

        for bad_roman in ("", "IIII", "IIX", "VV", "mild", "lid", "dim", "iv"):
            with self.subTest(bad_roman=bad_roman):
                self.assertIsNone(novel_index.roman_to_int(bad_roman))

    def test_english_non_heading_lines_are_not_matched_and_toc_is_dropped(self) -> None:
        toc = "\n".join(
            [
                "Table of Contents",
                "Chapter 1: First",
                "Chapter 2: Second",
                "Chapter 3: Third",
            ]
        )
        body = (
            f"Chapter 1: First\n{self._en_prose()}\n"
            "Chapter of the old book sat open on the desk.\n"
            "Chapter mild weather arrived by noon.\n"
            "Chapter 10a is an appendix code.\n"
            "Chapter 1-2: Combined recap note.\n"
            "Chapter 1-3\n"
            "Chapter 1 - Chapter 2 summary\n"
            "Chapter IV-V arc\n"
            "Chapter Twenty-First century blues\n\n"
            f"Chapter 2: Second\n{self._en_prose()}\n\n"
            f"Chapter 3: Third\n{self._en_prose()}\n"
        )
        index, verified = index_and_verify(toc + "\n\n" + body)
        self.assertEqual(index["chapter_unit"], "Chapter")
        self.assertEqual(index["contents_entries_dropped"], 3)
        self.assertEqual(index["chapter_count"], 3)
        self.assertEqual(index["problems"], [])
        self.assertTrue(verified["verified"], verified)

    def test_isolated_cli_smoke_runs_without_selftest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "novel.txt"
            index_path = root / "index.json"
            source.write_text(
                f"Chapter 1: Opening\n{self._en_prose()}\n\n"
                f"Chapter 2: Turn\n{self._en_prose()}\n",
                encoding="utf-8",
            )
            env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
            cmd = (
                [sys.executable, "-B", "-P", str(SCRIPT)]
                if sys.version_info >= (3, 11)
                else [
                    sys.executable,
                    "-B",
                    "-c",
                    (
                        "import pathlib, runpy, sys; "
                        "script = sys.argv[1]; "
                        "script_dir = str(pathlib.Path(script).resolve().parent); "
                        "sys.path[:] = [p for p in sys.path if p not in ('', script_dir)]; "
                        "sys.argv = [script, *sys.argv[2:]]; "
                        "runpy.run_path(script, run_name='__main__')"
                    ),
                    str(SCRIPT),
                ]
            )
            built = subprocess.run(
                [*cmd, "index", str(source), "--out", str(index_path)],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(built.returncode, 0, built.stderr)
            verified = subprocess.run(
                [*cmd, "verify", str(index_path), str(source)],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(verified.returncode, 0, verified.stderr)
            source.write_text(source.read_text(encoding="utf-8") + "drift\n", encoding="utf-8")
            drifted = subprocess.run(
                [*cmd, "verify", str(index_path), str(source)],
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(drifted.returncode, 1)



class ProseThatStartsLikeAHeadingTests(unittest.TestCase):
    def test_a_sentence_glued_to_the_unit_is_not_a_heading(self) -> None:
        lines = [
            "第一章重生",
            "第三集团军已经到了。",
            "第二回合他又输了。",
            "第二章 他死了。",
            "第三章：终局",
        ]
        headings, _ = novel_index.find_heading_lines(lines)
        self.assertEqual(
            [heading["raw"] for heading in headings],
            ["第一章重生", "第二章 他死了。", "第三章：终局"],
        )


if __name__ == "__main__":
    unittest.main()
