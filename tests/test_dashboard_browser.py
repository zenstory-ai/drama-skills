"""Real-browser regressions for creator-facing Dashboard behaviour."""

import io
import json
import os
import re
import shutil
import struct
import tempfile
import threading
import unittest
import wave
import zlib
from pathlib import Path
from urllib.parse import quote

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # pragma: no cover - exercised by dependency-free local runs
    if os.environ.get("DASHBOARD_BROWSER_REQUIRED") == "1":
        raise
    expect = sync_playwright = None

from tests.test_dashboard_server import (
    EXAMPLE,
    PIXEL,
    STILL_CUT_LIST,
    create_server,
    make_creator_project,
    make_project,
    movie,
    write_render_record,
)

# Speaker, listener, speaker again: the listener's line starts early, over the
# first cut, and is written there as the format spec asks.
SPLIT_CUT_LIST = """# EP001 剪辑单

- 画幅与帧率：1080×1920 · 24fps
- 接镜匹配：无
- 片尾淡出：0.8 秒

## CUT-EP001-001 · 开口

- 来源：MOTION-EP001-001 · 制作成果/videos/cup.mp4
- 入点：0.50
- 出点：3.50
- 时长：3.00
- 原声：增益 -6；延后 1.5 秒
- 字幕 1：0.20-1.40 钥匙在你那里。
- 字幕 2：2.60-3.00 不在。

## CUT-EP001-002 · 听的人

- 来源：MOTION-EP001-002 · 制作成果/videos/laugh.mp4
- 入点：1.00
- 出点：3.00
- 时长：2.00
- 原声：提前 0.5 秒
- 画面：亮度 0.05 饱和 1.1

## CUT-EP001-003 · 追问

- 来源：MOTION-EP001-001 · 制作成果/videos/cup.mp4
- 入点：4.50
- 出点：8.50
- 时长：4.00
- 原声：静音
- 重放：他反复想起这一刻
- 字幕：0.50-2.00 那在谁那里？
"""


def tone(seconds: int) -> bytes:
    """Something a <video> element can really play and seek, without ffmpeg."""

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as track:
        track.setparams((1, 1, 8000, 0, "NONE", ""))
        track.writeframes(b"\x80" * 8000 * seconds)
    return buffer.getvalue()

NO_OVERFLOW = """() => {
  const width = document.documentElement.clientWidth;
  const escaped = [...document.querySelectorAll('body *')].filter((node) => {
    const box = node.getBoundingClientRect();
    if (!box.width || box.right <= width + 1) return false;
    for (let parent = node.parentElement; parent; parent = parent.parentElement) {
      if (['auto', 'hidden', 'scroll'].includes(getComputedStyle(parent).overflowX)) return false;
    }
    return true;
  });
  return [document.documentElement.scrollWidth - width, escaped.slice(0, 5).map((node) => node.tagName + '.' + node.className)];
}"""


class Browser:
    """One server over a temporary workspace and one Chromium, shared by a test class."""

    @classmethod
    def start(cls, workspace: Path) -> None:
        cls.server = create_server(workspace, port=0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        cls.thread.start()
        host, port = cls.server.server_address[:2]
        cls.origin = f"http://{host}:{port}"
        cls.url = f"{cls.origin}/#{cls.server.access_token}"
        cls.playwright = sync_playwright().start()
        try:
            try:
                cls.browser = cls.playwright.chromium.launch(headless=True)
            except Exception:
                cls.browser = cls.playwright.chromium.launch(headless=True, channel="chrome")
        except Exception:
            cls.playwright.stop()
            cls.server.shutdown()
            cls.server.server_close()
            cls.thread.join(timeout=3)
            raise

    @classmethod
    def stop(cls) -> None:
        cls.browser.close()
        cls.playwright.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)

    def open(self, width: int = 1440, height: int = 900, route: str = "#/", **options):
        context = self.browser.new_context(
            viewport={"width": width, "height": height}, reduced_motion="reduce", **options
        )
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto(self.url)
        expect(page.locator("#view")).to_have_attribute("data-state", "ready")
        if route != "#/":
            self.go(page, route)
        return page

    @staticmethod
    def go(page, route: str) -> None:
        page.evaluate("(hash) => { location.hash = hash; }", route)
        page.wait_for_function(
            "(hash) => { const v = document.querySelector('#view'); return v.dataset.route === hash && v.dataset.state === 'ready'; }",
            arg=route,
        )

    def assertNoHorizontalOverflow(self, page) -> None:
        extra, escaped = page.evaluate(NO_OVERFLOW)
        self.assertEqual((extra, escaped), (0, []))


@unittest.skipUnless(sync_playwright, "Playwright is unavailable")
class CreatorDeskBrowserTests(Browser, unittest.TestCase):
    """The stage views over a creator-first project with a cut list, media and a review."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        workspace = Path(cls.temporary.name)
        cls.project = workspace / "creator"
        make_creator_project(cls.project)
        for number in range(3, 9):
            (cls.project / f"剧集/EP{number:03d}").mkdir()
        cls.start(workspace)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.stop()
        cls.temporary.cleanup()

    def test_overview_lists_every_episode_and_leads_with_what_must_change(self) -> None:
        page = self.open()
        cards = page.locator(".ep-card")
        self.assertEqual(
            cards.evaluate_all("nodes => nodes.map((node) => node.dataset.episode)"),
            [f"EP{number:03d}" for number in range(1, 9)],
        )
        expect(cards.first).to_contain_text("1 条必须改")
        expect(page.locator("#nextSteps")).to_have_count(0)
        cards.nth(1).click()
        page.wait_for_function("() => location.hash === '#/EP002'")

    def test_creator_first_overview_avoids_redundant_status_fetch_and_shows_cut_only_duration(self) -> None:
        episode = self.project / "剧集/EP004"
        (episode / "剪辑单.md").write_text(STILL_CUT_LIST, encoding="utf-8")
        self.addCleanup(lambda: (episode / "剪辑单.md").unlink())
        status_requests: list[str] = []
        context = self.browser.new_context(
            viewport={"width": 1440, "height": 900}, reduced_motion="reduce"
        )
        self.addCleanup(context.close)
        page = context.new_page()
        page.on(
            "request",
            lambda req: status_requests.append(req.url) if "/api/status" in req.url else None,
        )
        page.goto(self.url)
        expect(page.locator("#view")).to_have_attribute("data-state", "ready")
        self.assertEqual(status_requests, [])
        expect(page.locator('.ep-card[data-episode="EP004"]')).to_contain_text("0:07")

    def test_copy_to_assistant_puts_a_request_on_the_clipboard_instead_of_producing(self) -> None:
        page = self.open(route="#/EP001/review")
        page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.origin)
        page.get_by_role("button", name="复制修改请求").first.click()
        expect(page.locator("#toast")).to_contain_text("已复制")
        self.assertIn("REV-001", page.evaluate("() => navigator.clipboard.readText()"))

    def test_the_stage_bar_is_the_episodes_progress(self) -> None:
        page = self.open(route="#/EP001")
        tabs = page.locator("#stagebar .tab")
        self.assertEqual(
            tabs.evaluate_all("nodes => nodes.map((node) => node.querySelector('.lbl').textContent)"),
            ["概况", "剧本", "设定", "分镜", "提示词", "成片"],
        )
        expect(page.locator('#stagebar [data-stage="board"] .meta')).to_have_text("22 镜")
        expect(page.locator('#stagebar [data-stage="review"]')).to_have_count(0)
        page.locator('#stagebar [data-stage="script"]').click()
        page.wait_for_function("() => location.hash === '#/EP001/script'")
        expect(page.locator('#stagebar [aria-current="page"]')).to_have_attribute("data-stage", "script")
        self.go(page, "#/EP002")
        expect(page.locator('#stagebar [data-stage="board"] .meta')).to_have_text("未写")

    def test_rhythm_strip_is_proportional_and_metrics_follow_the_profile(self) -> None:
        page = self.open(route="#/EP001/board")
        bars = page.locator(".strip-bars .sb")
        expect(bars).to_have_count(22)
        widths = bars.evaluate_all("nodes => nodes.map((node) => node.getBoundingClientRect().width)")
        # SHOT-002 is 4 s and SHOT-003 is 2 s: twice the width, less the gap.
        self.assertAlmostEqual(widths[1] / widths[2], 2, delta=0.15)
        expect(page.locator('.sb[data-shot="SHOT-EP001-006"]')).to_have_class(re.compile(r"\bunsized\b"))
        expect(page.locator(".sb .cl")).to_have_count(11)
        cards = page.locator("#boardMetrics .gauge")
        # A target without a tolerance is reported as a distance, not judged.
        expect(cards.nth(0)).to_contain_text(re.compile(r"目标 60 秒 · (多|少) [\d.]+ 秒"))
        expect(cards.nth(0).locator(".status")).to_have_count(0)
        expect(cards.nth(2)).to_contain_text("50%")
        expect(cards.nth(3)).to_contain_text("留意")
        # The one bound start frame is shown; the others are shot-size diagrams.
        expect(page.locator(".shot .thumb img")).to_have_count(1)
        # Every colour on the strip has its word under it, and a verdict sits by its own label.
        colours = "(nodes) => [...new Set(nodes.map((node) => getComputedStyle(node).backgroundColor))].sort()"
        self.assertEqual(
            page.locator(".strip-key i:not(.close)").evaluate_all(colours), bars.evaluate_all(colours))
        gap = cards.nth(2).evaluate(
            "(node) => node.querySelector('.status').getBoundingClientRect().left - node.querySelector('.k span').getBoundingClientRect().right")
        self.assertLess(gap, 16)

    def test_shots_without_a_length_are_not_drawn_as_very_short_ones(self) -> None:
        board = self.project / "剧集/EP001/分镜.md"
        original = board.read_text(encoding="utf-8")
        self.addCleanup(board.write_text, original, encoding="utf-8")
        head, *shots = re.split(r"(?m)^(?=## SHOT-)", original)
        board.write_text(head + "".join(
            re.sub(r"(?m)^- 时长：.*\n", "", shot) if index % 2 else shot for index, shot in enumerate(shots)), encoding="utf-8")
        page = self.open(route="#/EP001/board")
        expect(page.locator(".shot")).to_have_count(22)
        bars = page.locator(".strip-bars .sb")
        expect(bars).to_have_count(11)
        self.assertGreater(min(bars.evaluate_all("nodes => nodes.map((node) => node.getBoundingClientRect().width)")), 40)

    def test_the_shot_drawer_follows_the_strip_and_the_keyboard(self) -> None:
        page = self.open(route="#/EP001/board")
        page.locator('.sb[data-shot="SHOT-EP001-004"]').click()
        page.wait_for_function("() => location.hash === '#/EP001/board/SHOT-EP001-004'")
        drawer = page.locator("#inspector")
        expect(drawer).to_be_visible()
        expect(drawer.locator(".ins-head .t")).to_have_text("没有针眼的手")
        expect(page.locator(".sb.sel")).to_have_attribute("data-shot", "SHOT-EP001-004")
        page.keyboard.press("ArrowRight")
        page.wait_for_function("() => location.hash === '#/EP001/board/SHOT-EP001-005'")
        expect(drawer.locator(".ins-head .id")).to_have_text("SHOT-EP001-005")
        page.keyboard.press("Escape")
        page.wait_for_function("() => location.hash === '#/EP001/board'")
        expect(drawer).to_be_hidden()

    def test_script_reads_as_a_screenplay_with_links_from_the_cut_list(self) -> None:
        page = self.open(route="#/EP001/script")
        expect(page.locator(".slug")).to_have_count(2)
        expect(page.locator(".dlg")).to_have_count(12)
        expect(page.locator(".dlg.vo").first).to_contain_text("上辈子，我死在病床上。")
        expect(page.locator(".onscreen")).to_have_count(5)
        # A line links to a shot only where the cut list quotes it as a subtitle.
        quoted = page.locator('.dlg[data-line="都听见了。新媒体这摊子，本来就是空白。"] .shotref')
        expect(quoted).to_have_attribute("href", "#/EP001/board/SHOT-EP001-002")
        expect(page.locator('.dlg[data-line="空白才好。"] .shotref')).to_have_count(0)
        expect(page.locator('.dlg .shotref[href$="SHOT-EP001-001"]')).to_have_count(1)
        page.locator(".slug .go").first.click()
        page.wait_for_function("() => location.hash === '#/EP001/board?scene=EP001-SC001'")
        expect(page.locator(".shot")).to_have_count(13)
        expect(page.locator(".blocking-card")).to_have_count(1)
        expect(page.locator('.blocking-card[data-scene="EP001-SC001"] dd').first).to_contain_text("办公桌")
        page.locator(".shot").first.click()
        expect(page.locator("#insBlocking")).to_contain_text("机位侧")

    def test_settings_cards_show_locks_and_filter_the_storyboard(self) -> None:
        page = self.open(route="#/EP001/settings")
        card = page.locator('.asset[data-entry="江晨"]')
        expect(card.locator(".lock .surface")).to_have_text("pine-green lapel service jacket")
        expect(card.locator(".pstrip i")).to_have_count(22)
        expect(card.locator(".pstrip i.lk")).to_have_count(11)
        expect(page.locator(".era .p")).to_have_text("当下（2020 年代）")
        card.get_by_role("link", name="在分镜里筛出").click()
        page.wait_for_function("() => location.hash.startsWith('#/EP001/board?entity=')")
        expect(page.locator(".filter-note")).to_contain_text("江晨")
        expect(page.locator(".shot")).to_have_count(13)

    def test_prompts_copy_verbatim_and_count_what_was_copied(self) -> None:
        page = self.open(route="#/EP001/prompts/video")
        page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.origin)
        source = (EXAMPLE / "视频提示词.md").read_text(encoding="utf-8").split("\n")
        first = source[source.index("### 可复制提示词") + 1][2:]
        expect(page.locator("#copyProgress")).to_have_text("0 / 22")
        page.locator(".copybar").get_by_role("button", name="复制下一条").click()
        expect(page.locator("#copyProgress")).to_have_text("1 / 22")
        self.assertEqual(page.evaluate("() => navigator.clipboard.readText()"), first)
        expect(page.locator('.pcard[data-key="MOTION-EP001-001"]')).to_have_class(re.compile(r"\bcopied\b"))
        page.get_by_role("button", name="清除标记").click()
        expect(page.locator("#copyProgress")).to_have_text("0 / 22")

    def test_film_view_lays_the_cut_list_on_a_timeline(self) -> None:
        page = self.open(route="#/EP001/film")
        expect(page.locator(".tl-cut")).to_have_count(3)
        expect(page.locator(".tl-sub")).to_have_count(3)
        expect(page.locator(".tl-txt")).to_have_count(4)
        expect(page.locator(".tl-sfx")).to_have_count(2)
        expect(page.locator("#film")).to_have_count(1)
        widths = page.locator(".tl-cut").evaluate_all("nodes => nodes.map((node) => node.getBoundingClientRect().width)")
        self.assertAlmostEqual(widths[1] / widths[2], 2, delta=0.1)
        page.locator("#r-CUT-EP001-002").click()
        expect(page.locator("#r-CUT-EP001-002")).to_have_class(re.compile(r"\bon\b"))
        expect(page.locator("#nowCut")).to_contain_text("四个号，四个粉")
        # Clips come only from 来源: SHOT-002 has a file named after it, and still waits.
        self.go(page, "#/EP001/film/clips")
        tiles = page.locator("[data-shot-tile]")
        self.assertEqual(tiles.evaluate_all("nodes => nodes.filter((node) => node.dataset.hasClip === '1').map((node) => node.dataset.shotTile)"), ["SHOT-EP001-001"])

    def test_film_view_marks_still_cuts_and_lays_voice_lines_on_their_own_track(self) -> None:
        episode = self.project / "剧集/EP003"
        (episode / "剪辑单.md").write_text(STILL_CUT_LIST, encoding="utf-8")
        (episode / "制作成果/images").mkdir(parents=True)
        (episode / "制作成果/images/002.png").write_bytes(PIXEL)
        self.addCleanup(lambda: (episode / "剪辑单.md").unlink())
        page = self.open(route="#/EP003/film")
        expect(page.locator(".tl-cut")).to_have_count(3)
        self.assertEqual(
            page.locator(".tl-cut").evaluate_all("nodes => nodes.map((node) => node.classList.contains('still'))"),
            [False, True, True],
        )
        expect(page.locator(".tl-voice")).to_have_count(4)
        expect(page.locator(".tl-sfx:not(.tl-voice)")).to_have_count(1)
        lefts = page.locator(".tl-voice").evaluate_all("nodes => nodes.map((node) => node.getBoundingClientRect().left)")
        self.assertEqual(lefts, sorted(lefts))
        # The last cut's line is a J-cut: it is heard before its picture starts.
        cut_left = page.locator(".tl-cut").nth(2).evaluate("node => node.getBoundingClientRect().left")
        self.assertLess(lefts[-1], cut_left)
        expect(page.locator("#r-CUT-EP001-002")).to_contain_text("静帧 · 推近 2.5%/秒")
        expect(page.locator("#r-CUT-EP001-002")).to_contain_text("S_room.mp3")
        expect(page.locator("#r-CUT-EP001-003")).to_contain_text("静帧 · 固定")
        expect(page.locator("#r-CUT-EP001-002")).to_contain_text("L02.mp3")

    def test_a_self_check_is_not_shown_like_an_independent_review(self) -> None:
        review = self.project / "审查/EP001-审查.md"
        original = review.read_text(encoding="utf-8")
        self.addCleanup(review.write_text, original, encoding="utf-8")
        said = []
        for kind in ("独立 reviewer", "自检"):
            review.write_text(original.replace("独立 reviewer", kind), encoding="utf-8")
            said.append(self.open(route="#/EP001/review").locator(".verdict .vm").inner_text())
        self.assertIn("剧本", said[0])
        self.assertNotEqual(*said)

    def test_review_findings_link_to_where_they_are(self) -> None:
        page = self.open(route="#/EP001/review")
        finding = page.locator("#f-REV-001")
        expect(finding).to_contain_text("先给周薄森半拍停顿")
        self.assertNotIn("STY-14", page.locator("#view").inner_text())
        finding.get_by_role("link", name="镜 011").click()
        page.wait_for_function("() => location.hash === '#/EP001/board/SHOT-EP001-011'")
        expect(page.locator("#inspector .refstate.must")).to_contain_text("空白才好")
        self.go(page, "#/EP001/review")
        page.locator('[data-rf="could"]').click()
        expect(page.locator(".finding")).to_have_count(1)

    def test_search_jumps_to_the_line_it_found(self) -> None:
        page = self.open(route="#/EP001/board")
        page.keyboard.press("Control+k")
        expect(page.locator("#palette")).to_be_visible()
        page.fill("#palq", "空白才好")
        expect(page.locator(".pal-item").first).to_be_visible()
        expect(page.locator(".pal-item mark").first).to_have_text("空白才好")
        page.locator(".pal-item", has_text="江晨").first.click()
        page.wait_for_function("() => location.hash === '#/EP001/script/EP001-SC001'")
        expect(page.locator(".dlg.hl")).to_contain_text("空白才好")
        page.keyboard.press("/")
        page.locator('[data-scope="series"]').click()
        page.fill("#palq", "空白才好")
        expect(page.locator(".pal-item .w", has_text="EP002").first).to_be_visible()

    def test_editing_saves_markdown_and_refuses_to_overwrite_a_newer_file(self) -> None:
        page = self.open(route="#/EP001/board/SHOT-EP001-011")
        page.get_by_role("link", name="在分镜.md 里编辑这一镜").click()
        expect(page.locator("#editState")).to_have_text("已载入")
        editor = page.locator("#editor")
        caret = editor.evaluate("node => node.value.slice(node.selectionStart, node.selectionStart + 18)")
        self.assertEqual(caret, "## SHOT-EP001-011 ")
        path = self.project / "剧集/EP001/分镜.md"
        original = path.read_text(encoding="utf-8")
        self.addCleanup(path.write_text, original, encoding="utf-8")
        editor.evaluate("node => { node.value = node.value.replace('## SHOT-EP001-011 · 冷茶', '## SHOT-EP001-011 · 凉茶'); node.dispatchEvent(new Event('input')); }")
        path.write_text(original + "\n<!-- 别处的修改 -->\n", encoding="utf-8")
        page.keyboard.press("Control+s")
        expect(page.locator("#saveError")).to_have_attribute("data-conflict", "1")
        self.assertIn("别处的修改", path.read_text(encoding="utf-8"))
        page.once("dialog", lambda dialog: dialog.accept())
        page.get_by_role("button", name="载入磁盘版本").click()
        expect(page.locator("#editState")).to_have_text("已载入")
        editor.evaluate("node => { node.value = node.value.replace('## SHOT-EP001-011 · 冷茶', '## SHOT-EP001-011 · 凉茶'); node.dispatchEvent(new Event('input')); }")
        page.get_by_role("button", name="保存").click()
        expect(page.locator("#editState")).to_contain_text("已保存")
        saved = path.read_text(encoding="utf-8")
        self.assertIn("## SHOT-EP001-011 · 凉茶", saved)
        self.assertIn("别处的修改", saved)
        # The structured view reads the saved Markdown.
        self.go(page, "#/EP001/board/SHOT-EP001-011")
        expect(page.locator("#inspector .ins-head .t")).to_have_text("凉茶")

    def test_typing_while_background_reload_is_in_flight_keeps_the_draft(self) -> None:
        path = self.project / "剧集/EP001/剧本.md"
        original = path.read_bytes()
        self.addCleanup(path.write_bytes, original)
        page = self.open(route=f"#/edit?path={quote('剧集/EP001/剧本.md')}")
        editor = page.locator("#editor")
        editor.blur()
        path.write_bytes(original + b"\n<!-- newer disk version -->\n")
        original_value = editor.input_value()
        draft = original_value + "\n我的新草稿\n"

        def edit_during_reload(route):
            response = route.fetch()
            editor.fill(draft)
            route.fulfill(response=response)

        page.route("**/api/file?*", edit_during_reload, times=1)
        page.evaluate("() => window.dispatchEvent(new Event('focus'))")
        expect(page.locator("#externalUpdateBanner")).to_be_visible(timeout=4500)
        expect(editor).to_have_value(draft)
        expect(page.locator("#saveButton")).to_be_enabled()
        self.assertIn(b"newer disk version", path.read_bytes())

    def test_undo_during_save_remains_protected_when_leaving(self) -> None:
        path = self.project / "剧集/EP001/剧本.md"
        original = path.read_bytes()
        self.addCleanup(path.write_bytes, original)
        page = self.open(route=f"#/edit?path={quote('剧集/EP001/剧本.md')}")
        editor = page.locator("#editor")
        initial = editor.input_value()
        editor.press("ControlOrMeta+End")
        editor.press("x")
        submitted = editor.input_value()
        self.assertNotEqual(submitted, initial)
        prompts = []

        def cancel(dialog):
            prompts.append(dialog.type)
            dialog.dismiss()

        def undo_before_receipt(route):
            response = route.fetch()
            editor.press("ControlOrMeta+z")
            expect(editor).to_have_value(initial)
            page.evaluate("() => { location.hash = '#/EP001/script'; }")
            page.wait_for_function("() => location.hash.startsWith('#/edit') || !document.querySelector('#editor')")
            route.fulfill(response=response)

        page.on("dialog", cancel)
        page.route("**/api/file?*", undo_before_receipt, times=1)
        page.get_by_role("button", name="保存").click()
        expect(page.locator("#saveButton")).to_be_enabled(timeout=3500)
        self.assertEqual(prompts, ["confirm"])
        expect(editor).to_have_value(initial)
        self.assertEqual(path.read_text(encoding="utf-8"), submitted)

    def test_reverting_an_edit_of_a_crlf_document_clears_the_dirty_state(self) -> None:
        path = self.project / "剧集/EP001/剧本.md"
        original = path.read_bytes()
        self.addCleanup(path.write_bytes, original)
        windows_text = original.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        path.write_bytes(windows_text)
        page = self.open(route=f"#/edit?path={quote('剧集/EP001/剧本.md')}")
        editor = page.locator("#editor")
        initial_value = editor.input_value()
        editor.fill(initial_value + "临时文字")
        expect(page.locator("#saveButton")).to_be_enabled()
        editor.fill(initial_value)
        expect(page.locator("#saveButton")).to_be_disabled(timeout=1500)
        self.assertEqual(path.read_bytes(), windows_text)
        editor.fill(initial_value + "新增一行\n")
        page.get_by_role("button", name="保存").click()
        expect(page.locator("#editState")).to_contain_text("已保存")
        expect(page.locator("#saveButton")).to_be_disabled()
        self.assertEqual(path.read_bytes(), windows_text + "新增一行\r\n".encode())

    def test_phone_width_keeps_every_view_inside_the_screen(self) -> None:
        page = self.open(390, 844)
        for route in (
            "#/", "#/EP001", "#/EP001/script", "#/EP001/settings", "#/EP001/board",
            "#/EP001/board/SHOT-EP001-004", "#/EP001/prompts/video", "#/EP001/film",
            "#/EP001/review", "#/files",
        ):
            with self.subTest(route=route):
                self.go(page, route)
                self.assertNoHorizontalOverflow(page)
        self.go(page, "#/EP001/board/SHOT-EP001-004")
        box = page.locator("#inspector").bounding_box()
        self.assertEqual((box["x"], box["width"]), (0, 390))
        self.go(page, "#/EP001/film")
        current = page.locator('#stagebar [aria-current="page"]').bounding_box()
        self.assertLessEqual(current["x"] + current["width"], 390)

    def test_zenstory_cuts_and_mobile_board_metrics_and_theme_toggle(self) -> None:
        # 1440x900: scene blocking collapsed by default so first shot card enters the fold.
        page = self.open(1440, 900, route="#/EP001/board")
        details = page.locator("#boardBlockingDetails")
        expect(details).to_be_visible()
        self.assertFalse(details.evaluate("node => node.open"))
        first_shot_top = page.locator(".shot").first.bounding_box()["y"]
        self.assertLess(first_shot_top, 900)
        # Prompts stage bar count matches all sub-tabs including keyframes.
        self.go(page, "#/EP001/prompts/video")
        stage_prompts = page.locator('#stagebar [data-stage="prompts"] .meta').inner_text()
        self.assertEqual(stage_prompts, "48 条")
        # Overview maps motion_comic -> 二维动态漫 and episode settings summary is concise.
        self.go(page, "#/")
        expect(page.locator(".profile")).to_contain_text("二维动态漫")
        self.assertNotIn("motion_comic", page.locator("#view").inner_text())
        self.go(page, "#/EP001")
        expect(page.locator('.pl-row[href="#/EP001/settings"]')).to_contain_text("7 项 · 人物 2 · 地点 2 · 道具 3")
        # Review page remains directly viewable without contradicting 编辑原文.
        self.go(page, "#/EP001/review")
        self.assertNotIn("只读；修改请交给助手", page.locator(".head .sub").inner_text())
        # 390x844 mobile: theme button visible & working; board metrics are 2x2 with .rule visible.
        mobile = self.open(390, 844, route="#/EP001/board")
        theme_btn = mobile.locator(".theme-btn")
        expect(theme_btn).to_be_visible()
        theme_btn.click()
        self.assertIn(mobile.evaluate("() => document.documentElement.dataset.theme"), ("light", "dark"))
        rules = mobile.locator("#boardMetrics .gauge .rule")
        expect(rules).to_have_count(4)
        expect(rules.first).to_be_visible()
        cols = mobile.locator("#boardMetrics .gauge").evaluate_all(
            "nodes => nodes.map((n) => Math.round(n.getBoundingClientRect().x))"
        )
        # 2x2 grid: row 1 has 2 distinct x positions, row 2 aligns with row 1.
        self.assertEqual(cols[0], cols[2])
        self.assertEqual(cols[1], cols[3])
        self.assertNotEqual(cols[0], cols[1])

    def test_missing_start_frame_is_distinguished_from_text_to_video(self) -> None:
        board_path = self.project / "剧集/EP001/分镜.md"
        original = board_path.read_text(encoding="utf-8")
        self.addCleanup(board_path.write_text, original, encoding="utf-8")
        patched = original.replace(
            "## SHOT-EP001-004 · 没有针眼的手\n",
            "## SHOT-EP001-004 · 没有针眼的手\n- 输入参考图：REF-START-004（顺序：1）· 剧集/EP001/制作成果/images/missing-frame.png《起始帧》（用途：起始帧；控制：构图、人物位置；不得控制：镜头运动）\n",
            1,
        )
        # Remove any existing 输入参考图 inside SHOT-EP001-004 section after our inserted line.
        patched = re.sub(
            r"(## SHOT-EP001-004 · 没有针眼的手\n- 输入参考图：REF-START-004[^\n]*\n[\s\S]*?)\n- 输入参考图：[^\n]+",
            r"\1",
            patched,
            count=1,
        )
        board_path.write_text(patched, encoding="utf-8")
        page = self.open(route="#/EP001/board")
        card = page.locator('#c-SHOT-EP001-004')
        expect(card.locator(".thumb.thumb-missing")).to_have_count(1)
        expect(card.locator(".missing-badge")).to_contain_text("缺图")
        card.click()
        drawer = page.locator("#inspector")
        expect(drawer.locator(".ins-media-note.missing")).to_contain_text("起始帧文件缺失")
        expect(drawer.locator(".refstate.missing")).to_contain_text("起始帧文件缺失")
        expect(drawer.locator(".refstate.missing")).to_contain_text("missing-frame.png")
        # Contrast with an unbound text-to-video shot, and with one that has references and no picture yet.
        self.go(page, "#/EP001/board/SHOT-EP001-006")
        expect(drawer.locator(".ins-media-note")).to_contain_text("文生视频")
        self.go(page, "#/EP001/board/SHOT-EP001-005")
        expect(drawer.locator(".refstate.bound, .refstate.pending")).to_have_count(1)
        expect(drawer.locator(".ins-media-note")).not_to_contain_text("文生视频")

    def test_hot_reload_zero_change_silent_in_place_and_drawer_focus_preservation(self) -> None:
        board_path = self.project / "剧集/EP001/分镜.md"
        script_path = self.project / "剧集/EP001/剧本.md"
        ep2_script = self.project / "剧集/EP002/剧本.md"
        orig_board = board_path.read_text(encoding="utf-8")
        orig_script = script_path.read_text(encoding="utf-8")
        orig_ep2 = ep2_script.read_text(encoding="utf-8")
        self.addCleanup(board_path.write_text, orig_board, encoding="utf-8")
        self.addCleanup(script_path.write_text, orig_script, encoding="utf-8")
        self.addCleanup(ep2_script.write_text, orig_ep2, encoding="utf-8")

        # T8: zero-change return -> 0 DOM mutations and scrollY preserved.
        page = self.open(1440, 900, route="#/EP001/board")
        page.evaluate("() => window.scrollTo(0, 720)")
        page.evaluate(
            """() => {
              window.__muts = 0;
              window.__loadingSeen = false;
              const obs = new MutationObserver((records) => {
                window.__muts += records.length;
                if (document.querySelector('#view .loading')) window.__loadingSeen = true;
              });
              obs.observe(document.querySelector('#view'), { childList: true, subtree: true });
              window.__obs = obs;
            }"""
        )
        page.evaluate(
            """() => {
              Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true });
              document.dispatchEvent(new Event('visibilitychange'));
            }"""
        )
        page.wait_for_timeout(400)
        self.assertEqual(page.evaluate("() => window.__muts"), 0)
        self.assertGreater(page.evaluate("() => window.scrollY"), 600)

        # Unrelated episode edit -> 0 DOM mutations on EP001 board.
        ep2_script.write_text(orig_ep2 + "\n<!-- unrelated -->\n", encoding="utf-8")
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_timeout(400)
        self.assertEqual(page.evaluate("() => window.__muts"), 0)
        self.assertFalse(page.evaluate("() => window.__loadingSeen"))

        # T4: drawer open + scrolled -> same-shot edit updates text, keeps scrollY and ins-body scrollTop, 0 loading flash.
        self.go(page, "#/EP001/board/SHOT-EP001-005")
        page.evaluate(
            """() => {
              window.__loadingSeen = false;
              const body = document.querySelector('#inspector .ins-body');
              body.scrollTop = 180;
            }"""
        )
        before_ins_scroll = page.evaluate("() => document.querySelector('#inspector .ins-body').scrollTop")
        board_path.write_text(
            orig_board.replace("## SHOT-EP001-005 · ", "## SHOT-EP001-005 · 热更新后-", 1),
            encoding="utf-8",
        )
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        expect(page.locator("#inspector .ins-head .t")).to_contain_text("热更新后-")
        self.assertFalse(page.evaluate("() => window.__loadingSeen"))
        after_ins_scroll = page.evaluate("() => document.querySelector('#inspector .ins-body').scrollTop")
        self.assertAlmostEqual(after_ins_scroll, before_ins_scroll, delta=4)

        # T7: script view preserves scrollY and focused scene-link across external write.
        self.go(page, "#/EP001/script")
        page.evaluate(
            """() => {
              window.scrollTo(0, 420);
              document.querySelector('a.scene-link').focus({ preventScroll: true });
            }"""
        )
        script_path.write_text(orig_script + "\n江晨：热更新测试台词。\n", encoding="utf-8")
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        expect(page.locator(".page")).to_contain_text("热更新测试台词")
        self.assertGreater(page.evaluate("() => window.scrollY"), 350)
        self.assertEqual(
            page.evaluate("() => document.activeElement?.className || ''"),
            "scene-link",
        )

    def test_editor_409_force_save_and_clean_focused_external_banner(self) -> None:
        path = self.project / "剧集/EP001/剧本.md"
        original = path.read_text(encoding="utf-8")
        self.addCleanup(path.write_text, original, encoding="utf-8")

        page = self.open(route=f"#/edit?path={quote('剧集/EP001/剧本.md')}")
        page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.origin)
        expect(page.locator("#editState")).to_have_text("已载入")
        editor = page.locator("#editor")
        editor.focus()

        # Clean-focused external write -> amber banner without stealing focus or clobbering text.
        path.write_text(original + "\n<!-- 外部新版 -->\n", encoding="utf-8")
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        expect(page.locator("#externalUpdateBanner")).to_be_visible()
        self.assertEqual(page.evaluate("() => document.activeElement?.id"), "editor")
        page.get_by_role("button", name="载入新版").click()
        expect(page.locator("#externalUpdateBanner")).to_have_count(0)
        self.assertIn("外部新版", editor.input_value())

        # Trigger 409 conflict and resolve via force-save.
        editor.evaluate(
            "node => { node.value = node.value + '\\n<!-- 我的修改 -->\\n'; node.dispatchEvent(new Event('input')); }"
        )
        path.write_text(original + "\n<!-- 第二次外部修改 -->\n", encoding="utf-8")
        page.keyboard.press("Control+s")
        conflict = page.locator("#saveError")
        expect(conflict).to_have_attribute("data-conflict", "1")
        expect(conflict.get_by_role("button", name="复制我的修改")).to_be_visible()
        expect(conflict.get_by_role("button", name="载入磁盘版本")).to_be_visible()
        expect(conflict.get_by_role("button", name="以我的修改覆盖保存")).to_be_visible()
        self.assertNotEqual(
            page.evaluate("() => document.activeElement?.dataset?.act || ''"),
            "force-save",
        )
        conflict.get_by_role("button", name="复制我的修改").click()
        self.assertIn("我的修改", page.evaluate("() => navigator.clipboard.readText()"))
        conflict.get_by_role("button", name="以我的修改覆盖保存").click()
        expect(page.locator("#editState")).to_contain_text("已保存")
        expect(page.locator("#saveError")).to_have_count(0)
        self.assertIn("我的修改", path.read_text(encoding="utf-8"))

    def test_round3_zenstory_logo_direct_interactions_and_defect_fixes(self) -> None:
        # 1. ZenStory SVG logo, favicon Data URI, zero legacy stamp.
        page = self.open(1440, 900, route="#/")
        expect(page.locator("#topbar .zs-brand svg.zs-logo-mark")).to_have_count(1)
        expect(page.locator(".zs-mark")).to_have_count(0)
        self.assertIn("data:image/svg+xml", page.locator('link[rel="icon"]').get_attribute("href") or "")
        self.go(page, "#/EP001/board")
        expect(page.locator("#stagebar .tab-sep")).to_have_count(0)
        expect(page.locator(".strip-card .legend")).to_have_count(0)

        # 2. Inspector drawer exposes edit & prompt copy above the fold.
        page.locator('.shot[data-shot="SHOT-EP001-001"]').click()
        page.wait_for_function("() => location.hash === '#/EP001/board/SHOT-EP001-001'")
        edit_box = page.locator("#inspector").get_by_role("link", name="在分镜.md 里编辑这一镜").bounding_box()
        self.assertIsNotNone(edit_box)
        self.assertLess(edit_box["y"] + edit_box["height"], 900)
        expect(page.locator("#inspector .ins-quick").get_by_role("button", name="复制提示词")).to_be_visible()

        # 3. Review cards drop the heavy left stripe.
        self.go(page, "#/EP001/review")
        expect(page.locator(".finding .stripe")).to_have_count(0)

        # 4. Global '[' / ']' switches episodes while preserving current view; script dblclick opens editor.
        self.go(page, "#/EP001/script")
        page.keyboard.press("]")
        page.wait_for_function("() => location.hash === '#/EP002/script'")
        page.keyboard.press("[")
        page.wait_for_function("() => location.hash === '#/EP001/script'")
        page.locator('[data-view="script"] .page .slug').first.dblclick()
        page.wait_for_function("() => location.hash.startsWith('#/edit?') && location.hash.includes('at=EP001-SC001')")
        expect(page.locator("#editState")).to_have_text("已载入")

        # 5. Micro-defect #1: 409 conflict card suppresses duplicate #externalUpdateBanner even across polls.
        script_path = self.project / "剧集/EP001/剧本.md"
        original = script_path.read_text(encoding="utf-8")
        self.addCleanup(script_path.write_text, original, encoding="utf-8")
        editor = page.locator("#editor")
        editor.evaluate("node => { node.value = node.value + '\\n<!-- 本地草稿 -->\\n'; node.dispatchEvent(new Event('input')); }")
        script_path.write_text(original + "\n<!-- 外部改动1 -->\n", encoding="utf-8")
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        expect(page.locator("#externalUpdateBanner")).to_be_visible()
        page.keyboard.press("Control+s")
        expect(page.locator('#saveError[data-conflict="1"]')).to_be_visible()
        expect(page.locator("#externalUpdateBanner")).to_have_count(0)
        script_path.write_text(original + "\n<!-- 外部改动2 -->\n", encoding="utf-8")
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_timeout(300)
        expect(page.locator("#externalUpdateBanner")).to_have_count(0)

        # 6. Micro-defect #2: 768px tablet topbar has no 70px gap between search & theme buttons.
        tablet = self.open(768, 1024, route="#/")
        search_box = tablet.locator(".search-trigger").bounding_box()
        theme_box = tablet.locator(".theme-btn").bounding_box()
        self.assertIsNotNone(search_box)
        self.assertIsNotNone(theme_box)
        gap = theme_box["x"] - (search_box["x"] + search_box["width"])
        self.assertGreaterEqual(gap, 4)
        self.assertLessEqual(gap, 16)


@unittest.skipUnless(sync_playwright, "Playwright is unavailable")
class ProjectHomeBrowserTests(Browser, unittest.TestCase):
    """The project home over projects of one, a few and many episodes."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        cls.workspace = Path(cls.temporary.name)
        # Cut and rendered without 视觉设定 and 图片提示词; nothing reviewed yet.
        solo = cls.make("只有一集", 1, "16:9")
        cls.episode(solo, 1, film=tone(9), cut_list=SPLIT_CUT_LIST, documents=("剧本.md", "分镜.md", "视频提示词.md"))
        write_render_record(solo, clips=())
        broken = cls.make("打不开", 1, "9:16")
        cls.episode(broken, 1, film=b"not a film" * 200, cut_list=SPLIT_CUT_LIST, documents=("剧本.md",))
        write_render_record(broken, clips=())
        begun = cls.make("刚开头", 1, "9:16")
        cls.episode(begun, 1, documents=("剧本.md",))
        few = cls.make("八集", 8, "9:16")
        for number in range(1, 9):
            cls.episode(few, number, film=tone(2) if number != 7 else None, documents=("剧本.md",) if number < 8 else ())
        many = cls.make("六十集", 60, "9:16")
        for number in range(1, 61):
            cls.episode(many, number, film=tone(1) if number < 20 else None, documents=("剧本.md",) if number < 40 else ())
        screenplay = many / "剧集/EP005/剧本.md"
        text = screenplay.read_text(encoding="utf-8")
        name = re.search(r"^# (.+)$", text, re.MULTILINE).group(1)
        cls.long_name = "渡口的灯一夜没有熄" * 5
        screenplay.write_text(text.replace(name, f"EP005 · {cls.long_name}", 1), encoding="utf-8")
        cls.start(cls.workspace)

    @classmethod
    def make(cls, title: str, count: int, ratio: str) -> Path:
        project = cls.workspace / title
        make_project(project, title)
        manifest = json.loads((project / "short-drama.json").read_text(encoding="utf-8"))
        manifest["format"] = {"episode_count": count, "target_seconds_per_episode": 60, "aspect_ratio": ratio}
        (project / "short-drama.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        shutil.rmtree(project / "剧集", ignore_errors=True)
        return project

    @staticmethod
    def episode(project: Path, number: int, *, documents=(), film=None, cut_list=None) -> None:
        name = f"EP{number:03d}"
        folder = project / "剧集" / name
        folder.mkdir(parents=True)
        for document in documents:
            text = (EXAMPLE / document).read_text(encoding="utf-8").replace("EP001", name)
            (folder / document).write_text(text, encoding="utf-8")
        if cut_list:
            (folder / "剪辑单.md").write_text(cut_list, encoding="utf-8")
        if film:
            (folder / "制作成果/成片").mkdir(parents=True)
            (folder / "制作成果/成片/成片.mp4").write_bytes(film)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.stop()
        cls.temporary.cleanup()

    def home(self, title: str, width: int = 1440, height: int = 900):
        page = self.open(width, height)
        self.choose(page, title)
        return page

    @staticmethod
    def choose(page, title: str) -> None:
        value = page.locator("#projectSelect option", has_text=title).get_attribute("value")
        page.select_option("#projectSelect", value, force=True)
        page.wait_for_function(
            "(title) => document.title.includes(title) && document.querySelector('#view').dataset.state === 'ready'", arg=title
        )

    @staticmethod
    def poll(page) -> None:
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")

    def test_one_finished_episode_leads_with_its_film_and_is_ready_to_export(self) -> None:
        page = self.home("只有一集")
        expect(page.locator("#nextSteps")).to_have_count(0)
        expect(page.locator(".matrix, .ep-cards, .cast, .profile, #view .empty")).to_have_count(0)
        expect(page.locator('.stage[data-stage="review"]')).to_have_count(0)
        # What was skipped is still said, and still leads to where it can be asked for.
        expect(page.locator('.stage[data-stage="settings"]')).to_have_class(re.compile(r"\boff\b"))
        boxes = page.evaluate(
            "() => ['.solo', '.solo .still', '.home-foot'].map((s) => {"
            " const b = document.querySelector(s).getBoundingClientRect(); return [b.left, b.right, b.width / b.height]; })"
        )
        lefts, rights = [box[0] for box in boxes], [boxes[i][1] for i in (0, 2)]
        self.assertLess(max(lefts) - min(lefts), 1)
        self.assertLess(max(rights) - min(rights), 1)
        self.assertAlmostEqual(boxes[1][2], 16 / 9, delta=0.02)
        page.locator('.stage[data-stage="settings"]').click()
        page.wait_for_function("() => location.hash === '#/EP001/settings'")

    def test_one_click_on_the_picture_plays_the_film(self) -> None:
        page = self.home("只有一集")
        page.get_by_role("link", name="播放 EP001 成片").click()
        page.wait_for_function("() => location.hash === '#/EP001/film' && document.querySelector('#film')?.currentTime > 0")
        # Going there any other way leaves it to the viewer.
        self.go(page, "#/")
        self.go(page, "#/EP001/film")
        self.assertTrue(page.evaluate("() => document.querySelector('#film').paused"))

    def test_a_film_that_will_not_open_is_not_offered_to_play_or_to_review(self) -> None:
        page = self.home("打不开")
        expect(page.locator("#nextSteps")).to_have_count(0)
        expect(page.locator('.stage[data-stage="film"]')).to_have_class(re.compile(r"\bwarn\b"))
        expect(page.locator(".solo video, .play-mark")).to_have_count(0)
        # A new file at the same place is tried again.
        film = self.workspace / "打不开/剧集/EP001/制作成果/成片/成片.mp4"
        self.addCleanup(film.write_bytes, film.read_bytes())
        film.write_bytes(tone(3))
        self.poll(page)
        expect(page.locator(".solo video")).to_have_count(1)
        expect(page.locator(".play-mark")).to_have_count(1)

    def test_a_background_refresh_leaves_the_top_bar_alone(self) -> None:
        page = self.home("打不开")
        expect(page.locator('.stage[data-stage="film"]')).to_have_class(re.compile(r"\bwarn\b"))
        page.evaluate("() => { window.searchButton = document.querySelector('.search-trigger'); }")
        film = self.workspace / "打不开/剧集/EP001/制作成果/成片/成片.mp4"
        self.addCleanup(film.write_bytes, film.read_bytes())
        film.write_bytes(tone(3))
        self.poll(page)
        expect(page.locator(".solo video")).to_have_count(1)
        self.assertTrue(page.evaluate("() => window.searchButton.isConnected"))
        # What it says still follows the choice of theme.
        before = page.locator(".theme-btn").get_attribute("aria-label")
        page.locator(".theme-btn").click()
        self.assertNotEqual(page.locator(".theme-btn").get_attribute("aria-label"), before)

    def test_a_film_that_will_not_open_is_found_on_the_episode_page_too(self) -> None:
        page = self.home("打不开")
        page.evaluate("() => { location.hash = '#/EP001'; }")
        page.reload()
        expect(page.locator(".ep-next")).to_have_count(0)
        expect(page.locator(".ep-play, #epFilm")).to_have_count(0)
        expect(page.locator('#stagebar [data-stage="film"] .dot')).to_have_class(re.compile(r"\bwarn\b"))
        expect(page.locator('.pl-row[href="#/EP001/film"] .mark')).to_have_class(re.compile(r"\bwarn\b"))

    def test_a_film_that_will_not_open_is_found_in_a_table_without_pictures(self) -> None:
        film = self.workspace / "六十集/剧集/EP012/制作成果/成片/成片.mp4"
        self.addCleanup(film.write_bytes, film.read_bytes())
        film.write_bytes(b"not a film" * 200)
        page = self.home("六十集")
        expect(page.locator('tr[data-episode="EP012"] [data-stage="film"]')).to_have_class(re.compile(r"\bwarn\b"))
        expect(page.locator(".matrix a.pip.warn")).to_have_count(1)
        expect(page.locator("#view video")).to_have_count(0)

    def test_a_film_is_not_called_broken_because_the_server_did_not_answer(self) -> None:
        page = self.open()
        page.route("**/api/media/content?**", lambda route: route.abort())
        with page.expect_event("requestfailed", lambda request: request.headers.get("range") == "bytes=0-0"):
            self.choose(page, "只有一集")
        page.wait_for_timeout(100)
        expect(page.locator(".play-mark")).to_have_count(1)
        expect(page.locator('.stage[data-stage="film"]')).not_to_have_class(re.compile(r"\bwarn\b"))

    def test_the_focus_ring_of_a_card_picture_is_drawn_inside_the_card(self) -> None:
        page = self.home("八集")
        page.locator('.ep-card[data-episode="EP002"] .ttl').focus()
        page.keyboard.press("Shift+Tab")
        still = page.locator('.ep-card[data-episode="EP002"] a.still')
        expect(still).to_be_focused()
        box = still.bounding_box()
        edge = {"x": box["x"], "y": box["y"] + box["height"] / 2, "width": 4, "height": 4}
        focused = page.screenshot(clip=edge)
        still.evaluate("(node) => node.blur()")
        self.assertNotEqual(focused, page.screenshot(clip=edge))

    def test_a_few_episodes_are_cards_with_pictures_that_load_when_near(self) -> None:
        page = self.home("八集")
        expect(page.locator(".ep-card")).to_have_count(8)
        expect(page.locator(".ep-card video")).to_have_count(7)
        expect(page.locator("#nextSteps")).to_have_count(0)
        shapes = page.locator(".ep-card .still").evaluate_all(
            "nodes => nodes.map((n) => { const b = n.getBoundingClientRect(); return b.width / b.height; })"
        )
        for shape in shapes:
            self.assertAlmostEqual(shape, 9 / 16, delta=0.02)
        page.locator('.ep-card[data-episode="EP002"] .ttl').focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => location.hash === '#/EP002'")
        phone = self.home("八集", 390, 844)
        last = phone.locator('.ep-card[data-episode="EP008"] video')
        self.assertIsNone(last.get_attribute("src"))
        last.scroll_into_view_if_needed()
        expect(last).to_have_attribute("src", re.compile("content"))

    def test_sixty_episodes_are_scanned_as_rows_without_loading_a_picture(self) -> None:
        page = self.home("六十集")
        expect(page.locator(".matrix tbody tr")).to_have_count(60)
        expect(page.locator("#view video, #view img")).to_have_count(0)
        rows = page.locator(".matrix tbody tr").evaluate_all("nodes => nodes.map((n) => n.getBoundingClientRect().height)")
        # All but the one with the long name.
        self.assertLess(sorted(rows)[-2], 44)
        # Far down the list the stage names are still there to read the marks by.
        page.locator('tr[data-episode="EP050"]').scroll_into_view_if_needed()
        self.assertGreaterEqual(page.locator(".matrix th").first.bounding_box()["y"], 40)
        page.locator('tr[data-episode="EP003"] a.pip[data-stage="script"]').click()
        page.wait_for_function("() => location.hash === '#/EP003/script'")

    def test_a_row_stays_a_row_at_every_width_even_with_a_long_name(self) -> None:
        page = self.home("六十集")
        expect(page.locator('tr[data-episode="EP005"] .ttl')).to_have_text(self.long_name)
        for width in (1440, 1000, 999, 800, 761, 390):
            with self.subTest(width=width):
                page.set_viewport_size({"width": width, "height": 800})
                heights = page.locator(".matrix tbody tr").evaluate_all(
                    "nodes => nodes.map((n) => n.getBoundingClientRect().height)"
                )
                self.assertLess(max(heights), 60)
                # Room for a name of ten characters.
                self.assertGreater(page.locator('tr[data-episode="EP005"] .ttl').bounding_box()["width"], 110)
                self.assertNoHorizontalOverflow(page)

    def test_every_line_under_the_title_starts_with_words(self) -> None:
        page = self.home("六十集", 320, 700)
        facts = page.locator(".hero .facts span").evaluate_all(
            "nodes => nodes.map((n) => { const box = n.getBoundingClientRect();"
            " return [box.top, box.left + parseFloat(getComputedStyle(n, '::before').width)]; })"
        )
        starts = {}
        for top, left in facts:
            starts.setdefault(round(top), left)
        self.assertGreater(len(starts), 1)
        # Every line begins with words at the edge of the title: its dot is in the part that is cut off.
        title = page.locator(".hero h1").bounding_box()["x"]
        for left in starts.values():
            self.assertAlmostEqual(left, title, delta=1)

    def test_home_is_rebuilt_only_when_something_it_shows_changed(self) -> None:
        page = self.home("只有一集")
        folder = self.workspace / "只有一集/剧集/EP001"
        page.wait_for_timeout(300)
        page.evaluate("() => { document.querySelector('.solo').dataset.kept = '1'; }")
        before = page.locator(".solo video").get_attribute("data-src")
        (folder / "制作成果/成片/叠层.tmp.json").write_text("{}", encoding="utf-8")
        self.addCleanup((folder / "制作成果/成片/叠层.tmp.json").unlink)
        self.poll(page)
        expect(page.locator("#syncHint")).to_have_class(re.compile("show"))
        expect(page.locator(".solo[data-kept]")).to_have_count(1)
        (folder / "制作成果/成片/成片.mp4").write_bytes(tone(8))
        self.addCleanup((folder / "制作成果/成片/成片.mp4").write_bytes, tone(9))
        page.wait_for_timeout(200)
        self.poll(page)
        expect(page.locator(".solo video")).not_to_have_attribute("data-src", before)

    def test_every_project_shape_fits_both_screens(self) -> None:
        for width, height in ((1440, 900), (1000, 700), (800, 700), (390, 844)):
            page = self.home("只有一集", width, height)
            for title in ("只有一集", "刚开头", "八集", "六十集"):
                with self.subTest(width=width, project=title):
                    self.choose(page, title)
                    self.assertNoHorizontalOverflow(page)

    def test_phone_project_selector_stays_visible_and_switches_projects(self) -> None:
        for width in (390, 360):
            with self.subTest(width=width):
                page = self.open(width, 844, route="#/EP001/script")
                select = page.locator("#projectSelect")
                for route in ("#/EP001/script", "#/"):
                    with self.subTest(width=width, route=route):
                        self.go(page, route)
                        expect(select).to_be_visible()
                        box = select.bounding_box()
                        self.assertIsNotNone(box)
                        self.assertGreater(box["width"], 0)
                        self.assertGreaterEqual(box["x"], 0)
                        self.assertLessEqual(box["x"] + box["width"], width)
                        expect(page.locator("#topbar")).to_have_css("height", "48px")
                        if route.startswith("#/EP"):
                            ep_menu = page.locator("#epMenuBtn")
                            expect(ep_menu).to_be_visible()
                            ep_box = ep_menu.bounding_box()
                            self.assertIsNotNone(ep_box)
                            self.assertLessEqual(ep_box["x"] + ep_box["width"], width)
                        self.assertNoHorizontalOverflow(page)
                original = select.input_value()
                original_title = page.locator("#projectSelect option:checked").inner_text().strip("《》")
                target_title = "八集" if original_title != "八集" else "六十集"
                target = page.locator(
                    "#projectSelect option", has_text=target_title
                ).get_attribute("value")
                self.assertNotEqual(original, target)
                select.select_option(target)
                page.wait_for_function(
                    "(arg) => document.title.includes(arg.title) && "
                    "document.querySelector('#view').dataset.state === 'ready' && "
                    "localStorage.getItem('desk.project') === JSON.stringify(arg.value)",
                    arg={"title": target_title, "value": target},
                )
                expect(page.locator("#projectSelect")).to_have_value(target)
                expect(page.locator(".hero h1")).to_contain_text(target_title)
                self.assertNoHorizontalOverflow(page)
                select.select_option(original)
                page.wait_for_function(
                    "(arg) => document.title.includes(arg.title) && "
                    "document.querySelector('#view').dataset.state === 'ready' && "
                    "localStorage.getItem('desk.project') === JSON.stringify(arg.value)",
                    arg={"title": original_title, "value": original},
                )
                expect(page.locator("#projectSelect")).to_have_value(original)


@unittest.skipUnless(sync_playwright, "Playwright is unavailable")
class WatchingTheFilmBrowserTests(Browser, unittest.TestCase):
    """What a director sees while watching: where the player is, what the film is, what each cut does."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        workspace = Path(cls.temporary.name)
        cls.project = workspace / "creator"
        make_creator_project(cls.project)
        make_project(workspace / "other", "另一部")
        cls.episode = cls.project / "剧集/EP001"
        (cls.episode / "剪辑单.md").write_text(SPLIT_CUT_LIST, encoding="utf-8")
        cls.outputs = cls.episode / "制作成果"
        (cls.outputs / "videos/cup.mp4").write_bytes(tone(10))
        (cls.outputs / "成片/成片.mp4").write_bytes(tone(9))
        # Footage without any document yet.
        (cls.project / "剧集/EP003/制作成果/videos").mkdir(parents=True)
        (cls.project / "剧集/EP003/制作成果/videos/take1.mp4").write_bytes(tone(1))
        cls.start(workspace)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.stop()
        cls.temporary.cleanup()

    def desk(self, route: str):
        page = self.open()
        value = page.locator("#projectSelect option", has_text="让你管账号").get_attribute("value")
        if page.locator("#projectSelect").input_value() != value:
            page.select_option("#projectSelect", value)
            expect(page.locator("#view")).to_have_attribute("data-state", "ready")
        self.go(page, route)
        return page

    def drop(self, relative: str, data: bytes) -> None:
        path = self.episode / relative
        path.write_bytes(data)
        self.addCleanup(path.unlink)

    @staticmethod
    def poll(page) -> None:
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")

    def test_a_refresh_never_moves_the_player(self) -> None:
        state = "(q) => { const v = document.querySelector(q); return [v.currentTime, v.paused, v.muted, v.playbackRate, Boolean(v.dataset.first)]; }"
        for number, (route, query) in enumerate((
            ("#/EP001/film?cut=CUT-EP001-003", "#film"), ("#/EP001/board/SHOT-EP001-001", "#inspector video"),
        )):
            with self.subTest(route):
                page = self.desk(route)
                page.evaluate(
                    """async (q) => {
                      const v = document.querySelector(q);
                      if (v.readyState < 1) await new Promise((done) => v.addEventListener('loadedmetadata', done, { once: true }));
                      v.dataset.first = '1'; v.muted = true; v.playbackRate = 0.5; v.currentTime = 2;
                      await v.play();
                    }""", query,
                )
                self.drop(f"制作成果/videos/new-{number}-a.mp4", tone(1))
                self.poll(page)
                page.wait_for_timeout(500)
                at, paused, muted, rate, first = page.evaluate(state, query)
                self.assertGreater(at, 2)
                self.assertEqual((paused, muted, rate, first), (False, True, 0.5, True))
                # Paused, the page catches up and the player stays where it was.
                stopped = page.evaluate("(q) => { const v = document.querySelector(q); v.pause(); return v.currentTime; }", query)
                self.poll(page)
                page.wait_for_function(
                    "(q) => { const v = document.querySelector(q); return v && !v.dataset.first && v.readyState >= 1; }", arg=query,
                )
                at, paused, muted, rate, _ = page.evaluate(state, query)
                self.assertAlmostEqual(at, stopped, delta=0.1)
                self.assertEqual((paused, muted, rate), (True, True, 0.5))

    def test_a_new_render_is_the_film_that_plays(self) -> None:
        film = self.outputs / "成片/成片.mp4"
        self.addCleanup(film.write_bytes, film.read_bytes())
        record = self.outputs / "成片/渲染记录.json"
        self.addCleanup(lambda: record.unlink(missing_ok=True))
        write_render_record(self.project)
        page = self.desk("#/EP001/film")
        length = "(seconds) => { const v = document.querySelector('#film'); return v && v.readyState >= 1 && Math.abs(v.duration - seconds) < 0.1; }"
        page.wait_for_function(length, arg=9)
        page.evaluate("() => { const v = document.querySelector('#film'); v.muted = true; v.currentTime = 4; }")

        fresh = film.with_name("next.tmp")
        fresh.write_bytes(tone(6))
        os.replace(fresh, film)
        write_render_record(self.project)
        self.poll(page)
        page.wait_for_function(length, arg=6)
        expect(page.locator("#filmState .status.ok")).to_have_count(1)
        # The same place in the new version, so a fix is checked where it was asked for.
        self.assertAlmostEqual(page.evaluate("() => document.querySelector('#film').currentTime"), 4, delta=0.1)
        self.assertTrue(page.evaluate("() => document.querySelector('#film').muted"))

        # The file's own page follows as well.
        self.go(page, f"#/file?path={quote('剧集/EP001/制作成果/成片/成片.mp4')}")
        opened = length.replace("#film", ".media-view video")
        page.wait_for_function(opened, arg=6)
        film.write_bytes(tone(3))
        self.poll(page)
        page.wait_for_function(opened, arg=3)

    def test_footage_borrowed_from_another_episode_is_replaced_on_the_page(self) -> None:
        other = self.project / "剧集/EP002"
        for name in ("分镜.md", "视频提示词.md"):
            text = (self.episode / name).read_text(encoding="utf-8").replace("EP001", "EP002")
            (other / name).write_text(text.replace("剧集/EP002/制作成果", "剧集/EP001/制作成果"), encoding="utf-8")
            self.addCleanup((other / name).unlink)
        (other / "剪辑单.md").write_text(
            SPLIT_CUT_LIST.replace("EP001", "EP002").replace("制作成果/videos/cup.mp4", "剧集/EP001/制作成果/videos/cup.mp4"),
            encoding="utf-8",
        )
        self.addCleanup((other / "剪辑单.md").unlink)
        clip, picture = self.outputs / "videos/cup.mp4", self.outputs / "images/001.png"
        for path in (clip, picture):
            self.addCleanup(path.write_bytes, path.read_bytes())
        page = self.desk("#/EP002/board/SHOT-EP002-001")
        length = "(seconds) => { const v = document.querySelector('#inspector video'); return v && v.readyState >= 1 && Math.abs(v.duration - seconds) < 0.1; }"
        page.wait_for_function(length, arg=10)
        shown = page.locator("#inspector .refs img").get_attribute("src")
        clip.write_bytes(tone(4))
        picture.write_bytes(PIXEL + b"\0")
        self.poll(page)
        page.wait_for_function(length, arg=4)
        self.assertNotEqual(page.locator("#inspector .refs img").get_attribute("src"), shown)

        # A change over there that nothing here shows leaves the page as it is, 概况 included.
        for route in ("#/EP002/film", "#/EP002"):
            self.go(page, route)
            page.evaluate("() => { document.querySelector('#view .wrap').dataset.first = '1'; }")
            note = f"制作成果/note-{route.count('/')}.txt"
            self.drop(note, b"1")
            with page.expect_response(lambda response: "/api/episode?" in response.url):
                self.poll(page)
            expect(page.locator("#syncHint")).to_have_class(re.compile("show"))
            page.wait_for_function("() => !S.refreshInFlight")
            self.assertEqual(page.evaluate("() => document.querySelector('#view .wrap').dataset.first"), "1", route)

    def shape(self, page, selector: str = ".film .frame") -> tuple:
        box = page.locator(selector).bounding_box()
        return box["x"], box["y"], box["width"], box["height"]

    def test_a_landscape_film_leads_the_page_with_its_timeline_in_view(self) -> None:
        film = self.outputs / "成片/成片.mp4"
        self.addCleanup(film.write_bytes, film.read_bytes())
        # The project says 9:16; the file knows better, and before the player has loaded anything.
        film.write_bytes(movie("vide", "soun", size=(1920, 1080)))
        for theme in ("light", "dark"):
            page = self.open(1440, 900, color_scheme=theme)
            self.go(page, "#/EP001/film")
            x, y, width, height = self.shape(page)
            self.assertAlmostEqual(width / height, 16 / 9, delta=0.02)
            self.assertGreater(width, 700)
            table = page.locator(".film .table-card").bounding_box()
            self.assertGreater(width, table["width"])
            self.assertGreaterEqual(table["x"], x + width)
            timeline = page.locator(".tl").bounding_box()
            self.assertGreaterEqual(timeline["y"], y + height)
            self.assertLessEqual(timeline["y"] + timeline["height"], 900)
            self.assertNoHorizontalOverflow(page)
        # Following the cuts moves their list, not the picture.
        cut_list = self.episode / "剪辑单.md"
        self.addCleanup(cut_list.write_text, SPLIT_CUT_LIST, encoding="utf-8")
        blocks = SPLIT_CUT_LIST[SPLIT_CUT_LIST.index("## CUT-EP001-003"):]
        cut_list.write_text(
            SPLIT_CUT_LIST + "".join("\n" + blocks.replace("CUT-EP001-003", f"CUT-EP001-{n:03d}") for n in range(4, 24)), encoding="utf-8"
        )
        self.go(page, "#/")
        page.evaluate("() => refreshProject()")
        self.go(page, "#/EP001/film?cut=CUT-EP001-023")
        row, table = page.locator("#r-CUT-EP001-023").bounding_box(), page.locator(".film .table-card").bounding_box()
        self.assertGreaterEqual(row["y"], table["y"])
        self.assertLessEqual(row["y"] + row["height"], table["y"] + table["height"] + 1)
        self.assertEqual(page.evaluate("() => scrollY"), 0)

        page = self.open(390, 844)
        self.go(page, "#/EP001/film")
        x, _, width, height = self.shape(page)
        self.assertAlmostEqual(width / height, 16 / 9, delta=0.02)
        self.assertGreater(width, 340)
        self.assertNoHorizontalOverflow(page)
        # The picture stays while the cuts under it are read.
        page.evaluate("() => scrollTo(0, 700)")
        self.assertGreaterEqual(self.shape(page)[1], 80)
        self.assertLess(self.shape(page)[1], 110)

    def test_playing_a_landscape_film_never_moves_the_page_or_hides_the_cut_on_screen(self) -> None:
        cut_list, film = self.episode / "剪辑单.md", self.outputs / "成片/成片.mp4"
        self.addCleanup(cut_list.write_text, SPLIT_CUT_LIST, encoding="utf-8")
        self.addCleanup(film.write_bytes, film.read_bytes())
        wide = SPLIT_CUT_LIST.replace("1080×1920", "1920×1080")
        last = wide[wide.index("## CUT-EP001-003"):]
        jump = """async (seconds) => {
          const v = document.querySelector('#film');
          v.muted = true;
          await v.play();
          v.currentTime = seconds;
        }"""
        on = "(id) => document.querySelector('.cuts tr.on')?.id === id"

        # Few cuts, so their list has nothing to scroll: what is being read below stays put.
        cut_list.write_text(wide, encoding="utf-8")
        page = self.open(1440, 640)
        self.go(page, "#/EP001/film")
        page.evaluate("() => scrollTo(0, 300)")
        before = page.evaluate("() => scrollY")
        self.assertGreater(before, 0)
        page.evaluate(jump, 3.2)
        page.wait_for_function(on, arg="r-CUT-EP001-002")
        self.assertEqual(page.evaluate("() => scrollY"), before)

        # One column on a tablet: the picture scrolls with the page, so the page does not chase the cuts.
        page = self.open(1024, 768)
        self.go(page, "#/EP001/film")
        for seconds, cut in ((3.2, "r-CUT-EP001-002"), (5.2, "r-CUT-EP001-003")):
            page.evaluate(jump, seconds)
            page.wait_for_function(on, arg=cut)
            self.assertEqual(page.evaluate("() => scrollY"), 0)

        # On a phone the picture stays on top; going back puts the cut under it, not behind it.
        cut_list.write_text(
            wide + "".join("\n" + last.replace("CUT-EP001-003", f"CUT-EP001-{n:03d}") for n in range(4, 16)), encoding="utf-8"
        )
        film.write_bytes(tone(57))
        page = self.open(390, 844)
        self.go(page, "#/EP001/film")
        page.evaluate(jump, 54)
        page.wait_for_function(on, arg="r-CUT-EP001-015")
        page.evaluate(jump, 3.2)
        page.wait_for_function(on, arg="r-CUT-EP001-002")
        _, y, _, height = self.shape(page)
        self.assertGreaterEqual(page.locator("#r-CUT-EP001-002").bounding_box()["y"], y + height)

    def test_portrait_phone_playback_across_cuts_never_moves_the_page(self) -> None:
        page = self.open(390, 844)
        value = page.locator("#projectSelect option", has_text="让你管账号").get_attribute("value")
        if page.locator("#projectSelect").input_value() != value:
            page.select_option("#projectSelect", value)
            expect(page.locator("#view")).to_have_attribute("data-state", "ready")
        self.go(page, "#/EP001/film")
        page.evaluate(
            """() => {
              const frame = document.querySelector('.player .frame').getBoundingClientRect();
              const bars = document.querySelector('.topbar').getBoundingClientRect().height
                + document.querySelector('#stagebar').getBoundingClientRect().height;
              scrollTo(0, Math.max(0, scrollY + frame.top - bars));
            }"""
        )
        before = page.evaluate("() => scrollY")
        jump = """async (seconds) => {
          const v = document.querySelector('#film');
          v.muted = true;
          await v.play();
          v.currentTime = seconds;
        }"""
        on = "(id) => document.querySelector('.cuts tr.on')?.id === id"
        page.evaluate(jump, 3.2)
        page.wait_for_function(on, arg="r-CUT-EP001-002")
        self.assertEqual(page.evaluate("() => scrollY"), before)
        page.evaluate(jump, 5.2)
        page.wait_for_function(on, arg="r-CUT-EP001-003")
        self.assertEqual(page.evaluate("() => scrollY"), before)

    def test_portrait_film_fits_the_phone_viewport_below_the_bars(self) -> None:
        page = self.open(390, 664)
        value = page.locator("#projectSelect option", has_text="让你管账号").get_attribute("value")
        if page.locator("#projectSelect").input_value() != value:
            page.select_option("#projectSelect", value)
            expect(page.locator("#view")).to_have_attribute("data-state", "ready")
        self.go(page, "#/EP001/film")
        bars = page.evaluate(
            "() => document.querySelector('.topbar').getBoundingClientRect().height"
            " + document.querySelector('#stagebar').getBoundingClientRect().height"
        )
        frame = page.locator(".film .frame").bounding_box()
        self.assertIsNotNone(frame)
        self.assertAlmostEqual(frame["width"] / frame["height"], 9 / 16, delta=0.01)
        self.assertLessEqual(frame["height"], 664 - bars - 20 + 1)
        page.evaluate(
            """() => {
              const frame = document.querySelector('.player .frame').getBoundingClientRect();
              const bars = document.querySelector('.topbar').getBoundingClientRect().height
                + document.querySelector('#stagebar').getBoundingClientRect().height;
              scrollTo(0, Math.max(0, scrollY + frame.top - bars));
            }"""
        )
        frame = page.locator(".film .frame").bounding_box()
        self.assertGreaterEqual(frame["y"], bars - 1)
        self.assertLessEqual(frame["y"] + frame["height"], 664 + 0.5)
        self.assertGreaterEqual(frame["x"], 0)
        self.assertLessEqual(frame["x"] + frame["width"], 390)
        self.assertNoHorizontalOverflow(page)

    def test_a_portrait_film_still_to_come_leaves_room_for_the_cut_list(self) -> None:
        film = self.outputs / "成片/成片.mp4"
        self.addCleanup(film.write_bytes, film.read_bytes())
        film.unlink()
        for width, height in ((390, 844), (390, 664), (820, 1180)):
            with self.subTest(width=width, height=height):
                page = self.open(width, height)
                value = page.locator("#projectSelect option", has_text="让你管账号").get_attribute("value")
                if page.locator("#projectSelect").input_value() != value:
                    page.select_option("#projectSelect", value)
                    expect(page.locator("#view")).to_have_attribute("data-state", "ready")
                self.go(page, "#/EP001/film")
                expect(page.locator(".film .frame .ph-note")).to_have_text("暂无成片")
                x, _, frame_width, frame_height = self.shape(page)
                self.assertAlmostEqual(frame_width / frame_height, 9 / 16, delta=0.01)
                self.assertLessEqual(frame_height, height * 0.58 + 1)
                self.assertAlmostEqual(x + frame_width / 2, width / 2, delta=1)
                self.assertNoHorizontalOverflow(page)

    def test_faults_in_other_documents_take_one_line_above_the_film(self) -> None:
        script, cut_list = self.episode / "剧本.md", self.episode / "剪辑单.md"
        self.addCleanup(script.write_bytes, script.read_bytes())
        self.addCleanup(cut_list.write_text, SPLIT_CUT_LIST, encoding="utf-8")
        script.write_text("# 剧本\n\n## EP001-SC001\n\n走吧。\n", encoding="utf-8")
        page = self.desk("#/EP001/film")
        expect(page.locator("#otherNotices summary")).to_contain_text("剧本")
        expect(page.locator(".notice:visible")).to_have_count(0)
        page.locator("#otherNotices summary").click()
        expect(page.locator("#otherNotices .notice:visible")).to_have_count(1)
        # What is wrong with the cut list itself stays in the open.
        cut_list.write_text(SPLIT_CUT_LIST.replace("- 时长：2.00", "- 时长：二秒"), encoding="utf-8")
        page = self.desk("#/EP001/film")
        expect(page.locator("#view .wrap > .notice:visible").first).to_contain_text("CUT-EP001-002")

    def test_a_portrait_film_keeps_its_place_beside_the_timeline(self) -> None:
        for size in (None, (1080, 1920)):
            if size:
                film = self.outputs / "成片/成片.mp4"
                self.addCleanup(film.write_bytes, film.read_bytes())
                film.write_bytes(movie("vide", size=size))
            page = self.desk("#/EP001/film")
            x, y, width, height = self.shape(page)
            self.assertAlmostEqual(width / height, 9 / 16, delta=0.01)
            self.assertEqual(round(width), 330)
            timeline = page.locator(".tl").bounding_box()
            self.assertGreaterEqual(timeline["x"], x + width)

    def test_a_film_nobody_could_read_beforehand_takes_its_shape_from_the_player(self) -> None:
        page = self.desk("#/EP001/film")
        self.assertLess(self.shape(page)[2], self.shape(page)[3])
        page.evaluate(
            """() => {
              const video = document.querySelector('#film');
              Object.defineProperty(video, 'videoWidth', { value: 1280 });
              Object.defineProperty(video, 'videoHeight', { value: 720 });
              video.dispatchEvent(new Event('loadedmetadata'));
            }"""
        )
        _, _, width, height = self.shape(page)
        self.assertAlmostEqual(width / height, 16 / 9, delta=0.02)
        # Known from then on: coming back starts with the right shape.
        self.go(page, "#/EP001")
        self.go(page, "#/EP001/film")
        self.assertGreater(self.shape(page)[2], self.shape(page)[3])

    def test_a_landscape_clip_is_shown_whole_in_the_drawer(self) -> None:
        clip = self.outputs / "videos/cup.mp4"
        self.addCleanup(clip.write_bytes, clip.read_bytes())
        clip.write_bytes(movie("vide", size=(1920, 1080)))
        for width in (1440, 390):
            page = self.open(width, 844)
            self.go(page, "#/EP001/board/SHOT-EP001-001")
            _, _, wide, high = self.shape(page, "#inspector .ins-media .thumb")
            self.assertAlmostEqual(wide / high, 16 / 9, delta=0.02)
            self.assertGreater(wide, 340)
            self.assertEqual(
                page.locator("#inspector .ins-media video").evaluate("(node) => getComputedStyle(node).objectFit"), "contain"
            )
            self.assertNoHorizontalOverflow(page)

    def test_a_track_with_nothing_in_it_is_left_out(self) -> None:
        labels = "nodes => nodes.map((node) => node.textContent)"
        page = self.desk("#/EP001/film")
        self.assertEqual(page.locator(".tl-lab").evaluate_all(labels), ["画面", "原声", "字幕", "停顿"])
        cut_list = self.episode / "剪辑单.md"
        self.addCleanup(cut_list.write_text, SPLIT_CUT_LIST, encoding="utf-8")
        cut_list.write_text(SPLIT_CUT_LIST.replace(
            "- 原声：静音\n", "- 原声：静音\n- 音效：0.50-1.00 制作成果/audio/door.mp3\n- 画面文字：0-1 字卡 三年前\n"
        ), encoding="utf-8")
        page = self.desk("#/EP001/film")
        self.assertEqual(page.locator(".tl-lab").evaluate_all(labels), ["画面", "原声", "字幕", "停顿", "画面文字", "音效"])

    def test_own_sound_is_not_claimed_for_footage_that_has_none(self) -> None:
        clip = self.outputs / "videos/cup.mp4"
        self.addCleanup(clip.write_bytes, clip.read_bytes())
        cut_list = self.episode / "剪辑单.md"
        self.addCleanup(cut_list.write_text, SPLIT_CUT_LIST, encoding="utf-8")
        # 001 and 003 use cup.mp4, 002 a file that is not there.
        cut_list.write_text(SPLIT_CUT_LIST.replace("- 原声：静音\n", "").replace("- 原声：增益 -6；延后 1.5 秒\n", ""), encoding="utf-8")
        bars = "nodes => nodes.map((node) => [node.className, node.dataset.tip])"
        for data, first in ((movie("vide"), "silent"), (movie("vide", "soun"), "sound"), (clip.read_bytes(), "unchecked")):
            with self.subTest(first):
                clip.write_bytes(data)
                page = self.desk("#/EP001/film")
                (one, said), (two, _), (three, _) = page.locator("#ownSound .tl-own").evaluate_all(bars)
                self.assertIn("missing", two)
                self.assertEqual(["silent" in one, "silent" in three], [first == "silent"] * 2)
                # Only a file that was read and has a sound track is said to be heard.
                self.assertEqual(said == "原声跟着画面", first == "sound")
                expect(page.locator(".tl-key .missing")).to_have_count(1)
                expect(page.locator(".tl-key .silent")).to_have_count(1 if first == "silent" else 0)

    def test_a_file_appearing_leaves_the_open_file_list_and_the_film_alone(self) -> None:
        page = self.desk("#/EP001")
        page.locator("#episodeFiles summary").click()
        page.evaluate("() => { document.querySelector('#epFilm').dataset.kept = '1'; document.querySelector('.ephome').dataset.kept = '1'; }")
        self.drop("制作成果/成片/叠层.tmp.json", b"{}")
        self.poll(page)
        expect(page.locator(".ephome[data-kept]")).to_have_count(0)
        expect(page.locator("#episodeFiles")).to_have_attribute("open", "")
        expect(page.locator("#epFilm[data-kept]")).to_have_count(1)

    def test_a_film_is_watched_even_when_its_cut_list_cannot_be_read(self) -> None:
        cut_list = self.episode / "剪辑单.md"
        self.addCleanup(cut_list.write_text, cut_list.read_text(encoding="utf-8"), encoding="utf-8")
        cut_list.write_text("# 剪辑\n\n还没想好。\n", encoding="utf-8")
        page = self.desk("#/EP001/film")
        page.wait_for_function("() => document.querySelector('#film')?.readyState > 0")
        expect(page.locator("[data-raw] .doc")).to_contain_text("还没想好。")

    def test_working_files_of_a_render_leave_the_page_alone(self) -> None:
        page = self.desk("#/EP001/film")
        page.evaluate("() => { document.querySelector('#film').dataset.first = '1'; }")
        folder = self.outputs / "成片/分段"
        folder.mkdir()
        self.addCleanup(folder.rmdir)
        self.drop("制作成果/成片/分段/CUT-EP001-001.mp4", tone(1))
        with page.expect_response(lambda response: "/api/episode?" in response.url):
            self.poll(page)
        expect(page.locator("#syncHint")).to_have_class(re.compile("show"))
        self.assertEqual(page.evaluate("() => document.querySelector('#film').dataset.first"), "1")

    def test_a_large_project_does_not_call_a_picture_missing(self) -> None:
        self.drop("制作成果/成片/切点预览-1.jpg", PIXEL)
        page = self.desk("#/")
        # What /api/tree answers for an episode past its node limit: none of its files.
        page.route("**/api/tree?*", lambda route: route.fulfill(json={"tree": [], "warnings": ["结果已截断"]}))
        page.evaluate("() => refreshProject()")
        self.assertEqual(page.evaluate("() => S.files.length"), 0)
        self.go(page, "#/EP001/board/SHOT-EP001-001")
        expect(page.locator("#inspector .refs a.ref img")).to_have_count(1)
        expect(page.locator("#inspector .missing-badge")).to_have_count(0)
        page.locator("#inspector .refs a.ref").click()
        expect(page.locator(".media-view img")).to_have_count(1)
        self.go(page, "#/EP001/film")
        expect(page.locator(".seams img")).to_have_count(1)
        self.go(page, "#/EP001/film/clips")
        expect(page.locator("#looseClips .cliptile")).to_have_count(1)

    def test_a_cut_that_cannot_be_read_is_not_called_unused(self) -> None:
        cut_list = self.episode / "剪辑单.md"
        self.addCleanup(cut_list.write_text, SPLIT_CUT_LIST, encoding="utf-8")
        (self.outputs / "videos/laugh.mp4").write_bytes(tone(6))
        self.addCleanup((self.outputs / "videos/laugh.mp4").unlink)
        cut_list.write_text(SPLIT_CUT_LIST.replace("- 时长：2.00", "- 时长：二秒"), encoding="utf-8")
        page = self.desk("#/EP001/film/clips")
        expect(page.locator('[data-shot-tile="SHOT-EP001-002"]')).to_contain_text("剪辑单这一段读不出")
        expect(page.locator('[data-shot-tile="SHOT-EP001-004"]')).to_contain_text("剪辑单未采用")
        self.assertEqual(
            page.locator("#looseClips .m").evaluate_all("nodes => nodes.map((node) => node.title)"), ["SHOT-EP001-002.mp4"]
        )

    def test_a_bed_says_how_it_comes_in_and_goes(self) -> None:
        cut_list = self.episode / "剪辑单.md"
        self.addCleanup(cut_list.write_text, SPLIT_CUT_LIST, encoding="utf-8")
        beds = (
            ("- 原声：增益 -6；延后 1.5 秒\n", "- 环境声：-0.4 制作成果/audio/room.mp3（增益：-18；淡入：1.5；淡出：2）\n- 画面文字：0-1 字卡左 三年前\n"),
            ("- 原声：提前 0.5 秒\n", "- 环境声：0.5 无（淡出：0）\n- 画面文字：0-1 字卡右 三年后\n"),
        )
        text = SPLIT_CUT_LIST
        for before, after in beds:
            self.assertIn(before, text)
            text = text.replace(before, after)
        cut_list.write_text(text, encoding="utf-8")
        page = self.desk("#/EP001/film")
        expect(page.locator(".notice:visible")).to_have_count(0)
        first, second = page.locator("#r-CUT-EP001-001"), page.locator("#r-CUT-EP001-002")
        for shown in ("room.mp3", "提前 0.4 秒", "-18 dB", "淡入 1.5 秒", "淡出 2 秒", "字卡左｜三年前"):
            expect(first).to_contain_text(shown)
        for shown in ("第 0.5 秒停", "直接断", "字卡右｜三年后"):
            expect(second).to_contain_text(shown)
        self.assertNoHorizontalOverflow(page)

    def test_refusing_to_leave_keeps_the_draft(self) -> None:
        page = self.desk(f"#/edit?path={quote('剧集/EP001/分镜.md')}")
        page.locator("#editor").fill("还没保存的批注")
        page.on("dialog", lambda dialog: dialog.dismiss())
        chosen = page.locator("#projectSelect").input_value()
        other = page.locator("#projectSelect option", has_text="另一部").get_attribute("value")
        page.select_option("#projectSelect", other)
        expect(page.locator("#projectSelect")).to_have_value(chosen)
        page.wait_for_timeout(300)
        self.assertEqual(page.locator("#editor").input_value(), "还没保存的批注")

    def test_the_film_page_says_which_film_it_is_playing(self) -> None:
        film = self.outputs / "成片/成片.mp4"
        self.addCleanup(film.write_bytes, film.read_bytes())
        record = self.outputs / "成片/渲染记录.json"
        self.addCleanup(lambda: record.unlink(missing_ok=True))
        write_render_record(self.project)
        page = self.desk("#/EP001/film")
        expect(page.locator("#filmState .status.ok")).to_have_count(1)
        expect(page.locator("#filmLength")).to_be_hidden()

        film.write_bytes(tone(6))
        write_render_record(self.project, partial=True, subtitles_burned=False)
        page = self.desk("#/EP001/film")
        expect(page.locator("#filmState .status.warn")).to_have_count(2)
        expect(page.locator("#filmLength")).to_contain_text("成片 6.0 秒，剪辑单 9.0 秒")
        # Not stretched over a timeline it does not belong to.
        page.locator("#r-CUT-EP001-002").click()
        self.assertAlmostEqual(page.evaluate("() => document.querySelector('#film').currentTime"), 3.01, delta=0.05)
        expect(page.locator('#stagebar [data-stage="film"] .dot')).to_have_class("dot warn")

        record.unlink()
        page = self.desk("#/EP001/film")
        expect(page.locator("#filmState")).to_have_count(0)
        self.go(page, "#/EP001")
        self.assertNotIn("渲染记录", page.locator("#view").inner_text())
        self.assertNotIn("确认成片是当前版", page.locator("#view").inner_text())

    def test_the_film_page_shows_what_each_cut_does_to_sound_and_picture(self) -> None:
        page = self.desk("#/EP001/film")
        expect(page.locator("#r-CUT-EP001-001")).to_contain_text("原声 -6 dB / 延后 1.5 秒")
        expect(page.locator("#r-CUT-EP001-002")).to_contain_text("原声 提前 0.5 秒")
        expect(page.locator("#r-CUT-EP001-002")).to_contain_text("亮度 0.05 / 饱和 1.1")
        expect(page.locator("#r-CUT-EP001-003")).to_contain_text("原声 静音")
        expect(page.locator("#r-CUT-EP001-003")).to_contain_text("他反复想起这一刻")
        expect(page.locator(".deliv")).to_contain_text("片尾淡出 0.8 秒")
        expect(page.locator(".deliv")).to_contain_text("接镜匹配 关")
        self.assertIn("静音", page.locator(".tl-cut").nth(2).get_attribute("data-tip"))
        self.assertNoHorizontalOverflow(page)

    def test_seam_previews_sit_on_the_film_page_in_order(self) -> None:
        film = self.outputs / "成片/成片.mp4"
        self.addCleanup(os.utime, film)
        for number in (1, 2, 10):
            self.drop(f"制作成果/成片/切点预览-{number}.jpg", PIXEL)
        os.utime(film, (1_000_000, 1_000_000))
        page = self.desk("#/EP001/film")
        images = page.locator(".seams img")
        self.assertEqual(
            images.evaluate_all("nodes => nodes.map((node) => node.alt)"), ["切点预览-1.jpg", "切点预览-2.jpg", "切点预览-10.jpg"]
        )
        stale = page.locator(".section-t .status.warn")
        expect(stale).to_have_count(0)
        later = (self.outputs / "成片/切点预览-10.jpg").stat().st_mtime + 60
        os.utime(film, (later, later))
        page = self.desk("#/EP001/film")
        # Older than the film now is all that is known: two renders may lie between, and the film before is another file.
        expect(stale).to_have_count(1)
        self.assertNotIn("上一版", stale.inner_text())
        expect(page.locator(".section-t [data-copy]")).to_have_count(0)
        page.locator(".seams a").first.click()
        expect(page.locator(".media-view img")).to_have_count(1)

    def test_the_drawer_lists_every_cut_of_a_shot_and_its_reference_pictures(self) -> None:
        page = self.desk("#/EP001/board/SHOT-EP001-001")
        cuts = page.locator("#insCuts .ins-cut")
        expect(cuts).to_have_count(2)
        expect(cuts.nth(0)).to_contain_text("钥匙在你那里。")
        expect(cuts.nth(1)).to_contain_text("那在谁那里？")
        video = page.locator("#inspector video")
        self.assertIn("#t=0.5,3.5", video.get_attribute("src"))
        cuts.nth(1).locator("button").click()
        self.assertIn("#t=4.5,8.5", video.get_attribute("src"))
        expect(cuts.nth(1).locator("button")).to_have_attribute("aria-pressed", "true")
        # The bound picture is shown beside the clip and opens; it is not just a path.
        picture = page.locator("#inspector .refs a.ref")
        expect(picture.locator("img")).to_have_count(1)
        self.assertIn(quote("剧集/EP001/制作成果/images/001.png", safe=""), picture.get_attribute("href"))

        # The early line is the listener's, though the cut list writes it over the speaker.
        self.go(page, "#/EP001/board/SHOT-EP001-002")
        expect(page.locator("#insCuts")).to_contain_text("不在。")
        expect(page.locator("#insCuts")).to_contain_text("声音先进")
        expect(page.locator("#inspector .refs .missing-badge")).to_have_count(1)
        expect(page.locator("#inspector .refs")).to_contain_text("missing.png")
        self.assertNoHorizontalOverflow(page)

    def test_footage_outside_the_cut_list_is_listed_and_not_called_missing(self) -> None:
        page = self.desk("#/EP001/film/clips")
        tile = "[data-shot-tile=\"SHOT-EP001-{}\"]"
        expect(page.locator(tile.format("001"))).to_have_attribute("data-has-clip", "1")
        expect(page.locator(tile.format("002"))).to_contain_text("缺素材文件")
        expect(page.locator(tile.format("004"))).to_contain_text("剪辑单未采用")
        # Named like a shot, still not attached to it.
        self.assertEqual(
            page.locator("#looseClips .m").evaluate_all("nodes => nodes.map((node) => node.title)"), ["SHOT-EP001-002.mp4"]
        )
        self.go(page, "#/EP003/film")
        page.locator('a[href="#/EP003/film/clips"]').click()
        expect(page.locator("#looseClips .cliptile")).to_have_count(1)
        page.locator("#looseClips .cliptile").click()
        expect(page.locator(".media-view video")).to_have_count(1)


@unittest.skipUnless(sync_playwright, "Playwright is unavailable")
class SideBySideBrowserTests(Browser, unittest.TestCase):
    """Two takes or two versions of the film on one clock; own sound and pauses on the timeline."""

    LENGTHS = "() => [...document.querySelectorAll('.cmp video')].map((v) => v.readyState >= 1 ? v.duration : 0)"
    AT = "() => [...document.querySelectorAll('.cmp video')].map((v) => v.currentTime)"
    MUTED = "() => [...document.querySelectorAll('.cmp video')].map((v) => v.muted)"
    CUTS = (("CUT-EP001-001", 3.0), ("CUT-EP001-002", 2.0), ("CUT-EP001-003", 4.0))
    BEFORE = (("CUT-EP001-001", 3.0), ("CUT-EP001-009", 1.0), ("CUT-EP001-003", 2.5))

    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        workspace = Path(cls.temporary.name)
        cls.project = workspace / "creator"
        make_creator_project(cls.project)
        cls.episode = cls.project / "剧集/EP001"
        cls.videos = cls.episode / "制作成果/videos"
        cls.films = cls.episode / "制作成果/成片"
        (cls.episode / "剪辑单.md").write_text(SPLIT_CUT_LIST, encoding="utf-8")
        (cls.videos / "cup.mp4").write_bytes(tone(10))
        (cls.videos / "SHOT-EP001-002.mp4").write_bytes(tone(4))
        (cls.films / "成片.mp4").write_bytes(tone(9))
        cls.start(workspace)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.stop()
        cls.temporary.cleanup()

    @staticmethod
    def placed(cuts) -> list:
        at, listed = 0.0, []
        for name, seconds in cuts:
            listed.append({"id": name, "start": at, "duration": seconds})
            at += seconds
        return listed

    def versions(self, *, now=CUTS, before=BEFORE, seconds: int = 7, **record) -> None:
        """The two films and their records, as the edit tool's render leaves them."""

        kept, kept_record = self.films / "上一版成片.mp4", self.films / "上一版渲染记录.json"
        record_path = self.films / "渲染记录.json"
        for path in (kept, kept_record, record_path):
            self.addCleanup(path.unlink, missing_ok=True)
        kept.write_bytes(tone(seconds))
        if before:
            write_render_record(self.project, film_size=kept.stat().st_size, cuts=self.placed(before))
            os.replace(record_path, kept_record)
        else:
            kept_record.unlink(missing_ok=True)
        write_render_record(self.project, **({"cuts": self.placed(now)} if now else {}), **record)

    def ready(self, page) -> None:
        expect(page.locator("#cmpPlay")).to_be_enabled()

    def take(self, name: str) -> str:
        return f"剧集/EP001/制作成果/videos/{name}"

    def compare(self, page, a: str, b: str) -> None:
        self.go(page, f"#/EP001/film/compare?a={quote(self.take(a))}&b={quote(self.take(b))}")
        self.ready(page)

    def test_two_takes_are_picked_from_the_clips_page_or_from_a_shot(self) -> None:
        page = self.open(route="#/EP001/film/clips")
        page.locator("[data-compare]").click()
        picks = page.locator(".cmp-side.pick")
        expect(picks).to_have_count(2)
        tiles = picks.first.locator("[data-take]")
        expect(tiles).to_have_count(2)
        expect(tiles.nth(0)).to_contain_text("剪辑 001、003 · 镜 001")
        # Named after shot 002, used by no cut.
        expect(tiles.nth(1)).to_contain_text("未对应到镜头")
        tiles.nth(1).focus()
        page.keyboard.press("Enter")
        expect(picks).to_have_count(1)
        expect(picks.locator("[data-take]")).to_have_count(1)
        picks.locator("[data-take]").click()
        self.ready(page)
        expect(page.locator(".cmp-side").nth(0)).to_contain_text("未对应到镜头")
        expect(page.locator(".cmp-side").nth(1)).to_contain_text("剪进去的是 0.5–3.5、4.5–8.5 秒")
        page.locator(".cmp-side").nth(0).get_by_role("link", name="换一条").click()
        expect(picks).to_have_count(1)
        self.ready(page)

        self.go(page, "#/EP001/board/SHOT-EP001-001")
        page.locator("#inspector [data-compare]").click()
        expect(page.locator(".cmp-side").nth(0)).to_contain_text("cup.mp4")
        expect(picks).to_have_count(1)
        page.locator(".head .btn").click()
        page.wait_for_function("() => location.hash === '#/EP001/board/SHOT-EP001-001'")
        # A shot without footage of its own starts with both sides open.
        self.go(page, "#/EP001/board/SHOT-EP001-004")
        page.locator("#inspector [data-compare]").click()
        expect(picks).to_have_count(2)

    def test_a_take_that_is_gone_or_outside_the_episode_is_asked_for_again(self) -> None:
        page = self.open()
        for path in ("剧集/EP001/制作成果/videos/gone.mp4", "../outside.mp4", '"><img id="pwn">'):
            with self.subTest(path):
                self.go(page, f"#/EP001/film/compare?a={quote(path, safe='')}&b={quote(self.take('cup.mp4'), safe='')}")
                expect(page.locator(".cmp-side.pick")).to_contain_text("找不到了")
                expect(page.locator(".cmp video[preload=auto]")).to_have_count(1)
                self.assertEqual(page.locator("#pwn").count(), 0)

    def test_two_takes_play_seek_and_change_speed_together(self) -> None:
        page = self.open()
        self.compare(page, "cup.mp4", "SHOT-EP001-002.mp4")
        self.assertEqual([round(length) for length in page.evaluate(self.LENGTHS)], [10, 4])
        expect(page.locator("#cmpNote")).to_contain_text("右边短 6.0 秒")
        page.locator('[data-rate="0.5"]').click()
        page.evaluate("() => document.activeElement.blur()")
        page.keyboard.press("Space")
        page.wait_for_function("() => [...document.querySelectorAll('.cmp video')].every((v) => v.currentTime > 0.6)")
        left, right = page.evaluate(self.AT)
        self.assertAlmostEqual(left, right, delta=0.12)
        self.assertAlmostEqual(page.evaluate("() => document.querySelector('.cmp video').playbackRate"), 0.5, delta=0.06)
        # One side is heard at a time, and the switch says which.
        self.assertEqual(page.evaluate(self.MUTED), [False, True])
        page.locator('[data-hear="1"]').click()
        self.assertEqual(page.evaluate(self.MUTED), [True, False])
        expect(page.locator('[data-hear="1"]')).to_have_attribute("aria-pressed", "true")
        expect(page.locator('[data-hear="0"]')).to_have_attribute("aria-pressed", "false")

        # The page's own refresh leaves two running players alone.
        page.evaluate("() => { document.querySelector('#compare').dataset.first = '1'; }")
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_timeout(300)
        self.assertEqual(page.evaluate("() => document.querySelector('#compare').dataset.first"), "1")

        page.locator('[data-rate="2"]').click()
        page.locator("#cmpSeek").evaluate("(s) => { s.value = 3.6; s.dispatchEvent(new Event('input')); }")
        # The shorter one stops on its last frame and says so; the longer one goes on.
        page.wait_for_function("() => document.querySelector('.cmp video').currentTime > 5")
        expect(page.locator(".cmp-end").nth(1)).to_be_visible()
        expect(page.locator(".cmp-end").nth(0)).to_be_hidden()
        self.assertEqual(page.evaluate("() => [...document.querySelectorAll('.cmp video')].map((v) => v.paused)"), [False, True])
        self.assertAlmostEqual(page.evaluate(self.AT)[1], 4, delta=0.1)
        page.wait_for_function("() => !document.querySelector('#compare').hasAttribute('data-playing')")
        self.assertAlmostEqual(page.evaluate(self.AT)[0], 10, delta=0.1)
        # Playing again after the end starts over.
        page.locator("#cmpPlay").click()
        page.wait_for_function("() => { const [a, b] = document.querySelectorAll('.cmp video'); return !a.paused && !b.paused && a.currentTime < 3; }")
        page.locator("#cmpPlay").click()
        self.assertEqual(page.evaluate("() => [...document.querySelectorAll('.cmp video')].map((v) => v.paused)"), [True, True])

    def test_space_plays_right_after_a_cut_a_side_or_a_speed_was_chosen(self) -> None:
        self.versions()
        page = self.open(route="#/EP001/film/versions")
        self.ready(page)
        root = page.locator("#compare")
        for control in ('[data-cmp-cut="CUT-EP001-003"]', '[data-hear="1"]', '[data-rate="0.5"]'):
            with self.subTest(control):
                page.locator(control).click()
                page.keyboard.press("Space")
                expect(root).to_have_attribute("data-playing", "")
                page.keyboard.press("Space")
                expect(root).not_to_have_attribute("data-playing", "")
        # It went on from the chosen cut; Enter still presses the button itself.
        self.assertGreater(page.evaluate(self.AT)[0], 5)
        page.locator('[data-cmp-cut="CUT-EP001-001"]').focus()
        page.keyboard.press("Enter")
        self.assertAlmostEqual(page.evaluate(self.AT)[0], 0, delta=0.05)
        expect(root).not_to_have_attribute("data-playing", "")

    def test_a_refresh_keeps_the_place_of_a_comparison(self) -> None:
        page = self.open()
        self.compare(page, "cup.mp4", "SHOT-EP001-002.mp4")
        page.locator('[data-hear="1"]').click()
        page.locator('[data-rate="0.5"]').click()
        page.locator("#cmpSeek").evaluate("(s) => { s.value = 2; s.dispatchEvent(new Event('input')); }")
        page.evaluate("() => { document.querySelector('#compare').dataset.first = '1'; }")
        extra = self.videos / "third.mp4"
        extra.write_bytes(tone(1))
        self.addCleanup(extra.unlink)
        page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_function("() => { const c = document.querySelector('#compare'); return c && !c.dataset.first; }")
        self.ready(page)
        self.assertEqual([round(at, 1) for at in page.evaluate(self.AT)], [2, 2])
        self.assertEqual(page.evaluate(self.MUTED), [True, False])
        expect(page.locator('[data-rate="0.5"]')).to_have_attribute("aria-pressed", "true")

    def test_choosing_a_cut_takes_each_film_to_its_own_start(self) -> None:
        self.versions()
        page = self.open(route="#/EP001/film")
        expect(page.locator("#film")).to_have_count(1)
        page.locator("#compareFilms").click()
        self.ready(page)
        self.assertEqual([round(length) for length in page.evaluate(self.LENGTHS)], [9, 7])
        rows = page.locator("[data-change]")
        self.assertEqual(
            rows.evaluate_all("nodes => nodes.map((node) => [node.dataset.cmpCut.slice(-3), node.dataset.change])"),
            [["001", "same"], ["009", "removed"], ["002", "added"], ["003", "longer"]],
        )
        expect(page.locator("#cmpSummary")).to_contain_text("加了 1 段，删了 1 段，1 段改了长度")
        expect(rows.nth(1)).to_contain_text("删掉了")
        expect(rows.nth(2)).to_contain_text("新加的")
        expect(rows.nth(3)).to_contain_text("2.5 → 4 秒")
        expect(rows.nth(3)).to_contain_text("长了 1.5 秒")
        for name, places in (("003", [5, 4]), ("009", [3, 3]), ("002", [3, 3]), ("001", [0, 0])):
            with self.subTest(name):
                page.locator(f'[data-cmp-cut="CUT-EP001-{name}"]').click()
                for at, place in zip(page.evaluate(self.AT), places):
                    self.assertAlmostEqual(at, place, delta=0.05)
        page.locator('[data-cmp-cut="CUT-EP001-009"]').click()
        expect(page.locator("#cmpNote")).to_contain_text("当前成片里没有剪辑 009")
        # From there they run together, each at its own place.
        page.locator('[data-cmp-cut="CUT-EP001-003"]').click()
        page.locator("#cmpPlay").click()
        page.wait_for_function("() => document.querySelector('.cmp video').currentTime > 5.6")
        now, before = page.evaluate(self.AT)
        self.assertAlmostEqual(now - before, 1, delta=0.12)
        page.locator("#cmpPlay").click()
        page.locator('[data-cmp-cut=""]').click()
        self.assertEqual([round(at, 1) for at in page.evaluate(self.AT)], [0, 0])

    def test_a_trial_does_not_call_the_cuts_it_left_out_deleted(self) -> None:
        self.versions(now=self.CUTS[:1], partial=True)
        page = self.open(route="#/EP001/film/versions")
        self.ready(page)
        expect(page.locator('[data-change="removed"]').first).to_contain_text("这次没渲染")
        expect(page.locator("#cmpSummary")).not_to_contain_text("删")
        expect(page.locator(".cmp-side").first).to_contain_text("局部试剪")

    def test_films_without_cut_lists_are_compared_by_the_second(self) -> None:
        self.versions(before=None)
        page = self.open(route="#/EP001/film/versions")
        self.ready(page)
        expect(page.locator("#cmpBySecond")).to_contain_text("上一版没有记下")
        expect(page.locator("[data-cmp-cut]")).to_have_count(0)
        page.locator("#cmpSeek").evaluate("(s) => { s.value = 5; s.dispatchEvent(new Event('input')); }")
        self.assertEqual([round(at) for at in page.evaluate(self.AT)], [5, 5])
        # Neither version is listed as spare footage, nor its record as a file.
        self.go(page, "#/EP001/film/clips")
        expect(page.locator("#looseClips .cliptile")).to_have_count(1)
        self.go(page, "#/files")
        self.assertNotIn("渲染记录", page.locator("#view").inner_text())

    def test_without_a_version_before_there_is_nothing_to_compare(self) -> None:
        page = self.open(route="#/EP001/film")
        expect(page.locator("#film")).to_have_count(1)
        expect(page.locator("#compareFilms")).to_have_count(0)
        self.go(page, "#/EP001/film/versions")
        expect(page.locator(".empty")).to_contain_text("还没有上一版")

    def test_a_file_that_cannot_play_does_not_hold_up_the_other(self) -> None:
        broken = self.videos / "broken.mp4"
        broken.write_bytes(b"0" * 64)
        self.addCleanup(broken.unlink)
        page = self.open()
        self.compare(page, "broken.mp4", "cup.mp4")
        expect(page.locator(".cmp-end").nth(0)).to_contain_text("放不出来")
        page.locator("#cmpPlay").click()
        page.wait_for_function("() => document.querySelectorAll('.cmp video')[1].currentTime > 0.3")

    def test_own_sound_shows_where_it_crosses_a_cut_and_where_it_stops(self) -> None:
        listener = self.videos / "laugh.mp4"
        listener.write_bytes(tone(6))
        self.addCleanup(listener.unlink)
        page = self.open(route="#/EP001/film")
        track = page.locator("#ownSound .tl-track")
        box = track.bounding_box()

        def span(selector: str) -> list:
            found = track.locator(selector).bounding_box()
            return [round((found["x"] - box["x"]) / box["width"] * 9, 1), round(found["width"] / box["width"] * 9, 1)]

        # 延后 1.5 秒 runs on over the second cut, 提前 0.5 秒 starts under the first; both can be seen.
        self.assertEqual((span(".tail"), span(".lead")), ([3.0, 1.5], [2.5, 0.5]))
        self.assertNotEqual(track.locator(".tail").bounding_box()["y"], track.locator(".lead").bounding_box()["y"])
        self.assertEqual(span(".off"), [5.0, 4.0])
        self.assertEqual(span(".tl-fade"), [8.2, 0.8])
        expect(track).to_contain_text("-6 dB")
        # The click layer of the timeline does not hide what a mark says.
        tail = track.locator(".tail").bounding_box()
        page.mouse.move(tail["x"] + tail["width"] / 2, tail["y"] + tail["height"] / 2)
        expect(page.locator("#tip")).to_contain_text("延后 1.5 秒")

    def test_a_pause_is_marked_across_cuts_and_plays_from_just_before(self) -> None:
        page = self.open(route="#/EP001/film")
        marks = page.locator(".tl-pause")
        self.assertEqual(marks.evaluate_all("nodes => nodes.map((node) => node.textContent)"), ["1.2s", "2.5s", "2s"])
        expect(page.locator("#pauseUnknown")).to_have_count(0)
        page.wait_for_function("() => document.querySelector('#film').readyState >= 1")
        # 3.0 to 5.5 lies over two cuts.
        marks.nth(1).focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => { const v = document.querySelector('#film'); return !v.paused && v.currentTime > 2; }")
        self.assertLess(page.evaluate("() => document.querySelector('#film').currentTime"), 2.9)

    def test_a_line_without_a_time_is_said_to_be_unknown(self) -> None:
        cut_list = self.episode / "剪辑单.md"
        self.addCleanup(cut_list.write_text, SPLIT_CUT_LIST, encoding="utf-8")
        cut_list.write_text(SPLIT_CUT_LIST.replace("- 字幕：0.50-2.00 那在谁那里？", "- 字幕：那在谁那里？"), encoding="utf-8")
        page = self.open(route="#/EP001/film")
        expect(page.locator(".tl-unknown")).to_have_count(1)
        expect(page.locator("#pauseUnknown")).to_contain_text("003")
        self.assertEqual(
            page.locator(".tl-pause").evaluate_all("nodes => nodes.map((node) => node.textContent)"), ["1.2s", "2s+"]
        )

    def test_every_comparison_fits_both_screens(self) -> None:
        self.versions()
        a, b = quote(self.take("cup.mp4")), quote(self.take("SHOT-EP001-002.mp4"))
        for width, height in ((1440, 900), (390, 844)):
            for theme in ("light", "dark"):
                page = self.open(width, height, color_scheme=theme)
                for route in ("film", "film/versions", "film/compare", f"film/compare?a={a}", f"film/compare?a={a}&b={b}"):
                    with self.subTest(width=width, theme=theme, route=route):
                        self.go(page, f"#/EP001/{route}")
                        self.assertNoHorizontalOverflow(page)
                        if route not in ("film", "film/compare"):
                            # The shared controls are on screen with both films.
                            self.ready(page)
                            box = page.locator("#cmpPlay").bounding_box()
                            self.assertLessEqual(box["y"] + box["height"], height)


@unittest.skipUnless(sync_playwright, "Playwright is unavailable")
class DeliveryGroupBrowserTests(Browser, unittest.TestCase):
    """A multi-shot group is copied once, in sequence, instead of its members."""

    GROUP_BODY = "镜头1：攥紧的茶杯。镜头2：穿 pine-green lapel service jacket 的四个号四个粉。"

    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        workspace = Path(cls.temporary.name)
        project = workspace / "grouped"
        make_creator_project(project)
        video = project / "剧集/EP001/视频提示词.md"
        video.write_text(
            video.read_text(encoding="utf-8")
            + "\n## GROUP-EP001-01 · 低头到手\n- 成员：MOTION-EP001-003、MOTION-EP001-004\n"
            + f"- 时长：5s\n\n### 可复制提示词\n> {cls.GROUP_BODY}\n",
            encoding="utf-8",
        )
        cls.start(workspace)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.stop()
        cls.temporary.cleanup()

    def test_the_group_replaces_its_members_in_the_copy_queue(self) -> None:
        page = self.open(route="#/EP001/prompts/video")
        page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.origin)
        expect(page.locator("#copyProgress")).to_have_text("0 / 21")
        keys = page.locator(".pcard").evaluate_all("nodes => nodes.map((node) => node.dataset.key)")
        self.assertEqual(keys[:4], ["MOTION-EP001-001", "MOTION-EP001-002", "GROUP-EP001-01", "MOTION-EP001-005"])
        self.assertNotIn("MOTION-EP001-004", keys)
        page.locator('.pcard[data-key="GROUP-EP001-01"] .pact button').click()
        self.assertEqual(page.evaluate("() => navigator.clipboard.readText()"), self.GROUP_BODY)


@unittest.skipUnless(sync_playwright, "Playwright is unavailable")
class MusicPromptsBrowserTests(Browser, unittest.TestCase):
    """MUSIC-* entries render in Video Prompts, escape raw HTML, and work with Cmd+K jumps."""

    MUSIC_PROMPT_BODY = (
        "Dark minimalist suspense underscore, low pulsing analog synth bass and pizzicato cello, "
        "<script>window.__musicXss = true;</script> clean tail."
    )

    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        workspace = Path(cls.temporary.name)
        project = workspace / "with-music"
        make_creator_project(project)
        video = project / "剧集/EP001/视频提示词.md"
        video.write_text(
            video.read_text(encoding="utf-8")
            + '\n## MUSIC-EP001-01 · 监控室悬疑铺底<img id="pwn" src="x">\n'
            + '- 区间：SHOT-EP001-001 至 SHOT-EP001-006<img id="pwn2" src="x">\n'
            + "- 剧情作用：压低环境焦躁感，烘托断电前的紧张对峙\n"
            + "- 情绪与乐器：冷峻克制、低频脉冲合成器、轻拨大提琴\n"
            + "- 风格：暗黑极简悬疑\n"
            + "- 禁用：人声哼唱、欢快鼓点\n"
            + "- 时长：22s\n\n"
            + "### 可复制提示词\n"
            + f"> {cls.MUSIC_PROMPT_BODY}\n",
            encoding="utf-8",
        )
        cls.start(workspace)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.stop()
        cls.temporary.cleanup()

    def test_music_prompt_renders_safely_copies_and_responds_to_search_jump(self) -> None:
        page = self.open(route="#/EP001/prompts/video")
        page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.origin)

        # Tab counter, dedicated section, copybar progress, and anchor card.
        expect(page.locator('.seg a[aria-current="page"]')).to_contain_text("视频 22 · 配乐 1")
        expect(page.locator("#musicPromptsSection h3")).to_have_text("成片配乐")
        expect(page.locator("#copyProgress")).to_have_text("0 / 23")

        card = page.locator("#p-MUSIC-EP001-01")
        expect(card).to_be_visible()
        expect(card).to_contain_text("监控室悬疑铺底")
        expect(card).to_contain_text("情绪与乐器：冷峻克制、低频脉冲合成器、轻拨大提琴")
        expect(card).to_contain_text("风格：暗黑极简悬疑")
        expect(card).to_contain_text("禁用：人声哼唱、欢快鼓点")
        expect(card).to_contain_text("22 秒")

        # XSS guard: raw HTML/script payloads stay text, never elements or executed scripts.
        self.assertEqual(page.locator("#pwn, #pwn2").count(), 0)
        self.assertFalse(page.evaluate("() => Boolean(window.__musicXss)"))
        expect(card).to_contain_text('<img id="pwn"')
        expect(card).to_contain_text("<script>window.__musicXss = true;</script>")

        # Copy button on music card copies verbatim text and updates progress.
        card.locator(".pact button").click()
        expect(page.locator("#copyProgress")).to_have_text("1 / 23")
        self.assertEqual(page.evaluate("() => navigator.clipboard.readText()"), self.MUSIC_PROMPT_BODY)
        expect(card).to_have_class(re.compile(r"\bcopied\b"))
        page.get_by_role("button", name="清除标记").click()
        expect(page.locator("#copyProgress")).to_have_text("0 / 23")

        # Navigate away and jump back via Cmd/Ctrl+K search matching - 情绪与乐器：.
        self.go(page, "#/EP001/board")
        page.keyboard.press("Control+k")
        expect(page.locator("#palette")).to_be_visible()
        page.fill("#palq", "轻拨大提琴")
        hit = page.locator(".pal-item", has_text="配乐 01").first
        expect(hit).to_be_visible()
        hit.click()
        page.wait_for_function("() => location.hash === '#/EP001/prompts/video?id=MUSIC-EP001-01'")
        expect(page.locator("#view")).to_have_attribute("data-state", "ready")
        target = page.locator("#p-MUSIC-EP001-01")
        expect(target).to_be_visible()
        # Target card is expanded (not clamped) and scrolled into the viewport.
        self.assertFalse(
            target.locator(".ptext").evaluate("node => node.classList.contains('clamp')")
        )
        page.wait_for_function(
            """() => {
              const el = document.getElementById('p-MUSIC-EP001-01');
              if (!el) return false;
              const box = el.getBoundingClientRect();
              return box.top >= 0 && box.top < window.innerHeight;
            }"""
        )
        self.assertEqual(page.locator("#pwn, #pwn2").count(), 0)

        # Narrow phone layout stays free of horizontal overflow.
        page.set_viewport_size({"width": 390, "height": 844})
        self.assertNoHorizontalOverflow(page)


@unittest.skipUnless(sync_playwright, "Playwright is unavailable")
class PlainProjectBrowserTests(Browser, unittest.TestCase):
    """Projects outside the five documents still open, and raw text stays text."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        workspace = Path(cls.temporary.name)
        project = workspace / "alpha"
        make_project(project, "ABCDEFGHIJKLMNOPQRSTUVWXYZABCDEFGHIJKLMN")
        (project / "带注释.md").write_text(
            "# 带注释\n\n"
            "<!-- 改编取舍：\n     番号一律虚构。 -->\n\n"
            "第一段正文。\n\n"
            "第二段正文 <!-- 行内备注 --> 后半句。\n\n"
            "```md\n<!-- 代码块里的注释要保留 -->\n```\n\n"
            "嵌套 <!<!-- 内层 -->-- 外层 --> 之后。\n\n"
            "<!-- 跨行备注\n     第二行 --> 终止符后面的正文。\n\n"
            "<!-- 注释里的围栏\n```md\n围栏里的内容不该出现\n```\n-->\n\n"
            "围栏之后的正文。\n\n"
            "<!-- 这条没有闭合\n还有一行\n",
            encoding="utf-8",
        )
        make_project(workspace / "empty", "空项目")
        cls.start(workspace)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.stop()
        cls.temporary.cleanup()

    def test_creator_notes_in_markdown_comments_stay_out_of_the_reading_view(self) -> None:
        page = self.open(route=f"#/file?path={quote('带注释.md')}")
        body = page.locator("[data-raw] .doc")
        expect(body).to_contain_text("第一段正文。")
        text = body.inner_text()
        for kept in ("第一段正文。", "第二段正文", "后半句", "嵌套", "之后。", "代码块里的注释要保留",
                     "终止符后面的正文。", "围栏之后的正文。", "这条没有闭合", "还有一行"):
            self.assertIn(kept, text)
        for dropped in ("改编取舍", "番号一律虚构", "行内备注", "外层", "跨行备注", "第二行",
                        "围栏里的内容不该出现", "注释里的围栏"):
            self.assertNotIn(dropped, text)
        self.assertEqual(text.count("嵌套"), 1)

    def test_long_project_title_never_creates_horizontal_page_scroll(self) -> None:
        page = self.open()
        for width in (1440, 861, 760, 620, 390, 360):
            with self.subTest(width=width):
                page.set_viewport_size({"width": width, "height": 700})
                self.assertNoHorizontalOverflow(page)

    def test_projects_switch_and_an_empty_one_says_what_to_do(self) -> None:
        page = self.open()
        value = page.locator("#projectSelect option", has_text="空项目").get_attribute("value")
        page.select_option("#projectSelect", value)
        expect(page.locator("#view")).to_have_attribute("data-state", "ready")
        expect(page.locator("#nextSteps")).to_have_count(0)
        expect(page.locator("#view .empty")).to_contain_text("还没有分集")
        expect(page.locator(".matrix, .ep-cards, .solo")).to_have_count(0)

    def test_invalid_projects_payload_shows_creator_safe_chinese_error(self) -> None:
        context = self.browser.new_context(viewport={"width": 861, "height": 650})
        self.addCleanup(context.close)
        page = context.new_page()
        page.route(
            "**/api/projects",
            lambda route: route.fulfill(status=200, content_type="application/json", body=json.dumps({"projects": None})),
        )
        page.goto(self.url)
        expect(page.locator("#notices")).to_contain_text("无效")
        self.assertNotIn("Cannot read properties", page.locator("#notices").inner_text())


# A project taken up from its footage: the storyboard and the prompts only name things, the cut list knows the rest.
BARE_BOARD = "# 分镜\n" + "".join(
    f"\n## SHOT-EP001-{number:03d}\n\n- 来源：EP001-SC001\n" for number in range(1, 31)
)
BARE_PROMPTS = "# 视频提示词\n" + "".join(
    f"\n## MOTION-EP001-{number:03d} · 第{number}条\n\n- 分镜：SHOT-EP001-{number:03d}\n"
    f"\n## GROUP-EP001-{number:03d} · 第{number}组\n\n- 成员：MOTION-EP001-{number:03d}\n"
    for number in (1, 2, 3, 30)
)


@unittest.skipUnless(sync_playwright, "Playwright is unavailable")
class BareEpisodeBrowserTests(Browser, unittest.TestCase):
    """What the pages of an episode say when most of its documents say little, and what a complete one keeps."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        workspace = Path(cls.temporary.name)
        cls.project = project = workspace / "bare"
        make_creator_project(project, rhythm=False)
        manifest = json.loads((project / "short-drama.json").read_text(encoding="utf-8"))
        manifest["title"] = "素材先行"
        manifest["format"].update(aspect_ratio="16:9", target_seconds_per_episode=9)
        (project / "short-drama.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        episode = project / "剧集/EP001"
        for name in ("视觉设定.md", "图片提示词.md"):
            (episode / name).unlink()
        (project / "审查/EP001-审查.md").unlink()
        scenes = "".join(f"\n## EP001-SC{number:03d}\n\n" + "他把门推开，又停住。\n\n" * 6 for number in (1, 2))
        (episode / "剧本.md").write_text("# 剧本\n" + scenes, encoding="utf-8")
        (episode / "分镜.md").write_text(BARE_BOARD, encoding="utf-8")
        (episode / "视频提示词.md").write_text(BARE_PROMPTS, encoding="utf-8")
        (episode / "剪辑单.md").write_text(
            SPLIT_CUT_LIST.replace("1080×1920", "1920×1080").replace("MOTION-EP001-002", "MOTION-EP001-030"),
            encoding="utf-8")
        for name in ("cup", "laugh"):
            (episode / f"制作成果/videos/{name}.mp4").write_bytes(tone(12))
        (episode / "制作成果/成片/成片.mp4").write_bytes(tone(9))
        write_render_record(project, clips=[f"剧集/EP001/制作成果/videos/{name}.mp4" for name in ("cup", "laugh")])
        make_creator_project(workspace / "full")
        cls.start(workspace)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.stop()
        cls.temporary.cleanup()

    def visit(self, title: str, route: str, **options):
        width = options.pop("width", 1440)
        page = self.open(**options)
        page.select_option("#projectSelect", label=f"《{title}》")
        expect(page.locator("#view")).to_have_attribute("data-state", "ready")
        # A phone has no project menu, so the project is chosen first.
        page.set_viewport_size({"width": width, "height": options.get("height", 900)})
        self.go(page, route)
        return page

    def bare(self, view: str = "", **options):
        return self.visit("素材先行", f"#/EP001{view}", **options)

    def test_each_page_shows_its_own_faults_openly_and_folds_or_drops_the_rest(self) -> None:
        page = self.bare("/script")
        expect(page.locator("#view .notice:visible")).to_have_count(1)
        # The place to put it right is the first scene heading that could not be read.
        page.locator("#view .notice").get_by_role("link").click()
        page.wait_for_function("() => location.hash.startsWith('#/edit')")
        self.assertIn("EP001-SC001", page.evaluate("() => decodeURIComponent(location.hash)"))
        for view, folded in (("/settings", 0), ("/review", 0), ("/board", 1), ("/film", 1), ("/prompts", 0)):
            with self.subTest(view=view):
                self.go(page, f"#/EP001{view}")
                expect(page.locator("#view .notice:visible")).to_have_count(0)
                expect(page.locator("#otherNotices")).to_have_count(folded)
        page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.origin)
        self.go(page, "#/EP001/film")
        page.locator("#otherNotices summary").click()
        # Four groups with one cause are one notice; the assistant is told which four.
        expect(page.locator("#otherNotices .notice")).to_have_count(2)
        page.locator("#otherNotices .notice").nth(1).get_by_role("button").click()
        expect(page.locator("#toast")).to_contain_text("已复制")
        asked = page.evaluate("() => navigator.clipboard.readText()")
        self.assertEqual(re.findall(r"GROUP-EP001-\d{3}", asked)[:4], [f"GROUP-EP001-{number:03d}" for number in (1, 2, 3, 30)])

    def test_a_storyboard_without_lengths_shows_none_and_takes_them_from_the_cut_list(self) -> None:
        page = self.bare("/board")
        expect(page.locator(".shot")).to_have_count(30)
        for absent in ("#boardMetrics", ".strip-card", ".shot .chain", ".shot .pill"):
            with self.subTest(absent=absent):
                expect(page.locator(absent)).to_have_count(0)
        # Shot 1 is cut twice, 3 s and 4 s; shot 30 once; the others are not in the film.
        self.assertEqual(
            page.locator(".shot").evaluate_all("nodes => nodes.map((node) => node.querySelector('.sec')?.textContent ?? '')"),
            ["剪出 7s"] + [""] * 28 + ["剪出 2s"],
        )
        self.assertNotRegex(page.locator("#view").inner_text(), r"(?<![\d.:])0 ?(秒|s\b|%)")
        page.locator("#view .seg").get_by_text("列表").click()
        self.assertEqual(
            page.locator(".shot-table tbody tr").evaluate_all(
                "nodes => nodes.map((node) => node.querySelector('.col-sec').textContent)"),
            ["剪出 7s"] + [""] * 28 + ["剪出 2s"],
        )
        # Nor is there a column in which no row has anything.
        self.assertEqual(page.evaluate("""() => {
          const rows = [...document.querySelectorAll('.shot-table tbody tr')].map((row) => [...row.children]);
          return rows[0].filter((_cell, i) => rows.every((row) => !row[i].textContent.trim() && !row[i].querySelector('img, video, svg'))).length;
        }"""), 0)
        headings = page.locator(".shot-table thead th").count()
        self.assertEqual(page.locator(".shot-table tbody tr").first.locator("td").count(), headings)

    def test_a_shot_without_a_start_frame_shows_its_footage_and_only_loads_what_is_near(self) -> None:
        page = self.bare("/board", height=420)
        expect(page.locator(".shot .from")).to_have_count(2)
        first, last = page.locator(".shot").first.locator("video"), page.locator(".shot").last.locator("video")
        expect(first).to_have_attribute("src", re.compile(r"cup\.mp4.*#t=0\.5$"))
        self.assertIsNone(last.get_attribute("src"))
        last.scroll_into_view_if_needed()
        expect(last).to_have_attribute("src", re.compile(r"laugh\.mp4.*#t=1$"))

    def test_the_drawer_leaves_out_what_the_shot_does_not_say(self) -> None:
        page = self.bare("/board/SHOT-EP001-001")
        drawer = page.locator("#inspector")
        self.assertEqual(
            drawer.locator(".fact .k").all_inner_texts(), ["时长", "场次"])
        expect(drawer.locator(".fact .v").first).to_contain_text("7 秒")
        expect(drawer.locator(".timeline3")).to_have_count(0)
        self.assertEqual([text for text in drawer.locator(".ins-sec").all_inner_texts() if text.strip().endswith("—")], [])

    def test_prompts_that_are_only_titles_are_counted_listed_and_not_offered_for_copying(self) -> None:
        page = self.bare("/prompts")
        shown = page.locator("[data-prompt-id]")
        expect(shown).to_have_count(4)
        expect(page.locator('#stagebar [data-stage="prompts"] .meta')).to_contain_text("4 条")
        expect(page.locator("#copyProgress")).to_have_count(0)
        expect(page.locator("#view").get_by_role("button", name="复制给助手")).to_have_count(1)
        # A film that is finished needs none of them, so nothing here asks to be pressed.
        expect(page.locator("#view .btn.primary")).to_have_count(0)

    def test_the_tabs_of_a_complete_project_count_what_the_page_lists(self) -> None:
        page = self.visit("让你管账号", "#/EP001/prompts")
        listed = 0
        for tab in ("video", "keyframe", "image"):
            self.go(page, f"#/EP001/prompts/{tab}")
            listed += page.locator("#view [data-prompt-id]").count()
        self.assertGreater(listed, 40)
        expect(page.locator('#stagebar [data-stage="prompts"] .meta')).to_have_text(f"{listed} 条")

    def test_the_episode_page_leads_with_the_film_and_one_next_step(self) -> None:
        page = self.bare()
        expect(page.locator(".ep-head h2")).to_have_text("EP001")
        expect(page.locator(".ep-head")).to_contain_text("成片 0:09")
        expect(page.locator(".ep-next")).to_have_count(0)
        # Written once, with the fault where it belongs, and no notice box.
        self.assertEqual(page.locator(".pl-row .nm").all_inner_texts(), ["剧本", "分镜", "提示词", "剪辑与成片"])
        expect(page.locator(".pl-row").first.locator(".fault")).to_have_count(1)
        self.assertEqual(page.locator(".pl-absent a").all_inner_texts(), ["视觉设定"])
        picture, column = (page.locator(selector).bounding_box() for selector in (".ep-picture", ".pipeline"))
        self.assertAlmostEqual(picture["width"] / picture["height"], 16 / 9, delta=0.05)
        self.assertGreater(picture["width"], column["width"] * 1.5)
        self.assertGreater(column["x"], picture["x"] + picture["width"])
        play = page.locator(".ep-play")
        play.focus()
        page.keyboard.press("Enter")
        page.wait_for_function("() => !document.querySelector('#epFilm').paused")
        expect(play).to_have_count(0)
        expect(page.locator("#epFilm")).to_be_focused()
        self.assertTrue(page.locator("#epFilm").evaluate("(node) => node.controls"))
        # A refresh behind the page leaves the player where it was; coming back to the page starts over.
        page.evaluate("() => { const film = document.querySelector('#epFilm'); film.pause(); film.currentTime = 4; }")
        page.evaluate("() => refreshProject().then(() => render({ silent: true }))")
        page.wait_for_function("() => Math.abs(document.querySelector('#epFilm').currentTime - 4) < 0.1")
        expect(play).to_have_count(0)
        self.go(page, "#/EP001/script")
        self.go(page, "#/EP001")
        expect(play).to_have_count(1)

    def test_the_picture_keeps_its_shape_and_nothing_overflows_on_a_phone(self) -> None:
        page = self.bare(width=390, height=844)
        head, picture, pipeline = (
            page.locator(selector).bounding_box() for selector in (".ep-head", ".ep-picture", ".pipeline"))
        self.assertLess(head["y"], picture["y"])
        self.assertLess(picture["y"], pipeline["y"])
        self.assertLess(pipeline["y"] + pipeline["height"], 844)
        for view in ("", "/script", "/settings", "/board", "/board/SHOT-EP001-001", "/prompts", "/film/clips", "/review"):
            with self.subTest(view=view):
                self.go(page, f"#/EP001{view}")
                self.assertNoHorizontalOverflow(page)

    def test_a_complete_episode_keeps_its_parts_and_a_begun_one_has_no_empty_frame(self) -> None:
        page = self.visit("让你管账号", "#/EP001")
        expect(page.locator(".ep-head h2")).to_have_text("四个号，四个粉")
        self.assertEqual(page.locator(".pl-row .nm").all_inner_texts(), ["剧本", "视觉设定", "分镜", "提示词", "剪辑与成片", "审查"])
        # What the review found is one press away from the episode's own page.
        expect(page.locator('.pl-row[href="#/EP001/review"]')).to_be_visible()
        expect(page.locator(".pl-absent")).to_have_count(0)
        expect(page.locator(".gauges .gauge")).to_have_count(4)
        tall = page.locator(".ep-picture").bounding_box()
        self.assertAlmostEqual(tall["width"] / tall["height"], 9 / 16, delta=0.02)
        self.go(page, "#/EP002")
        # Nothing to show yet: no empty frame, and the written list is what there is.
        expect(page.locator(".ep-picture")).to_have_count(0)
        self.assertEqual(page.locator(".pl-row .nm").all_inner_texts(), ["剧本"])
        expect(page.locator(".pl-absent a")).to_have_count(4)

    def test_a_page_is_in_the_same_state_in_the_list_and_in_the_stage_bar(self) -> None:
        for title in ("素材先行", "让你管账号"):
            with self.subTest(project=title):
                page = self.visit(title, "#/EP001")
                rows = dict(page.locator(".pl-row").evaluate_all(
                    "nodes => nodes.map((n) => [n.getAttribute('href').split('/').pop(), n.querySelector('.mark').className.slice(5)])"))
                bar = dict(page.locator("#stagebar .tab:not([data-stage=home])").evaluate_all(
                    "nodes => nodes.map((n) => [n.dataset.stage, n.querySelector('.dot').className.slice(4)])"))
                same = {"on": "", "": "part", "warn": "warn", "fault": "warn"}
                rows.pop("review", None)  # The bar carries no review tab.
                self.assertEqual(rows, {key: same[bar[key]] for key in rows})
        self.assertEqual(self.bare().locator('#stagebar [data-stage="script"] .dot.fault').count(), 1)

    def test_who_is_in_how_many_shots_is_left_out_until_the_storyboard_says_so(self) -> None:
        page = self.visit("让你管账号", "#/EP001/settings")
        expect(page.locator(".presence")).to_have_count(7)
        board = self.project.parent / "full/剧集/EP001/分镜.md"
        self.addCleanup(board.write_text, board.read_text(encoding="utf-8"), encoding="utf-8")
        board.write_text(BARE_BOARD, encoding="utf-8")
        page = self.visit("让你管账号", "#/EP001/settings")
        expect(page.locator(".asset")).to_have_count(7)
        expect(page.locator(".presence")).to_have_count(0)
        self.go(page, "#/EP001/prompts/image")
        self.assertNotRegex(page.locator("#view").inner_text(), r"(?<!\d)0 ?镜")

    def test_prompts_that_cannot_be_read_are_shown_as_written_and_not_as_missing(self) -> None:
        episode = self.project.parent / "full/剧集/EP001"
        for name in ("图片提示词.md", "视频提示词.md"):
            document = episode / name
            self.addCleanup(document.write_text, document.read_text(encoding="utf-8"), encoding="utf-8")
            document.write_text(f"# 随便写\n\n{name}里的一段说明。\n", encoding="utf-8")
        page = self.visit("让你管账号", "#/EP001/prompts")
        expect(page.locator("#view .notice:visible")).to_have_count(1)
        expect(page.locator("[data-raw] .doc")).to_contain_text("视频提示词.md里的一段说明")
        self.go(page, "#/EP001/prompts/image")
        expect(page.locator("[data-raw] .doc")).to_contain_text("图片提示词.md里的一段说明")
        expect(page.locator("#view .to-come")).to_have_count(0)

    def test_a_scene_link_reaches_its_heading_in_a_script_shown_as_written(self) -> None:
        page = self.bare("/script/EP001-SC002", height=500)
        page.wait_for_function(
            "() => { const at = [...document.querySelectorAll('.doc h2')].find((n) => n.textContent.startsWith('EP001-SC002'))"
            "?.getBoundingClientRect().top; return at > 80 && at < 250; }")

    def test_a_page_without_its_document_offers_one_action_and_asks_for_it_only_when_it_is_needed(self) -> None:
        page = self.bare("/settings")
        expect(page.locator("#view button")).to_have_count(1)
        expect(page.locator("#view .btn.primary")).to_have_count(0)
        self.go(page, "#/EP001/review")
        expect(page.locator("#view .btn.primary")).to_have_count(0)
        expect(page.locator("#view .empty")).to_contain_text("没有审查意见文件")
        for view in ("settings", "board", "prompts", "film"):
            with self.subTest(view=view):
                self.go(page, "#/EP002/" + view)
                expect(page.locator("#view button.primary")).to_have_count(1)
                expect(page.locator("#view h2")).to_have_count(1)

    def test_a_script_read_as_raw_text_keeps_a_readable_line(self) -> None:
        for width in (1440, 2560):
            with self.subTest(width=width):
                page = self.bare("/script", width=width)
                line = page.locator("[data-raw] .doc p").first
                expect(line).to_be_visible()
                box = line.bounding_box()
                size = line.evaluate("(node) => parseFloat(getComputedStyle(node).fontSize)")
                self.assertLessEqual(box["width"] / size, 46)
                self.assertAlmostEqual(box["x"] + box["width"] / 2, width / 2, delta=12)


@unittest.skipUnless(sync_playwright, "Playwright is unavailable")
class PlantedMarkupBrowserTests(Browser, unittest.TestCase):
    """Project text is shown as text in every view, never parsed as markup."""

    MARK = '<img id="pwn" src="x">'

    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        workspace = Path(cls.temporary.name)
        project = workspace / "creator"
        make_creator_project(project)
        episode = project / "剧集/EP001"
        # Free-text fields only: IDs, durations and sources stay parseable, so each view renders its structure.
        free = "运镜|起点|终点|目的|景别/机位|声音|动作|画面文字|用途|外观特征|提示词名称|本集造型|连戏锁|时代背景|生成方式|动作过程"
        for path in [*episode.glob("*.md"), *project.glob("审查/*.md")]:
            text = path.read_text(encoding="utf-8")
            text = re.sub(rf"^(## .+ · .+|- (?:{free})：.+|[^#\-\n\[].+)$", lambda m: m.group(1) + cls.MARK, text, flags=re.M)
            path.write_text(text, encoding="utf-8")
        cls.start(workspace)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.stop()
        cls.temporary.cleanup()

    def test_no_view_turns_project_text_into_elements(self) -> None:
        page = self.open()
        for route in (
            "#/", "#/EP001", "#/EP001/script", "#/EP001/settings", "#/EP001/board", "#/EP001/board/SHOT-EP001-004",
            "#/EP001/prompts/video", "#/EP001/prompts/image", "#/EP001/prompts/keyframe", "#/EP001/film",
            "#/EP001/review",
        ):
            with self.subTest(route=route):
                self.go(page, route)
                self.assertEqual(page.locator("#pwn").count(), 0)
        self.go(page, "#/EP001/board")
        expect(page.locator(".shot")).to_have_count(22)
        expect(page.locator("#view")).to_contain_text('<img id="pwn"')
        self.go(page, "#/EP001/prompts/video")
        expect(page.locator("#view")).to_contain_text('文生视频<img id="pwn"')
        page.keyboard.press("/")
        page.fill("#palq", "没有针眼")
        expect(page.locator(".pal-item").first).to_be_visible()
        self.assertEqual(page.locator("#pwn").count(), 0)


def make_png(width: int, height: int, rgb: tuple[int, int, int] = (40, 110, 210)) -> bytes:
    """Minimal valid RGB PNG of exact dimensions, without external image libraries."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    row = b"\x00" + bytes(rgb) * width
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(row * height, 1)) + chunk(b"IEND", b"")


@unittest.skipUnless(sync_playwright, "Playwright is unavailable")
class MediaAndUxPolishBrowserTests(Browser, unittest.TestCase):
    """End-to-end regressions for setting photos, keyframes, review removal, pill overflow, ref aspect & film polish."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory()
        workspace = Path(cls.temporary.name)
        project = workspace / "polished"
        make_project(project, "婚宴反转")
        manifest = json.loads((project / "short-drama.json").read_text(encoding="utf-8"))
        manifest["format"] = {"episode_count": 1, "target_seconds_per_episode": 30, "aspect_ratio": "16:9"}
        (project / "short-drama.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        shutil.rmtree(project / "剧集", ignore_errors=True)
        ep = project / "剧集/EP001"
        for sub in ("制作成果/设定图", "制作成果/首帧图", "制作成果/视频", "制作成果/成片"):
            (ep / sub).mkdir(parents=True)

        (ep / "制作成果/设定图/IMG-QU-SUIT.png").write_bytes(make_png(120, 160, (30, 60, 120)))
        (ep / "制作成果/设定图/IMG-LOC-HALL.png").write_bytes(make_png(160, 90, (180, 140, 80)))
        (ep / "制作成果/设定图/IMG-PROP-BOUQUET.png").write_bytes(make_png(120, 120, (220, 220, 210)))
        (ep / "制作成果/首帧图/SHOT-EP001-001.png").write_bytes(make_png(160, 90, (50, 90, 150)))
        (ep / "制作成果/首帧图/SHOT-EP001-002.png").write_bytes(make_png(160, 90, (150, 70, 50)))
        (ep / "制作成果/视频/GROUP-EP001-01.mp4").write_bytes(tone(12))
        (ep / "制作成果/视频/GROUP-EP001-02.mp4").write_bytes(tone(10))
        (ep / "制作成果/成片/成片.mp4").write_bytes(movie("vide", "soun", size=(1280, 720)))

        (ep / "剧本.md").write_text(
            "# EP001 · 礼堂报幕撞见女友嫁人\n\n## EP001-SC001 · 内 · 星澜酒店婚礼大礼堂 · 日\n\n曲长歌：有请新娘。\n",
            encoding="utf-8",
        )
        (ep / "视觉设定.md").write_text(
            "# EP001 视觉设定\n\n"
            "- 制作形态：16:9 横屏现代都市电影感真人实拍短剧\n"
            "- 时代背景：当代中国一线都市高端酒店婚礼现场，自然真实衣料纹理与电影级侧逆光布光，画面纯净无界面杂字\n\n"
            "## 人物 · 曲长歌\n"
            "- 外观特征：二十六岁青年男性，清瘦挺拔。\n\n"
            "## 造型 · 曲长歌白色司仪西装\n"
            "- 归属人物：曲长歌\n"
            "- 外观特征：修身象牙白单排扣西装外套。\n"
            "- 连戏锁：LOCK-QU-SUIT《曲长歌白色司仪西装》（镜头：入画；图片提示词项：IMG-QU-SUIT）· 锁定词：修身象牙白西装\n\n"
            "## 地点 · 星澜酒店婚礼大礼堂\n"
            "- 外观特征：挑高宏阔的现代奢华酒店室内宴会大礼堂。\n\n"
            "## 道具 · 白玫瑰新娘捧花\n"
            "- 外观特征：纯白厄瓜多尔玫瑰新娘手捧花。\n",
            encoding="utf-8",
        )
        (ep / "图片提示词.md").write_text(
            "# EP001 图片提示词\n\n"
            "## IMG-QU-SUIT · 曲长歌白色司仪西装设定板\n- 用途：人物与造型设定\n\n### 可复制提示词\n> portrait sheet\n\n"
            "## IMG-LOC-HALL · 星澜酒店婚礼大礼堂空镜\n- 用途：地点空镜\n\n### 可复制提示词\n> hall wide\n\n"
            "## IMG-PROP-BOUQUET · 白玫瑰新娘捧花道具图\n- 用途：关键道具\n\n### 可复制提示词\n> bouquet\n",
            encoding="utf-8",
        )
        (ep / "分镜.md").write_text(
            "# EP001 分镜\n\n"
            "## SHOT-EP001-001 · 礼堂开场司仪报幕\n"
            "- 来源：EP001-SC001\n- 时长：6s\n- 景别/机位：中景\n"
            "- 运镜：随推搡动作轻幅下晃扫到砸落草地四散的捧花再稳住刻薄神情\n"
            "- 起点：礼堂灯光下举麦\n- 动作：微笑报幕\n- 终点：目光转向红毯\n"
            "- 出场设定：《视觉设定.md》·人物「曲长歌」（控制：正面）；造型「曲长歌白色司仪西装」（控制：西装）；地点「星澜酒店婚礼大礼堂」（控制：礼堂）；道具「白玫瑰新娘捧花」（控制：捧花）\n"
            "- 输入参考图：REF-QU（顺序：1）· 剧集/EP001/制作成果/设定图/IMG-QU-SUIT.png《曲长歌白色司仪西装设定板》（用途：外貌；控制：五官；不得控制：动作）；REF-HALL（顺序：2）· 剧集/EP001/制作成果/设定图/IMG-LOC-HALL.png《星澜酒店婚礼大礼堂空镜》（用途：空间布局；控制：礼堂；不得控制：人物）\n\n"
            "## SHOT-EP001-002 · 司仪抬头笑容骤僵\n"
            "- 来源：EP001-SC001\n- 时长：6s\n- 景别/机位：近景\n- 运镜：缓推\n"
            "- 起点：刚抬眼\n- 动作：笑容凝固\n- 终点：死盯红毯\n"
            "- 出场设定：《视觉设定.md》·人物「曲长歌」（控制：面部）\n",
            encoding="utf-8",
        )
        (ep / "视频提示词.md").write_text(
            "# EP001 视频提示词\n\n"
            "## MOTION-EP001-001 · 报幕\n- 分镜：SHOT-EP001-001\n- 时长：6s\n- 生成方式：图生视频\n\n### 可复制提示词\n> shot 1\n\n"
            "## MOTION-EP001-002 · 骤僵\n- 分镜：SHOT-EP001-002\n- 时长：6s\n- 生成方式：图生视频\n\n### 可复制提示词\n> shot 2\n\n"
            "## GROUP-EP001-01 · 礼堂开场连贯组\n- 成员：MOTION-EP001-001、MOTION-EP001-002\n- 时长：12s\n\n### 可复制提示词\n> group 1\n",
            encoding="utf-8",
        )
        (ep / "剪辑单.md").write_text(
            "# EP001 剪辑单\n\n- 画幅与帧率：16:9 · 1280×720 · 24fps\n- 接镜匹配：无\n\n"
            "## CUT-EP001-001 · 礼堂报幕撞见女友嫁人\n"
            "- 来源：GROUP-EP001-01 · 制作成果/视频/GROUP-EP001-01.mp4\n- 入点：0.50\n- 出点：12.50\n- 时长：12.00\n"
            "- 声音：保留原声（婚礼礼堂掌声与原生对白）\n- 字幕 1：1.00-4.00 有请新娘。\n\n"
            "## CUT-EP001-002 · 后台侧廊质问与画饼敷衍\n"
            "- 来源：GROUP-EP001-02 · 制作成果/视频/GROUP-EP001-02.mp4\n- 入点：0.20\n- 出点：10.20\n- 时长：10.00\n"
            "- 声音：保留原声（高跟鞋脚步声与对白）\n- 字幕 1：1.00-4.00 你急什么？\n",
            encoding="utf-8",
        )
        cls.start(workspace)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.stop()
        cls.temporary.cleanup()

    def test_settings_photos_lightbox_era_solo_and_overview_cast_avatar(self) -> None:
        page = self.open(1440, 900, route="#/")
        # Project Home shows real character photo thumbnail and zero review clutter.
        expect(page.locator(".person .tile-photo img")).to_have_count(1)
        self.assertNotIn("成片待审", page.locator("#view").inner_text())
        self.assertNotIn("审查这一集", page.locator("#view").inner_text())

        # EP 概况: concise 视觉设定 summary & no 审查 tab / no 还没有 审查.
        self.go(page, "#/EP001")
        expect(page.locator('#stagebar [data-stage="review"]')).to_have_count(0)
        expect(page.locator('.pl-row[href="#/EP001/settings"]')).to_contain_text("4 项 · 人物 1 · 造型 1 · 地点 1 · 道具 1")
        self.assertNotIn("自然真实衣料纹理", page.locator(".pipeline").inner_text())
        expect(page.locator(".pl-absent")).to_have_count(0)

        # 设定 tab: all 4 setting cards render matched photos & .era.era-solo spans full width.
        self.go(page, "#/EP001/settings")
        expect(page.locator(".asset .asset-photo img")).to_have_count(4)
        expect(page.locator('.asset[data-entry="星澜酒店婚礼大礼堂"] .asset-photo.landscape')).to_have_count(1)
        expect(page.locator('.asset[data-entry="曲长歌"] .asset-photo.portrait')).to_have_count(1)
        expect(page.locator('.asset[data-entry="白玫瑰新娘捧花"] .asset-photo.square')).to_have_count(1)
        era_w = page.locator(".era.era-solo .era-l").bounding_box()["width"]
        era_box_w = page.locator(".era.era-solo").bounding_box()["width"]
        self.assertGreater(era_w / era_box_w, 0.85)

        # Clicking a setting photo opens lightbox and Escape closes it.
        page.locator('.asset[data-entry="曲长歌"] .asset-photo').click()
        expect(page.locator("#lightbox img")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.locator("#lightbox")).to_have_count(0)
        self.assertNoHorizontalOverflow(page)

        # The Back button leaves the page, so the photo opened on it goes too.
        page.evaluate("location.hash = '#/EP001/script'")
        expect(page.locator('[data-entry="曲长歌"] .asset-photo')).to_have_count(0)
        page.evaluate("location.hash = '#/EP001/settings'")
        page.locator('.asset[data-entry="曲长歌"] .asset-photo').click()
        expect(page.locator("#lightbox img")).to_be_visible()
        page.go_back()
        expect(page.locator("#lightbox")).to_have_count(0)

    def test_setting_photo_dialog_keeps_keyboard_focus_and_returns_it_to_the_photo(self) -> None:
        other_episode = Path(self.temporary.name) / "polished/剧集/EP002"
        other_episode.mkdir()
        self.addCleanup(other_episode.rmdir)
        for width, height in ((1440, 900), (390, 844)):
            with self.subTest(width=width):
                page = self.open(width, height, route="#/EP001/settings")
                photo = page.locator(".asset-photo").first
                photo.focus()
                page.keyboard.press("Enter")
                dialog = page.get_by_role("dialog")
                expect(dialog.get_by_role("button", name="关闭")).to_be_focused()
                page.keyboard.press("Tab")
                page.keyboard.press("Tab")
                self.assertTrue(dialog.evaluate("node => node.contains(document.activeElement)"))
                page.keyboard.press("/")
                expect(page.locator("#palette")).to_be_hidden()
                page.keyboard.press("]")
                self.assertTrue(page.url.endswith("#/EP001/settings"))
                page.keyboard.press("Escape")
                expect(dialog).to_have_count(0)
                expect(photo).to_be_focused()
                page.keyboard.press("]")
                expect(page).to_have_url(re.compile(r"#/EP002/settings$"))

    def test_board_keyframes_pill_overflow_and_landscape_ref_aspect(self) -> None:
        page = self.open(1440, 900, route="#/EP001/board")
        # Both shots in GROUP-EP001-01 show distinct keyframe <img>, zero <video> mounted in grid.
        expect(page.locator(".shot .thumb video")).to_have_count(0)
        srcs = page.locator(".shot .thumb img").evaluate_all("nodes => nodes.map((n) => n.getAttribute('src'))")
        self.assertEqual(len(srcs), 2)
        self.assertNotEqual(srcs[0], srcs[1])

        # Long 运镜 pill does not overflow card border and carries full tooltip.
        card = page.locator("#c-SHOT-EP001-001")
        pill = card.locator(".pill.move-pill")
        expect(pill).to_have_attribute("title", re.compile("随推搡动作"))
        card_box = card.bounding_box()
        pill_box = pill.bounding_box()
        self.assertLessEqual(pill_box["x"] + pill_box["width"], card_box["x"] + card_box["width"] + 1)

        # Shot Detail: poster set on video, landscape ref renders as wide (width > height), portrait ref as portrait.
        card.click()
        expect(page.locator("#inspector video")).to_have_attribute("poster", re.compile("SHOT-EP001-001"))
        wide_ref = page.locator("#inspector .ref.ref-wide .thumb").bounding_box()
        self.assertIsNotNone(wide_ref)
        self.assertGreater(wide_ref["width"], wide_ref["height"] * 1.5)
        self.assertNoHorizontalOverflow(page)

    def test_film_clips_keyframes_sound_note_untruncated_title_and_clickable_timeline_cuts(self) -> None:
        page = self.open(1440, 900, route="#/EP001/film")
        # Active cut title is not truncated by ellipsis.
        now_cut = page.locator("#nowCut")
        expect(now_cut).to_contain_text("礼堂报幕撞见女友嫁人")
        self.assertFalse(now_cut.evaluate("(el) => el.scrollWidth > el.clientWidth + 1"))

        # Sound column displays soundNote on both rows.
        expect(page.locator("#r-CUT-EP001-001")).to_contain_text("保留原声（婚礼礼堂掌声与原生对白）")
        expect(page.locator("#r-CUT-EP001-002")).to_contain_text("保留原声（高跟鞋脚步声与对白）")

        # Timeline segment buttons (01, 02) are NOT occluded by #tlhit and click directly.
        for cut_id in ("CUT-EP001-001", "CUT-EP001-002"):
            btn = page.locator(f'.tl-cut[data-cut="{cut_id}"]')
            box = btn.bounding_box()
            hit_cut = page.evaluate(
                "([x, y]) => document.elementFromPoint(x, y)?.closest('.tl-cut')?.dataset?.cut || ''",
                [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2],
            )
            self.assertEqual(hit_cut, cut_id)
        page.locator('.tl-cut[data-cut="CUT-EP001-002"]').click()
        expect(page.locator("#r-CUT-EP001-002")).to_have_class(re.compile(r"\bon\b"))
        expect(page.locator("#nowCut")).to_contain_text("后台侧廊质问与画饼敷衍")

        # 逐镜素材 uses distinct per-shot keyframes, zero <video> elements mounted.
        self.go(page, "#/EP001/film/clips")
        expect(page.locator("[data-shot-tile] video")).to_have_count(0)
        tile_srcs = page.locator("[data-shot-tile] img").evaluate_all("nodes => nodes.map((n) => n.getAttribute('src'))")
        self.assertEqual(len(tile_srcs), 2)
        self.assertNotEqual(tile_srcs[0], tile_srcs[1])
        self.assertNoHorizontalOverflow(page)


if __name__ == "__main__":
    unittest.main()
