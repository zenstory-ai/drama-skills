"""One grammar, four readers: the checker, production, the dashboard and the edit tool.

Every case feeds the same text to each reader that parses it and asserts they
reach the same verdict. A reader that accepts what another rejects lets a
document pass one stage and fail the next.
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from typing import Any

SUITE = Path(__file__).resolve().parents[1]
EXAMPLE = SUITE / "examples/creator-first/EP001"


def _load(module_name: str, relative_path: str) -> Any:
    spec = importlib.util.spec_from_file_location(module_name, SUITE / relative_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


check = _load("grammar_check", "skills/short-drama/scripts/creator_markdown_check.py")
views = _load("grammar_views", "skills/short-drama/scripts/creator_views.py")
production = _load("grammar_production", "skills/short-drama-produce/scripts/production_tool.py")
edit = _load("grammar_edit", "skills/short-drama-edit/scripts/edit_tool.py")

SCOPE = "用途：外貌；控制：脸；不得控制：衣服"


def checker_accepts(value: str) -> bool:
    errors: list[str] = []
    check._references(value, "SHOT-X", None, errors)
    return not errors


def production_accepts(value: str) -> bool:
    try:
        production._markdown_reference_bindings_with_purpose(
            f"## SHOT-X · x\n- 输入参考图：{value}\n", field_name="输入参考图"
        )
    except ValueError:
        return False
    return True


class ReferenceDeclarationTests(unittest.TestCase):
    CASES = (
        ("fullwidth", f"REF-A（顺序：1）· 输入/a.png《a》（{SCOPE}）", True),
        ("halfwidth", "REF-A(顺序:1)· 输入/a.png《a》(用途:外貌; 控制:脸; 不得控制:衣服)", True),
        ("compact", f"REF-A（顺序：1）·输入/a.png《a》（{SCOPE}）", True),
        ("loose", f"REF-A （顺序：1） ・ 输入/a.png 《a》 （{SCOPE}）", True),
        (
            "two slots",
            f"REF-A（顺序：1）· 输入/a.png《a》（{SCOPE}）; REF-B(顺序:2)· 输入/b.png《b》（{SCOPE}）",
            True,
        ),
        ("no 不得控制", "REF-A（顺序：1）· 输入/a.png《a》（用途：外貌；控制：脸）", False),
        ("no name", f"REF-A（顺序：1）· 输入/a.png（{SCOPE}）", False),
        ("not an image", f"REF-A（顺序：1）· 输入/a.gif《a》（{SCOPE}）", False),
        ("lowercase id", f"ref-a（顺序：1）· 输入/a.png《a》（{SCOPE}）", False),
        ("no order", f"REF-A · 输入/a.png《a》（{SCOPE}）", False),
    )

    def test_checker_and_production_reach_the_same_verdict(self) -> None:
        for label, value, accepted in self.CASES:
            with self.subTest(case=label):
                self.assertEqual(
                    (checker_accepts(value), production_accepts(value)),
                    (accepted, accepted),
                    value,
                )


class EmptyAndPendingReferenceTests(unittest.TestCase):
    def test_text_to_video_reads_in_either_bracket_width(self) -> None:
        for value in ("无（文生视频）", "无(文生视频)", "无"):
            with self.subTest(value=value):
                self.assertTrue(check._is_explicit_text_to_video(value))
                self.assertEqual(
                    production._markdown_reference_bindings_with_purpose(
                        f"## MOTION-X · x\n- 输入参考图：{value}\n", field_name="输入参考图"
                    ),
                    [],
                )

    def test_pending_references_read_in_either_bracket_width(self) -> None:
        for value in ("无（待补参考图：许棠人物图）", "无(待补参考图：许棠人物图)"):
            with self.subTest(value=value):
                self.assertTrue(check._has_pending_references(value))
                with self.assertRaises(ValueError):
                    production._markdown_reference_bindings_with_purpose(
                        f"## MOTION-X · x\n- 输入参考图：{value}\n", field_name="输入参考图"
                    )

    def test_a_halfwidth_pending_group_stays_out_of_the_copy_queue(self) -> None:
        texts = {name: (EXAMPLE / name).read_text(encoding="utf-8") for name in check.REQUIRED_DOCUMENTS}
        video = texts["视频提示词.md"] + (
            "\n## GROUP-EP001-01 · 茶杯到双人\n"
            "- 成员：MOTION-EP001-001、MOTION-EP001-002\n"
            "- 时长：7s\n"
            "- 输入参考图：无(待补参考图：江晨人物图)\n\n"
            "### 可复制提示词\n> 镜头1：……\n"
        )
        texts["视频提示词.md"] = video
        errors = check.validate_documents(texts, None)
        self.assertTrue(
            any(e.startswith("GROUP-EP001-01:") and "待补参考图" in e for e in errors), errors
        )
        problems: list[str] = []
        self.assertEqual(views.usable_groups(video, problems, texts), [])


class HeadingTests(unittest.TestCase):
    def test_a_title_without_a_space_before_the_dot_is_found_by_every_reader(self) -> None:
        document = "## MOTION-EP001-001·攥紧的茶杯\n- 分镜：SHOT-EP001-001\n"
        ids, titled = check._titled_headings(document, "MOTION")
        self.assertEqual((ids, titled), (["MOTION-EP001-001"], [("MOTION-EP001-001", "攥紧的茶杯")]))
        self.assertIn("分镜", production._markdown_section(document, "MOTION-EP001-001"))
        with self.assertRaises(ValueError):
            production._markdown_section(
                "## MOTION-EP001-0010·另一镜\n", "MOTION-EP001-001"
            )


class TimeRangeTests(unittest.TestCase):
    def test_views_and_edit_tool_read_the_same_seconds(self) -> None:
        for line, expected in (
            (".5-2 字卡 三天后", (".5", "2")),
            ("0.5～2 字卡 三天后", ("0.5", "2")),
            ("1..5-2 字卡 三天后", None),
            ("0.5.1-2 字卡 三天后", None),
        ):
            with self.subTest(line=line):
                shown = views.SCREEN_TEXT_RE.match(line)
                burned = edit.SCREEN_TEXT.match(line)
                self.assertEqual(shown.groups()[:2] if shown else None, expected)
                self.assertEqual(burned.groups()[:2] if burned else None, expected)


if __name__ == "__main__":
    unittest.main()
