"""Check the built product pages in Chromium, including with JavaScript disabled.

    uv run --with playwright python scripts/marketing_check.py --site _site

Checks metadata, structured data, all local links/fragments/assets, small-screen layout,
keyboard access, native FAQ controls, CSP errors and absence of third-party requests.
Screenshots go to browser-shots/marketing/. No real sessions or private data are used.
"""

import argparse
import collections.abc
import contextlib
import functools
import http.server
import json
import pathlib
import threading
import tomllib
import urllib.parse
import xml.etree.ElementTree as ET

import marketing_site
import playwright.sync_api

ROOT = pathlib.Path(__file__).resolve().parent.parent
SHOTS = ROOT / "browser-shots" / "marketing"
VIEWPORTS = ((1440, "light"), (390, "light"), (320, "light"), (1440, "dark"))
# A local 21-second clip should start promptly; a decoder failure must not hang CI.
MEDIA_START_TIMEOUT_MS = 10_000
# Where the product picture must have started by on a desktop: a 900 px tall laptop screen, less
# the browser's own bars, with room left to see what it is.
FIRST_SCREEN_PX = 620


@contextlib.contextmanager
def serve(folder: pathlib.Path, prefix: str = "") -> collections.abc.Iterator[str]:
    """Serve the built files on a free loopback port for the duration of the checks."""

    class Quiet(http.server.SimpleHTTPRequestHandler):
        """Suppress successful access logs so failures remain easy to find."""

        def log_message(self, message: str, *args: object) -> None:
            """Keep the verification output compact."""

        def translate_path(self, path: str) -> str:
            """Exercise the same project-prefix paths used by GitHub Pages."""
            return super().translate_path(path.removeprefix(prefix) if prefix else path)

    handler = functools.partial(Quiet, directory=str(folder))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}{prefix}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def check_links(page: playwright.sync_api.Page, folder: pathlib.Path, origin: str) -> None:
    """Resolve every local URL and fragment exactly as a browser on project Pages would."""
    links = page.locator("a[href], img[src], source[src], link[href], video[poster]").evaluate_all(
        "els => els.map(e => e.href || e.src || new URL(e.getAttribute('poster'), location).href)"
    )
    links += page.locator("img[srcset]").evaluate_all(
        "els => els.flatMap(e => e.srcset.split(',').map("
        "s => new URL(s.trim().split(' ')[0], location).href))"
    )
    for link in links:
        url = urllib.parse.urlsplit(link)
        if not link.startswith(origin + "/"):
            continue
        prefix = urllib.parse.urlsplit(origin).path
        relative = urllib.parse.unquote(url.path).removeprefix(prefix).lstrip("/")
        target = folder / relative
        if target.is_dir():
            target /= "index.html"
        assert target.is_file(), f"Broken local link on {page.url}: {link}"
        if url.fragment and target.suffix == ".html":
            # Fragments used here are author-written IDs, not script navigation.
            fragment = urllib.parse.unquote(url.fragment)
            assert f'id="{fragment}"' in target.read_text(), f"Missing fragment: {link}"


def check(folder: pathlib.Path, prefix: str = "") -> None:
    """Check a built site; assert on failures and save representative visual evidence."""
    SHOTS.mkdir(parents=True, exist_ok=True)
    sitemap = ET.parse(folder / "sitemap.xml")  # noqa: S314 — locally generated XML
    urls = {element.text for element in sitemap.iter() if element.tag.endswith("}loc")}
    expected = {marketing_site.BASE_URL + page.path for page in marketing_site.PAGES}
    with (ROOT / "pyproject.toml").open("rb") as source:
        contact_email = tomllib.load(source)["project"]["maintainers"][0]["email"]
    assert contact_email in (folder / "llms.txt").read_text()
    assert urls == expected, "Sitemap must include public pages, not shared reports"
    assert f"Sitemap: {marketing_site.BASE_URL}sitemap.xml" in (folder / "robots.txt").read_text()
    assert "noindex" in (folder / "s" / "index.html").read_text()
    assert (folder / "llms.txt").read_text().count("https://") >= len(expected)
    with serve(folder, prefix) as origin, playwright.sync_api.sync_playwright() as browser_tool:
        browser = browser_tool.chromium.launch()
        count = 0
        for width, scheme in VIEWPORTS:
            context = browser.new_context(
                viewport={"width": width, "height": 960},
                color_scheme=scheme,
                reduced_motion="reduce",
                java_script_enabled=False,
            )
            page = context.new_page()
            errors: list[str] = []
            external: list[str] = []
            page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
            page.on(
                "console",
                lambda msg, errors=errors: errors.append(msg.text) if msg.type == "error" else None,
            )
            page.on(
                "request",
                lambda req, external=external: (
                    external.append(req.url) if not req.url.startswith(origin + "/") else None
                ),
            )
            for item in marketing_site.PAGES:
                response = page.goto(origin + "/" + item.path, wait_until="networkidle")
                assert response and response.status == 200, item.path
                assert page.locator("main h1").count() == 1, item.path
                assert page.locator('meta[http-equiv="refresh"]').count() == 0
                assert page.title() == item.title
                assert page.locator("html").get_attribute("lang") == item.lang
                canonical = page.locator('link[rel="canonical"]').get_attribute("href")
                assert canonical == marketing_site.BASE_URL + item.path
                pair = next(
                    (pair for pair in marketing_site.LANGUAGE_PAIRS if item.path in pair), None
                )
                if pair:
                    for lang, path in zip(("en", "zh-CN"), pair, strict=True):
                        assert (
                            page.locator(f'link[hreflang="{lang}"]').get_attribute("href")
                            == marketing_site.BASE_URL + path
                        )
                    other = pair[0] if item.lang == "zh-CN" else pair[1]
                    language = "en" if item.lang == "zh-CN" else "zh-CN"
                    prefix_path = "../" * item.path.count("/") or "./"
                    assert (
                        page.locator(f'nav a[lang="{language}"]').get_attribute("href")
                        == prefix_path + other
                    )
                assert page.locator('meta[name="description"]').get_attribute("content")
                data = json.loads(page.locator('script[type="application/ld+json"]').inner_text())
                software = data["@graph"][0]
                assert software["name"] == "Chief of Staff" and software["softwareVersion"]
                assert software["maintainer"]["email"] == contact_email
                assert page.locator(f'footer a[href="mailto:{contact_email}"]').count() == 1
                check_links(page, folder, origin)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (
                    f"Horizontal overflow: {item.path} at {width}px"
                )
                if not item.path:
                    assert page.locator(".feature-grid article").count() == 8
                    # The product itself has to show before any scrolling, not only the words.
                    shot = page.locator(".product-shot").bounding_box()
                    assert shot and (width < 700 or shot["y"] < FIRST_SCREEN_PX), (
                        f"Product starts too low: {shot} at {width}px"
                    )
                    # Exercise browser-native controls without relying on an app bundle.
                    page.keyboard.press("Tab")
                    assert page.locator(".skip-link").evaluate("e => e === document.activeElement")
                    page.keyboard.press("Enter")
                    assert page.url.endswith("#main")
                    page.locator("summary").first.click()
                    assert page.locator("details").first.get_attribute("open") is not None
                if (
                    item.path
                    in {
                        "",
                        "zh/",
                        "install/",
                        "guides/multiple-coding-agents/",
                        "zh/install/",
                        "first-task/",
                        "zh/first-task/",
                        "guides/shared-decisions/",
                        "guides/",
                        "guides/run-multiple-claude-code-agents/",
                        "guides/claude-code-and-codex-together/",
                        "compare/",
                        "compare/conductor-alternative/",
                        "compare/vibe-kanban-alternative/",
                        "zh/guides/",
                        "zh/guides/run-multiple-claude-code-agents/",
                    }
                    and width != 320
                ):
                    # Load lazy images before capturing a full page.
                    page.locator("footer").scroll_into_view_if_needed()
                    page.evaluate("window.scrollTo(0, 0)")
                    name = item.path.strip("/").replace("/", "-") or "home"
                    page.screenshot(
                        path=str(SHOTS / f"{name}-{width}-{scheme}.png"), full_page=True
                    )
                assert not errors, f"Browser errors on {item.path}: {errors}"
                assert not external, f"Third-party requests on {item.path}: {external}"
                count += 1
            context.close()
        # Exercise the actual local MP4 as well as its poster and download URL.
        context = browser.new_context(viewport={"width": 1440, "height": 1080})
        page = context.new_page()
        errors = []
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.goto(origin + "/", wait_until="networkidle")
        playback = page.locator("video").evaluate(
            """async (v, timeout) => {
            const advanced = new Promise(resolve => {
                const tick = () => {
                    if (v.currentTime > 0.1) {
                        v.removeEventListener('timeupdate', tick);
                        resolve(true);
                    }
                };
                v.addEventListener('timeupdate', tick);
            });
            const started = (async () => { await v.play(); await advanced; })();
            await Promise.race([started, new Promise((_, reject) =>
                setTimeout(() => reject(new Error('Local demo did not start')), timeout))]);
            v.pause();
            return {time: v.currentTime, duration: v.duration, error: v.error?.message};
        }""",
            MEDIA_START_TIMEOUT_MS,
        )
        assert playback["time"] > 0 and 20 < playback["duration"] < 40 and not playback["error"]
        assert not errors, f"CSP or media errors with JavaScript enabled: {errors}"
        page.screenshot(path=str(SHOTS / "home-preview.png"))
        context.close()
        browser.close()
    print(f"PASS: {count} page/viewport checks; links, metadata, sitemap, CSP, no JS or trackers")
    print(f"Screenshots: {SHOTS}")
    print("PASS: local MP4 playback and CSP with JavaScript enabled")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", type=pathlib.Path, default=ROOT / "_site")
    parser.add_argument("--prefix", choices=("", "/chiefofstaff"), default="")
    args = parser.parse_args()
    check(args.site.resolve(), args.prefix)
