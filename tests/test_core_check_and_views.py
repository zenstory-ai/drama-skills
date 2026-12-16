from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType


ROOT = Path(__file__).resolve().parents[1]
CHECK_SCRIPT = ROOT / "skills/short-drama/scripts/creator_markdown_check.py"
VIEWS_SCRIPT = ROOT / "skills/short-drama/scripts/creator_views.py"


def _load_module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


check = _load_module("test_core_creator_markdown_check", CHECK_SCRIPT)
views = _load_module("test_core_creator_views", VIEWS_SCRIPT)


def _minimal_episode_texts(
    *,
    motion_duration: str = "6s",
    motion_prompt: str,
    shot_duration: str | None = None,
    shot_framing: str = "近景，平视",
) -> dict[str, str]:
    board_duration = shot_duration or motion_duration
    return {
        "剧本.md": (
            "# EP001 · 测试集\n\n"
            "## EP001-SC001 内 · 茶室 · 白天\n\n"
            "林岚推门进来。\n\n"
            "林岚：先坐下说。\n"
        ),
        "视觉设定.md": (
            "# EP001 视觉设定\n\n"
            "- 制作形态：实拍\n\n"
            "## 人物 · 林岚\n"
            "- 外观特征：黑长发、米色风衣。\n"
            "- 角色声线：清亮平稳女声。\n"
            "- 提示词名称：林岚, Lin Lan\n\n"
            "## 地点 · 茶室\n"
            "- 空间特征：木桌与落地窗。\n"
        ),
        "图片提示词.md": (
            "# EP001 图片提示词\n\n"
            "## IMG-LINLAN-SHEET · 林岚角色板\n"
            "- 用途：角色设定\n"
            "- 参考：无外部参考\n\n"
            "### 可复制提示词\n"
            "> 林岚站在茶室木桌旁，米色风衣，自然光。\n"
        ),
        "分镜.md": (
            "# EP001 分镜\n\n"
            "## SHOT-EP001-001 · 茶室开场\n"
            "- 来源：EP001-SC001\n"
            f"- 时长：{board_duration}\n"
            "- 目的：交代谈话开场。\n"
            f"- 景别/机位：{shot_framing}\n"
            "- 运镜：固定。\n"
            "- 起点：林岚推门进屋。\n"
            "- 动作：林岚落座开口。\n"
            "- 终点：林岚直视对面。\n"
            "- 图片提示词项：IMG-LINLAN-SHEET《林岚角色板》（控制：外貌与风衣）\n"
            "- 输入参考图：无（文生视频）\n"
            "- 出场设定：《视觉设定.md》·人物「林岚」（控制：外貌）；地点「茶室」（控制：木桌与窗光）\n"
            "- 声音：林岚现场对白。\n\n"
            "### 首帧提示词\n"
            "> 茶室木桌旁，林岚穿米色风衣平视前方，自然窗光。\n"
        ),
        "视频提示词.md": (
            "# EP001 视频提示词\n\n"
            "## MOTION-EP001-001 · 茶室开场\n"
            "- 分镜：SHOT-EP001-001\n"
            f"- 时长：{motion_duration}\n"
            "- 生成方式：文生视频\n"
            "- 输入参考图：无（文生视频）\n"
            "- 开场画面：茶室木桌旁，林岚穿米色风衣平视前方，自然窗光。\n"
            "- 起始帧：林岚站在木桌旁。\n"
            "- 动作过程：林岚落座开口说话。\n"
            "- 终点：林岚直视对面。\n\n"
            "### 可复制提示词\n"
            f"> {motion_prompt}\n"
        ),
    }


def _write_project(
    root: Path,
    texts: dict[str, str],
    manifest: dict[str, object] | None,
) -> Path:
    episode = root / "剧集/EP001"
    episode.mkdir(parents=True, exist_ok=True)
    for name, body in texts.items():
        (episode / name).write_text(body, encoding="utf-8")
    if manifest is not None:
        (root / "short-drama.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    return episode


class SpeechRateSoftGateTests(unittest.TestCase):
    """F-10: soft-gate single-shot speech-rate warning against declared pacing."""

    def test_normal_and_slightly_brisk_shots_emit_zero_warnings(self) -> None:
        # 4.2 chars/sec * 6s = 25.2 chars; 28 chars => 6.67s => 1.11x (<= 1.35x).
        prompt = (
            "固定近景，林岚落座抬眼，{林岚用中文说：“先坐下把桌上的合同看清，"
            "我们今天只谈这一件事，别绕弯子了。”}，无字幕叠加。"
        )
        manifest = {
            "format": {
                "prompt_language": "zh-CN",
                "pacing": {"spoken_characters_per_second": 4.2},
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            episode = _write_project(
                root,
                _minimal_episode_texts(motion_duration="6s", motion_prompt=prompt),
                manifest,
            )
            result = check.validate_episode_with_warnings(episode, root)
            self.assertEqual(result.errors, [])
            self.assertEqual(result.warnings, [])

    def test_overloaded_chinese_shot_warns_softly_and_exits_zero(self) -> None:
        # 64 Chinese chars in 6s at 4.2 chars/sec => ~15.2s (2.54x) -> soft WARNING.
        prompt = (
            "固定近景，林岚语气急促，{林岚用中文说：“这份合同里所有条款我都逐页核对过了，"
            "你们上个月临时改掉的违约金比例、交付节点和回款顺序全都和当初会议纪要完全对不上，"
            "今天必须当场改回原版！”}，无字幕叠加。"
        )
        manifest = {
            "format": {
                "prompt_language": "zh-CN",
                "pacing": {"spoken_characters_per_second": 4.2},
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            episode = _write_project(
                root,
                _minimal_episode_texts(motion_duration="6s", motion_prompt=prompt),
                manifest,
            )
            result = check.validate_episode_with_warnings(episode, root)
            self.assertEqual(result.errors, [])
            self.assertEqual(len(result.warnings), 1)
            self.assertIn("MOTION-EP001-001", result.warnings[0])
            self.assertIn("VID-05", result.warnings[0])

            cli = subprocess.run(
                [sys.executable, str(CHECK_SCRIPT), str(episode), "--project-root", str(root)],
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
            self.assertIn("WARNING:", cli.stdout)
            self.assertIn("MOTION-EP001-001", cli.stdout)
            self.assertIn("OK:", cli.stdout)
            self.assertNotIn("ERROR:", cli.stdout)

    def test_supports_d_tags_wan_and_english_word_rate(self) -> None:
        cases = (
            (
                "minimax_h3_d_tag",
                "5s",
                "[Shot 1] Lin Lan leans forward and says: "
                "<d>[Chinese] 这件事从头到尾都是你们在推脱责任，今天不把账本摊开说清楚谁都别想离开这间茶室。</d>",
                {"spoken_characters_per_second": 4.0},
                "en",
            ),
            (
                "wan_chinese_cue",
                "5s",
                "近景固定，林岚盯着桌面冷声说道：“你把前三个季度的出入库清单全部藏起来，"
                "现在还敢当着大伙的面说账目没问题，真当大家都不识数吗？”",
                {"spoken_characters_per_second": 4.0},
                "zh-CN",
            ),
            (
                "english_words_overloaded",
                "4s",
                'Close shot, Lin Lan speaks rapidly: "We already checked every single invoice from last quarter '
                'and none of these numbers match the signed ledger you handed over yesterday morning."',
                {"spoken_words_per_second": 3.0},
                "en",
            ),
        )
        for label, duration, prompt, pacing, prompt_lang in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                episode = _write_project(
                    root,
                    _minimal_episode_texts(motion_duration=duration, motion_prompt=prompt),
                    {"format": {"prompt_language": prompt_lang, "pacing": pacing}},
                )
                result = check.validate_episode_with_warnings(episode, root)
                self.assertEqual(result.errors, [])
                self.assertTrue(
                    any("MOTION-EP001-001" in warning for warning in result.warnings),
                    result.warnings,
                )

    def test_undeclared_or_invalid_pacing_emits_no_speech_warning(self) -> None:
        overloaded_prompt = (
            "{林岚用中文说：“这份合同里所有条款我都逐页核对过了，"
            "你们上个月临时改掉的违约金比例、交付节点和回款顺序全都和当初会议纪要完全对不上！”}"
        )
        manifests: list[dict[str, object] | None] = [
            None,
            {"format": {"prompt_language": "zh-CN", "pacing": {}}},
            {
                "format": {
                    "prompt_language": "zh-CN",
                    "pacing": {
                        "spoken_characters_per_second": None,
                        "spoken_words_per_second": None,
                    },
                }
            },
            {
                "format": {
                    "prompt_language": "zh-CN",
                    "pacing": {
                        "spoken_characters_per_second": 0,
                        "spoken_words_per_second": True,
                    },
                }
            },
        ]
        for idx, manifest in enumerate(manifests):
            with self.subTest(manifest_index=idx), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                episode = _write_project(
                    root,
                    _minimal_episode_texts(motion_duration="4s", motion_prompt=overloaded_prompt),
                    manifest,
                )
                result = check.validate_episode_with_warnings(episode, root)
                self.assertEqual(result.errors, [])
                speech_warnings = [w for w in result.warnings if "实读对白" in w]
                self.assertEqual(speech_warnings, [])

    def test_on_screen_text_quotes_are_not_counted_as_spoken_dialogue(self) -> None:
        # Long quoted text on a screen/sign must NOT trigger a speech-rate warning.
        prompt = (
            'Close-up on the wall sign, where the board clearly reads: '
            '“本店所有原料均于每日清晨五点前冷链送达并由值班店长逐项核验签字留档，逾期一律拒收。” '
            'No speech, only room tone.'
        )
        manifest = {
            "format": {
                "prompt_language": "en",
                "pacing": {"spoken_characters_per_second": 4.0},
            }
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            episode = _write_project(
                root,
                _minimal_episode_texts(motion_duration="3s", motion_prompt=prompt),
                manifest,
            )
            result = check.validate_episode_with_warnings(episode, root)
            self.assertEqual(result.errors, [])
            self.assertEqual(result.warnings, [])

    def test_chinese_dao_speech_cues_detected_without_written_false_positives(self) -> None:
        spoken_cues = (
            "近景固定，林岚冷笑道：“你把前三个季度的出入库清单全部藏起来，"
            "现在还敢当着大伙的面说账目没问题，真当大家都不识数吗？”",
            "近景固定，林岚笑道：“你把前三个季度的出入库清单全部藏起来，"
            "现在还敢当着大伙的面说账目没问题，真当大家都不识数吗？”",
            "近景固定，林岚沉声道：“你把前三个季度的出入库清单全部藏起来，"
            "现在还敢当着大伙的面说账目没问题，真当大家都不识数吗？”",
            "近景固定，林岚补充道：“你把前三个季度的出入库清单全部藏起来，"
            "现在还敢当着大伙的面说账目没问题，真当大家都不识数吗？”",
        )
        manifest = {
            "format": {
                "prompt_language": "zh-CN",
                "pacing": {"spoken_characters_per_second": 4.0},
            }
        }
        for prompt in spoken_cues:
            with self.subTest(prompt=prompt[:14]), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                episode = _write_project(
                    root,
                    _minimal_episode_texts(motion_duration="5s", motion_prompt=prompt),
                    manifest,
                )
                result = check.validate_episode_with_warnings(episode, root)
                self.assertEqual(result.errors, [])
                self.assertTrue(
                    any("MOTION-EP001-001" in warning for warning in result.warnings),
                    result.warnings,
                )

        # Written/sign "写道：" must NOT be counted as spoken dialogue.
        written_prompt = (
            "近景特写，黑板上清晰写道：“本店所有原料均于每日清晨五点前冷链送达并由值班店长逐项核验签字留档，逾期一律拒收。”"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            episode = _write_project(
                root,
                _minimal_episode_texts(motion_duration="3s", motion_prompt=written_prompt),
                manifest,
            )
            result = check.validate_episode_with_warnings(episode, root)
            self.assertEqual(result.errors, [])
            self.assertEqual(result.warnings, [])


class CompoundShotScaleTests(unittest.TestCase):
    """F-09: compound and transition shot-scale matching in creator_views.py."""

    def test_compound_and_transition_scales_count_close_accurately(self) -> None:
        close_cases = (
            ("近景，平视", "近景"),
            ("手与茶杯大特写", "大特写"),
            ("面部近特写", "特写"),
            ("中景缓推至近景", "中景"),
            ("中景推至特写", "中景"),
            ("双人中近景缓推至主角孤冷近景，平视侧角度", "中近景"),
            ("全景推进至手部细节", "全景"),
            ("低机位近景起幅上摇至中全景", "近景"),
            ("桌面俯拍细节，活页纸居中", "细节"),
            ("medium shot pushing into close-up", "中景"),
            ("medium close-up push to extreme close-up", "中近景"),
            ("close-up of hands on desk", "特写"),
            ("close shot, eye level", "近景"),
            ("detail shot of the ledger", "细节"),
        )
        for framing, expected_primary in close_cases:
            with self.subTest(framing=framing):
                self.assertEqual(views.shot_scale(framing), expected_primary)
                self.assertTrue(views.is_close_framing(framing))

    def test_plain_wide_medium_and_standalone_medium_close_do_not_false_match(self) -> None:
        non_close_cases = (
            ("中景，平视", "中景"),
            ("全景，庭院纵深", "全景"),
            ("中全景，玄关斜后侧", "全景"),
            ("远景，城市天际线", "远景"),
            ("过肩中近景，桌面高度", "中近景"),
            ("中景缓推至扶手按键与冷脸中近景", "中景"),
            ("中景，画面环境细节丰富", "中景"),
            ("medium shot, static", "中景"),
            ("medium close-up, eye level", "中近景"),
            ("wide shot of the hallway", "全景"),
            ("full shot, eye level", "全景"),
            ("long shot at dusk", "远景"),
            ("越过右肩看屏幕", ""),
        )
        for framing, expected_primary in non_close_cases:
            with self.subTest(framing=framing):
                self.assertEqual(views.shot_scale(framing), expected_primary)
                self.assertFalse(views.is_close_framing(framing))

    def test_storyboard_metrics_include_transition_close_shots(self) -> None:
        storyboard = (
            "# EP001 分镜\n\n"
            "## SHOT-EP001-001 · 过渡近景\n"
            "- 来源：EP001-SC001\n"
            "- 时长：5s\n"
            "- 景别/机位：双人中近景缓推至主角近景\n"
            "- 运镜：缓推\n"
            "- 输入参考图：无（文生视频）\n"
            "- 出场设定：无\n\n"
            "### 首帧提示词\n"
            "> 中近景起幅。\n\n"
            "## SHOT-EP001-002 · 中景推特写\n"
            "- 来源：EP001-SC001\n"
            "- 时长：4s\n"
            "- 景别/机位：中景推至面部特写\n"
            "- 运镜：缓推\n"
            "- 输入参考图：无（文生视频）\n"
            "- 出场设定：无\n\n"
            "### 首帧提示词\n"
            "> 中景起幅。\n\n"
            "## SHOT-EP001-003 · 纯中景\n"
            "- 来源：EP001-SC001\n"
            "- 时长：4s\n"
            "- 景别/机位：双人中景，平视\n"
            "- 运镜：固定\n"
            "- 输入参考图：无（文生视频）\n"
            "- 出场设定：无\n\n"
            "### 首帧提示词\n"
            "> 双人中景。\n\n"
            "## SHOT-EP001-004 · 纯全景\n"
            "- 来源：EP001-SC001\n"
            "- 时长：4s\n"
            "- 景别/机位：全景，门廊斜侧\n"
            "- 运镜：固定\n"
            "- 输入参考图：无（文生视频）\n"
            "- 出场设定：无\n\n"
            "### 首帧提示词\n"
            "> 全景。\n"
        )
        parsed = views.parse_storyboard(storyboard)
        stats = views.metrics(None, parsed)
        self.assertEqual(stats["shots"], 4)
        self.assertEqual(stats["closeCount"], 2)
        self.assertEqual(stats["close"], 0.5)
        self.assertEqual(stats["unsized"], 0)
        self.assertEqual(
            [shot["close"] for shot in parsed["shots"]],
            [True, True, False, False],
        )


class BoardReferenceSoftWarningTests(unittest.TestCase):
    """Issue #295: soft warnings when IMG boards are unattached or already rendered on disk."""

    def _episode_texts(
        self,
        *,
        shot_input: str,
        motion_mode: str = "图生视频",
        motion_input: str | None = None,
        include_image_prompt_field: bool = False,
        image_prompts_doc: str | None = None,
        shot_basis: str = "《视觉设定.md》·人物「林岚」（控制：外貌）；地点「茶室」（控制：木桌与窗光）",
    ) -> dict[str, str]:
        texts = _minimal_episode_texts(motion_prompt="近景固定，林岚微微点头。")
        image_field_line = (
            "- 图片提示词项：IMG-LINLAN-SHEET《林岚角色板》（控制：外貌与风衣）\n"
            if include_image_prompt_field
            else ""
        )
        texts["分镜.md"] = (
            "# EP001 分镜\n\n"
            "## SHOT-EP001-001 · 茶室开场\n"
            "- 来源：EP001-SC001\n"
            "- 时长：6s\n"
            "- 目的：交代谈话开场。\n"
            "- 景别/机位：近景，平视\n"
            "- 运镜：固定。\n"
            "- 起点：林岚推门进屋。\n"
            "- 动作：林岚落座开口。\n"
            "- 终点：林岚直视对面。\n"
            f"{image_field_line}"
            f"- 输入参考图：{shot_input}\n"
            f"- 出场设定：{shot_basis}\n"
            "- 声音：林岚现场对白。\n\n"
            "### 首帧提示词\n"
            "> 茶室木桌旁，林岚穿米色风衣平视前方，自然窗光。\n"
        )
        resolved_motion_input = shot_input if motion_input is None else motion_input
        texts["视频提示词.md"] = (
            "# EP001 视频提示词\n\n"
            "## MOTION-EP001-001 · 茶室开场\n"
            "- 分镜：SHOT-EP001-001\n"
            "- 时长：6s\n"
            f"- 生成方式：{motion_mode}\n"
            f"- 输入参考图：{resolved_motion_input}\n"
            "- 开场画面：茶室木桌旁，林岚穿米色风衣平视前方，自然窗光。\n"
            "- 起始帧：林岚站在木桌旁。\n"
            "- 动作过程：林岚落座开口说话。\n"
            "- 终点：林岚直视对面。\n\n"
            "### 可复制提示词\n"
            "> 近景固定，林岚微微点头。\n"
        )
        if image_prompts_doc is not None:
            texts["图片提示词.md"] = image_prompts_doc
        return texts

    def test_storyboard_first_board_later_warns_when_only_self_plan_start_is_bound(self) -> None:
        self_only = (
            "PLAN-START（顺序：1）· SHOT-EP001-001《本镜首帧》"
            "（用途：起始帧；控制：构图；不得控制：动作）"
        )
        manifest = {"format": {"prompt_language": "zh-CN"}}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Even without `- 图片提示词项：` (storyboard written before boards),
            # existing IMG-LINLAN-SHEET triggers soft warning (a) with exit code 0.
            episode = _write_project(
                root,
                self._episode_texts(shot_input=self_only, include_image_prompt_field=False),
                manifest,
            )
            result = check.validate_episode_with_warnings(episode, root)
            self.assertEqual(result.errors, [])
            self.assertEqual(len(result.warnings), 1)
            self.assertIn("SHOT-EP001-001", result.warnings[0])
            self.assertIn("IMG-LINLAN-SHEET", result.warnings[0])

            cli = subprocess.run(
                [sys.executable, str(CHECK_SCRIPT), str(episode), "--project-root", str(root)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
            self.assertIn("WARNING:", cli.stdout)
            self.assertIn("IMG-LINLAN-SHEET", cli.stdout)

    def test_explicit_t2v_and_pending_references_do_not_trigger_unattached_board_warning(
        self,
    ) -> None:
        manifest = {"format": {"prompt_language": "zh-CN"}}
        cases = (
            ("无（文生视频）", "文生视频", "无（文生视频）", False),
            ("无", "文生视频", "无", False),
            ("无（待补参考图：林岚角色板）", "图生视频", None, True),
            (
                "PLAN-START（顺序：1）· SHOT-EP001-001《本镜首帧》"
                "（用途：起始帧；控制：构图；不得控制：动作）；待补参考图：林岚角色板",
                "图生视频",
                None,
                True,
            ),
        )
        for shot_input, mode, motion_input, partial in cases:
            with self.subTest(shot_input=shot_input), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                texts = self._episode_texts(
                    shot_input=shot_input,
                    motion_mode=mode,
                    motion_input=motion_input,
                )
                if partial:
                    texts.pop("视频提示词.md")
                episode = _write_project(root, texts, manifest)
                result = check.validate_episode_with_warnings(episode, root, partial=partial)
                self.assertEqual(result.errors, [])
                self.assertEqual(result.warnings, [])

    def test_attaching_plan_board_clears_a_and_rendering_board_triggers_b_until_rebound_to_ref(
        self,
    ) -> None:
        manifest = {"format": {"prompt_language": "zh-CN"}}
        plan_with_board = (
            "PLAN-START（顺序：1）· SHOT-EP001-001《本镜首帧》"
            "（用途：起始帧；控制：构图；不得控制：动作）；"
            "PLAN-HERO（顺序：2）· IMG-LINLAN-SHEET《林岚角色板》"
            "（用途：外貌；控制：五官与风衣；不得控制：姿态与光线）"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            episode = _write_project(
                root,
                self._episode_texts(
                    shot_input=plan_with_board,
                    motion_input="无（文生视频）",
                    motion_mode="文生视频",
                ),
                manifest,
            )
            # Board not yet rendered on disk: neither (a) nor (b) fires.
            before_render = check.validate_episode_with_warnings(episode, root)
            self.assertEqual(before_render.errors, [])
            self.assertEqual(before_render.warnings, [])

            # Once IMG-LINLAN-SHEET.png lands under 剧集/EP001/制作成果/, (b) warns to rebind to REF-.
            rendered_file = episode / "制作成果/images/IMG-LINLAN-SHEET.png"
            rendered_file.parent.mkdir(parents=True, exist_ok=True)
            rendered_file.write_bytes(b"\x89PNG\r\n\x1a\n")

            after_render = check.validate_episode_with_warnings(episode, root)
            self.assertEqual(after_render.errors, [])
            self.assertEqual(len(after_render.warnings), 1)
            self.assertIn("SHOT-EP001-001", after_render.warnings[0])
            self.assertIn("PLAN-HERO", after_render.warnings[0])
            self.assertIn("IMG-LINLAN-SHEET", after_render.warnings[0])
            self.assertIn("剧集/EP001/制作成果/images/IMG-LINLAN-SHEET.png", after_render.warnings[0])

            # Rebinding PLAN-HERO -> REF-HERO clears warning (b).
            rebound = (
                "PLAN-START（顺序：1）· SHOT-EP001-001《本镜首帧》"
                "（用途：起始帧；控制：构图；不得控制：动作）；"
                "REF-HERO（顺序：2）· 剧集/EP001/制作成果/images/IMG-LINLAN-SHEET.png《林岚角色板》"
                "（用途：外貌；控制：五官与风衣；不得控制：姿态与光线）"
            )
            (episode / "分镜.md").write_text(
                (episode / "分镜.md").read_text(encoding="utf-8").replace(plan_with_board, rebound),
                encoding="utf-8",
            )
            after_rebind = check.validate_episode_with_warnings(episode, root)
            self.assertEqual(after_rebind.errors, [])
            self.assertEqual(after_rebind.warnings, [])

    def test_unrelated_board_or_other_shot_plan_does_not_false_warn(self) -> None:
        manifest = {"format": {"prompt_language": "zh-CN"}}
        unrelated_board_doc = (
            "# EP001 图片提示词\n\n"
            "## IMG-LOOKDEV-01 · 视觉定调测试图\n"
            "- 用途：确认整集冷灰胶片色调\n"
            "- 参考：无外部参考\n\n"
            "### 可复制提示词\n"
            "> 视觉定调图，自然窗光。\n"
        )
        self_only = (
            "PLAN-START（顺序：1）· SHOT-EP001-001《本镜首帧》"
            "（用途：起始帧；控制：构图；不得控制：动作）"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            episode = _write_project(
                root,
                self._episode_texts(
                    shot_input=self_only,
                    motion_input="无（文生视频）",
                    motion_mode="文生视频",
                    image_prompts_doc=unrelated_board_doc,
                ),
                manifest,
            )
            result = check.validate_episode_with_warnings(episode, root)
            self.assertEqual(result.errors, [])
            self.assertEqual(result.warnings, [])

        # Location board matched via `- 用途：` triggers (a) even if title is generic.
        purpose_matched_doc = (
            "# EP001 图片提示词\n\n"
            "## IMG-ROOM-PLATE · 室内空镜板\n"
            "- 用途：固定茶室木桌与落地窗空间布局\n"
            "- 参考：无外部参考\n\n"
            "### 可复制提示词\n"
            "> 空无一人的茶室，木桌与落地窗。\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            episode = _write_project(
                root,
                self._episode_texts(
                    shot_input=self_only,
                    motion_input="无（文生视频）",
                    motion_mode="文生视频",
                    image_prompts_doc=purpose_matched_doc,
                ),
                manifest,
            )
            result = check.validate_episode_with_warnings(episode, root)
            self.assertEqual(result.errors, [])
            self.assertEqual(len(result.warnings), 1)
            self.assertIn("IMG-ROOM-PLATE", result.warnings[0])

        # Reusing another shot's keyframe via PLAN-... -> SHOT-EP001-001 does not trigger (a).
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            texts = self._episode_texts(
                shot_input="无（文生视频）",
                motion_input="无（文生视频）",
                motion_mode="文生视频",
            )
            texts["分镜.md"] += (
                "\n## SHOT-EP001-002 · 反打续接\n"
                "- 来源：EP001-SC001\n"
                "- 时长：4s\n"
                "- 输入参考图：PLAN-ABA（顺序：1）· SHOT-EP001-001《上镜首帧》"
                "（用途：起始帧；控制：构图；不得控制：动作）\n"
                "- 出场设定：《视觉设定.md》·人物「林岚」（控制：外貌）\n\n"
                "### 首帧提示词\n"
                "> 茶室近景，林岚抬头。\n"
            )
            texts["视频提示词.md"] += (
                "\n## MOTION-EP001-002 · 反打续接\n"
                "- 分镜：SHOT-EP001-002\n"
                "- 时长：4s\n"
                "- 生成方式：文生视频\n"
                "- 输入参考图：无（文生视频）\n"
                "- 开场画面：茶室近景，林岚抬头。\n\n"
                "### 可复制提示词\n"
                "> 近景固定，林岚抬眼。\n"
            )
            episode = _write_project(root, texts, manifest)
            result = check.validate_episode_with_warnings(episode, root)
            self.assertEqual(result.errors, [])
            self.assertEqual(result.warnings, [])

    def test_prop_board_mentioning_in_frame_character_in_purpose_is_not_listed_when_prop_absent(
        self,
    ) -> None:
        manifest = {"format": {"prompt_language": "zh-CN"}}
        self_only = (
            "PLAN-START（顺序：1）· SHOT-EP001-001《本镜首帧》"
            "（用途：起始帧；控制：构图；不得控制：动作）"
        )
        visual_with_prop = (
            "# EP001 视觉设定\n\n"
            "- 制作形态：实拍\n\n"
            "## 人物 · 林雾\n"
            "- 外观特征：黑长发、米色风衣。\n"
            "- 角色声线：清亮平稳女声。\n"
            "- 提示词名称：林雾, Lin Wu\n\n"
            "## 地点 · 茶室\n"
            "- 空间特征：木桌与落地窗。\n\n"
            "## 道具 · 怀表\n"
            "- 外观特征：旧铜壳翻盖怀表，内盖刻字「林雾」。\n"
        )
        # 1) Prop board title names 怀表, purpose mentions 林雾; 林雾 is in frame, 怀表 is not.
        # Only IMG-LINWU-SHEET should be listed; IMG-WATCH-PROP must NOT be listed.
        boards_with_both = (
            "# EP001 图片提示词\n\n"
            "## IMG-LINWU-SHEET · 林雾角色板\n"
            "- 用途：定好林雾五官与风衣造型\n"
            "- 参考：无外部参考\n\n"
            "### 可复制提示词\n"
            "> 林雾三视图，米色风衣。\n\n"
            "## IMG-WATCH-PROP · 怀表道具板\n"
            "- 用途：定好旧铜壳怀表外观，内盖刻字「林雾」\n"
            "- 参考：无外部参考\n\n"
            "### 可复制提示词\n"
            "> 旧铜壳翻盖怀表，内盖刻字。\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            texts = self._episode_texts(
                shot_input=self_only,
                motion_input="无（文生视频）",
                motion_mode="文生视频",
                shot_basis="《视觉设定.md》·人物「林雾」（控制：外貌）",
                image_prompts_doc=boards_with_both,
            )
            texts["视觉设定.md"] = visual_with_prop
            texts["剧本.md"] = texts["剧本.md"].replace("林岚", "林雾")
            episode = _write_project(root, texts, manifest)
            result = check.validate_episode_with_warnings(episode, root)
            self.assertEqual(result.errors, [])
            self.assertEqual(len(result.warnings), 1)
            self.assertIn("IMG-LINWU-SHEET", result.warnings[0])
            self.assertNotIn("IMG-WATCH-PROP", result.warnings[0])

        # 2) Prop board with generic title whose purpose names 怀表 before 林雾:
        # primary subject is 怀表 (absent from frame) -> zero warnings when no character board exists.
        prop_only_generic_title = (
            "# EP001 图片提示词\n\n"
            "## IMG-WATCH-PROP · 关键道具板\n"
            "- 用途：定好怀表外观，内盖刻字「林雾」\n"
            "- 参考：无外部参考\n\n"
            "### 可复制提示词\n"
            "> 旧铜壳翻盖怀表，内盖刻字。\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            texts = self._episode_texts(
                shot_input=self_only,
                motion_input="无（文生视频）",
                motion_mode="文生视频",
                shot_basis="《视觉设定.md》·人物「林雾」（控制：外貌）",
                image_prompts_doc=prop_only_generic_title,
            )
            texts["视觉设定.md"] = visual_with_prop
            texts["剧本.md"] = texts["剧本.md"].replace("林岚", "林雾")
            episode = _write_project(root, texts, manifest)
            result = check.validate_episode_with_warnings(episode, root)
            self.assertEqual(result.errors, [])
            self.assertEqual(result.warnings, [])


if __name__ == "__main__":
    unittest.main()
