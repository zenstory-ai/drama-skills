"""Core checker and dashboard readers: exact grammar for fields, reminders for judgement.

Each case starts from the shipped creator-first episode, which passes the full
check, and changes one thing a creator plausibly writes.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EPISODE = ROOT / "examples/creator-first/EP001"
SCRIPTS = ROOT / "skills/short-drama/scripts"
APP = ROOT / "skills/short-drama/assets/dashboard/app.js"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = _load("regex_gates_check", "creator_markdown_check.py")
project_tool = _load("regex_gates_project_tool", "project_tool.py")

GROUP = """
## GROUP-EP001-02 · 榜单到大笑
- 成员：MOTION-EP001-014、MOTION-EP001-015
- 时长：6s
- 理由：同场连续。

### 可复制提示词
> 镜头1：榜单停在榜首。镜头2：江晨仰头大笑。
"""


class EpisodeCase(unittest.TestCase):
    def setUp(self) -> None:
        self._directory = tempfile.TemporaryDirectory()
        self.project = Path(self._directory.name)
        self.episode = self.project / "剧集/EP001"
        shutil.copytree(EPISODE, self.episode)

    def tearDown(self) -> None:
        self._directory.cleanup()

    def edit(self, name: str, old: str, new: str) -> None:
        path = self.episode / name
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    def append(self, name: str, text: str) -> None:
        path = self.episode / name
        path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")

    def result(self):
        return check.validate_episode_with_warnings(self.episode, self.project)


class ScreenNameTests(EpisodeCase):
    def test_a_one_character_screen_name_is_a_reminder_not_a_block(self) -> None:
        self.edit("视觉设定.md", "- 提示词名称：Jiangchen", "- 提示词名称：K")
        result = self.result()
        self.assertEqual(result.errors, [])
        self.assertTrue(any("「K」" in warning for warning in result.warnings), result.warnings)


class SourceSceneTests(EpisodeCase):
    def test_a_scene_named_in_a_note_after_the_source_is_not_carried(self) -> None:
        self.edit(
            "分镜.md",
            "## SHOT-EP001-014 · 榜首八千\n\n- 来源：EP001-SC002",
            "## SHOT-EP001-014 · 榜首八千\n\n- 来源：EP001-SC002，紧接 EP001-SC001 的争吵",
        )
        self.append("视频提示词.md", GROUP)
        self.assertEqual(self.result().errors, [])

    def test_scenes_listed_at_the_start_are_all_carried(self) -> None:
        sources = check._shot_sources(
            "EP001-SC001、EP001-SC002「转场」",
            "SHOT-X",
            frozenset({"EP001-SC001", "EP001-SC002"}),
            [],
        )
        self.assertEqual(sources, ["EP001-SC001", "EP001-SC002"])


class DurationTests(EpisodeCase):
    def test_written_forms_read_and_others_do_not_guess(self) -> None:
        for value, seconds in (
            ("4s", 4.0), ("4 秒", 4.0), ("4秒", 4.0), ("3.5s", 3.5), ("4", 4.0),
            ("4s（含半拍停顿）", 4.0), ("1分05秒", None), ("0:05", None), ("3-5s", None),
            ("待定", None),
        ):
            with self.subTest(value=value):
                self.assertEqual(check._declared_seconds(value), seconds)

    def test_a_duration_in_another_form_is_reported_not_misread(self) -> None:
        self.edit(
            "分镜.md",
            "## SHOT-EP001-001 · 攥紧的茶杯\n\n- 来源：EP001-SC001\n- 时长：3s",
            "## SHOT-EP001-001 · 攥紧的茶杯\n\n- 来源：EP001-SC001\n- 时长：0分03秒",
        )
        errors = self.result().errors
        self.assertTrue(
            any(e.startswith("SHOT-EP001-001: 时长读不出秒数") for e in errors), errors
        )
        self.assertFalse(any("不一致" in e for e in errors), errors)

    def test_a_pending_duration_is_not_a_format_error(self) -> None:
        self.assertFalse(check._unreadable_seconds("待定"))


class NoneValueTests(EpisodeCase):
    def test_halfwidth_brackets_read_like_fullwidth(self) -> None:
        self.edit(
            "视频提示词.md",
            "- 分镜：SHOT-EP001-001\n- 时长：3s\n- 生成方式：文生视频\n- 输入参考图：无（文生视频）。",
            "- 分镜：SHOT-EP001-001\n- 时长：3s\n- 生成方式：文生视频\n- 输入参考图：无(文生视频)。",
        )
        self.assertEqual(self.result().errors, [])


class SlotPunctuationTests(unittest.TestCase):
    def errors_for(self, value: str) -> list[str]:
        errors: list[str] = []
        check._references(value, "SHOT-X", None, errors)
        return errors

    def test_halfwidth_order_bracket_names_the_fix(self) -> None:
        errors = self.errors_for(
            "REF-A(顺序:1)· 输入/a.png《a》（用途：外貌；控制：脸；不得控制：衣服）"
        )
        self.assertTrue(any("全角括号和全角冒号" in error for error in errors), errors)

    def test_missing_space_after_the_dot_names_the_fix(self) -> None:
        errors = self.errors_for(
            "REF-A（顺序：1）·输入/a.png《a》（用途：外貌；控制：脸；不得控制：衣服）"
        )
        self.assertTrue(any("一个空格" in error for error in errors), errors)

    def test_the_exact_grammar_still_passes(self) -> None:
        self.assertEqual(
            self.errors_for(
                "REF-A（顺序：1）· 输入/a.png《a》（用途：外貌；控制：脸；不得控制：衣服）"
            ),
            [],
        )


class HeadingTests(EpisodeCase):
    def test_an_id_glued_to_its_title_is_named_not_split(self) -> None:
        self.edit("分镜.md", "## SHOT-EP001-001 · 攥紧的茶杯", "## SHOT-EP001-001攥紧的茶杯")
        errors = self.result().errors
        self.assertTrue(any("标题里的 ID 后面要空一格" in e for e in errors), errors)
        self.assertFalse(any("ID 重复" in e for e in errors), errors)
        self.assertNotIn("SHOT-EP001-", check._sections("## SHOT-EP001-001镜头 · x\n", "SHOT"))


class FieldLineTests(EpisodeCase):
    def test_a_known_field_with_a_bracketed_key_is_named(self) -> None:
        self.edit(
            "分镜.md",
            "## SHOT-EP001-001 · 攥紧的茶杯\n\n- 来源：EP001-SC001",
            "## SHOT-EP001-001 · 攥紧的茶杯\n\n- 来源（剧本）：EP001-SC001",
        )
        errors = self.result().errors
        self.assertTrue(any("字段名「来源」后面不能带括注" in e for e in errors), errors)

    def test_a_bracketed_speaker_bullet_is_prose(self) -> None:
        errors: list[str] = []
        check._fields("## SHOT-X · x\n- 声音：\n  - 林晚（OS）：你好\n", owner="SHOT-X", errors=errors)
        self.assertEqual(errors, [])


class CopyableHeadingTests(unittest.TestCase):
    def test_a_heading_with_regex_characters_is_matched_literally(self) -> None:
        section = "## X · x\n### 首帧提示词X\n> body\n"
        self.assertIsNone(check._copyable_prompt(section, heading="首帧提示词."))
        self.assertEqual(check._copyable_prompt(section, heading="首帧提示词X"), "body")


class FindingSubjectTests(unittest.TestCase):
    def test_owner_and_named_entries_are_read_from_the_id_grammar(self) -> None:
        finding = "GROUP-EP001-02: MOTION-EP001-001 已属于 GROUP-EP001-01，一个镜头只能进一个合生分组"
        self.assertEqual(check.finding_owner(finding), "GROUP-EP001-02")
        self.assertEqual(
            check.finding_subjects(finding),
            {"GROUP-EP001-02", "MOTION-EP001-001", "GROUP-EP001-01"},
        )
        self.assertEqual(check.finding_subjects("分镜.md: 没有 SHOT 条目"), {"分镜.md"})


class LanguageTagTests(unittest.TestCase):
    def test_language_names_are_not_tags(self) -> None:
        for value in ("Chinese", "Mandarin", "english"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    project_tool.normalize_language_tag(value, field="language")


views = _load("regex_gates_views", "creator_views.py")


class ReviewVerdictTests(unittest.TestCase):
    def test_tone_and_kind_come_from_the_value_not_the_sentence(self) -> None:
        for verdict, tone, kind in (
            ("REJECT", "bad", "redo"),
            ("PROVISIONAL", "warn", "recheck"),
            ("PASS", "ok", "continue"),
            ("不可以继续，需补两场", "warn", ""),
            ("不需要重做", "warn", ""),
        ):
            with self.subTest(verdict=verdict):
                parsed = views.parse_review(f"# EP001 审查\n- 结论：{verdict}\n")
                self.assertEqual((parsed["verdictTone"], parsed["verdictKind"]), (tone, kind))


class CutListTimeTests(unittest.TestCase):
    def test_a_malformed_time_does_not_break_the_cut_list(self) -> None:
        self.assertIsNone(views.WINDOW_RE.match("0.5.1-2"))
        self.assertEqual(views.WINDOW_RE.match("0.5-2").groups(), ("0.5", "2"))


@unittest.skipUnless(shutil.which("node"), "node is required to exercise app.js")
class DashboardScriptTests(unittest.TestCase):
    def run_app(self, body: str) -> object:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "snippet.js"
            path.write_text(
                f"const logic = require({json.dumps(str(APP))});\n{body}", encoding="utf-8"
            )
            completed = subprocess.run(
                ["node", str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout)

    def test_a_four_space_fence_is_not_a_fence(self) -> None:
        offsets = self.run_app(
            "process.stdout.write(JSON.stringify(["
            "logic.findHeadingOffset('    ```\\n## SHOT-1 · x\\n', 'SHOT-1'),"
            "logic.findHeadingOffset('   ```\\n## SHOT-1 · x\\n', 'SHOT-1')]));"
        )
        self.assertEqual(offsets, [8, -1])

    def test_next_step_reads_the_verdict_kind_not_the_label(self) -> None:
        row = {
            "id": "EP001", "has": {"review": True}, "review": {"must": 0}, "must": [],
            "reviewTone": "bad", "reviewLabel": "不需要重做，改两处", "reviewKind": "revise",
        }
        text = self.run_app(
            f"process.stdout.write(JSON.stringify(logic.nextFor({json.dumps(row, ensure_ascii=False)}).text));"
        )
        self.assertEqual(text, "按审查意见修改这一集")


if __name__ == "__main__":
    unittest.main()
