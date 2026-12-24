"""Edges of the shared parsers that a reader got wrong before the 0.14.0 release.

Each case is an input a creator can write; every reader that parses it must give
the same result, and the shared helper must read it the documented way.
"""

from __future__ import annotations

import importlib.util
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

SUITE = Path(__file__).resolve().parents[1]
EPISODE = SUITE / "examples/creator-first/EP001"


def _load(module_name: str, relative_path: str) -> Any:
    spec = importlib.util.spec_from_file_location(module_name, SUITE / relative_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


check = _load("edges_check", "skills/short-drama/scripts/creator_markdown_check.py")
views = _load("edges_views", "skills/short-drama/scripts/creator_views.py")
estimate = _load("edges_estimate", "skills/short-drama-write/scripts/duration_estimate.py")
edit = _load("edges_edit", "skills/short-drama-edit/scripts/edit_tool.py")
novel = _load("edges_novel", "skills/short-drama-novel-analyze/scripts/novel_index.py")
production = _load("edges_production", "skills/short-drama-produce/scripts/production_tool.py")
adapters = _load("edges_adapters", "skills/short-drama-produce/scripts/provider_adapters.py")


class ScreenplayFenceTests(unittest.TestCase):
    def test_a_fenced_heading_is_not_a_scene_in_any_reader(self) -> None:
        screenplay = (
            "# EP001 · 测\n\n## EP001-SC001 内 · 室 · 夜\n\n林晚：你好。\n\n"
            "```text\n## 示例\n林晚：示例台词。\n```\n"
        )
        script = views.parse_screenplay(screenplay)
        self.assertEqual(len(script["scenes"]), 1)
        self.assertEqual(
            [block["text"] for block in script["scenes"][0]["blocks"]], ["你好。"]
        )
        _, paragraphs = check.screenplay_paragraphs(screenplay)
        self.assertEqual(paragraphs, ["林晚：你好。"])

    def test_inline_triple_backticks_do_not_open_a_fence(self) -> None:
        screenplay = (
            "# EP001 · 测\n\n## EP001-SC001 内 · 室 · 夜\n\n```code``` 提示\n\n林晚：你好。\n"
        )
        self.assertIsNone(check.fence_open("```code``` 提示"))
        self.assertIsNone(estimate._fence_open("```code``` 提示"))
        _, paragraphs = check.screenplay_paragraphs(screenplay)
        self.assertIn("林晚：你好。", paragraphs)
        script = views.parse_screenplay(screenplay)
        self.assertIn("你好。", [block["text"] for block in script["scenes"][0]["blocks"]])


class CrlfChapterTests(unittest.TestCase):
    def test_untitled_english_chapters_read_with_crlf_line_ends(self) -> None:
        lines = ["Chapter 1\r", "Hello.\r", "Chapter 2\r", "World.\r", ""]
        headings, _ = novel.find_heading_lines(lines)
        self.assertEqual([heading["number"] for heading in headings], [1, 2])
        self.assertEqual([heading["line_index"] for heading in headings], [0, 2])


class DeliverySpecEdgeTests(unittest.TestCase):
    CASES = (
        ("交付响度", "-16 LUFS，真峰 -1.0 dBTP上限", {"lufs": -16.0, "true_peak": -1.0}),
        ("交付响度", "真峰 -1.0 dBTP上限，-16 LUFS响度", {"lufs": -16.0, "true_peak": -1.0}),
        ("交付响度", "-16 ± 1 LUFS", {"lufs": -16.0}),
        ("交付响度", "-14 LUFS（平台建议 -16）", {"lufs": -14.0}),
        ("颗粒", "无（数字清晰风格）", {"grain": None}),
        ("字幕", "无（默片）", {"burn": False}),
        ("接镜匹配", "关（每镜独立调色）", {"shot_match": False}),
        ("接镜匹配", "不做", {"shot_match": False}),
        ("接镜匹配", "不需要。", {"shot_match": False}),
        ("接镜匹配", "开启，同场", {"shot_match": True}),
        ("画幅与帧率", "1080X1920 · 24fps", {"frame": (1080, 1920), "fps": 24.0}),
        ("成片目标时长", "约 1:30", {"target": 90.0}),
    )

    def test_edit_tool_and_dashboard_read_the_same_values(self) -> None:
        for name, value, expected in self.CASES:
            with self.subTest(field=name, value=value):
                self.assertEqual(edit.read_delivery_field(name, value), expected)
                self.assertEqual(views.read_delivery_field(name, value), expected)

    def test_an_unreadable_shot_match_is_refused_not_left_on(self) -> None:
        for reader in (edit, views):
            with self.subTest(reader=reader.__name__), self.assertRaises(ValueError):
                reader.read_delivery_field("接镜匹配", "看情况")
        self.assertTrue(views._delivery([])["shot_match"])
        self.assertIsNone(views._delivery(["- 接镜匹配：看情况"])["shot_match"])

    def test_zero_size_or_rate_is_refused(self) -> None:
        for value in ("00×00 · 24fps", "1080×1920 · 0fps"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                edit.read_delivery_field("画幅与帧率", value)


class SourceSceneTests(unittest.TestCase):
    CASES = (
        ("EP001-SC002（紧接 EP001-SC001 的争吵）", ("EP001-SC002",)),
        ("EP001-SC001、EP001-SC002 交叉剪", ("EP001-SC001", "EP001-SC002")),
        ("延续 EP001-SC001 的争吵", ()),
    )

    def test_only_the_leading_scene_ids_are_sources_in_every_reader(self) -> None:
        for value, expected in self.CASES:
            with self.subTest(value=value):
                errors: list[str] = []
                checked = check._shot_sources(value, "SHOT-X", None, errors)
                self.assertEqual(tuple(checked), expected)
                self.assertEqual(bool(errors), not expected)
                self.assertEqual(edit._shot_scenes("SHOT-X", {"SHOT-X": value}), expected)
                board = views.parse_storyboard(
                    f"# EP001 · 分镜\n\n## SHOT-X · 测\n- 来源：{value}\n"
                )
                self.assertEqual(board["shots"][0]["scene"], expected[0] if expected else "")


class NoneAndPendingEdgeTests(unittest.TestCase):
    def test_no_external_reference_accepts_balanced_nested_notes(self) -> None:
        for value, expected in (
            ("无（许棠人物图（IMG-001））", True),
            ("无外部参考（风格自由）；按文字出图", True),
            ("无（a）（b）", False),
            ("无外部参考abc", False),
        ):
            with self.subTest(value=value):
                self.assertEqual(check.is_no_external_reference(value), expected)
                self.assertEqual(production.is_no_external_reference(value), expected)

    def test_space_before_the_pending_list_reads_like_none(self) -> None:
        value = "REF-A（顺序：1）· 输入/a.png《a》（用途：外貌；控制：脸；不得控制：衣服） ；待补参考图：场景图"
        self.assertTrue(check._has_pending_references(value))
        self.assertEqual(
            check.strip_pending_suffix(value),
            "REF-A（顺序：1）· 输入/a.png《a》（用途：外貌；控制：脸；不得控制：衣服）",
        )
        errors: list[str] = []
        check._references(value, "SHOT-X", None, errors)
        self.assertEqual(errors, [])

    def test_a_group_note_that_is_not_text_to_video_is_refused_by_both(self) -> None:
        with self.assertRaises(ValueError):
            production._markdown_reference_bindings_with_purpose(
                "## GROUP-X · x\n- 输入参考图：无（由分镜承接）\n", field_name="输入参考图"
            )
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            episode = project / "剧集/EP001"
            shutil.copytree(EPISODE, episode)
            video = episode / "视频提示词.md"
            sections = check._sections(video.read_text(encoding="utf-8"), "MOTION")
            first = check._copyable_prompt(sections["MOTION-EP001-001"])
            second = check._copyable_prompt(sections["MOTION-EP001-002"])
            seconds = sum(
                check._declared_seconds(
                    check._plain(check._fields(sections[motion], owner=motion, errors=[])["时长"])
                )
                or 0
                for motion in ("MOTION-EP001-001", "MOTION-EP001-002")
            )
            group = (
                "\n## GROUP-EP001-01 · 茶杯到双人\n"
                "- 成员：MOTION-EP001-001、MOTION-EP001-002\n"
                f"- 时长：{seconds:g}s\n"
                "- 输入参考图：{input}\n"
                "- 理由：同场连续。\n\n### 可复制提示词\n"
                f"> 镜头1：{first} 镜头2：{second}\n"
            )
            base = video.read_text(encoding="utf-8")
            video.write_text(base + group.format(input="无"), encoding="utf-8")
            self.assertEqual(check.validate_episode(episode, project), [])
            video.write_text(base + group.format(input="无（由分镜承接）"), encoding="utf-8")
            self.assertTrue(
                any(
                    "GROUP-EP001-01" in error and "分组输入参考图" in error
                    for error in check.validate_episode(episode, project)
                )
            )


class AudioSlotTests(unittest.TestCase):
    GOOD = "REF-V1（顺序：1）· a.wav《声1》（用途：音色；角色：林晚；控制：音色；不得控制：台词）"

    def bindings(self, value: str) -> Any:
        return production._markdown_audio_bindings(f"## MOTION-X · x\n- 参考音频：{value}\n")

    def test_the_error_points_at_the_slot_that_is_wrong(self) -> None:
        second = "REF-V2（顺序：2）· b.txt《声2》（用途：音色；角色：陈默；控制：音色；不得控制：台词）"
        with self.assertRaisesRegex(ValueError, "supported image or audio extension"):
            self.bindings(f"{self.GOOD}；{second}")

    def test_purpose_must_be_voice_in_production_and_checker(self) -> None:
        value = self.GOOD.replace("用途：音色", "用途：外貌")
        with self.assertRaisesRegex(ValueError, "用途 must be 音色"):
            self.bindings(value)
        self.assertEqual(len(self.bindings(self.GOOD)), 1)


class ErrorDetailTests(unittest.TestCase):
    SHOWN = (
        "ratio must be 9/16 or 16:9",
        "rate limit 10/min",
        "HTTP/1.1 503 Service Unavailable",
        "use either both width/height or size",
    )
    HIDDEN = (
        "error at /etc/passwd",
        "file /opt/app/secret.txt missing",
        "see C:\\secret\\a.png",
        "see C:/secret/a.png",
        "share \\\\fileserver\\share\\key is gone",
        "fetch https://api.example/v1 failed",
        "token at ~/keys/a",
        'path="/var/x"',
        "cannot read “/private/project/secret.txt”",
        "cannot read `/srv/app/key.pem`",
        "Authorization: Bearer abcdef",
    )

    def test_both_readers_hide_locations_and_keep_ordinary_slashes(self) -> None:
        for value in self.SHOWN:
            with self.subTest(value=value):
                self.assertEqual(adapters._safe_detail(value), value)
                self.assertEqual(production._safe_error_detail(value), value)
        for value in self.HIDDEN:
            with self.subTest(value=value):
                self.assertIsNone(adapters._safe_detail(value))
                self.assertIsNone(production._safe_error_detail(value))


class PromptExpansionModeTests(unittest.TestCase):
    def job(self, **parameters: object) -> dict[str, object]:
        return {
            "modality": "video",
            "prompt": "slow push in",
            "references": [],
            "outputs": ["剧集/EP001/制作成果/video/shot.mp4"],
            "parameters": {"duration": 6, "ratio": "9:16", "resolution": "768P", **parameters},
        }

    def test_max_models_send_it_under_extra(self) -> None:
        for model in ("MiniMax-H3-Max", "MiniMax-H3-Max-Turbo"):
            with self.subTest(model=model):
                payload = adapters.compile_minimax_h3_payload(
                    self.job(prompt_expansion_mode="disabled"), model=model
                )
                self.assertEqual(payload["extra"], {"prompt_expansion_mode": "disabled"})
        self.assertNotIn("extra", adapters.compile_minimax_h3_payload(self.job(), model="MiniMax-H3"))

    def test_other_models_and_unknown_values_are_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "only accepted by"):
            adapters.compile_minimax_h3_payload(
                self.job(prompt_expansion_mode="disabled"), model="MiniMax-H3"
            )
        with self.assertRaisesRegex(ValueError, "must be one of"):
            adapters.compile_minimax_h3_payload(
                self.job(prompt_expansion_mode="off"), model="MiniMax-H3-Max"
            )


if __name__ == "__main__":
    unittest.main()
