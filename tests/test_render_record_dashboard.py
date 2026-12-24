"""The edit tool's real render, read back by the dashboard: both skills agree on what the film is."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.media_require import has_ffmpeg
from tests.test_dashboard_server import ProjectStore, dashboard_server

SUITE = Path(__file__).resolve().parents[1]
EDIT_TOOL = SUITE / "skills/short-drama-edit/scripts/edit_tool.py"
CUT_LIST = """# EP001 剪辑单

- 画幅与帧率：160×90 · 24fps
- 接镜匹配：不做

## CUT-EP001-001 · 开口

- 来源：MOTION-EP001-001 · 制作成果/videos/a.mp4
- 入点：0.00
- 出点：1.00
- 时长：1.00
- 取舍：入点=起；出点=止
- 声音：保留原声
- 环境声：0.20 素材/room.wav（增益：-8；淡入：0.5；淡出：0.4）
- 字幕：无

## CUT-EP001-002 · 回答

- 来源：MOTION-EP001-002 · 制作成果/videos/b.mp4
- 入点：0.00
- 出点：1.00
- 时长：1.00
- 取舍：入点=起；出点=止
- 声音：保留原声
- 环境声：0.50 无（淡出：0）
- 字幕：无
"""


@unittest.skipUnless(has_ffmpeg(), "needs ffmpeg and ffprobe")
class RenderedFilmStateTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        workspace = Path(temporary.name).resolve()
        self.root = workspace / "合成"
        self.episode = self.root / "剧集/EP001"
        (self.episode / "制作成果/videos").mkdir(parents=True)
        (self.root / "素材").mkdir()
        (self.root / "short-drama.json").write_text(
            json.dumps({"project_id": "synthetic", "title": "合成样片"}, ensure_ascii=False), encoding="utf-8"
        )
        (self.episode / "剧本.md").write_text(
            "# EP001\n\n## EP001-SC001 · 内 · 办公室 · 日\n\n甲：走吧。\n", encoding="utf-8"
        )
        (self.episode / "视频提示词.md").write_text(
            "## MOTION-EP001-001 · 甲\n\n## MOTION-EP001-002 · 乙\n", encoding="utf-8"
        )
        self.cut_list = self.episode / "剪辑单.md"
        self.cut_list.write_text(CUT_LIST, encoding="utf-8")
        self.take("a", "red")
        self.take("b", "blue")
        self.bed(120)
        self.store = ProjectStore(workspace, dashboard_server.load_project_tool(SUITE / "skills/short-drama"))
        self.addCleanup(self.store.close)
        self.project = self.store.discover()[0][0]["id"]

    @staticmethod
    def ffmpeg(*arguments: str) -> None:
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *arguments], check=True)

    def take(self, name: str, colour: str) -> None:
        self.ffmpeg(
            "-f", "lavfi", "-i", f"color=c={colour}:s=160x90:r=24:d=2", "-f", "lavfi", "-i", "sine=frequency=300:d=2",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            str(self.episode / f"制作成果/videos/{name}.mp4"),
        )

    def bed(self, frequency: int) -> None:
        self.ffmpeg("-f", "lavfi", "-i", f"sine=frequency={frequency}:d=1", str(self.root / "素材/room.wav"))

    def render(self, *flags: str) -> None:
        done = subprocess.run(
            [sys.executable, "-B", str(EDIT_TOOL), "render", str(self.episode), "--project-root", str(self.root), *flags],
            capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"}, check=False,
        )
        self.assertEqual(done.returncode, 0, f"{done.stdout}\n{done.stderr}")

    def film(self):
        return self.store.series(self.project)["episodes"][0]["film"]

    def test_the_page_knows_which_film_a_real_render_left(self) -> None:
        whole = {"match": "current", "partial": False, "subtitles": True}
        self.assertIsNone(self.film())
        self.render()
        self.assertEqual(self.film(), whole)
        first = self.store.episode(self.project, "EP001")
        self.assertEqual(first["problems"], [])
        self.assertEqual(set(first["media"]["clips"]), {"CUT-EP001-001", "CUT-EP001-002"})
        # What ffmpeg writes is read the way it was meant: the frame of the cut list, and a sound track.
        self.assertEqual(first["media"]["shapes"][first["media"]["film"]], [160, 90])
        self.assertIs(first["media"]["sound"][first["media"]["film"]], True)

        # The cut list moved on; rendering again catches up, under another address.
        self.cut_list.write_text(CUT_LIST.replace("· 回答", "· 他回答"), encoding="utf-8")
        self.assertEqual(self.film()["match"], "cut")
        self.render()
        self.assertEqual(self.film(), whole)
        film = first["media"]["film"]
        self.assertNotEqual(self.store.episode(self.project, "EP001")["media"]["stamps"][film], first["media"]["stamps"][film])

        # Another take under the same name, and a bed kept outside the episode.
        for replace in (lambda: self.take("a", "yellow"), lambda: self.bed(90)):
            replace()
            self.assertEqual(self.film()["match"], "source")
            self.render()
            self.assertEqual(self.film(), whole)

        # A trial of one cut, then the full list again without rendering it.
        self.cut_list.write_text(CUT_LIST.split("## CUT-EP001-002")[0], encoding="utf-8")
        self.render("--partial")
        self.assertEqual(self.film(), {**whole, "partial": True})
        self.cut_list.write_text(CUT_LIST, encoding="utf-8")
        self.assertEqual(self.film(), {"match": "cut", "partial": True, "subtitles": True})

        self.cut_list.write_text(CUT_LIST.replace("- 字幕：无", "- 字幕：走吧。", 1), encoding="utf-8")
        self.render("--no-subtitles")
        self.assertEqual(self.film(), {**whole, "subtitles": False})


if __name__ == "__main__":
    unittest.main()
