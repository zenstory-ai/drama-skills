"""Real-browser regressions for creator-facing Dashboard behaviour."""

import json
import os
import re
import tempfile
import threading
import unittest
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
)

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
        rows = page.locator(".matrix tbody tr")
        self.assertEqual(
            rows.evaluate_all("nodes => nodes.map((node) => node.dataset.episode)"),
            [f"EP{number:03d}" for number in range(1, 9)],
        )
        first = rows.first
        self.assertEqual(
            first.locator(".pip[data-on='1']").evaluate_all("nodes => nodes.map((node) => node.dataset.stage)"),
            ["script", "settings", "board", "imgp", "vidp", "cut", "film", "review"],
        )
        todos = page.locator("#nextSteps .todo")
        self.assertEqual(
            todos.evaluate_all("nodes => nodes.map((node) => node.dataset.ep)"), ["EP001", "EP002", "EP003"]
        )
        expect(todos.first).to_contain_text("必须改")
        # Series status badge derives from actual episode progress instead of staying stuck on 创作中.
        expect(page.locator(".hero-t .eyebrow")).to_have_text("全剧 · 需要修改")
        rows.nth(1).click()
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
        ep004_row = page.locator('.matrix tbody tr[data-episode="EP004"]')
        expect(ep004_row).to_contain_text("0:07")

    def test_copy_to_assistant_puts_a_request_on_the_clipboard_instead_of_producing(self) -> None:
        page = self.open()
        page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.origin)
        page.locator("#nextSteps .todo").first.get_by_role("button", name="复制给助手").click()
        expect(page.locator("#toast")).to_contain_text("已复制")
        self.assertEqual(
            page.evaluate("() => navigator.clipboard.readText()"),
            "请按 EP001 的审查意见，先改必须改的 1 条（REV-001）。",
        )

    def test_the_stage_bar_is_the_episodes_progress(self) -> None:
        page = self.open(route="#/EP001")
        tabs = page.locator("#stagebar .tab")
        self.assertEqual(
            tabs.evaluate_all("nodes => nodes.map((node) => node.querySelector('.lbl').textContent)"),
            ["概况", "剧本", "设定", "分镜", "提示词", "成片", "审查"],
        )
        expect(page.locator('#stagebar [data-stage="board"] .meta')).to_have_text("22 镜")
        expect(page.locator('#stagebar [data-stage="review"] .dot')).to_have_class("dot warn")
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
        self.go(page, "#/EP001/review")
        current = page.locator('#stagebar [aria-current="page"]').bounding_box()
        self.assertLessEqual(current["x"] + current["width"], 390)
        self.go(page, "#/")
        expect(page.locator(".ep-cards")).to_be_visible()
        expect(page.locator(".matrix-wrap")).to_be_hidden()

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
        # Overview maps motion_comic -> 二维动态漫 and review summary includes 可以更好.
        self.go(page, "#/")
        expect(page.locator(".profile")).to_contain_text("二维动态漫")
        self.assertNotIn("motion_comic", page.locator("#view").inner_text())
        self.go(page, "#/EP001")
        expect(page.locator(".pipeline")).to_contain_text("可以更好 1")
        # Review page subtitle no longer contradicts 编辑原文.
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
        # Contrast with an unbound text-to-video shot.
        self.go(page, "#/EP001/board/SHOT-EP001-005")
        expect(drawer.locator(".ins-media-note")).to_contain_text("文生视频")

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
        # 1. ZenStory SVG logo, favicon Data URI, zero legacy stamp, and matrix pip direct jump.
        page = self.open(1440, 900, route="#/")
        expect(page.locator("#topbar .zs-brand svg.zs-logo-mark")).to_have_count(1)
        expect(page.locator(".zs-mark")).to_have_count(0)
        self.assertIn("data:image/svg+xml", page.locator('link[rel="icon"]').get_attribute("href") or "")
        page.locator('.matrix tbody tr[data-episode="EP001"] a.pip[data-stage="board"]').click()
        page.wait_for_function("() => location.hash === '#/EP001/board'")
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
        expect(page.locator(".matrix-wrap, .empty").first).to_contain_text("还没有分集")
        expect(page.locator("#view")).to_have_attribute("data-state", "ready")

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


if __name__ == "__main__":
    unittest.main()
