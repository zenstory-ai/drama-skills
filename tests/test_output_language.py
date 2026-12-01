import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any

SUITE = Path(__file__).resolve().parents[1]
SCRIPT = SUITE / "skills/short-drama/scripts/project_tool.py"
SPEC = importlib.util.spec_from_file_location("short_drama_project_tool", SCRIPT)
assert SPEC and SPEC.loader
project_tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(project_tool)

CORE = SUITE / "skills/short-drama"


class LanguageTagTests(unittest.TestCase):
    def test_well_formed_tags_are_accepted_and_trimmed(self) -> None:
        for value, expected in (
            ("zh-CN", "zh-CN"),
            (" en ", "en"),
            ("ko", "ko"),
            ("zh-Hant-TW", "zh-Hant-TW"),
        ):
            with self.subTest(value=value):
                self.assertEqual(
                    project_tool.normalize_language_tag(value, field="language"),
                    expected,
                )

    def test_malformed_tag_is_refused_at_init_not_at_use(self) -> None:
        # Nothing downstream re-checks this value, so a bad tag would otherwise
        # propagate into every artifact that claims to follow it.
        for value in ("", "   ", "zh_CN", "中文", "e", "en--US", "Chinese", "Mandarin"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    project_tool.normalize_language_tag(value, field="language")


class ProjectLanguageTests(unittest.TestCase):
    def initialize(self, **kwargs: str) -> tuple[Path, dict[str, Any]]:
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        root = Path(directory) / "project"
        options: dict[str, str] = {
            "title": "测试项目",
            "language": "zh-CN",
            "aspect_ratio": "9:16",
        }
        options.update(kwargs)
        result = project_tool.initialize_project(root, suite_root=CORE, **options)
        return root, result["project"]

    def test_defaults_split_creator_language_from_prompt_language(self) -> None:
        _, project = self.initialize()
        self.assertEqual(project["language"], "zh-CN")
        self.assertEqual(project["format"]["prompt_language"], "en")

    def test_prompt_language_can_follow_the_project_language_on_request(self) -> None:
        _, project = self.initialize(prompt_language="zh-CN")
        self.assertEqual(project["format"]["prompt_language"], "zh-CN")
        self.assertEqual(project["language"], "zh-CN")

    def test_video_prompt_language_follows_the_target_model_profile(self) -> None:
        root, project = self.initialize(prompt_language="en")
        project["creator_authority"]["production_profile"] = {
            "status": "accepted",
            "choices": {"video_prompt_language": "zh-CN"},
        }
        project_tool.atomic_json(root / project_tool.PROJECT_FILE, project)
        status = project_tool.project_status(root)
        self.assertEqual(status["prompt_language"], "en")
        self.assertEqual(status["video_prompt_language"], "zh-CN")

    def test_status_exposes_prompt_facing_video_model_choices(self) -> None:
        root, project = self.initialize(prompt_language="en")
        choices = {
            "target_video_model": "minimax-h3",
            "video_prompt_dialect": "minimax-h3",
            "video_prompt_language": "en",
            "native_duration_seconds": {"min": 4, "max": 15},
            "supported_generation_modes": ["text", "reference"],
            "audio_generation": "same_pass",
        }
        project["creator_authority"]["production_profile"] = {
            "status": "accepted",
            "choices": choices,
        }
        project_tool.atomic_json(root / project_tool.PROJECT_FILE, project)
        self.assertEqual(
            project_tool.project_status(root)["video_model_profile"], choices
        )

        project["creator_authority"]["production_profile"]["status"] = "unset"
        project_tool.atomic_json(root / project_tool.PROJECT_FILE, project)
        self.assertEqual(
            project_tool.project_status(root)["video_model_profile"], {}
        )

    def test_video_prompt_language_falls_back_to_general_prompt_language(self) -> None:
        root, _ = self.initialize(prompt_language="ko")
        self.assertEqual(project_tool.project_status(root)["video_prompt_language"], "ko")

    def test_creator_language_change_does_not_move_prompt_language(self) -> None:
        # The two fields address different audiences. Writing a project in
        # Korean must not silently change what generators are asked to render.
        _, project = self.initialize(language="ko")
        self.assertEqual(project["language"], "ko")
        self.assertEqual(project["format"]["prompt_language"], "en")

    def test_malformed_language_refuses_initialization(self) -> None:
        for kwargs in ({"language": "zh_CN"}, {"prompt_language": ""}):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    self.initialize(**kwargs)

    def test_status_reports_both_languages_so_skills_stop_guessing(self) -> None:
        root, _ = self.initialize(language="ja", prompt_language="en")
        status = project_tool.project_status(root)
        self.assertEqual(status["language"], "ja")
        self.assertEqual(status["prompt_language"], "en")

    def test_status_falls_back_for_projects_created_before_the_field(self) -> None:
        root, _ = self.initialize()
        project_path = root / project_tool.PROJECT_FILE
        project = json.loads(project_path.read_text(encoding="utf-8"))
        del project["format"]["prompt_language"]
        project_path.write_text(
            json.dumps(project, ensure_ascii=False), encoding="utf-8"
        )

        status = project_tool.project_status(root)
        self.assertEqual(
            status["prompt_language"], project_tool.DEFAULT_PROMPT_LANGUAGE
        )


class TemplateTests(unittest.TestCase):
    def test_template_ships_the_documented_default(self) -> None:
        template = json.loads(
            (CORE / "assets/project-template/short-drama.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(template["schema_version"], "1.0.0")
        self.assertEqual(template["language"], "zh-CN")
        self.assertEqual(template["format"]["prompt_language"], "en")


CHECKER_SCRIPT = SUITE / "skills/short-drama/scripts/creator_markdown_check.py"
CHECKER_SPEC = importlib.util.spec_from_file_location(
    "short_drama_creator_markdown_check", CHECKER_SCRIPT
)
assert CHECKER_SPEC and CHECKER_SPEC.loader
checker = importlib.util.module_from_spec(CHECKER_SPEC)
CHECKER_SPEC.loader.exec_module(checker)


class CheckerLanguageAndDialogueTests(unittest.TestCase):
    def _write_episode(
        self,
        root: Path,
        *,
        prompt_language: str,
        character_name: str,
        prompt_text: str,
        declare_in_basis: bool = True,
    ) -> Path:
        project_tool.initialize_project(
            root,
            suite_root=CORE,
            title="Language Check",
            language="en",
            prompt_language=prompt_language,
            aspect_ratio="9:16",
        )
        ep = root / "剧集/EP001"
        ep.mkdir(parents=True)
        (ep / "剧本.md").write_text(
            "# EP001 · Night Watch\n\n"
            "## EP001-SC001 外 · Pier · 夜\n\n"
            f"{character_name}： Stay right there.\n",
            encoding="utf-8",
        )
        (ep / "视觉设定.md").write_text(
            "# EP001 视觉设定\n"
            "- 制作形态：真人写实。\n"
            "- 时代背景：当下。\n\n"
            f"## 人物 · {character_name}\n"
            "- 外观特征：dark wool coat, calm gaze。\n\n"
            "## 地点 · Pier\n"
            "- 外观特征：wet wooden pier under fog lamps。\n",
            encoding="utf-8",
        )
        basis = (
            f"《视觉设定.md》·人物「{character_name}」（控制：外貌、服装）；地点「Pier」（控制：空间）"
            if declare_in_basis
            else "《视觉设定.md》·地点「Pier」（控制：空间）"
        )
        (ep / "分镜.md").write_text(
            "# EP001 分镜\n\n"
            "## SHOT-EP001-001 · Stand Still\n"
            "- 来源：EP001-SC001\n"
            "- 时长：3 秒\n"
            "- 目的：立住人物对峙\n"
            "- 景别/机位：近景 · 平视\n"
            "- 运镜：固定\n"
            "- 起点：人物站在码头灯下\n"
            "- 动作：目光锁定前方\n"
            "- 终点：嘴角绷紧\n"
            f"- 声音：{character_name}：「Stay right there.」\n"
            "- 画面文字：无\n"
            f"- 出场设定：{basis}\n"
            "- 图片提示词项：无\n"
            "- 输入参考图：无（纯文生视频）\n\n"
            "### 首帧提示词\n"
            f"> {prompt_text}\n",
            encoding="utf-8",
        )
        return ep

    def test_english_character_heading_passes_without_designator_in_english_prompts(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "en_project"
            ep = self._write_episode(
                root,
                prompt_language="en",
                character_name="Elena Vance",
                prompt_text="9:16 vertical still, Elena Vance stands on the wet wooden Pier in a dark wool coat.",
            )
            self.assertEqual(
                checker.validate_episode(ep, root, partial=True), []
            )

    def test_cross_language_character_headings_emit_soft_warning_without_blocking(self) -> None:
        cases = (
            (
                "zh_name_in_en_prompt",
                "en",
                "陈予安",
                "9:16 vertical still, a figure stands on the wet wooden pier.",
            ),
            (
                "en_name_in_zh_prompt",
                "zh-CN",
                "Elena Vance",
                "9:16 竖屏静帧，码头雾灯下穿深色呢大衣的女子驻足凝视。",
            ),
        )
        for label, prompt_lang, name, prompt_text in cases:
            with self.subTest(case=label):
                with tempfile.TemporaryDirectory() as directory:
                    root = Path(directory) / label
                    ep = self._write_episode(
                        root,
                        prompt_language=prompt_lang,
                        character_name=name,
                        prompt_text=prompt_text,
                    )
                    result = checker.validate_episode_with_warnings(
                        ep, root, partial=True
                    )
                    self.assertEqual(result.errors, [])
                    self.assertTrue(
                        any(
                            f"人物「{name}」缺少提示词名称" in warn
                            for warn in result.warnings
                        ),
                        result.warnings,
                    )

    def test_fullwidth_colon_allows_optional_horizontal_whitespace_in_dialogue(
        self,
    ) -> None:
        screenplay = (
            "# EP001 · Test\n\n"
            "## EP001-SC001 内 · 走廊 · 夜\n\n"
            "Elena Vance： 站在那别动。\n\n"
            "陈予安（压低声音）：\t别回头。\n\n"
            "[VO] Elena Vance (whisper)： 我们来晚了。\n"
        )
        speakers = checker._screenplay_dialogue(screenplay)
        self.assertEqual(speakers, {"Elena Vance", "陈予安"})
        english = checker.SCREENPLAY_DIALOGUE_RE.fullmatch(
            "Elena Vance： Stay right there."
        )
        self.assertIsNotNone(english)
        assert english is not None
        self.assertEqual(
            (english.group("speaker"), english.group("text")),
            ("Elena Vance", "Stay right there."),
        )


if __name__ == "__main__":
    unittest.main()
