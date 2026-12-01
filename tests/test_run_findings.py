"""Behaviour found in the v0.14.0 main-workflow run.

- `[VO]` / `[OS]` written after the speaker must be flagged, not read as action.
- Every burned subtitle is white, whoever speaks and whatever is marked 重点.
"""

import importlib.util
import sys
import unittest
from pathlib import Path

SUITE = Path(__file__).resolve().parents[1]


def _load(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, SUITE / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


estimate = _load("run_findings_estimate", "skills/short-drama-write/scripts/duration_estimate.py")
check = _load("run_findings_check", "skills/short-drama/scripts/creator_markdown_check.py")
edit = _load("run_findings_edit", "skills/short-drama-edit/scripts/edit_tool.py")

MISPLACED = (
    "系统音（冰冷机械音）[VO]：宿主你好，任务开始。",
    "林晚[OS]：他不会回来了。",
)
CORRECT = (
    "[VO] 系统音（冰冷机械音）：宿主你好，任务开始。",
    "[OS] 林晚：他不会回来了。",
)


def _screenplay(line: str) -> str:
    return "# EP001\n\n人物：林晚\n\n## EP001-SC001 内 · 客厅 · 夜\n\n林晚推门进来。\n\n" + line + "\n"


class MisplacedVoiceTagTests(unittest.TestCase):
    def test_the_estimate_flags_a_tag_after_the_speaker(self) -> None:
        for line in MISPLACED:
            with self.subTest(line=line):
                _, issues = estimate.parse_screenplay(_screenplay(line).encode("utf-8"))
                codes = [issue["issue_code"] for issue in issues]
                self.assertIn("misplaced_voice_tag", codes)

    def test_the_estimate_reads_a_line_leading_tag_as_speech(self) -> None:
        for line in CORRECT:
            with self.subTest(line=line):
                blocks, issues = estimate.parse_screenplay(_screenplay(line).encode("utf-8"))
                self.assertNotIn("misplaced_voice_tag", [issue["issue_code"] for issue in issues])
                self.assertTrue(any(block.get("tag") in {"VO", "OS"} for block in blocks))

    def test_the_checker_warns_and_never_blocks(self) -> None:
        for line, expect in [(line, True) for line in MISPLACED] + [(line, False) for line in CORRECT]:
            with self.subTest(line=line):
                result = check.validate_documents_with_warnings(
                    {"剧本.md": _screenplay(line)}, None, partial=True
                )
                flagged = [w for w in result.warnings if "写在了说话者后面" in w]
                self.assertEqual(bool(flagged), expect, result.warnings)
                self.assertFalse(any("写在了说话者后面" in e for e in result.errors))


class WhiteSubtitleTests(unittest.TestCase):
    def test_every_burned_subtitle_is_white(self) -> None:
        cues = [
            edit.DisplayCue(0.0, 1.0, "普通对白", "line", ()),
            edit.DisplayCue(1.0, 2.0, "旁白说话", "vo", ("旁白",)),
            edit.DisplayCue(2.0, 3.0, "任务开始", "system", ("任务",)),
        ]
        ass = edit._build_ass(cues, 1080, 1920)
        style = next(row for row in ass.splitlines() if row.startswith("Style: 正片"))
        self.assertEqual(style.split(",")[3], "&H00FFFFFF")
        dialogue = [row for row in ass.splitlines() if row.startswith("Dialogue:")]
        self.assertEqual(len(dialogue), 3)
        self.assertFalse(any("\\c" in row or "\\1c" in row for row in dialogue), dialogue)


if __name__ == "__main__":
    unittest.main()
