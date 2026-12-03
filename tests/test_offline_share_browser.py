"""Opt-in Chromium gate: real UI and CSP, isolated profile, all HTTP served by TestClient.

CHIEFOFSTAFF_TEST_SHARE_BROWSER=1 uv run --extra dev --with playwright pytest -q \
    tests/test_offline_share_browser.py
Set CHIEFOFSTAFF_TEST_BROWSER to an installed Chromium executable if needed.
"""

import os
import zlib
from urllib.parse import urlsplit

import pytest
from test_share_import import TOKEN, client, router_prompts  # noqa: F401

from chiefofstaff import offline, sharing

pytestmark = pytest.mark.skipif(
    os.environ.get("CHIEFOFSTAFF_TEST_SHARE_BROWSER") != "1", reason="opt-in Chromium share gate"
)


def test_offline_export_view_and_save(client, tmp_path):  # noqa: F811
    from playwright.sync_api import expect, sync_playwright

    rt = client.runtime
    origin = "http://127.0.0.1:8765"
    title = "Review the weekly report"
    headers = ["Group", "Active min", "Min to save", "Clicks", "Edits", "Launched %"]
    cell = '25% · `x|y` · [notes](https://example.org/notes) · <img alt="chart">'
    fenced = "````markdown\r\n```\r\n| Not | a table |\r\n| --- | --- |\r\n````"
    result = (
        "Ready for review. <b>literal text</b>\n\n"
        "| Group | Active min | Min to save | Clicks | Edits | Launched % |\n"
        "| :--- | ---: | ---: | ---: | ---: | ---: |\n"
        "| A \\| B | 12 | 3 | 7 | 2 | 50% |\n\n"
        f"| sample@example.org | 8 | 2 | 5 | 1 | {cell} |\n\n{fenced}"
    )
    task = rt.tasks.create(rt.router_id(), title, title)
    rt.tasks.move(task["id"], "review", result=result)
    del client.headers["X-Chief-Key"]
    requests, external, errors = [], [], []

    def serve(route):
        req = route.request
        url = urlsplit(req.url)
        if (url.scheme, url.netloc) != ("http", "127.0.0.1:8765"):
            external.append((url.scheme, url.hostname))
            return route.abort()
        requests.append((req.method, url.path))
        if url.path == "/api/events":
            return route.fulfill(status=204)
        path = url.path + (f"?{url.query}" if url.query else "")
        res = client.request(req.method, path, headers=req.headers, content=req.post_data_buffer)
        return route.fulfill(status=res.status_code, headers=dict(res.headers), body=res.content)

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=os.environ.get("CHIEFOFSTAFF_TEST_BROWSER"),
            args=[
                "--disable-background-networking",
                "--host-resolver-rules=MAP * ~NOTFOUND",
                "--proxy-server=127.0.0.1:9",
            ],
        )
        context = browser.new_context(
            viewport={"width": 1440, "height": 900}, service_workers="block"
        )
        context.grant_permissions(["clipboard-read", "clipboard-write"], origin=origin)
        context.route("**/*", serve)
        page = context.new_page()
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{origin}/#token={TOKEN}")
        expect(page.locator("#application")).to_be_visible()
        entry = page.locator("#needs .card.task", has_text=title)
        entry.locator(".more-button").first.click()
        entry.get_by_role("menuitem", name="Share…").click()
        dialog = page.locator("dialog.share-dialog")
        create = dialog.get_by_role("button", name="Create links")
        file = dialog.get_by_role("button", name="Download HTML file")
        expect(create).to_be_disabled()
        expect(file).to_be_disabled()
        preview = dialog.locator(".share-preview table")
        expect(preview.locator("th")).to_have_text(headers)
        expect(preview.locator("tbody tr")).to_have_count(2)
        expect(preview.locator("td").first).to_have_text("A | B")
        expect(preview.locator("td mark")).to_have_text("sample@example.org")
        dialog.get_by_role("button", name="Remove").click()
        expect(preview.locator("td mark.removed .instead")).to_have_text("[removed]")
        with page.expect_download() as downloading:
            file.click()
        saved = tmp_path / "report.html"
        downloading.value.save_as(saved)
        html = saved.read_text()
        assert "<script" not in html and "sample@example.org" not in html and "[removed]" in html
        create.click()
        expect(dialog.get_by_role("heading", name="Links ready")).to_be_visible()
        dialog.screenshot(path=tmp_path / "links-ready.png")
        data = dialog.get_by_role("textbox", name="Offline link").input_value()
        local = dialog.get_by_role("textbox", name="Link for Chief of Staff").input_value()
        for label, address in (("Offline link", data), ("Link for Chief of Staff", local)):
            copy = dialog.get_by_role("button", name=f"Copy {label}")
            copy.click()
            expect(copy).to_have_text("Copied")
            assert page.evaluate("navigator.clipboard.readText()") == address
        assert local.startswith(origin + "/s/#2.") and data.startswith("data:text/html;base64,")
        assert not rt.shares.exists() and not rt.shares.exists("shared_cards")

        # A separate, signed-out recipient. Route every HTTP request; data/file need none.
        recipient = browser.new_context(
            viewport={"width": 390, "height": 844}, color_scheme="dark", service_workers="block"
        )
        recipient.route("http**://**/*", serve)
        viewer = recipient.new_page()
        viewer.on("pageerror", lambda error: errors.append(str(error)))
        before = len(requests)
        for address in (saved.as_uri(), data, local):
            viewer.goto(address)
            expect(viewer.get_by_role("heading", name=title)).to_be_visible()
            expect(viewer.locator("body")).to_contain_text("Sender not verified")
            expect(viewer.locator("body")).to_contain_text("<b>literal text</b>")
            expect(viewer.locator("body")).not_to_contain_text("sample@example.org")
            expect(viewer.locator("thead th")).to_have_text(headers)
            rows = viewer.locator("tbody tr")
            expect(rows).to_have_count(2)
            expect(rows.first.locator("td")).to_have_text(["A | B", "12", "3", "7", "2", "50%"])
            expect(rows.nth(1).locator("td").first).to_have_text("[removed]")
            if address != saved.as_uri():
                expect(rows.nth(1).locator("td").last).to_have_text(cell)
                expect(rows.first.locator("td").nth(1)).to_have_css("text-align", "right")
                assert fenced in viewer.locator("#report").text_content()
                assert viewer.locator("main a, main img, main b").count() == 0
                scroller = viewer.locator("#report .table")
                expect(scroller).to_have_css("overflow-x", "auto")
                assert scroller.evaluate("el => { el.scrollLeft = 100; return el.scrollLeft > 0 }")
                assert viewer.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert requests[before:] == [("GET", "/s/")]
        assert not rt.shares.exists("shared_cards")
        viewer.get_by_role("button", name="Open Home to save a copy").click()
        expect(viewer.locator("#signin")).to_be_visible()
        assert not rt.shares.exists("shared_cards")

        # NU5: a passed test does not mean every acceptance criterion was verified.
        example = "    | Literal | sample |\r\n    | --- | --- |\r\n    | A | B |"
        card = sharing.clean_card(
            {
                "title": title,
                "result": example,
                "verdict": "unverified",
                "criteria": [{"text": "Review the totals", "state": "not_checked"}],
                "checks": [{"label": "tests", "command": "pytest", "outcome": "passed", "runs": 1}],
            }
        )
        for address in offline.links(card, "2026-12-01T12:00:00Z").values():
            viewer.goto(address)
            report = viewer.locator("#report")
            expect(report).to_contain_text("Criteria not verified")
            expect(report).to_contain_text("tests: pytest · passed")
            expect(report).not_to_contain_text("unverified")
            expect(report.locator("table")).to_have_count(0)
            assert example in report.text_content()

        packed = sharing.unb64u(local.split("#2.")[1])
        noncanonical = zlib.compress(b" " + zlib.decompress(packed))
        for base in (data.split("#")[0], local.split("#")[0]):
            for invalid in (packed[:-1], packed + b"x", zlib.compress(b"x" * 65537), noncanonical):
                viewer.goto(base + "#2." + sharing.b64u(invalid))
                expect(viewer.get_by_role("heading")).to_contain_text("Could not open")
                expect(viewer.get_by_role("button")).to_have_count(0)
                expect(viewer.locator("#report")).to_be_empty()
        assert not rt.shares.exists("shared_cards")
        recipient.close()

        # Now already authenticated: neither clicking through nor cancelling stores anything.
        for confirm in ("Cancel", "Save on Home"):
            page.goto(local)
            page.get_by_role("button", name="Open Home to save a copy").click()
            expect(dialog.get_by_role("heading", name="Save this report on Home?")).to_be_visible()
            assert not rt.shares.exists("shared_cards")
            dialog.get_by_role("button", name=confirm, exact=True).click()
            expect(dialog).to_have_count(0)
        expect(page.locator(".shared-by")).to_contain_text("Sender not verified")
        expect(page.locator("article.imported thead th")).to_have_text(headers)
        box = page.locator("#composer-input")
        box.fill(data)
        expect(page.locator("#composer-open")).to_contain_text("Press Enter to save")
        box.press("Enter")
        expect(page.locator(".toast", has_text="Already opened")).to_be_visible()
        assert rt.store.value("SELECT count(*) FROM shared_cards") == 1
        assert requests.count(("POST", "/api/shared/open")) == 2
        assert local not in router_prompts(client) and data not in router_prompts(client)
        rt.tasks.move(task["id"], "review", result="界" * 24_000)
        entry.locator(".more-button").first.click()
        entry.get_by_role("menuitem", name="Share…").click()
        create.click()
        expect(dialog.get_by_role("alert")).to_contain_text("too large for a link")
        expect(create).to_be_disabled()
        expect(file).to_be_enabled()
        assert not external and not errors and not client.fake.reads
        browser.close()
