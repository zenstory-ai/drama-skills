"""The main-workflow evaluation: one real novel, run end to end, checked here.

`evaluations/让你管账号/reference-run` is the recorded output of the documented
workflow against a 147 KB novel. Why it exists alongside `examples/` -- and what
it deliberately carries that the hand-shaped samples do not -- is in
`evaluations/README.md`; this module is the gate that holds it to that bar.

It runs the current scripts over that run: the chapter index still reproduces
from the novel, the duration estimate still times the recorded screenplay
(voice-over included) to a fixed figure, and project status still reads every
artifact as accepted. Whether the episode is any good as drama is a creative
review, and the procedure for that is in the same README.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

SUITE = Path(__file__).resolve().parents[1]
SKILLS = SUITE / "skills"
EVAL = SUITE / "evaluations/让你管账号"
RUN = EVAL / "reference-run"
NOVEL = RUN / "输入/长篇-让你管账号，你高燃混剪炸全网.txt"
EPISODE = RUN / "剧集/EP001"


def script(relative: str) -> Path:
    return SKILLS / relative


def run_json(args: list[str]) -> dict[str, Any]:
    """Run a checker exactly as a creator would, and read its report."""
    completed = subprocess.run(
        [sys.executable, *args],
        capture_output=True,
        text=True,
        cwd=RUN,
    )
    payload = completed.stdout.strip() or completed.stderr.strip()
    try:
        return json.loads(payload)
    except json.JSONDecodeError as exc:  # pragma: no cover - only on a broken checker
        raise AssertionError(f"{args[0]} did not print a JSON report:\n{payload}") from exc


def records(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


class SourceMaterialTests(unittest.TestCase):
    def test_the_novel_is_present_and_whole(self) -> None:
        self.assertTrue(NOVEL.is_file(), "the evaluation input is missing")
        data = NOVEL.read_bytes()
        self.assertEqual(len(data), 147010, "the evaluation input changed size")

    def test_the_chapter_index_still_reproduces_from_the_novel(self) -> None:
        """S0 is the single slicing truth; a drifting index moves every stage."""

        recorded = json.loads(
            (RUN / "项目开发/source-analysis/_index.json").read_text(encoding="utf-8")
        )
        with tempfile.TemporaryDirectory() as directory:
            rebuilt_path = Path(directory) / "index.json"
            report = run_json(
                [
                    str(script("short-drama-novel-analyze/scripts/novel_index.py")),
                    "index",
                    str(NOVEL),
                    "--out",
                    str(rebuilt_path),
                ]
            )
            rebuilt = json.loads(rebuilt_path.read_text(encoding="utf-8"))

        self.assertEqual(report["problems"], [])
        self.assertEqual(report["chapter_count"], 20)
        self.assertEqual(
            [chapter["sequence"] for chapter in rebuilt["chapters"]],
            [chapter["sequence"] for chapter in recorded["chapters"]],
        )
        self.assertEqual(
            [chapter["line_start"] for chapter in rebuilt["chapters"]],
            [chapter["line_start"] for chapter in recorded["chapters"]],
        )


class DurationEstimateTests(unittest.TestCase):
    """Voice-over: eight lines here, none anywhere in `examples/`.

    A defect once timed voice-over at zero seconds with no failing test, because
    no sample exercised this path.
    """

    def test_voice_over_is_timed_as_speech(self) -> None:
        """The recorded run's length is asserted as a number, not as not-None.

        `assertIsNotNone` was the whole assertion here once, and it held while
        the estimate was wrong by thirty seconds. A concrete figure is the only
        form of this test that a mis-measurement can fail.
        """

        report = run_json(
            [
                str(script("short-drama-write/scripts/duration_estimate.py")),
                "--script",
                "剧集/EP001/screenplay.md",
                "--project",
                "short-drama.json",
            ]
        )
        self.assertNotIn(
            "incomplete",
            report,
            "the index left part of the recorded screenplay unclassified",
        )
        self.assertEqual(report["counts"]["dialogue_lines"], 18)
        self.assertEqual(report["counts"]["dialogue_characters"], 274)
        # Seconds come from what is pronounced: 43 punctuation marks are counted
        # for the VO share but not spoken.
        self.assertEqual(report["counts"]["voiced_characters"], 231)
        self.assertEqual(report["counts"]["action_paragraphs"], 16)
        self.assertEqual(report["seconds"], 86.2)
        self.assertLessEqual(
            abs(report["delta_ratio"]),
            0.15,
            "the episode left the declared tolerance; a voice-over regression "
            "shows up here first, as a large negative delta",
        )


class ProjectStatusTests(unittest.TestCase):
    def test_every_artifact_is_accepted(self) -> None:
        """A reference run ships in the state a creator would hand downstream."""

        report = run_json(
            [str(script("short-drama/scripts/project_tool.py")), "status", "."]
        )
        self.assertEqual(
            set(report["artifacts"].values()),
            {"accepted"},
            f"artifact states: {report['artifact_states']}",
        )


if __name__ == "__main__":
    unittest.main()
