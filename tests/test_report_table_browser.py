"""Opt in with CHIEFOFSTAFF_TEST_TABLE_BROWSER=1 and Playwright installed."""

import os
from urllib.parse import urlsplit

import pytest
from conftest import FakeClient, FakeSlackMcp, FakeTokens
from fastapi.testclient import TestClient
from share_world import FakeGitHub

from chiefofstaff.runtime import Runtime
from chiefofstaff.sources.github import GitHubSource
from chiefofstaff.sources.slack import SlackSource
from chiefofstaff.web import create_app

pytestmark = pytest.mark.skipif(
    os.environ.get("CHIEFOFSTAFF_TEST_TABLE_BROWSER") != "1", reason="opt-in Chromium table gate"
)

TITLE = "Compare synthetic groups for qa@example.invalid"
LONG_GROUP = "ThisSyntheticGroupNameHasNoNaturalBreakPoints12345"
REPORT = f"""| Group | Active min | Min to save | Clicks | Edits | Launched % |
|---|---:|---:|---:|---:|---:|
| [English sample](https://example.invalid/notes) | 4,020.50 | 97 | 20 | 9 | 98.5% |
| 小組測試 | 87 | 23.75 | 8 | 1 | 25% |
| Long unbroken sample: {LONG_GROUP} | 430 | 31 | 712 | 22 | 100% |"""
NOTE = "The schema changed for this"
PORT = 28467  # Virtual origin: all requests go to TestClient, never a listening port.
ORIGIN = f"http://127.0.0.1:{PORT}"


@pytest.fixture
def report_page(tmp_path, request):
    from playwright.sync_api import expect, sync_playwright

    backend = FakeClient()
    github = FakeGitHub()

    def factory(store, bus):
        async def quiet(title, text):
            pass

        rt = Runtime(store, bus, backend_factory=lambda settings: backend, notifier=quiet)
        rt.slack = SlackSource(store, rt, tokens=FakeTokens(""), mcp=FakeSlackMcp())
        rt.github = GitHubSource(store, rt, gh_command=github)
        rt.shares.transport = github.transport()
        return rt

    app = create_app(tmp_path / "table-store", "test-token", PORT, runtime_factory=factory)
    with TestClient(app, base_url=ORIGIN) as http, sync_playwright() as pw:
        rt = app.state.runtime
        task = rt.tasks.create(rt.router_id(), TITLE, TITLE)
        rt.tasks.move(task["id"], "review", result=REPORT)
        rt.store.add_message(rt.router_id(), "assistant", REPORT)
        rt.store.add_message(
            rt.router_id(),
            "inbound",
            "All 12 groups compared.\n\nThe rest is below.",
            {"from": "worker", "title": "Synthetic run", "status": "done", "task_id": task["id"]},
        )
        long = " It goes on in one paragraph." * 6
        rt.store.add_message(rt.router_id(), "update", f"{NOTE} update.{long}")
        rt.store.add_message(rt.router_id(), "peer", f"“Docs” told “Tests”: {NOTE} peer.{long}")
        browser = pw.chromium.launch(
            executable_path=os.environ.get("CHIEFOFSTAFF_TEST_BROWSER"),
            args=["--disable-background-networking", "--proxy-server=127.0.0.1:9"],
        )
        context = browser.new_context(
            viewport={"width": 1440, "height": 900}, has_touch=getattr(request, "param", False)
        )
        context.grant_permissions(["clipboard-read", "clipboard-write"], origin=ORIGIN)
        requests, errors = [], []

        def serve(route):
            req = route.request
            url = urlsplit(req.url)
            if url.netloc != f"127.0.0.1:{PORT}":
                requests.append(req.url)
                return route.fulfill(status=200, body="Synthetic link target")
            if url.path == "/api/events":
                return route.fulfill(status=204)
            res = http.request(
                req.method, req.url, headers=req.headers, content=req.post_data_buffer
            )
            return route.fulfill(
                status=res.status_code, headers=dict(res.headers), body=res.content
            )

        context.route("**/*", serve)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{ORIGIN}/#token=test-token")
        card = page.locator("#needs .card.task", has_text=TITLE)
        expect(page.locator("#application")).to_be_visible(timeout=5000)
        expect(card).to_be_visible(timeout=5000)
        if card.locator(".head .title[aria-expanded=false]").count():
            card.locator(".head .title").click()
        if not card.locator(".report table").is_visible():
            card.get_by_role("button", name="Show report").click(timeout=5000)
            page.keyboard.press("Escape")  # (Its whole card, large over the page too.)
            expect(page.locator(".card-dialog")).to_have_count(0)
        expect(card.locator(".report table")).to_be_visible()
        yield page, card
        browser.close()
        assert not errors and not github.reads
        assert set(requests) <= {"https://example.invalid/notes"}
        assert not any(session.sent for session in backend.sessions.values())


def widths(table):
    return table.locator("th").evaluate_all(
        "cells => cells.map(c => c.getBoundingClientRect().width)"
    )


def test_drag_through_a_report_redraw_and_reset(report_page):
    from playwright.sync_api import expect

    page, card = report_page
    table = card.locator(".report table")
    chat = page.locator("#timeline .markdown table").first
    original, untouched = widths(table), widths(chat)
    edge = table.get_by_role("separator", name="Resize Group column")
    edge.press("ArrowLeft")
    assert widths(table)[0] < original[0]
    card.evaluate("card => card.redraw()")
    expect(edge).to_be_focused(timeout=1000)
    page.keyboard.press("ArrowRight")
    assert widths(table) == pytest.approx(original, abs=1)
    edge.press("Home")

    edge.scroll_into_view_if_needed()
    box = edge.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x + 38, y, steps=3)
    old = table.element_handle()
    card.evaluate("card => card.redraw()")
    assert not old.evaluate("table => table.isConnected")
    assert widths(table) == pytest.approx([original[0] + 38, *original[1:]], abs=1)
    page.mouse.move(x + 64, y, steps=3)
    page.mouse.up()
    card.evaluate("card => card.redraw()")
    assert widths(table) == pytest.approx([original[0] + 64, *original[1:]], abs=1)
    assert widths(chat) == untouched
    edge.dblclick()
    assert widths(table) == pytest.approx(original, abs=1)
    for _ in range(24):
        edge.press("ArrowRight")
    assert widths(table)[0] == pytest.approx(
        table.locator("..").evaluate("n => n.clientWidth"), abs=0.1
    )
    edge.press("Home")
    assert widths(table) == pytest.approx(original, abs=1)


@pytest.mark.parametrize("report_page", [True], indirect=True)
def test_phone_touch_resize_scroll_selection_and_link(report_page):
    page, card = report_page
    page.set_viewport_size({"width": 390, "height": 844})
    page.locator("#home-tabs [data-tab=needs]").click()
    table = card.locator(".report table")
    wrapper = table.locator("..")
    assert wrapper.evaluate("n => (n.scrollLeft = n.scrollWidth, n.scrollLeft > 0)")
    wrapper.evaluate("n => n.scrollLeft = 0")
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    assert page.locator("#panel").evaluate("n => n.scrollWidth <= n.clientWidth")
    before = widths(table)
    edge = table.get_by_role("separator", name="Resize Group column")
    edge.scroll_into_view_if_needed()
    box = edge.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    touch = page.context.new_cdp_session(page)
    for kind, points in (
        ("touchStart", [{"x": x, "y": y}]),
        ("touchMove", [{"x": x - 40, "y": y}]),
        ("touchEnd", []),
    ):
        touch.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})
    assert widths(table) == pytest.approx([before[0] - 40, *before[1:]], abs=1)
    numeric = table.get_by_role("separator", name="Resize Active min column")
    for _ in range(10):
        numeric.press("ArrowLeft")
    amount = table.get_by_role("cell", name="4,020.50", exact=True)
    lines, right, cell_right = amount.evaluate("""cell => {
      const r = document.createRange(); r.selectNodeContents(cell);
      return [r.getClientRects().length, r.getBoundingClientRect().right,
              cell.getBoundingClientRect().right];
    }""")
    assert lines == 1 and right <= cell_right
    numeric.press("Home")
    group = table.get_by_role("cell", name="小組測試", exact=True)
    group.scroll_into_view_if_needed()
    left, right, y = group.evaluate("""cell => {
      const r = document.createRange(); r.selectNodeContents(cell);
      const {left, right, top, height} = r.getBoundingClientRect();
      return [left, right, top + height / 2];
    }""")
    page.mouse.move(left + 0.1, y)
    page.mouse.down()
    page.mouse.move(right + 1, y, steps=6)
    page.mouse.up()
    page.keyboard.press("ControlOrMeta+c")
    assert page.evaluate("navigator.clipboard.readText()") == "小組測試"
    with page.expect_popup() as opened:
        table.get_by_role("link", name="English sample").click()
    assert opened.value.url == "https://example.invalid/notes"
    opened.value.close()


def test_share_redraw_keeps_widths_but_file_has_no_controls(report_page, tmp_path):
    from playwright.sync_api import expect

    page, card = report_page
    card.locator(".more-button").first.click()
    card.get_by_role("menuitem", name="Share…").click()
    dialog = page.locator("dialog.share-dialog")
    table = dialog.locator(".markdown .table > table")
    edge = table.get_by_role("separator", name="Resize Group column")
    expect(edge).to_be_visible()
    dialog.evaluate("n => Promise.all(n.getAnimations().map(a => a.finished))")
    before = widths(table)
    edge.press("ArrowRight")
    adjusted = widths(table)
    assert adjusted[0] > before[0]
    dialog.get_by_role("button", name="Remove", exact=True).click()
    assert widths(table) == pytest.approx(adjusted, abs=1)
    with page.expect_download() as downloading:
        dialog.get_by_role("button", name="Download HTML file").click()
    report = tmp_path / "report.html"
    downloading.value.save_as(report)
    file = page.context.browser.new_page()
    file.goto(report.as_uri())
    expect(file.locator(".markdown table th")).to_have_count(6)
    expect(file.locator("script, .markdown [role=separator]")).to_have_count(0)
    file.close()


def test_show_report_opens_the_whole_card_large_too(report_page):
    """Over the page, a second card of the task: a click beside it, Esc or Close closes it, and
    the panel's stays open. What is half written in it stays as the task changes; it goes once
    its result is settled, or the page shows something else."""
    from playwright.sync_api import expect

    page, _ = report_page
    card = page.locator("#needs .card.task")  # (Its title changes below.)
    wide, toggle = page.locator(".card-dialog"), card.locator(".chips .expand")

    def show():
        if toggle.inner_text() == "Hide report":
            toggle.click()
            expect(card.locator(".report")).to_be_hidden()
            expect(wide).to_have_count(0)
        toggle.click()
        expect(wide.locator(".report table")).to_be_visible()

    for close in (
        lambda: page.mouse.click(4, 450),
        lambda: page.keyboard.press("Escape"),
        lambda: wide.get_by_role("button", name="Close").click(),
    ):
        show()
        expect(wide.locator(".title")).to_have_text(TITLE)
        expect(wide.locator(".chips .expand")).to_be_hidden()
        box = wide.bounding_box()
        assert box and abs(box["x"] + box["width"] / 2 - 720) < 2 and box["width"] > 800
        close()
        expect(wide).to_have_count(0)
        expect(toggle).to_have_text("Hide report")
        expect(card.locator(".report table")).to_be_visible()
    # A press inside that ends outside (text selected) closes nothing.
    show()
    box = wide.bounding_box()
    page.mouse.move(box["x"] + 200, box["y"] + 200)
    page.mouse.down()
    page.mouse.move(4, 450)
    page.mouse.up()
    expect(wide).to_be_visible()
    # Half-written words stay while its task is drawn again.
    wide.get_by_role("button", name="Request changes").click()
    wide.locator("textarea").fill("Round the percentages")
    page.evaluate(
        """async () => {
          const { state } = await import("/static/state.js");
          const { upsertTask } = await import("/static/tasks.js");
          const task = state.snapshot.tasks.find((item) => item.status === "review");
          upsertTask({ ...task, title: "Compared, again", updated_at: new Date().toISOString() });
        }"""
    )
    expect(wide.locator(".title")).to_have_text("Compared, again")
    expect(wide.locator("textarea")).to_have_value("Round the percentages")
    # Closed by any way, none of them is lost: the form goes back to the panel's card, and along
    # again when it opens large. (On the panel Esc in it is Cancel.)
    for close in (
        lambda: page.mouse.click(4, 450),
        lambda: wide.locator("textarea").press("Escape"),
        lambda: wide.get_by_role("button", name="Close").click(),
    ):
        close()
        expect(wide).to_have_count(0)
        expect(card.locator("textarea")).to_have_value("Round the percentages")
        page.wait_for_function("document.activeElement !== document.body", timeout=5000)
        show()
        expect(wide.locator("textarea")).to_have_value("Round the percentages")
        expect(card.locator("textarea")).to_have_count(0)
    wide.get_by_role("button", name="Cancel").click()
    expect(wide.locator("textarea")).to_have_count(0)
    # An open menu closes first; a note says what was copied over it, not behind it.
    wide.locator(".more-button").first.click()
    page.keyboard.press("Escape")
    expect(wide.locator(".menu:not([hidden])")).to_have_count(0)
    expect(wide).to_be_visible()
    wide.locator(".more-button").first.click()
    wide.get_by_role("menuitem", name="Copy report").click()
    note = page.locator("#toasts .toast").last
    expect(note).to_be_visible()
    assert note.evaluate("""(node) => {
      const { x, y, width, height } = node.getBoundingClientRect();
      return node.contains(document.elementFromPoint(x + width / 2, y + height / 2));
    }""")
    # Its actions stay in sight however long the report is.
    expect(wide.get_by_role("button", name="Accept")).to_be_in_viewport()
    page.mouse.click(4, 450)
    expect(wide).to_have_count(0)
    expect(card.locator("textarea")).to_have_count(0)
    expect(page.locator("body > #toasts")).to_have_count(1)
    # View report, a folded card's only way to it, opens it large too.
    # A double click opens it once, its second press beside it or not.
    button = card.get_by_role("button", name="View report").bounding_box()
    page.mouse.dblclick(button["x"] + button["width"] / 2, button["y"] + button["height"] / 2)
    page.wait_for_timeout(600)
    expect(wide.locator(".report table")).to_be_visible()
    expect(wide.get_by_role("button", name="View report")).to_be_hidden()
    page.keyboard.press("Escape")
    expect(wide).to_have_count(0)
    # Accepted there, it goes.
    show()
    wide.get_by_role("button", name="Accept").click()
    expect(wide).to_have_count(0)


def test_an_opened_report_line_says_its_words_once(report_page):
    """The Router chat's line of a report starts with what it came to; opened, that is in the
    report under it alone (the owner's screenshot, 2027-01-01)."""
    from playwright.sync_api import expect

    page, _ = report_page
    line = page.locator("#timeline .event.opens", has_text="Synthetic run finished")
    what = line.locator(".what")
    expect(what).to_have_text("Synthetic run finished: All 12 groups compared. The rest is below.")
    line.locator("button.line").click()
    assert what.inner_text() == "Synthetic run finished"
    assert line.inner_text().count("All 12 groups compared") == 1
    line.locator("button.line").click()
    assert "All 12 groups compared" in what.inner_text()
    # A note to the owner and what one worker told another: the same.
    for kind, title in (("update", "Note"), ("peer", "Docs told Tests")):
        line = page.locator("#timeline .event.opens", has_text=f"{NOTE} {kind}")
        line.locator("button.line").click()
        assert line.locator(".what").inner_text() == title
        assert line.inner_text().count(NOTE) == 1
        line.locator("button.line").click()
        assert NOTE in line.locator(".what").inner_text()
