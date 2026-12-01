"""Behavioural tests for the screenplay grammar inside duration_estimate.py.

The estimate parses the screenplay in memory; these cover its speaker, voice-tag,
cast-line, fence, comment and rate handling. They moved here from the retired
screenplay-index tests when that indexer was deleted.
"""

from __future__ import annotations

import importlib.util
import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any


SUITE = Path(__file__).resolve().parents[1]
DURATION_SCRIPT = SUITE / "skills/short-drama-write/scripts/duration_estimate.py"
DURATION_SPEC = importlib.util.spec_from_file_location(
    "short_drama_duration_estimate_grammar", DURATION_SCRIPT
)
assert DURATION_SPEC and DURATION_SPEC.loader
duration_estimate = importlib.util.module_from_spec(DURATION_SPEC)
DURATION_SPEC.loader.exec_module(duration_estimate)


class ScriptGrammarTests(unittest.TestCase):
    """The estimate's in-memory screenplay grammar on edge-case input."""

    def test_whitespace_after_fullwidth_colon_parses_in_dialogue_and_voice_tags(self) -> None:
        raw = (
            "# EP001 夜班\n\n"
            "## EP001-SC001 内 · 档案室 · 夜\n\n"
            "林岚： 我回来了。\n\n"
            "Dr. Lin (quietly)：\tStay back.\n\n"
            "[VO] 林岚： 先别出声。\n\n"
            "[OS] 船员（隔着门）： 关窗！\n"
        ).encode("utf-8")
        parsed, review = duration_estimate.parse_script_blocks(
            raw, speakers={"林岚", "Dr. Lin", "船员"}
        )
        self.assertEqual(review["review_status"], "clean")
        counts = duration_estimate.measure(raw, parsed)
        self.assertNotIn("unreadable_blocks", counts)
        self.assertEqual(counts["dialogue_lines"], 4)
        self.assertEqual(counts["voiced_characters"], 10)
        self.assertEqual(counts["voiced_words"], 2)

    def test_foreign_spaced_speakers_ascii_cues_and_colon_action_prose(self) -> None:
        long_speaker = "Inspector Alexander Hamilton-Wright"
        self.assertEqual(duration_estimate.MAX_SPEAKER_LENGTH, 40)
        raw = (
            "# EP001 Night Shift\n\n"
            "## EP001-SC001 内·档案室·夜\n\n"
            "他推开虚掩的木门，借着走廊微光看见桌上留着一张字条：今晚九点渡口见。\n\n"
            "Dr. Lin (quietly)：Stay back from the cabinet.\n\n"
            "[OS] Agent K (over radio)：Copy that, moving in.\n\n"
            f"{long_speaker} (calmly)：Seal the exit.\n"
        ).encode("utf-8")
        parsed, review = duration_estimate.parse_script_blocks(
            raw, speakers={"Dr. Lin", "Agent K", long_speaker}
        )
        self.assertEqual(review["review_status"], "clean")
        counts = duration_estimate.measure(raw, parsed)
        self.assertNotIn("unreadable_blocks", counts)
        self.assertEqual(counts["action_paragraphs"], 1)
        self.assertEqual(counts["dialogue_lines"], 3)
        self.assertEqual(counts["voiced_words"], 12)

    def test_placeholder_cast_falls_back_to_auto_discovery(self) -> None:
        for placeholder in ("人物：待定", "- 人物：无", "人物: 待定、无"):
            with self.subTest(placeholder=placeholder):
                raw = (
                    f"# EP001 夜班\n\n{placeholder}\n\n"
                    "## EP001-SC001 内 · 档案室 · 夜\n\n"
                    "许棠：门没锁。\n\n"
                    "周叙：别开灯。\n"
                ).encode("utf-8")
                parsed, review = duration_estimate.parse_script_blocks(raw)
                report = duration_estimate.estimate(raw, parsed, None, review)
                self.assertEqual(review["review_status"], "clean")
                self.assertNotIn("incomplete", report)
                self.assertEqual(report["counts"]["dialogue_lines"], 2)

    def test_numeric_clock_prefixes_parse_as_action_prose(self) -> None:
        raw = (
            "# EP001 夜班\n\n"
            "## EP001-SC001 内 · 走廊 · 夜\n\n"
            "12:00，走廊灯灭了。\n\n"
            "09:30 会议室门被推开。\n\n"
            "12：00，远处钟声响起。\n\n"
            "林岚抬手看表。\n23:59，电梯停在负一层。\n\n"
            "林岚：时间到了。\n"
        ).encode("utf-8")
        parsed, review = duration_estimate.parse_script_blocks(raw)
        report = duration_estimate.estimate(raw, parsed, None, review)
        self.assertEqual(review["review_status"], "clean")
        self.assertNotIn("incomplete", report)
        self.assertEqual(report["counts"]["action_paragraphs"], 4)
        self.assertEqual(report["counts"]["dialogue_lines"], 1)

    def test_utf8_bom_crlf_fenced_blocks_and_html_comments_are_not_production(self) -> None:
        raw = (
            "﻿# EP001·雨夜 <!-- 集备注 -->\r\n\r\n"
            "## EP001-SC001 内 · 调度室 · 雨夜 <!-- 场备注 -->\r\n\r\n"
            "```markdown\r\n"
            "## EP001-SC999 外 · 假场次 · 日\r\n"
            "许棠：代码块里的示例台词不计入正片。\r\n"
            "```\r\n\r\n"
            "~~~\r\n"
            "另一段波浪线围栏。\r\n"
            "~~~\r\n\r\n"
            "许棠：你好。<!-- TODO -->\r\n"
        ).encode("utf-8")
        parsed, review = duration_estimate.parse_script_blocks(raw, speakers={"许棠"})
        report = duration_estimate.estimate(raw, parsed, None, review)
        self.assertEqual(report["counts"]["dialogue_lines"], 1)
        self.assertEqual(report["counts"]["dialogue_characters"], 3)
        self.assertEqual(report["counts"]["voiced_characters"], 2)
        self.assertEqual(report["counts"]["voiced_words"], 0)
        self.assertEqual(report["counts"]["action_paragraphs"], 0)

    def test_ascii_colon_speakers_skip_urls_and_clocks_and_reject_clock_voice_tags(
        self,
    ) -> None:
        auto_raw = (
            "# EP001·夜巡\n\n"
            "## EP001-SC001 外 · 码头 · 夜\n\n"
            "Elena: Check the gate.\n\n"
            "Elena: All clear.\n\n"
            "12:00 sharp at the pier.\n\n"
            "https://example.com/gate\n\n"
            "https://example.com/pier\n"
        ).encode("utf-8")
        parsed, review = duration_estimate.parse_script_blocks(auto_raw)
        self.assertEqual(review["review_status"], "clean")
        report = duration_estimate.estimate(auto_raw, parsed, None, review)
        self.assertEqual(report["counts"]["dialogue_lines"], 2)
        self.assertEqual(report["counts"]["action_paragraphs"], 3)

        clock_vo = (
            "# EP001\n\n## EP001-SC001 内 · 房间 · 夜\n\n"
            "[VO] 12：00，走廊灯熄灭。\n"
        ).encode("utf-8")
        _, clock_review = duration_estimate.parse_script_blocks(clock_vo)
        self.assertEqual(clock_review["review_status"], "review_required")
        self.assertIn("invalid_voice_tag_syntax", clock_review["issue_codes"])


class LoosenedGrammarAndDirectEstimateTests(unittest.TestCase):

    def test_duration_estimate_script_flag_runs_in_memory_without_index_file(self) -> None:
        script_text = (
            "# EP001 夜班\n\n"
            "## EP001-SC001 内·客厅·夜\n\n"
            "陈予安推开门。\n\n"
            "陈予安 (压低声音)：关窗。\n\n"
            "Dr. Lin (quietly)：Stay back.\n\n"
            "[VO] 陈予安：不能让他看见。\n"
        )
        project = {
            "format": {
                "target_seconds_per_episode": 20,
                "pacing": {
                    "spoken_characters_per_second": 4.0,
                    "spoken_words_per_second": 2.0,
                    "seconds_per_action_paragraph": 3.0,
                },
            }
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "剧本.md"
            project_path = root / "short-drama.json"
            source.write_text(script_text, encoding="utf-8")
            project_path.write_text(json.dumps(project), encoding="utf-8")

            direct = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(DURATION_SCRIPT),
                    "--script",
                    str(source),
                    "--project",
                    str(project_path),
                    "--target-seconds",
                    "15",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(direct.returncode, 0, direct.stderr)
            self.assertEqual(list(root.glob("*.jsonl")), [])
            direct_report = json.loads(direct.stdout)
            self.assertNotIn("incomplete", direct_report)
            self.assertEqual(direct_report["counts"]["action_paragraphs"], 1)
            self.assertEqual(direct_report["counts"]["dialogue_lines"], 3)
            self.assertEqual(direct_report["counts"]["voiced_characters"], 8)
            self.assertEqual(direct_report["counts"]["voiced_words"], 2)
            self.assertEqual(direct_report["seconds"], 6.0)
            self.assertEqual(direct_report["target_seconds"], 15.0)

            # In-memory parse_screenplay matches the legacy indexer's block grammar.
            parsed_blocks, parsed_issues = duration_estimate.parse_screenplay(
                source.read_bytes(), {"陈予安", "Dr. Lin"}
            )
            self.assertEqual(parsed_issues, [])
            self.assertEqual(
                [row["kind"] for row in parsed_blocks],
                ["scene_heading", "action", "dialogue", "dialogue", "production_tag"],
            )

            # Positional screenplay argument works identically without --script.
            positional = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(DURATION_SCRIPT),
                    str(source),
                    "--project",
                    str(project_path),
                    "--target-seconds",
                    "15",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(positional.returncode, 0, positional.stderr)
            self.assertEqual(json.loads(positional.stdout), direct_report)

    def test_duration_estimate_script_honors_cast_speakers_and_structural_exclusions(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            # Bracketed dialect tags and colon-bearing action lines under a declared
            # cast are held for review rather than guessed as dialogue.
            for label, body in (
                (
                    "colon_action_with_cast",
                    "人物：许棠\n\n## EP001-SC001 内 · 办公室 · 夜\n\n他写下两个字：军宣。\n\n他写下两个字：必胜。\n",
                ),
                (
                    "panel_label_with_cast",
                    "人物：许棠\n\n## EP001-SC001 内 · 办公室 · 夜\n\n第二格：许棠猛地回头。\n\n第三格：走廊灯灭。\n",
                ),
                (
                    "bracket_tag",
                    "## EP001-SC001 内 · 办公室 · 夜\n\n【音效：雷声】\n",
                ),
            ):
                with self.subTest(case=label):
                    source = root / f"{label}.md"
                    source.write_text("# EP001 测试\n\n" + body, encoding="utf-8")
                    completed = subprocess.run(
                        [sys.executable, "-B", str(DURATION_SCRIPT), "--script", str(source)],
                        check=False,
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(completed.returncode, 0, completed.stderr)
                    report = json.loads(completed.stdout)
                    self.assertEqual(report["counts"]["dialogue_lines"], 0)
                    self.assertIn("incomplete", report)
                    self.assertTrue(report["incomplete"]["needs_human_review"])
                    self.assertEqual(
                        report["incomplete"]["index_review_status"], "review_required"
                    )

            # Recurring speaker (>=2 lines) without 人物： or --speaker is auto-enrolled cleanly.
            recurring = root / "recurring.md"
            recurring.write_text(
                "# EP001 测试\n\n## EP001-SC001 内 · 走廊 · 夜\n\n"
                "门外的人：开门。\n\n门外的人：别装不在。\n",
                encoding="utf-8",
            )
            rec_blocks, rec_review = duration_estimate.parse_script_blocks(
                recurring.read_bytes()
            )
            rec_report = duration_estimate.estimate(
                recurring.read_bytes(), rec_blocks, None, rec_review
            )
            self.assertNotIn("incomplete", rec_report)
            self.assertEqual(rec_report["counts"]["dialogue_lines"], 2)

            # When 人物： or --speaker is present, ONLY that union is accepted as speakers.
            cast_script = (
                "# EP001 测试\n\n"
                "人物：林岚、Dr. Lin\n\n"
                "## EP001-SC001 内 · 档案室 · 夜\n\n"
                "林岚：门锁被人动过。\n\n"
                "Dr. Lin (quietly)：Stay back.\n\n"
                "Agent K：Clear the hall.\n"
            )
            cast_path = root / "cast.md"
            cast_path.write_text(cast_script, encoding="utf-8")

            without_extra = subprocess.run(
                [sys.executable, "-B", str(DURATION_SCRIPT), "--script", str(cast_path)],
                check=False,
                capture_output=True,
                text=True,
            )
            unresolved_report = json.loads(without_extra.stdout)
            self.assertIn("incomplete", unresolved_report)
            self.assertTrue(unresolved_report["incomplete"]["needs_human_review"])
            self.assertIn(
                "ambiguous_dialogue_or_action",
                unresolved_report["incomplete"]["issue_codes"],
            )

            with_speaker_flag = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(DURATION_SCRIPT),
                    "--script",
                    str(cast_path),
                    "--speaker",
                    "Agent K",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            resolved_report = json.loads(with_speaker_flag.stdout)
            self.assertNotIn("incomplete", resolved_report)
            self.assertEqual(resolved_report["counts"]["dialogue_lines"], 3)

    def test_auto_speaker_accepts_names_alphanumeric_roles_and_latin_phrases_with_structural_exclusions(
        self,
    ) -> None:
        valid_script = (
            "# EP001 测试\n\n"
            "## EP001-SC001 内 · 门厅 · 夜\n\n"
            "林落：到了。\n\n"
            "周显：进来说。\n\n"
            "拉姆：等等。\n\n"
            "李有才：账本在这。\n\n"
            "看门大爷：谁啊？\n\n"
            "保镖1：退后。\n\n"
            "007：收到。\n\n"
            "Agent 47：Target acquired.\n\n"
            "Agent Smith：Stay where you are.\n"
        ).encode("utf-8")
        parsed_blocks, review = duration_estimate.parse_script_blocks(valid_script)
        report = duration_estimate.estimate(valid_script, parsed_blocks, None, review)
        self.assertEqual(review["review_status"], "clean")
        self.assertNotIn("incomplete", report)
        self.assertEqual(report["counts"]["dialogue_lines"], 9)

        # Structural exclusions hold without any cast declaration.
        for label, line in (
            ("bare_number", "1：推门进去。"),
            ("bracket_prefix", "【音效：雷声】"),
            ("punct_prefix", "桌上、墙上：字迹模糊。"),
            ("overlong_prefix", "门外突然跑进来送货的老张：放门口了。"),
        ):
            with self.subTest(case=label):
                raw = (
                    "# EP001 测试\n\n## EP001-SC001 内 · 门厅 · 夜\n\n" + line + "\n"
                ).encode("utf-8")
                bad_blocks, bad_review = duration_estimate.parse_script_blocks(raw)
                bad_report = duration_estimate.estimate(raw, bad_blocks, None, bad_review)
                self.assertEqual(bad_review["review_status"], "review_required")
                self.assertIn("incomplete", bad_report)
                self.assertEqual(bad_report["counts"]["dialogue_lines"], 0)

        # With an explicit 人物： declaration, any colon-bearing prose not in the cast
        # is flagged without relying on verb blacklists.
        for label, line in (
            ("pronoun_action", "他写下两个字：军宣。"),
            ("screen_display", "手机屏幕显示：密码错误。"),
            ("wall_writing", "墙上写着：闲人免进。"),
        ):
            with self.subTest(declared_cast_case=label):
                raw = (
                    "# EP001 测试\n\n人物：林落\n\n## EP001-SC001 内 · 门厅 · 夜\n\n"
                    + line
                    + "\n"
                ).encode("utf-8")
                bad_blocks, bad_review = duration_estimate.parse_script_blocks(raw)
                bad_report = duration_estimate.estimate(raw, bad_blocks, None, bad_review)
                self.assertEqual(bad_review["review_status"], "review_required")
                self.assertIn("incomplete", bad_report)
                self.assertEqual(bad_report["counts"]["dialogue_lines"], 0)

    def test_extra_speaker_unions_while_speaker_replaces_auto_discovery(self) -> None:
        script_text = (
            "# EP001 夜班\n\n"
            "## EP001-SC001 内 · 走廊 · 夜\n\n"
            "许棠：谁在外面？\n\n"
            "周叙：别出声。\n\n"
            "门外送货的老张：放门口了。\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "rare_speaker.md"
            source.write_text(script_text, encoding="utf-8")

            # Without --extra-speaker, the 7-char one-off label with "的" is held for review.
            default_run = subprocess.run(
                [sys.executable, "-B", str(DURATION_SCRIPT), "--script", str(source)],
                check=False,
                capture_output=True,
                text=True,
            )
            default_report = json.loads(default_run.stdout)
            self.assertIn("incomplete", default_report)
            self.assertEqual(default_report["counts"]["dialogue_lines"], 2)

            # --extra-speaker unions onto auto-discovered 许棠 and 周叙.
            extra_run = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(DURATION_SCRIPT),
                    "--script",
                    str(source),
                    "--extra-speaker",
                    "门外送货的老张",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(extra_run.returncode, 0, extra_run.stderr)
            extra_report = json.loads(extra_run.stdout)
            self.assertNotIn("incomplete", extra_report)
            self.assertEqual(extra_report["counts"]["dialogue_lines"], 3)

            # --speaker alone replaces auto-discovery with an explicit whitelist.
            override_run = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(DURATION_SCRIPT),
                    "--script",
                    str(source),
                    "--speaker",
                    "门外送货的老张",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            override_report = json.loads(override_run.stdout)
            self.assertIn("incomplete", override_report)
            self.assertEqual(override_report["counts"]["dialogue_lines"], 1)

    def test_voiced_units_excludes_unicode_symbols_and_estimate_validates_target_seconds(
        self,
    ) -> None:
        self.assertEqual(duration_estimate._voiced_units("Pay $100000 now."), (0, 3))
        self.assertEqual(duration_estimate._voiced_units(" Wire €500 + $20° now! "), (0, 4))
        self.assertEqual(duration_estimate._voiced_units("付了$100元。"), (6, 0))

        raw = (
            "# EP001 Deals\n\n"
            "## EP001-SC001 内 · 办公室 · 夜\n\n"
            "Agent K：Pay $100000 now.\n"
        ).encode("utf-8")
        parsed_blocks, review = duration_estimate.parse_script_blocks(raw)
        word_only_project = {
            "format": {
                "pacing": {
                    "spoken_words_per_second": 3.0,
                    "seconds_per_action_paragraph": 2.0,
                }
            }
        }
        english_report = duration_estimate.estimate(
            raw, parsed_blocks, word_only_project, review
        )
        self.assertNotIn("untimed_speech", english_report)
        self.assertEqual(english_report["counts"]["voiced_characters"], 0)
        self.assertEqual(english_report["counts"]["voiced_words"], 3)
        self.assertEqual(english_report["seconds"], 1.0)

        for bad_target in (True, False, 0, -5, math.nan, math.inf, -math.inf):
            with self.subTest(bad_target=bad_target):
                project_with_bad = {
                    "format": {
                        "target_seconds_per_episode": bad_target,
                        "pacing": {
                            "spoken_words_per_second": 3.0,
                            "seconds_per_action_paragraph": 2.0,
                        },
                    }
                }
                by_project = duration_estimate.estimate(
                    raw, parsed_blocks, project_with_bad, review
                )
                self.assertIsNone(by_project["target_seconds"])
                self.assertNotIn("delta_seconds", by_project)

                by_arg = duration_estimate.estimate(
                    raw,
                    parsed_blocks,
                    word_only_project,
                    review,
                    target_seconds=bad_target,  # type: ignore[arg-type]
                )
                self.assertIsNone(by_arg["target_seconds"])
                self.assertNotIn("delta_seconds", by_arg)

    def test_duration_estimate_runs_cleanly_under_isolated_sys_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            screenplay = root / "剧本.md"
            screenplay.write_text(
                "# EP001\n\n"
                "## EP001-SC001 内 · 房间 · 日\n\n"
                "<!-- 待确认：这一段的转场是否保留。 -->\n\n"
                "[画面文字] 店门告示：暂停营业\n\n"
                "林落： 一二三四五六。\n\n"
                "[VO] 林落：一二三四五。\n\n"
                "Agent Smith： Stay back.\n\n"
                "他站起来，\n走到窗边，\n把窗帘拉开。\n",
                encoding="utf-8",
            )
            cmd = (
                [sys.executable, "-B", "-P", str(DURATION_SCRIPT), "--script", str(screenplay)]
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
                    str(DURATION_SCRIPT),
                    "--script",
                    str(screenplay),
                ]
            )
            completed = subprocess.run(
                cmd,
                cwd=directory,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                check=False,
                capture_output=True,
                text=True,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        report = json.loads(completed.stdout)
        self.assertNotIn("incomplete", report)
        self.assertIsNone(report["seconds"])
        self.assertEqual(report["counts"]["dialogue_lines"], 3)
        self.assertEqual(report["counts"]["action_paragraphs"], 1)
        self.assertEqual(report["counts"]["production_tag_lines"], 1)


class R4ParserAndDurationHardeningTests(unittest.TestCase):

    def test_cast_line_head_scope_emphasis_parenthetical_roles_and_placeholders(
        self,
    ) -> None:
        # Head-level cast line with colon inside emphasis, parenthetical role notes
        # containing inner separators, and trailing Chinese full stop.
        raw_head = (
            "# EP001 试音\n\n"
            "- **人物：**许棠（女主、歌手）、周薄森（副团长/教官）。\n\n"
            "## EP001-SC001 内 · 排练厅 · 夜\n\n"
            "许棠: 先把伴奏停掉。\n\n"
            "周薄森: 再来一遍。\n"
        ).encode("utf-8")
        parsed_blocks, review = duration_estimate.parse_script_blocks(raw_head)
        self.assertEqual(review["review_status"], "clean")
        self.assertEqual(
            [(b["kind"], b.get("speaker")) for b in parsed_blocks],
            [
                ("scene_heading", None),
                ("dialogue", "许棠"),
                ("dialogue", "周薄森"),
            ],
        )

        # Mid-scene ``人物：...`` after action/dialogue must NOT be treated as a
        # cast declaration header or suppressed from issues.
        raw_mid_scene = (
            "# EP001\n\n"
            "## EP001-SC001 内 · 档案室 · 夜\n\n"
            "她翻开旧登记册。\n\n"
            "人物：林岚、赵野\n\n"
            "林岚: 别动那页。\n"
        ).encode("utf-8")
        _, mid_review = duration_estimate.parse_script_blocks(raw_mid_scene)
        self.assertEqual(mid_review["review_status"], "review_required")
        self.assertGreater(mid_review["source_issue_count"], 0)

        # Placeholder cast line must not populate a bogus speaker or disable
        # automatic speaker discovery.
        for placeholder in ("【待定】", "待定", "暂无", "无", "TBD", "待补", "N/A"):
            with self.subTest(placeholder=placeholder):
                raw_placeholder = (
                    f"# EP001\n\n人物：{placeholder}\n\n"
                    "## EP001-SC001 内 · 走廊 · 日\n\n"
                    "许棠：快把门关上。\n"
                ).encode("utf-8")
                ph_blocks, ph_review = duration_estimate.parse_script_blocks(
                    raw_placeholder
                )
                self.assertEqual(ph_review["review_status"], "clean")
                report = duration_estimate.estimate(
                    raw_placeholder, ph_blocks, None, ph_review
                )
                self.assertEqual(report["counts"]["dialogue_lines"], 1)

    def test_rate_floor_float_overflow_nan_rejection_and_malformed_project_guard(
        self,
    ) -> None:
        raw = (
            "# EP001\n\n## EP001-SC001 内 · 房间 · 夜\n\n"
            "许棠：一二三四。\n\n"
            "她退后半步。\n"
        ).encode("utf-8")
        parsed_blocks, review = duration_estimate.parse_script_blocks(raw)

        # Sub-threshold, bool, non-finite rates are rejected; 0.0 action rate stays valid.
        zero_action_project = {
            "format": {
                "pacing": {
                    "spoken_characters_per_second": 4.0,
                    "seconds_per_action_paragraph": 0.0,
                }
            }
        }
        zero_action_report = duration_estimate.estimate(
            raw, parsed_blocks, zero_action_project, review
        )
        self.assertTrue(zero_action_report["rates"]["declared"])
        self.assertEqual(zero_action_report["seconds"], 1.0)

        for bad_rate in (True, False, 0, -1.0, 1e-4, 1e-308, math.nan, math.inf):
            with self.subTest(bad_rate=bad_rate):
                bad_project = {
                    "format": {
                        "pacing": {
                            "spoken_characters_per_second": bad_rate,
                            "seconds_per_action_paragraph": 2.0,
                        }
                    }
                }
                bad_report = duration_estimate.estimate(
                    raw, parsed_blocks, bad_project, review
                )
                self.assertFalse(bad_report["rates"]["declared"])
                self.assertIsNone(bad_report["seconds"])

        # Overflowing valid huge finite rate must degrade cleanly without Infinity/NaN.
        overflow_project = {
            "format": {
                "pacing": {
                    "spoken_characters_per_second": 4.0,
                    "seconds_per_action_paragraph": 1e308,
                }
            }
        }
        many_actions = (
            "# EP001\n\n## EP001-SC001 内 · 房间 · 夜\n\n"
            + "\n\n".join(f"动作第{i}拍。" for i in range(1, 12))
            + "\n"
        ).encode("utf-8")
        action_blocks, action_review = duration_estimate.parse_script_blocks(many_actions)
        overflow_report = duration_estimate.estimate(
            many_actions, action_blocks, overflow_project, action_review
        )
        self.assertIsNone(overflow_report["seconds"])
        encoded = json.dumps(overflow_report, allow_nan=False)
        self.assertNotIn("Infinity", encoded)
        self.assertNotIn("NaN", encoded)

        # Malformed nested structures in project dicts do not raise AttributeError.
        for malformed in (
            {"format": "9:16"},
            {"format": {"pacing": ["bad"]}},
            {"creator_authority": "none"},
            {"creator_authority": {"rhythm_profile": 123}},
        ):
            with self.subTest(malformed=malformed):
                safe = duration_estimate.estimate(
                    raw, parsed_blocks, malformed, review  # type: ignore[arg-type]
                )
                self.assertIsNone(safe["seconds"])

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script_path = root / "剧本.md"
            script_path.write_bytes(raw)
            bad_proj_path = root / "short-drama.json"
            for content in ("{not json", '["not-an-object"]'):
                bad_proj_path.write_text(content, encoding="utf-8")
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        str(DURATION_SCRIPT),
                        "--script",
                        str(script_path),
                        "--project",
                        str(bad_proj_path),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertNotEqual(proc.returncode, 0)

    def test_numeric_currency_tokens_cf_stripping_and_index_mode_speaker_flags(
        self,
    ) -> None:
        self.assertEqual(duration_estimate._voiced_units("$100!"), (0, 1))
        self.assertEqual(duration_estimate._voiced_units("$1,000.50!"), (0, 1))
        self.assertEqual(duration_estimate._voiced_units("24/7"), (0, 2))
        self.assertEqual(
            duration_estimate._voiced_units("Hello\u200b world.\ufeff"), (0, 2)
        )

        raw = (
            "# EP001\n\n## EP001-SC001 内 · 交易室 · 夜\n\n"
            "Alex: $100!\n\n"
            "Alex: 24/7\u200b!\n"
        ).encode("utf-8")
        word_project = {
            "format": {
                "pacing": {
                    "spoken_words_per_second": 3.0,
                    "seconds_per_action_paragraph": 2.0,
                }
            }
        }
        parsed_blocks, review = duration_estimate.parse_script_blocks(raw)
        self.assertEqual(review["review_status"], "clean")
        self.assertTrue(all("block_id" not in b and "byte_start" not in b for b in parsed_blocks))
        report = duration_estimate.estimate(raw, parsed_blocks, word_project, review)
        self.assertNotIn("untimed_speech", report)
        self.assertEqual(report["counts"]["voiced_characters"], 0)
        self.assertEqual(report["counts"]["voiced_words"], 3)
        self.assertEqual(report["seconds"], 1.0)
        self.assertEqual(report["speech_seconds"], 1.0)

        # --extra-speaker and --speaker work in --script mode via CLI.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            script_path = root / "剧本.md"
            script_path.write_text(
                "# EP001\n\n## EP001-SC001 内 · 走廊 · 夜\n\n"
                "许棠：先别开门。\n\n"
                "Guest: Wait outside.\n",
                encoding="utf-8",
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    str(DURATION_SCRIPT),
                    "--script",
                    str(script_path),
                    "--extra-speaker",
                    "Guest",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            cli_report = json.loads(proc.stdout)
            self.assertNotIn("incomplete", cli_report)
            self.assertEqual(cli_report["counts"]["dialogue_lines"], 2)


class SpokenDurationTests(unittest.TestCase):
    """The estimate parses the screenplay directly in memory via one grammar.

    It times `[VO]` and `[OS]` as speech, ignores Markdown comments, refuses to
    guess colon-bearing action prose as dialogue when a cast/speaker list is
    declared, and counts a multi-line action paragraph once.
    """

    PROJECT = {"format": {"pacing": {
        "spoken_characters_per_second": 5.0, "seconds_per_action_paragraph": 2.5}}}

    def measure(
        self,
        body: str,
        speakers: list[str] | None = None,
        project: dict[str, Any] | None = None,
        target_seconds: float | None = None,
    ) -> dict[str, Any]:
        source = (
            "# EP001\n\n## EP001-SC001 内 · 值班室 · 夜\n\n" + body
        ).encode("utf-8")
        blocks, review = duration_estimate.parse_script_blocks(
            source,
            speakers=speakers or ["葛晴", "船员"],
        )
        return duration_estimate.estimate(
            source, blocks, project or self.PROJECT, review, target_seconds
        )

    def test_an_episode_target_replaces_the_project_target(self) -> None:
        project = {"format": dict(self.PROJECT["format"], target_seconds_per_episode=2)}
        body = "葛晴推开舱门。\n\n葛晴：关窗，水进来了。\n"
        self.assertEqual(self.measure(body, project=project)["delta_seconds"], 1.7)
        report = self.measure(body, project=project, target_seconds=7.4)
        self.assertEqual(report["target_seconds"], 7.4)
        self.assertEqual(report["delta_seconds"], -3.7)

    def test_a_target_that_is_not_a_positive_number_is_refused(self) -> None:
        for value in ("0", "-5", "nan", "inf"):
            with self.subTest(value=value), self.assertRaises(SystemExit) as raised:
                duration_estimate.main(
                    ["--script", "missing.md", "--target-seconds", value]
                )
            self.assertIn("--target-seconds", str(raised.exception.code))

    def test_a_voice_over_line_is_timed_as_speech(self) -> None:
        report = self.measure("[VO] 葛晴：十二个字的台词在这里。\n")
        self.assertEqual(report["counts"]["dialogue_lines"], 1)
        self.assertEqual(report["counts"]["production_tag_lines"], 0)
        self.assertEqual(report["counts"]["dialogue_characters"], 11)

    def test_the_voiced_part_of_the_estimate_is_reported(self) -> None:
        report = self.measure("葛晴推开舱门。\n\n葛晴：关窗，水进来了。\n")
        self.assertEqual(report["seconds"], 3.7)
        self.assertEqual(report["speech_seconds"], 1.2)
        self.assertEqual(report["speech_share"], 0.32)

    def test_no_voiced_share_when_some_speech_has_no_rate(self) -> None:
        report = self.measure("葛晴推开舱门。\n\n葛晴：Close the window now.\n")
        self.assertIn("untimed_speech", report)
        self.assertNotIn("speech_share", report)

    def test_an_off_screen_line_is_timed_as_speech(self) -> None:
        report = self.measure("[OS] 船员：关窗，水进来了！\n")
        self.assertEqual(report["counts"]["dialogue_lines"], 1)
        self.assertEqual(report["counts"]["dialogue_characters"], 8)

    def test_tags_that_are_not_speech_still_carry_no_duration(self) -> None:
        report = self.measure(
            "[SFX] 远处传来一声短促汽笛。\n\n"
            "[画面文字] 票面日期：11月6日\n\n"
            "[连续性] 钥匙交到左手。\n"
        )
        self.assertEqual(report["counts"]["dialogue_lines"], 0)
        self.assertEqual(report["counts"]["production_tag_lines"], 3)

    def test_untimed_tags_are_named_next_to_the_seconds(self) -> None:
        """On-screen text holds screen time the speech and action rates never see.

        A real run estimated 73 seconds; the storyboard, holding each text card
        long enough to read, came out at 114. The estimate names what it left
        out so the gap is visible at the writing stage.
        """

        report = self.measure(
            "[SFX] 远处传来一声短促汽笛。\n\n"
            "[画面文字] 票面日期：11月6日\n\n"
            "葛晴：开门。\n"
        )
        self.assertEqual(
            report["untimed"]["tag_lines"], {"画面文字": 1, "SFX": 1}
        )
        # The whole body is read, carrier included: 票面日期11月6日.
        self.assertEqual(report["counts"]["on_screen_text_characters"], 9)
        self.assertEqual(report["seconds"], 0.4)

    def test_a_declared_reading_rate_times_on_screen_text(self) -> None:
        project = json.loads(json.dumps(self.PROJECT))
        project["format"]["pacing"]["on_screen_text_characters_per_second"] = 2.5
        report = self.measure(
            "[画面文字] 票面日期：11月6日\n\n[SFX] 汽笛。\n", project=project
        )
        self.assertEqual(report["on_screen_text_seconds"], 3.6)
        self.assertEqual(report["seconds"], 3.6)
        self.assertEqual(report["untimed"]["tag_lines"], {"SFX": 1})

    def test_displayed_words_are_never_dropped_from_screen_text(self) -> None:
        """A colon or parentheses inside on-screen text are part of what is read.

        Treating the words before a colon as a carrier name dropped 已授予 from
        a credit card, and stripping parentheses as performer notes dropped the
        notice's own detail; both under-timed text the viewer has to read.
        """

        cases = {
            "[画面文字] 已授予：演唱　导演\n": 7,
            "[画面文字] 暂停营业（设备维修，请走东门）\n": 12,
        }
        for body, expected in cases.items():
            with self.subTest(body=body):
                report = self.measure(body)
                self.assertEqual(
                    report["counts"]["on_screen_text_characters"], expected
                )

    def test_an_off_screen_line_may_carry_a_performance_cue(self) -> None:
        """`[OS] 角色（提示）：台词` uses the dialogue grammar, cue and all.

        The index used to reject it as a voice tag with no speaker while the
        estimate accepted it, so the two disagreed about the same line.
        """

        report = self.measure("[OS] 船员（隔着门喊）：关窗！\n")
        self.assertNotIn("incomplete", report)
        self.assertEqual(report["counts"]["dialogue_lines"], 1)
        self.assertEqual(report["counts"]["voiced_characters"], 2)

    def test_one_action_paragraph_is_one_paragraph_however_many_lines(self) -> None:
        """`screenplay-format.md` lets an action paragraph run several lines.

        Counting per line inflated every such paragraph by its own line count,
        at 2.5 seconds a line.
        """

        report = self.measure("他站起来，\n走到窗边，\n把窗帘拉开。\n")
        self.assertEqual(report["counts"]["action_paragraphs"], 1)
        self.assertEqual(report["seconds"], 2.5)

    def test_a_colon_line_is_never_guessed_into_dialogue(self) -> None:
        """The index checks the speaker against the roster instead of guessing.

        `screenplay-format.md` §3.2 is explicit that the tooling does not infer a
        speaker from a colon prefix. The private parser did, and turned an action
        paragraph into three characters of speech. The index refuses either
        reading and raises it for review, so nothing is billed on a guess.
        """

        report = self.measure("他在纸上写下两个字：军宣。\n")
        self.assertEqual(report["counts"]["dialogue_lines"], 0)
        self.assertEqual(report["counts"]["dialogue_characters"], 0)
        self.assertIn("incomplete", report)

    def test_a_comment_is_not_production_content(self) -> None:
        """A Markdown comment matched the dialogue grammar and billed as speech."""

        report = self.measure("<!-- 待确认：这一段的转场是否保留。 -->\n")
        self.assertEqual(report["counts"]["dialogue_lines"], 0)
        self.assertEqual(report["counts"]["dialogue_characters"], 0)
        self.assertEqual(report["counts"]["action_paragraphs"], 0)

    def test_material_the_index_could_not_classify_is_reported(self) -> None:
        """An estimate over part of a screenplay must not read as the whole.

        A `[VO]` line with no speaker is a source issue, not a block. Timing what
        is left and staying silent would report a short episode as a fact.
        """

        report = self.measure("[VO] 没有说话人的一行字\n")
        self.assertIn("incomplete", report)
        self.assertEqual(report["incomplete"]["source_issue_count"], 1)
        self.assertEqual(report["incomplete"]["index_review_status"], "review_required")

    VO_HEAVY = "[VO] 葛晴：我知道他在撒谎。\n\n葛晴：你走吧。\n"

    def with_rhythm_profile(self, status: str, ceiling: Any = 0.3) -> dict[str, Any]:
        project = json.loads(json.dumps(self.PROJECT))
        project["creator_authority"] = {
            "rhythm_profile": {"status": status, "vo_share_max": ceiling}
        }
        return project

    def test_an_accepted_vo_ceiling_is_compared_against_the_vo_share(self) -> None:
        """Eight of twelve spoken characters are [VO]: over an accepted 0.3 cap."""

        report = self.measure(
            self.VO_HEAVY, project=self.with_rhythm_profile("accepted")
        )
        self.assertEqual(report["counts"]["voiceover_characters"], 8)
        self.assertEqual(report["vo_share"]["share"], round(8 / 12, 3))
        self.assertTrue(report["vo_share"]["over_max"])

    def test_a_proposed_or_missing_profile_compares_nothing(self) -> None:
        proposed = self.measure(
            self.VO_HEAVY, project=self.with_rhythm_profile("proposed")
        )
        self.assertNotIn("vo_share", proposed)
        self.assertNotIn("vo_share", self.measure(self.VO_HEAVY))

    def test_a_ceiling_that_is_not_a_share_compares_nothing(self) -> None:
        """A hand edit can put NaN or 5 where a share belongs; neither is a cap."""

        for ceiling in (float("nan"), 5, float("inf"), -0.1):
            with self.subTest(ceiling=ceiling):
                report = self.measure(
                    self.VO_HEAVY, project=self.with_rhythm_profile("accepted", ceiling)
                )
                self.assertNotIn("vo_share", report)

    def test_an_off_screen_line_is_speech_but_not_voice_over(self) -> None:
        """[OS] is in-scene dialogue from off frame, not narration or inner voice."""

        report = self.measure(
            "[OS] 船员：关窗，水进来了！\n\n[VO] 葛晴：我知道他在撒谎。\n",
            project=self.with_rhythm_profile("accepted"),
        )
        self.assertEqual(report["counts"]["dialogue_characters"], 16)
        self.assertEqual(report["counts"]["voiceover_characters"], 8)
        self.assertEqual(report["vo_share"]["share"], 0.5)

    BILINGUAL = {"format": {"pacing": {
        "spoken_characters_per_second": 4.0, "spoken_words_per_second": 2.5,
        "seconds_per_action_paragraph": 2.0}}}

    def test_each_script_is_timed_in_its_own_speech_unit(self) -> None:
        """An English line counted letter by letter ran about three times long."""

        cases = {
            # 4 words at 2.5 words/s.
            "Mara：Don't open that door.\n": (0, 4, 1.6),
            # One word and two characters: 1 / 2.5 + 2 / 4.0.
            "葛晴：OK，走吧。\n": (2, 1, 0.9),
            # Six characters at 4.0 characters/s, exactly as before.
            "葛晴：你把本子放下。\n": (6, 0, 1.5),
            # Bare digits read as a word in an English line, per digit in Chinese.
            "Mara：Room 302, now.\n": (0, 3, 1.2),
            "葛晴：我住302号。\n": (6, 0, 1.5),
            # A decomposed accent is the same word as the precomposed one.
            "Mara：Nai\u0308ve cafe\u0301.\n": (0, 2, 0.8),
            "Mara：Naïve café.\n": (0, 2, 0.8),
        }
        for body, (characters, words, seconds) in cases.items():
            with self.subTest(body=body):
                report = self.measure(body, ["Mara", "葛晴"], self.BILINGUAL)
                self.assertNotIn("incomplete", report)
                self.assertEqual(report["counts"]["voiced_characters"], characters)
                self.assertEqual(report["counts"]["voiced_words"], words)
                self.assertEqual(report["seconds"], seconds)
                self.assertNotIn("untimed_speech", report)

    def test_speech_in_an_undeclared_unit_is_named_not_borrowed(self) -> None:
        """A character rate must not time English words, and the gap is shown."""

        report = self.measure("Mara：Don't open that door.\n\n葛晴：走吧。\n", ["Mara", "葛晴"])
        self.assertEqual(report["seconds"], 0.4)
        self.assertEqual(report["untimed_speech"]["counts"], {"voiced_words": 4})

        english_only = {"format": {"pacing": {
            "spoken_words_per_second": 2.5, "seconds_per_action_paragraph": 2.0}}}
        report = self.measure("Mara：Don't open that door.\n", ["Mara"], english_only)
        self.assertTrue(report["rates"]["declared"])
        self.assertEqual(report["seconds"], 1.6)

    def test_out_of_range_block_spans_are_reported_as_unreadable(self) -> None:
        """A block span that does not fit the screenplay bytes is reported, not guessed."""

        bad_blocks = [
            {
                "record_type": "block",
                "block_id": "BLK-0001",
                "kind": "dialogue",
                "byte_start": 0,
                "byte_end": 9999,
            }
        ]
        report = duration_estimate.estimate(b"short", bad_blocks, self.PROJECT)
        self.assertIn("incomplete", report)
        self.assertEqual(report["incomplete"]["unreadable_blocks"], ["BLK-0001"])


if __name__ == "__main__":
    unittest.main()
