import contextlib
import hashlib
import importlib.util
import io
import itertools
import json
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.media_require import has_ffmpeg


SCRIPT = Path(__file__).resolve().parents[1] / "skills/short-drama-edit/scripts/edit_tool.py"
SPEC = importlib.util.spec_from_file_location("edit_own_sound", SCRIPT)
assert SPEC and SPEC.loader
edit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(edit)

QUIET = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
LOW, HIGH = "lowpass=f=800,lowpass=f=800", "highpass=f=2000,highpass=f=2000"


def block(number, start, end, *extra, media=None):
    return (
        f"## CUT-{number} · 段\n\n- 来源：MOTION-{number} · media/{media or number}.mp4\n"
        f"- 入点：{start}\n- 出点：{end}\n- 时长：{end - start:.3f}\n- 取舍：入点=起；出点=止\n"
        "- 声音：保留原声\n- 字幕：无\n" + "".join(f"- {line}\n" for line in extra) + "\n"
    )


class Project:
    def __init__(self, root):
        self.root = root
        self.episode = root / "剧集" / "EP001"
        self.media = self.episode / "media"
        self.media.mkdir(parents=True)
        (self.episode / edit.MOTION_DOCUMENT).write_text("## MOTION-1\n\n## MOTION-2\n", encoding="utf-8")

    def clip(self, name, picture="color=c=gray:size=160x90:rate=24", sound="sine=frequency=300", duration=3):
        subprocess.run(
            QUIET + ["-f", "lavfi", "-i", picture, "-f", "lavfi", "-i", sound, "-t", str(duration),
                     "-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv420p", "-c:a", "aac",
                     str(self.media / f"{name}.mp4")], check=True)

    def write(self, *blocks, head=""):
        (self.episode / edit.CUT_LIST_NAME).write_text(
            "# 剪辑单\n\n- 接镜匹配：不做\n" + head + "\n" + "".join(blocks), encoding="utf-8")
        return edit.parse_cut_list(self.episode / edit.CUT_LIST_NAME)

    def inspect(self, *blocks):
        delivery, cuts, _ = self.write(*blocks)
        return edit._inspect_cuts(self.episode, cuts, self.root, probe=True, delivery=delivery)

    def render(self, *blocks, head=""):
        delivery, cuts, _ = self.write(*blocks, head=head)
        report = edit.render(self.episode, self.root, cuts, delivery, burn_subtitles=False)
        return Path(report["成片"])


def loudest(film, start, end, band="anull"):
    """Peak, 0 to 1, of the film's sound between two times after a band filter."""

    raw = subprocess.run(
        QUIET[:-1] + ["-i", str(film), "-af", f"{band},atrim={start}:{end}", "-ac", "1",
                      "-f", "s16le", "-"], capture_output=True, check=True).stdout
    values = edit.array("h")
    values.frombytes(raw)
    return max(map(abs, values), default=0) / 32768


def roughness(film, start, end):
    """The sharpest bend between neighbouring samples; a click stands far above a tone."""

    raw = subprocess.run(
        QUIET[:-1] + ["-i", str(film), "-af", f"atrim={start}:{end}", "-ac", "1", "-f", "s16le", "-"],
        capture_output=True, check=True).stdout
    values = edit.array("h")
    values.frombytes(raw)
    return max(abs(a - 2 * b + c) for a, b, c in zip(values, values[1:], values[2:]))


def greys(film):
    """The mean level of every frame, in order."""

    raw = subprocess.run(
        QUIET[:-1] + ["-i", str(film), "-vf", "scale=1:1:flags=area,format=gray", "-fps_mode",
                      "passthrough", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
    return list(raw)


class ClipSoundParsingTests(unittest.TestCase):
    def parse(self, value, source="MOTION-1 · 1.mp4"):
        text = block(1, 0, 1, f"原声：{value}").replace("MOTION-1 · media/1.mp4", source)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / edit.CUT_LIST_NAME
            path.write_text("# 剪辑单\n\n" + text, encoding="utf-8")
            return edit.parse_cut_list(path)[1][0].sound

    def test_each_way_of_using_the_clip_sound(self):
        self.assertEqual(self.parse("保留"), edit.ClipSound())
        self.assertEqual(self.parse("静音"), edit.ClipSound(muted=True))
        self.assertEqual(self.parse("增益 -4 dB；提前 0.50"), edit.ClipSound(False, -4, 0.5, 0))
        self.assertEqual(self.parse("延后：0.6 秒"), edit.ClipSound(False, 0, 0, 0.6))
        self.assertEqual(self.parse("增益 −4 dB；"), edit.ClipSound(False, -4, 0, 0))

    def test_a_remark_or_a_full_stop_does_not_hide_the_setting(self):
        for value in ("保留原声", "保留。", "保留（含底噪）", "保留原声（含底噪；有脚步）。"):
            with self.subTest(value=value):
                self.assertEqual(self.parse(value), edit.ClipSound())
        for value in ("静音（换配音）", "静音。(换配音)"):
            with self.subTest(value=value):
                self.assertEqual(self.parse(value), edit.ClipSound(muted=True))
        self.assertEqual(self.parse("增益 -6（盖过雨声）；延后 0.4 秒（等他收声）。"), edit.ClipSound(False, -6, 0, 0.4))

    def test_unreadable_or_contradictory_lines_are_refused(self):
        for value in ("静音；提前 0.5", "提前 0.5；提前 0.6", "提前 -0.5", "增益 20", "增益 3 秒",
                      "提前 1 dB", "大声点", "", "无", "（换配音）", "保留（增益：-6）", "保留（提前约 0.5 秒）", "增益 -6（延后 0.4 秒）"):
            with self.subTest(value=value), self.assertRaises(edit.EditError):
                self.parse(value)
        with self.assertRaises(edit.EditError):
            self.parse("静音", source="SHOT-1 · 1.png")

    def test_the_end_fade_is_a_length_in_seconds_or_none(self):
        def fade(value):
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / edit.CUT_LIST_NAME
                path.write_text(f"# 剪辑单\n\n- 片尾淡出：{value}\n\n" + block(1, 0, 1), encoding="utf-8")
                return edit.parse_cut_list(path)[0].end_fade

        self.assertEqual(fade("0.80 秒"), 0.8)
        self.assertEqual(fade("0.80 秒（压在末拍上）。"), 0.8)
        for value in ("无", "无。", "不加", "不淡出（停在悬念上）"):
            with self.subTest(value=value):
                self.assertIsNone(fade(value))
        # 黑场 may be a cut to black or a fade to it.
        for value in ("60", "慢慢黑", "黑场", "。"):
            with self.subTest(value=value), self.assertRaises(edit.EditError):
                fade(value)


class BedFadeParsingTests(unittest.TestCase):
    def parse(self, line):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / edit.CUT_LIST_NAME
            path.write_text("# 剪辑单\n\n" + block(1, 0, 4, line), encoding="utf-8")
            return edit.parse_cut_list(path)[1][0].bed

    def test_a_bed_states_how_it_comes_in_and_goes_out(self):
        self.assertEqual(self.parse("环境声：1.50 a.mp3（增益：-18；淡入：2；淡出：1.5）"),
                         edit.Bed(1.5, "a.mp3", -18, 0, 2, 1.5))
        self.assertEqual(self.parse("环境声：1.50 无（淡出：0）"), edit.Bed(1.5, None, fade_out=0))
        for line in ("环境声：a.mp3（淡入：-1）", "环境声：a.mp3（淡出：1；淡出：2）", "环境声：无（淡入：1）",
                     "音效：0-1 a.mp3（淡入：1）", "配音：0 a.mp3（淡出：1）"):
            with self.subTest(line), self.assertRaises(edit.EditError):
                self.parse(line)

    def test_a_stop_line_settles_the_fade_of_the_bed_it_ends(self):
        def cut(number, bed):
            return edit.Cut(f"CUT-{number}", "", "MOTION-1", "1.mp4", 0, 4, 4, (), {}, 1, bed=bed)

        own = edit.Bed(0, "a.mp3", fade_out=1.5)
        for after, expected in ((edit.Bed(0, None), 1.5), (edit.Bed(0, None, fade_out=0), 0),
                                (edit.Bed(0, "b.mp3", fade_out=2), 1.5)):
            with self.subTest(after=after):
                placed = edit._placed_beds([cut(1, own), cut(2, after)], [4, 4])
                self.assertEqual(placed[0].fade_out, expected)


class LimitingNoticeTests(unittest.TestCase):
    def numbers(self, peaks):
        notice = edit._limiting_notice(peaks, 8.0, -3.0, -14.0)
        return notice and re.findall(r"\d+(?:\.\d+)?", notice)

    def test_one_blow_is_named_once_and_many_are_not_all_listed(self):
        # +8 dB lifts a -5 dBFS peak 6 dB over the -3 dB ceiling.
        self.assertIsNone(self.numbers([(1.0, -20.0), (2.0, -10.5)]))
        self.assertEqual(self.numbers([(2.0, -8.0), (2.4, -5.0), (3.2, -7.0)])[:4], ["14", "8.0", "2.4", "6.0"])
        many = self.numbers([(at * 10.0, -5.0 - at / 10) for at in range(12)])
        self.assertEqual(many[2:9], ["0.0", "10.0", "20.0", "30.0", "40.0", "12", "6.0"])

    def test_blows_that_run_on_are_named_by_their_span(self):
        run = [(at / 2, -5.0 if at == 12 else -8.0) for at in range(1, 41)]
        self.assertEqual(self.numbers(run)[:5], ["14", "8.0", "0.5", "20.0", "6.0"])
        # A lone blow after the run is still a moment of its own.
        self.assertEqual(self.numbers([*run, (30.0, -8.0)])[2:6], ["0.5", "20.0", "30.0", "6.0"])


@unittest.skipUnless(has_ffmpeg(), "需要 ffmpeg")
class ClipSoundRenderTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.project = Project(Path(directory.name))

    def test_sound_leads_and_trails_its_picture_without_a_gap_at_the_cut(self):
        self.project.clip(1)
        self.project.clip(2, sound="sine=frequency=3000")
        film = self.project.render(block(1, 0.5, 1.5, "原声：延后 0.40"),
                                   block(2, 1.0, 2.0, "原声：提前 0.40"))
        self.assertLess(loudest(film, 0.1, 0.5, HIGH), 0.01)
        self.assertGreater(loudest(film, 0.7, 0.95, HIGH), 0.05)
        self.assertGreater(loudest(film, 1.1, 1.35, LOW), 0.05)
        self.assertLess(loudest(film, 1.5, 1.9, LOW), 0.01)
        for tone in (LOW, HIGH):
            levels = [loudest(film, 0.95 + step / 100, 0.96 + step / 100, tone) for step in range(10)]
            self.assertGreater(min(levels), 0.6 * max(levels), "切点处原声不应断开")

    def test_a_clip_split_where_it_runs_straight_on_does_not_click(self):
        for rate, first, second in (("24", (0, 1), (1, 2)), ("30000/1001", (0.5, 1.5), (1.5, 2.5)),
                                    ("24", (0.02, 0.54), (0.54, 1.54))):
            with self.subTest(rate=rate, first=first):
                self.project.clip(1, f"color=c=gray:size=160x90:rate={rate}", "sine=frequency=200")
                film = self.project.render(
                    block(1, *first), block(1, *second).replace("CUT-1", "CUT-2"),
                    head="- 画幅与帧率：160×90 · 24fps\n")
                seam = round((first[1] - first[0]) * 24) / 24
                self.assertLess(roughness(film, seam - 0.05, seam + 0.05),
                                3 * roughness(film, seam + 0.2, seam + 0.3) + 30)

    def test_a_lead_may_use_everything_before_the_cut(self):
        self.project.clip(1, sound="anullsrc")
        self.project.clip(2, sound="sine=frequency=200")
        # 1.17 s is 28 frames, 1.1667 s: the film is a hair shorter than the lead.
        for length, start in ((1.17, 1.17), (0.51, 0.51), (1.0, 0.52)):
            with self.subTest(length=length, start=start):
                blocks = (block(1, 0, length), block(2, start, start + 1, f"原声：提前 {min(length, start)}"))
                self.assertEqual(self.project.inspect(*blocks)[0], [])
                film = self.project.render(*blocks)
                seam = round(length * 24) / 24
                self.assertLess(roughness(film, seam - 0.05, seam + 0.05),
                                3 * roughness(film, seam + 0.3, seam + 0.4) + 30)

    def test_sound_that_starts_after_its_picture_stays_on_its_own_seconds(self):
        self.project.clip(1, sound="anullsrc")
        self.project.clip("whole", sound="aevalsrc='if(between(t,0.5,0.9),0.3*sin(6000*t),0)'")
        subprocess.run(QUIET + ["-i", str(self.project.media / "whole.mp4"), "-ss", "0.5", "-copyts", "-i",
                                str(self.project.media / "whole.mp4"), "-map", "0:v", "-map", "1:a",
                                "-c:v", "copy", "-c:a", "aac", str(self.project.media / "2.mp4")], check=True)
        film = self.project.render(block(1, 0, 1), block(2, 0.7, 1.7, "原声：提前 0.40"))
        self.assertLess(loudest(film, 0.6, 0.75), 0.02)
        self.assertGreater(loudest(film, 0.85, 1.15), 0.1)
        self.assertLess(loudest(film, 1.3, 1.9), 0.02)

    def test_a_muted_cut_is_silent_and_gain_moves_only_its_own_cut(self):
        self.project.clip(1)
        self.project.clip(2)
        film = self.project.render(block(1, 0, 1), block(2, 0, 1, "原声：增益 -12"),
                                   block(1, 1.5, 2.5, "原声：静音").replace("CUT-1", "CUT-3"))
        plain = loudest(film, 0.2, 0.8)
        self.assertAlmostEqual(loudest(film, 1.2, 1.8) / plain, 10 ** (-12 / 20), delta=0.03)
        self.assertLess(loudest(film, 2.2, 2.8), 0.001)

    def test_one_clip_running_on_at_another_gain_neither_drops_out_nor_jumps(self):
        self.project.clip(1, sound="sine=frequency=1000")
        for gains in (("保留", "增益 -6"), ("增益 -6", "保留")):
            with self.subTest(gains=gains):
                film = self.project.render(
                    block(1, 0, 1, f"原声：{gains[0]}"),
                    block(1, 1, 2, f"原声：{gains[1]}").replace("CUT-1", "CUT-2"))
                before, after = loudest(film, 0.7, 0.9), loudest(film, 1.2, 1.4)
                self.assertAlmostEqual(min(before, after) / max(before, after), 10 ** (-6 / 20), delta=0.03)
                levels = [loudest(film, 0.97 + step / 500, 0.972 + step / 500) for step in range(55)]
                self.assertGreater(min(levels), 0.85 * min(before, after))
                for one, two in zip(levels, levels[1:]):
                    self.assertLess(abs(one - two), 0.35 * abs(before - after))

    def test_a_split_clip_whose_sound_crosses_the_cut_is_not_ramped_as_well(self):
        # The earlier half at full level, the later one 20 dB down.
        self.project.clip(1, sound="sine=frequency=1000", duration=4)
        for early, late, expected in (("延后 0.50", "增益 -20", 1.1), ("保留", "增益 -20；提前 0.50", 0.1)):
            with self.subTest(early=early, late=late):
                film = self.project.render(
                    block(1, 0, 1, f"原声：{early}"),
                    block(1, 1, 2, f"原声：{late}").replace("CUT-1", "CUT-2")).with_name("成片-含音效.mp4")
                full = loudest(film, 0.2, 0.4)
                self.assertAlmostEqual(loudest(film, 1.008, 1.03) / full, expected, delta=0.08)

    def test_loudness_is_one_gain_and_only_the_peaks_are_held(self):
        # Talk, a near-silence, talk again, with two blows close to full scale.
        self.project.clip(1, sound="aevalsrc='sin(2500*t)*if(between(t,3,5),0.004,0.06)"
                                   "+0.85*sin(5000*t)*(between(t,1,1.03)+between(t,6,6.03))':c=stereo", duration=8)
        delivery, cuts, _ = self.project.write(block(1, 0, 8), head="- 交付响度：-16 LUFS，-3 dBTP\n")
        report = edit.render(self.project.episode, self.project.root, cuts, delivery, burn_subtitles=False)
        film, source = Path(report["成片"]), Path(report["成片"]).with_name("成片-未混音.mp4")
        talk, hush = (loudest(film, *span) / loudest(source, *span) for span in ((2, 2.8), (3.5, 4.5)))
        self.assertGreater(talk, 1.5)
        self.assertAlmostEqual(20 * edit.math.log10(hush / talk), 0, delta=0.3)
        self.assertEqual(len(report["提醒"]), 1, report)
        measured = edit.verify(self.project.episode, cuts, delivery, self.project.root)
        self.assertAlmostEqual(measured["实测响度 LUFS"], -16, delta=1)
        self.assertLessEqual(measured["实测真峰 dBTP"], -3)

    def test_a_film_already_loud_enough_is_only_turned_down(self):
        self.project.clip(1, sound="aevalsrc='0.6*sin(2500*t)'")
        delivery, cuts, _ = self.project.write(block(1, 0, 3), head="- 交付响度：-16 LUFS\n")
        report = edit.render(self.project.episode, self.project.root, cuts, delivery, burn_subtitles=False)
        self.assertNotIn("提醒", report)
        measured = edit.verify(self.project.episode, cuts, delivery, self.project.root)
        self.assertAlmostEqual(measured["实测响度 LUFS"], -16, delta=0.3)

    def test_music_eases_in_and_stops_on_the_moment(self):
        self.project.clip(1, sound="anullsrc", duration=6)
        self.tone("music.wav", 0.5)
        film = self.project.render(block(1, 0, 6, "环境声：media/music.wav（淡入：2）")).with_name("成片-含音效.mp4")
        full = loudest(film, 3, 4)
        self.assertLess(loudest(film, 0.4, 0.5), 0.3 * full)
        self.assertAlmostEqual(loudest(film, 0.95, 1.0) / full, 0.5, delta=0.05)

        self.project.clip(2, sound="anullsrc", duration=3)
        film = self.project.render(
            block(1, 0, 3, "环境声：media/music.wav"), block(2, 0, 3, "环境声：1.00 无（淡出：0）"),
        ).with_name("成片-含音效.mp4")
        self.assertGreater(loudest(film, 3.95, 3.99), 0.95 * full)
        self.assertLess(loudest(film, 4.05, 4.5), 0.001)

    def test_fades_longer_than_the_bed_are_noticed_and_shrink_together(self):
        self.project.clip(1, sound="anullsrc")
        self.tone("music.wav", 0.5)
        blocks = (block(1, 0, 2, "环境声：media/music.wav（淡入：3；淡出：1）"),)
        self.assertEqual(len(self.project.inspect(*blocks)[1]), 1)
        film = self.project.render(*blocks).with_name("成片-含音效.mp4")
        # 1.5 s in and 0.5 s out: the loudest point is where they meet.
        full = loudest(film, 1.4, 1.6)
        self.assertAlmostEqual(loudest(film, 0.7, 0.75) / full, 0.5, delta=0.05)
        self.assertAlmostEqual(loudest(film, 1.75, 1.8) / full, 0.5, delta=0.05)

        # No fade in stays none, however much the fade out has to shrink.
        self.project.clip(2, sound="anullsrc")
        film = self.project.render(block(1, 0, 2, "环境声：1.60 media/music.wav（淡入：0；淡出：3）"),
                                   block(2, 0, 1, "环境声：无")).with_name("成片-含音效.mp4")
        self.assertGreater(loudest(film, 1.6, 1.64), 0.8 * full)
        self.assertLess(loudest(film, 1.95, 1.99), 0.2 * full)

    def test_verify_measures_music_against_everything_said_under_it(self):
        self.project.clip(1, sound="aevalsrc='0.5*sin(6000*t)'")
        self.tone("music.wav", 0.5)
        self.tone("line.wav", 0.25)
        music = "环境声：media/music.wav（增益：-20）"
        for lines, gap in (((music,), 20), ((music, "原声：静音", "配音：0 media/line.wav"), 14),
                           ((music, "原声：静音"), None)):
            with self.subTest(lines=lines):
                self.project.render(block(1, 0, 3, *lines))
                delivery, cuts, _ = edit.parse_cut_list(self.project.episode / edit.CUT_LIST_NAME)
                (row,) = edit.verify(self.project.episode, cuts, delivery, self.project.root)["环境声落点"]
                self.assertIsInstance(row["配乐 LUFS"], float)
                if gap is None:
                    self.assertIsInstance(row["低于原声 dB"], str)
                else:
                    self.assertAlmostEqual(row["低于原声 dB"], gap, delta=0.6)
                    self.assertAlmostEqual(row["同时段原声 LUFS"] - row["配乐 LUFS"], gap, delta=0.6)

    def tone(self, name, level):
        subprocess.run(QUIET + ["-f", "lavfi", "-i", f"aevalsrc='{level}*sin(6000*t)':d=3",
                                str(self.project.media / name)], check=True)

    def test_sound_may_not_reach_past_its_clip_or_the_film(self):
        self.project.clip(1)
        self.project.clip(2)
        for name, blocks in {
            "入点之前": (block(1, 0, 1), block(2, 0.2, 1.2, "原声：提前 0.5")),
            "成片开头": (block(1, 1, 2, "原声：提前 0.5"), block(2, 0, 1)),
            "出点之后": (block(1, 1.8, 2.8, "原声：延后 0.5"), block(2, 0, 1)),
            "成片结尾": (block(1, 0, 1), block(2, 0, 1, "原声：延后 0.5")),
        }.items():
            with self.subTest(name):
                findings, _ = self.project.inspect(*blocks)
                self.assertEqual(len(findings), 1, findings)
                self.assertIn(name, findings[0])
        self.assertEqual(self.project.inspect(
            block(1, 0, 1, "原声：延后 0.5"), block(2, 0.5, 1.5, "原声：提前 0.5"))[0], [])

    def test_a_cut_inside_a_voiced_stretch_is_noticed_until_the_sound_runs_out(self):
        self.project.clip(1, sound="aevalsrc='if(between(t,0.5,1.5),0.3*sin(1900*t),0)'")
        self.project.clip(2, sound="anullsrc")

        def listed(*extra):
            findings, notices = self.project.inspect(block(1, 0.2, 1.2, *extra), block(2, 0, 1))
            self.assertEqual(findings, [])
            return [notice for notice in notices if "有声处" in notice]

        self.assertIn("CUT-1 出点", listed()[0])
        self.assertEqual(listed("原声：延后 0.5"), [])
        self.assertEqual(listed("原声：静音"), [])

    def test_every_cut_opens_on_the_frame_its_in_point_names(self):
        # Each source frame has its own grey, 4 apart, so a skipped or held one shows.
        self.project.clip(1, "color=c=black:size=160x90:rate=24,format=gray,geq=lum='20+4*N',format=yuv420p",
                          duration=2)
        # 5/24 = 0.20833, 13/24 = 0.541667, 20/24 = 0.83333: written short, late and early.
        film = self.project.render(
            block(1, 0.21, 0.46), block(1, 0.542, 0.792).replace("CUT-1", "CUT-2"),
            block(1, 0.83, 1.08).replace("CUT-1", "CUT-3"))
        source, frames = greys(self.project.media / "1.mp4"), greys(film)
        expected = [source[first + step] for first in (5, 13, 20) for step in range(6)]
        self.assertEqual(len(frames), len(expected))
        for got, want in zip(frames, expected):
            self.assertAlmostEqual(got, want, delta=1.5)

    def test_a_picture_that_starts_late_or_sideways_is_read_as_it_plays(self):
        self.project.clip("grey", "color=c=black:size=160x90:rate=24,format=gray,geq=lum='20+4*N',format=yuv420p",
                          duration=2)
        grey = str(self.project.media / "grey.mp4")
        subprocess.run(QUIET + ["-itsoffset", "0.08", "-i", grey, "-i", grey, "-map", "0:v", "-map", "1:a",
                                "-c", "copy", str(self.project.media / "1.mp4")], check=True)
        frames = greys(self.project.render(block(1, 0.5, 1.0)))
        source = greys(grey)
        self.assertEqual(len(frames), 12)
        # 0.50 s in the file is 0.42 s into the picture: frame 10.
        for got, want in zip(frames, source[10:22]):
            self.assertAlmostEqual(got, want, delta=1.5)

        turned = str(self.project.media / "turned.mp4")
        subprocess.run(QUIET + ["-display_rotation", "90", "-i", grey, "-c", "copy", turned], check=True)
        stream = edit.probe_stream(Path(turned))
        self.assertEqual((stream["width"], stream["height"]), (90, 160))

    def test_a_held_last_frame_keeps_its_colour_and_no_frame_is_lost_under_an_overlay(self):
        media = self.project.media
        subprocess.run(QUIET + ["-f", "lavfi", "-i", "color=c=0x9a4632:size=160x90:rate=24,format=rgb24",
                                "-f", "lavfi", "-i", "sine", "-t", "2", "-vf",
                                "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p", "-colorspace", "bt709",
                                "-color_range", "tv", "-c:v", "libx264", "-qp", "0", "-c:a", "aac",
                                str(media / "1.mp4")], check=True)
        subprocess.run(QUIET + ["-i", str(media / "1.mp4"), "-frames:v", "1", str(media / "2.png")], check=True)
        overlay = self.project.root / "overlay.py"
        overlay.write_text(
            "import json, subprocess, sys\n"
            "props = json.load(open(sys.argv[2], encoding='utf-8'))\n"
            "subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=c=black@0:size=160x90:'\n"
            "    'rate=24,format=yuva420p', '-t', str(props['durationInSeconds']), '-c:v', 'libvpx',\n"
            "    '-auto-alt-ref', '0', sys.argv[4]], check=True)\n", encoding="utf-8")
        (self.project.episode / edit.SCREENPLAY_DOCUMENT).write_text("你好\n", encoding="utf-8")
        (self.project.episode / edit.STORYBOARD_DOCUMENT).write_text("## SHOT-2\n", encoding="utf-8")
        held = block(2, 0, 1, "运镜：推近 3%").replace("MOTION-2 · media/2.mp4", "SHOT-2 · media/2.png")
        delivery, cuts, _ = self.project.write(
            block(1, 0, 1).replace("字幕：无", "字幕：你好"), held,
            head="- 画幅与帧率：160×90 · 24fps\n- 片尾淡出：0.20\n")
        report = edit.render(self.project.episode, self.project.root, cuts, delivery, burn_subtitles=True, renderer="remotion",
                             overlay_renderer=f"{shlex.quote(sys.executable)} {shlex.quote(str(overlay))}")
        film = report["成片"]
        times = sorted(float(line.strip(",")) for line in subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "packet=pts_time", "-of",
             "csv=p=0", film], capture_output=True, text=True, check=True).stdout.split())
        self.assertEqual(len(times), 48)
        for number, time in enumerate(times):
            self.assertAlmostEqual(time, number / 24, delta=0.002)
        raw = subprocess.run(
            QUIET[:-1] + ["-i", film, "-vf", "setparams=colorspace=bt709:range=tv,scale=1:1:flags=area,format=rgb24",
                          "-fps_mode", "passthrough", "-f", "rawvideo", "-"], capture_output=True, check=True).stdout
        for moving, still in zip(raw[20 * 3:20 * 3 + 3], raw[30 * 3:30 * 3 + 3]):
            self.assertAlmostEqual(moving, still, delta=3)

    def test_the_film_closes_picture_and_sound_together(self):
        self.project.clip(1)
        film = self.project.render(block(1, 0, 2), head="- 片尾淡出：0.50 秒\n")
        levels = greys(film)
        self.assertGreater(levels[30], 100)
        self.assertLess(levels[-1], 30)
        self.assertLess(loudest(film, 1.95, 2.0), 0.25 * loudest(film, 1.0, 1.4))

    def test_verify_draws_each_cut_and_inspect_reads_a_raw_clip(self):
        self.project.clip(1)
        self.project.clip(2, "color=c=white:size=160x90:rate=24")
        self.project.render(block(1, 0, 1), block(2, 0, 1))
        delivery, cuts, _ = edit.parse_cut_list(self.project.episode / edit.CUT_LIST_NAME)
        preview = edit.verify(self.project.episode, cuts, delivery, self.project.root)["切点预览"]
        self.assertEqual([(row["前段"], row["后段"], row["切点秒"]) for row in preview["切点"]],
                         [("CUT-1", "CUT-2", 1.0)])
        stale = Path(preview["文件"][0]).with_name("切点预览-2.jpg")
        stale.write_bytes(b"old")
        edit.verify(self.project.episode, cuts, delivery, self.project.root)
        self.assertFalse(stale.exists())
        # Three dark cells, then three white ones: the cut falls in the middle.
        raw = subprocess.run(QUIET[:-1] + ["-i", preview["文件"][0], "-vf",
                                           "scale=6:1:flags=area,format=gray", "-f", "rawvideo", "-"],
                             capture_output=True, check=True).stdout
        self.assertTrue(max(raw[:3]) < 160 < 220 < min(raw[3:]), list(raw))

        self.project.clip(
            "raw", "color=c=black:size=160x90:rate=24,geq=lum='if(lt(T,1.5),30,220)':cb=128:cr=128",
            "aevalsrc='if(between(t,0.5,1)+between(t,2,2.5),0.3*sin(1900*t),0)'")
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            status = edit.main(["inspect", str(self.project.media / "raw.mp4")])
        self.assertEqual(status, 0)
        (clip,) = json.loads(printed.getvalue())["素材"]
        self.assertEqual([(shot["起"], shot["止"]) for shot in clip["镜头"]], [(0.0, 1.5), (1.5, 3.0)])
        for shot, (start, end) in zip(clip["镜头"], ((0.5, 1.0), (2.0, 2.5))):
            ((heard_from, heard_to),) = shot["有声"]
            self.assertAlmostEqual(heard_from, start, delta=0.05)
            self.assertAlmostEqual(heard_to, end, delta=0.05)
        self.assertTrue(Path(clip["拼图"]).is_file())

    def test_the_preview_also_shows_cuts_inside_a_clip_and_names_each_kind(self):
        # Clip 1 changes shot by itself at 1.0 and is split, mid-shot, at 2.0.
        self.project.clip(1, "color=c=black:size=160x90:rate=24,"
                             "geq=lum='if(lt(T,1),40,200)':cb=128:cr=128")
        self.project.clip(2, "color=c=black:size=160x90:rate=24")
        self.project.render(block(1, 0, 2), block(3, 2, 3, media=1).replace("MOTION-3", "MOTION-1"),
                            block(2, 0, 1))
        delivery, cuts, _ = edit.parse_cut_list(self.project.episode / edit.CUT_LIST_NAME)
        rows = edit.verify(self.project.episode, cuts, delivery, self.project.root)["切点预览"]["切点"]
        self.assertEqual([(row["切点秒"], row["类型"], row["前段"], row["后段"]) for row in rows], [
            (1.0, "素材内切镜", "CUT-1", "CUT-1"), (2.0, "同镜续接", "CUT-1", "CUT-3"),
            (3.0, "剪辑切点", "CUT-3", "CUT-2")])
        self.assertEqual(rows[0]["素材秒"], 1.0)

        # One cut holding one shot change is still worth a look.
        self.project.render(block(1, 0.5, 2))
        delivery, cuts, _ = edit.parse_cut_list(self.project.episode / edit.CUT_LIST_NAME)
        (row,) = edit.verify(self.project.episode, cuts, delivery, self.project.root)["切点预览"]["切点"]
        self.assertEqual((row["切点秒"], row["素材秒"]), (0.5, 1.0))

    def test_the_reported_sum_is_of_the_written_lengths(self):
        self.project.clip(1)
        self.project.clip(2)
        # 0.51 lies between two source frames; the clip is read from the nearer one.
        delivery, cuts, _ = self.project.write(block(1, 0.51, 1.51), block(2, 0.51, 1.51))
        report = edit.render(self.project.episode, self.project.root, cuts, delivery, burn_subtitles=False)
        self.assertEqual(report["各段时长之和"], 2.0)

    def test_a_still_is_read_by_its_literal_name(self):
        # `frame-%03d` must not be read as a sequence: frame-001 is another picture.
        for name, colour in (("frame-%03d", "white"), ("frame-001", "black")):
            subprocess.run(QUIET + ["-f", "lavfi", "-i", f"color=c={colour}:size=160x90", "-frames:v", "1",
                                    "-update", "1", str(self.project.media / f"{name}.png")], check=True)
        still = block(1, 0, 1).replace("MOTION-1 · media/1.mp4", "SHOT-1 · media/frame-%03d.png")
        self.assertEqual(edit.probe_stream(self.project.media / "frame-%03d.png")["width"], 160)
        film = self.project.render(still, head="- 画幅与帧率：160×90 · 24fps\n")
        self.assertGreater(min(greys(film)), 200)
        means, _ = edit._still_stats("ffmpeg", self.project.media / "frame-%03d.png", (160, 90))
        self.assertGreater(min(means), 200)

    def test_a_still_whose_path_looks_like_a_wildcard_is_read(self):
        # Before ffmpeg 9, `%` followed by a bracket was taken for a wildcard.
        for name in ("50%[定稿]", "50%{b}"):
            with self.subTest(name=name):
                picture = self.project.media / f"{name}.png"
                subprocess.run(QUIET + ["-f", "lavfi", "-i", "color=c=white:size=160x90", "-frames:v", "1",
                                        "-c:v", "png", "-f", "image2pipe", "file:" + str(picture)], check=True)
                still = block(1, 0, 1).replace("MOTION-1 · media/1.mp4", f"SHOT-1 · media/{name}.png")
                film = self.project.render(still, head="- 画幅与帧率：160×90 · 24fps\n")
                self.assertGreater(min(greys(film)), 200)

    def test_the_match_report_marks_a_cut_that_holds_several_shots(self):
        self.project.clip(1, "color=c=black:size=160x90:rate=24,"
                             "geq=lum='if(lt(T,1),40,200)':cb=128:cr=128")
        self.project.clip(2)
        scene = ("EP001-SC001",)
        delivery, cuts, _ = self.project.write(block(1, 0, 2), block(2, 0, 1))
        with patch.object(edit, "_scene_keys", return_value=[scene, scene]):
            report = edit.render(self.project.episode, self.project.root, cuts,
                                 delivery._replace(shot_match=True), burn_subtitles=False)
        self.assertIn("注意", report["自动接镜"]["CUT-1"])
        self.assertNotIn("注意", report["自动接镜"]["CUT-2"])

    def test_inspect_finds_one_short_line_and_its_sheet_keeps_time(self):
        self.project.clip("pct%03d", "color=c=black:size=64x36:rate=24,format=gray,"
                          "geq=lum='20+N',format=yuv420p",
                          "aevalsrc='if(between(t,3,3.35),0.3*sin(1900*t),0)'", duration=9)
        with patch.object(edit, "SHEET_STEP", 2.0):
            clip = edit.inspect_clip(self.project.media / "pct%03d.mp4", self.project.media)
        heard = [span for shot in clip["镜头"] for span in shot["有声"]]
        self.assertEqual(len(heard), 1)
        self.assertAlmostEqual(heard[0][0], 3, delta=0.05)
        self.assertTrue(Path(clip["拼图"]).is_file())
        # One grey per frame: cell n must show the frame at 2n seconds.
        source = greys(self.project.media / "pct%03d.mp4")
        # ffmpeg before 9 takes `%03d` in a picture's name for a numbered sequence.
        raw = subprocess.run(QUIET[:-1] + ["-f", "image2", "-pattern_type", "none", "-i", clip["拼图"],
                                           "-vf", "scale=8:1:flags=area,format=gray", "-f", "rawvideo", "-"],
                             capture_output=True, check=True).stdout
        self.assertGreater(source[-1], source[0])
        for shown, wanted in zip(raw, source[::48]):
            # The sheet is full-range RGB; the clip's levels run 16 to 235.
            self.assertAlmostEqual(shown, (wanted - 16) * 255 / 219, delta=10)


@unittest.skipUnless(has_ffmpeg(), "needs ffmpeg and ffprobe")
class RenderRecordTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.project = Project(Path(directory.name).resolve())
        self.out = self.project.episode / edit.OUTPUT_DIRECTORY
        self.film, self.record = self.out / edit.FILM_NAME, self.out / edit.RENDER_RECORD
        self.project.clip(1)
        self.project.clip(2)
        self.project.clip("bed", duration=1)

    def run_render(self, *flags):
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed):
            status = edit.main(["render", str(self.project.episode), "--project-root",
                                str(self.project.root), *flags])
        self.assertEqual(status, 0, printed.getvalue())
        return json.loads(self.record.read_text(encoding="utf-8"))

    def test_the_record_names_what_the_film_was_made_from(self):
        self.project.write(block(1, 0, 1, "环境声：media/bed.mp4"), block(2, 0, 1), block(3, 1, 2, media=1)
                           .replace("MOTION-3", "MOTION-1"))
        record = self.run_render()
        listing = self.project.episode / edit.CUT_LIST_NAME
        sources = {source.pop("path"): source for source in record.pop("sources")}
        self.assertEqual(record, {
            "version": 1, "film": "成片.mp4", "film_size": self.film.stat().st_size,
            "cut_list_sha256": hashlib.sha256(listing.read_bytes()).hexdigest(),
            "partial": False, "subtitles_burned": True,
            "cuts": [{"id": f"CUT-{number}", "start": number - 1.0, "duration": 1.0} for number in (1, 2, 3)],
        })
        self.assertEqual(set(sources), {f"剧集/EP001/media/{name}.mp4" for name in ("1", "2", "bed")})
        for path, source in sources.items():
            media = self.project.root / path
            self.assertEqual(source, {
                "size": media.stat().st_size, "mtime_ns": media.stat().st_mtime_ns,
                "sha256": hashlib.sha256(media.read_bytes()).hexdigest()})
        self.assertEqual([path.name for path in self.out.glob(".*")], [])

    def test_a_trial_render_says_so(self):
        self.project.write(block(1, 0, 1).replace("字幕：无", "字幕：走吧。"))
        record = self.run_render("--partial", "--no-subtitles")
        self.assertEqual((record["partial"], record["subtitles_burned"]), (True, False))
        # Nothing to burn, so leaving the subtitles out leaves nothing out.
        self.project.write(block(1, 0, 1))
        self.assertTrue(self.run_render("--partial", "--no-subtitles")["subtitles_burned"])

    def test_a_render_that_fails_or_is_stopped_keeps_the_film_and_its_record(self):
        self.project.render(block(1, 0, 1))
        before = self.film.read_bytes(), self.record.read_bytes()
        run, replace = edit._run, edit.os.replace

        def stopped(error):
            def last_step(command):
                if Path(command[-1]).parent == self.out and "成片-渲染中" in command[-1]:
                    Path(command[-1]).write_bytes(b"half a film")
                    raise error
                run(command)
            return patch.object(edit, "_run", side_effect=last_step)

        def busy(source, target):
            if Path(target) == self.film:
                raise PermissionError("in use")
            replace(source, target)

        for name, fault, raised in (
            ("failed", stopped(edit.EditError("x")), edit.EditError),
            ("stopped", stopped(KeyboardInterrupt()), KeyboardInterrupt),
            ("film in use", patch.object(edit.os, "replace", side_effect=busy), edit.EditError),
        ):
            with self.subTest(name), fault, self.assertRaises(raised):
                self.project.render(block(2, 0, 2))
            self.assertEqual((self.film.read_bytes(), self.record.read_bytes()), before)
            self.assertEqual([path.name for path in self.out.glob(".*")], [])

    def shelf(self):
        """What each of the four files holds, None when it is not there."""

        return {name: (self.out / name).read_bytes() if (self.out / name).is_file() else None
                for name in (edit.FILM_NAME, edit.RENDER_RECORD, edit.PREVIOUS_FILM, edit.PREVIOUS_RECORD)}

    def assert_paired(self):
        for film, record in ((edit.FILM_NAME, edit.RENDER_RECORD), (edit.PREVIOUS_FILM, edit.PREVIOUS_RECORD)):
            held = self.shelf()
            if held[film] is not None and held[record] is not None:
                self.assertEqual(json.loads(held[record])["film_size"], len(held[film]), film)

    def version(self, seconds):
        self.project.render(block(1, 0, seconds))
        return self.film.read_bytes(), self.record.read_bytes()

    def test_the_record_places_each_cut_on_whole_frames_of_the_film(self):
        self.project.write(block(2, 0.5, 1.01), block(1, 0, 0.77))
        rows = self.run_render("--partial")["cuts"]
        self.assertEqual([row["id"] for row in rows], ["CUT-2", "CUT-1"])
        self.assertEqual([row["start"] for row in rows], [0, 0.5])
        self.assertAlmostEqual(rows[1]["duration"], 18 / 24, places=5)
        self.assertAlmostEqual(sum(row["duration"] for row in rows), edit.probe_stream(self.film)["duration"],
                               delta=0.03)

    def test_the_replaced_film_is_kept_once_with_its_own_record(self):
        first = self.version(1)
        self.assertEqual(list(self.shelf().values()), [*first, None, None])
        second = self.version(2)
        self.assertEqual(list(self.shelf().values()), [*second, *first])
        third = self.version(1.5)
        self.assertEqual(list(self.shelf().values()), [*third, *second])
        self.assertEqual([path.name for path in self.out.glob(".*")], [])
        delivery, cuts, _ = edit.parse_cut_list(self.project.episode / edit.CUT_LIST_NAME)
        self.assertEqual(edit.verify(self.project.episode, cuts, delivery)["实测时长"], 1.5)

    def test_a_trial_never_becomes_the_previous_version(self):
        first = self.version(1)
        for flags, line in (("--partial",), "字幕：无"), (("--no-subtitles",), "字幕：走吧。"):
            with self.subTest(flags=flags):
                self.project.write(block(2, 0, 2).replace("字幕：无", line))
                delivery, cuts, _ = edit.parse_cut_list(self.project.episode / edit.CUT_LIST_NAME)
                edit.render(self.project.episode, self.project.root, cuts, delivery, burn_subtitles=False,
                            partial="--partial" in flags)
                self.assertEqual(list(self.shelf().values())[2:], list(first))
                full = self.version(1)
                self.assertEqual(list(self.shelf().values()), [*full, *first])

    def test_a_film_without_a_usable_record_is_kept_without_one(self):
        first = self.version(1)
        size = len(first[0])
        for record in (None, b"{", b"\xff", b"[1]", json.dumps({"film_size": size + 1, "partial": True}).encode()):
            with self.subTest(record=record):
                self.film.write_bytes(first[0])
                (self.out / edit.PREVIOUS_RECORD).write_bytes(b"{}")
                self.record.unlink(missing_ok=True)
                if record is not None:
                    self.record.write_bytes(record)
                second = self.version(2)
                self.assertEqual(list(self.shelf().values()), [*second, first[0], None])

    def test_a_film_that_cannot_be_replaced_leaves_all_four_files_alone(self):
        self.version(1)
        self.version(2)
        before = self.shelf()
        replace = edit.os.replace

        def fault(error):
            def swap(source, target):
                if Path(target) == self.film and "渲染中" in Path(source).name:
                    raise error
                replace(source, target)
            return patch.object(edit.os, "replace", side_effect=swap)

        no_links = patch.object(edit.os, "link", side_effect=OSError("not supported"))
        for name, error, raised, disk in (
            ("in use", PermissionError("in use"), edit.EditError, contextlib.nullcontext()),
            ("stopped", KeyboardInterrupt(), KeyboardInterrupt, contextlib.nullcontext()),
            ("in use, no hard links", PermissionError("in use"), edit.EditError, no_links),
        ):
            with self.subTest(name), disk, fault(error), self.assertRaises(raised):
                self.version(1.5)
            self.assertEqual(self.shelf(), before)
            self.assertEqual([path.name for path in self.out.glob(".*")], [])

    def test_killed_at_any_step_no_film_has_another_films_record(self):
        class Killed(BaseException):
            pass

        self.version(1)
        self.version(2)
        start = self.shelf()
        real = {"link": edit.os.link, "replace": edit.os.replace, "unlink": Path.unlink}

        def install(draft, stop, links, partial=False):
            """Install `draft`, killed before file operation number `stop`; whether it was."""

            done = []

            def watched(step):
                def call(*given, **options):
                    # After the kill nothing runs, clean-up included.
                    if len(done) >= stop:
                        raise Killed
                    if step == "link" and not links:
                        raise OSError("not supported")
                    done.append(step)
                    return real[step](*given, **options)
                return call

            with contextlib.ExitStack() as patches:
                for step in real:
                    owner = Path if step == "unlink" else edit.os
                    patches.enter_context(patch.object(owner, step, new=watched(step)))
                try:
                    edit._install_film(
                        draft, self.film, {"film_size": draft.stat().st_size, "partial": partial})
                except Killed:
                    return True
            return False

        draft = self.out / ".成片-渲染中.mp4"

        def reset():
            for path in self.out.glob(".*"):
                path.unlink()
            for name, content in start.items():
                (self.out / name).write_bytes(content)

        for links in (True, False):
            for stop in range(1, 30):
                reset()
                draft.write_bytes(b"a third film")
                killed = install(draft, stop, links)
                with self.subTest(links=links, stop=stop):
                    self.assert_paired()
                    if links:
                        self.assertTrue(self.film.is_file())
                    # The next render picks up from whatever was left: the film
                    # in place, or the one it had just replaced.
                    went_in = self.shelf()[edit.FILM_NAME] == b"a third film"
                    replaced = b"a third film" if went_in else start[edit.FILM_NAME]
                    draft.write_bytes(b"the fourth film!")
                    edit._install_film(draft, self.film, {"film_size": len(b"the fourth film!")})
                    self.assert_paired()
                    self.assertEqual(self.film.read_bytes(), b"the fourth film!")
                    self.assertEqual(self.shelf()[edit.PREVIOUS_FILM], replaced)
                    self.assertEqual([path.name for path in self.out.glob(".*")], [])
                if not killed:
                    break
            else:
                self.fail("the install never finished")

        # However often a trial is stopped, or finds the film in use, the last
        # full version is the one that is kept.
        def in_use(source, target):
            if Path(target) == self.film and Path(source) == draft:
                raise PermissionError("in use")
            real["replace"](source, target)

        for links in (True, False):
            for stop, again in itertools.product(range(1, 14), repeat=2):
                with self.subTest(links=links, stop=stop, again=again):
                    reset()
                    draft.write_bytes(b"a trial")
                    install(draft, stop, links, partial=True)
                    draft.write_bytes(b"another trial")
                    install(draft, again, links, partial=True)
                    self.assert_paired()
                    draft.write_bytes(b"the next film")
                    with patch.object(edit.os, "replace", side_effect=in_use), \
                            self.assertRaises(edit.EditError):
                        edit._install_film(draft, self.film, None)
                    edit._install_film(draft, self.film, {"film_size": len(b"the next film")})
                    self.assertEqual(self.shelf()[edit.PREVIOUS_FILM], start[edit.FILM_NAME])
                    self.assertIn(self.shelf()[edit.PREVIOUS_RECORD], (start[edit.RENDER_RECORD], None))
                    self.assertEqual([path.name for path in self.out.glob(".*.mp4")], [])

    def test_a_trial_stopped_while_going_in_does_not_cost_the_version_it_replaced(self):
        self.version(1)
        replace = edit.os.replace
        for step in (edit.PREVIOUS_FILM, edit.RENDER_RECORD):
            with self.subTest(stopped_before=step):
                replaced = self.version(1.5)

                def stopped(source, target, step=step):
                    if Path(target).name == step:
                        raise KeyboardInterrupt
                    replace(source, target)

                delivery, cuts, _ = self.project.write(block(1, 0, 0.5))
                with patch.object(edit.os, "replace", side_effect=stopped), \
                        self.assertRaises(KeyboardInterrupt):
                    edit.render(self.project.episode, self.project.root, cuts, delivery,
                                burn_subtitles=False, partial=True, cut_list_sha256="x")
                self.assertNotEqual(self.film.read_bytes(), replaced[0])
                full = self.version(2)
                self.assertEqual(list(self.shelf().values()), [*full, *replaced])

    def test_stopped_again_while_repairing_still_knows_the_trial_from_the_version(self):
        replaced = self.version(1.5)
        replace = edit.os.replace

        def stopped(source, target):
            if Path(target).name == edit.RENDER_RECORD:
                raise KeyboardInterrupt
            replace(source, target)

        for seconds, partial in ((0.5, True), (1, False)):
            delivery, cuts, _ = self.project.write(block(1, 0, seconds))
            with patch.object(edit.os, "replace", side_effect=stopped), self.assertRaises(KeyboardInterrupt):
                edit.render(self.project.episode, self.project.root, cuts, delivery,
                            burn_subtitles=False, partial=partial, cut_list_sha256="x")
        full = self.version(2)
        self.assertEqual(list(self.shelf().values()), [*full, *replaced])

    def test_a_previous_version_that_cannot_be_replaced_stays_as_it_was(self):
        first = self.version(1)
        self.version(2)
        replace = edit.os.replace

        def swap(source, target):
            if Path(target).name == edit.PREVIOUS_FILM:
                raise PermissionError("in use")
            replace(source, target)

        delivery, cuts, _ = self.project.write(block(1, 0, 1.5))
        with patch.object(edit.os, "replace", side_effect=swap):
            report = edit.render(self.project.episode, self.project.root, cuts, delivery, burn_subtitles=False)
        self.assertTrue(any(edit.PREVIOUS_FILM in line for line in report["提醒"]))
        self.assertEqual(list(self.shelf().values())[2:], list(first))
        self.assert_paired()
        self.assertEqual([path.name for path in self.out.glob(".*")], [])

    def test_a_new_film_never_sits_beside_the_old_record(self):
        self.project.render(block(1, 0, 1))
        replace = edit.os.replace
        seen = []

        def watched(source, target):
            if Path(target) == self.film:
                seen.append(self.record.exists())
            elif Path(target) == self.record:
                raise OSError("disk full")
            replace(source, target)

        delivery, cuts, _ = self.project.write(block(2, 0, 2))
        with patch.object(edit.os, "replace", side_effect=watched):
            report = edit.render(self.project.episode, self.project.root, cuts, delivery,
                                 burn_subtitles=False)
        self.assertEqual(seen, [False])
        self.assertFalse(self.record.exists())
        self.assertTrue(any(edit.RENDER_RECORD in line for line in report["提醒"]))


if __name__ == "__main__":
    unittest.main()
