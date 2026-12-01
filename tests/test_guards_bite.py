"""The guards a mutation run showed could be removed with the suite still green.

A mutation audit deleted 67 guards one at a time and ran the whole suite after
each. Fifty went red. The seventeen that did not are the ones covered here and
in `test_simple_lifecycle`: each was live code whose removal changed real
behaviour, and no test noticed.

The point of this module is not coverage in the line-counting sense. Each test
below was written against a specific mutation and confirmed to fail when that
mutation is reapplied -- a test that stays green under the break it names is
worth nothing, which is the whole finding this module answers.
"""

from __future__ import annotations

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

SUITE = Path(__file__).resolve().parents[1]
SKILLS = SUITE / "skills"


def _module(name: str, relative: str, root: Path = SKILLS) -> Any:
    spec = importlib.util.spec_from_file_location(name, root / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


provider_adapters = _module(
    "g_provider_adapters", "short-drama-produce/scripts/provider_adapters.py"
)
episode_intake = _module(
    "g_episode_intake", "short-drama-develop/scripts/episode_intake.py"
)
novel_index = _module("g_novel_index", "short-drama-novel-analyze/scripts/novel_index.py")
duration_estimate = _module(
    "g_duration_estimate", "short-drama-write/scripts/duration_estimate.py"
)


class CredentialScrubbingTests(unittest.TestCase):
    """`_safe_token` is what keeps a provider's reply out of an error report.

    Removing its allowlist leaves it echoing whatever the provider sent, into a
    file written to disk. `test_provider_adapters` is thorough about payloads
    and HTTP failures and asserted nothing about this.
    """

    def test_a_credential_shaped_string_is_not_echoed(self) -> None:
        # Spaces and punctuation are what a leaked secret or a prose error
        # message carries; the allowlist is what keeps both out of the report.
        for value in ("sk-live-SECRET KEY!", "Bearer sk-abc DEF!!", "a" * 201):
            with self.subTest(value=value[:20]):
                self.assertIsNone(provider_adapters._safe_token(value))

    def test_an_ordinary_identifier_still_passes_through(self) -> None:
        self.assertEqual(provider_adapters._safe_token("req-12ab34"), "req-12ab34")


class EpisodeIdentityTests(unittest.TestCase):
    """A merge must not write records for episodes the index does not carry.

    With the guard removed, a stale batch or an off-by-one silently creates
    phantom episodes in `episode-map.jsonl`.
    """

    def test_a_record_for_an_unknown_episode_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            episode_intake._validated_records(
                [{"episode_id": "EP999", "x": 1}], {"EP001", "EP002"}, "episode map"
            )


class ChapterNumberingTests(unittest.TestCase):
    """Two rules sit next to each other in `verify_index`; only one was tested.

    Line-span contiguity had a case. Sequence-number contiguity -- immediately
    above it -- did not, and this is the same neighbourhood as the shipped
    defect where a documented rebuild did not match the script.
    """

    def test_a_gap_in_the_sequence_numbers_is_reported(self) -> None:
        """Built by the script, then renumbered by hand -- as a creator would."""

        body = "正文内容。" * 20
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "novel.txt"
            source.write_text(
                f"第一章 起\n{body}\n第二章 承\n{body}\n第三章 转\n{body}\n",
                encoding="utf-8",
            )
            index_path = root / "index.json"
            document = novel_index.build_index(source)
            index_path.write_text(json.dumps(document), encoding="utf-8")
            self.assertTrue(novel_index.verify_index(index_path, source)["verified"])

            document["chapters"][2]["sequence"] = 4
            index_path.write_text(json.dumps(document), encoding="utf-8")
            result = novel_index.verify_index(index_path, source)

        self.assertFalse(result["verified"])
        self.assertTrue(
            any("sequence" in problem for problem in result["problems"]),
            f"the sequence gap was not the reported problem: {result['problems']}",
        )

    def test_a_chapter_with_almost_no_body_is_reported(self) -> None:
        chapters = [
            {"sequence": 1, "heading": "第一章", "char_count": 5, "source_number": 1},
        ]
        problems, warnings = novel_index.validate_chapters(chapters, [chapters])
        self.assertEqual(problems, [])
        self.assertTrue(
            any("almost no body" in warning for warning in warnings),
            warnings,
        )


class SpokenCharacterTests(unittest.TestCase):
    """A parenthesised direction is a note to the performer, not spoken time."""

    def test_a_parenthesised_direction_is_not_counted(self) -> None:
        self.assertEqual(duration_estimate._spoken_characters("（压着嗓子）你走"), 2)
        self.assertEqual(duration_estimate._spoken_characters("(quietly) 你走"), 2)


if __name__ == "__main__":
    unittest.main()
