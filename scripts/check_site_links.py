"""Crawl public site links, sitemap, llms.txt and both README website links.

Default: check a local build without making network requests. --live checks the public
deployment and READMEs on main. Exit nonzero on missing files, fragments or HTTP errors.
"""

import argparse
import html.parser
import json
import mimetypes
import pathlib
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parent.parent
ORIGIN = "https://chiefofstaff-agent.com"
OWN_HOSTS = {"chiefofstaff-agent.com", "www.chiefofstaff-agent.com"}
# Bound a crawl and each request so CI reports broken links instead of hanging.
MAX_RESOURCES = 500
REQUEST_TIMEOUT_SECONDS = 20
README_NAMES = ("README.md", "README.zh-CN.md")


class Links(html.parser.HTMLParser):
    """Collect rendered HTML links and anchor IDs; no JavaScript execution is needed."""

    def __init__(self) -> None:
        super().__init__()
        self.urls: list[str] = []
        self.ids: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        """Inspect URL-bearing attributes, including media and canonical metadata."""
        for name, value in attrs:
            if value and name in {"href", "src", "poster"}:
                self.urls.append(value)
            if value and name == "id":
                self.ids.add(value)


def own_links(text: str) -> list[str]:
    """Extract our absolute URLs from Markdown and discovery text; empty input gives []."""
    return re.findall(r'https?://(?:www\.)?chiefofstaff-agent\.com/[^\s<>"\)\]]*', text)


def read_url(url: str) -> tuple[bytes, str]:
    """Fetch a public HTTPS resource without credentials, returning bytes and media type."""
    if urllib.parse.urlsplit(url).scheme != "https":
        raise ValueError("Only HTTPS resources are checked")
    request = urllib.request.Request(  # noqa: S310 — HTTPS scheme checked above
        url, headers={"User-Agent": "Chief-Site-Link-Check/1.0"}
    )
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:  # noqa: S310
        return response.read(), response.headers.get_content_type()


def crawl(folder: pathlib.Path | None, readmes: dict[str, str], extra: list[str]) -> dict:
    """Check a local build, or the live site when folder is None, and return all failures."""
    pending = [ORIGIN + path for path in ("/", "/sitemap.xml", "/llms.txt")]
    pending += [urllib.parse.urljoin(ORIGIN + "/", route) for route in extra]
    for text in readmes.values():
        pending.extend(own_links(text))
    seen: dict[str, tuple[str, set[str]]] = {}
    fragments: list[tuple[str, str]] = []
    failures: list[dict[str, str]] = []
    while pending:
        url = pending.pop()
        parts = urllib.parse.urlsplit(url)
        if parts.hostname not in OWN_HOSTS:
            continue
        clean = urllib.parse.urlunsplit(
            (parts.scheme, parts.netloc, parts.path or "/", parts.query, "")
        )
        if parts.fragment and not parts.path.startswith("/s/"):
            fragments.append((clean, urllib.parse.unquote(parts.fragment)))
        if clean in seen:
            continue
        if len(seen) >= MAX_RESOURCES:
            raise ValueError("Site crawl exceeded its 500-resource limit")
        seen[clean] = ("", set())
        try:
            if folder is None:
                content, kind = read_url(clean)
            else:
                target = folder / urllib.parse.unquote(parts.path).lstrip("/")
                if target.is_dir():
                    target /= "index.html"
                if not target.resolve().is_relative_to(folder.resolve()):
                    raise ValueError("Link escapes the built site")
                content = target.read_bytes()
                kind = mimetypes.guess_type(target)[0] or "text/plain"
            if kind == "text/html":
                found = Links()
                found.feed(content.decode())
                seen[clean] = (kind, found.ids)
                pending.extend(urllib.parse.urljoin(clean, value) for value in found.urls)
            elif parts.path.endswith("sitemap.xml"):
                sitemap = ET.fromstring(content)  # noqa: S314 — own generated public sitemap
                locations = [
                    element.text or ""
                    for element in sitemap.iter()
                    if element.tag.rsplit("}", 1)[-1] == "loc"
                ]
                if not locations or any(not url for url in locations):
                    raise ValueError("Sitemap contains empty or missing page URLs")
                pending.extend(locations)
            elif parts.path.endswith("llms.txt"):
                pending.extend(own_links(content.decode()))
        except (OSError, ValueError, ET.ParseError) as error:
            failures.append({"url": clean, "error": str(error)})
    for url, fragment in fragments:
        kind, ids = seen[url]
        if kind == "text/html" and fragment not in ids:
            failures.append({"url": url + "#" + fragment, "error": "Missing HTML fragment"})
    return {
        "mode": "live" if folder is None else "build",
        "checked": len(seen),
        "urls": sorted(seen),
        "failures": failures,
    }


def main() -> None:
    """Check every public link and optionally retain a machine-readable crawl record."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", type=pathlib.Path, default=ROOT / "_site")
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--extra-route", action="append", default=[])
    parser.add_argument("--report", type=pathlib.Path)
    args = parser.parse_args()
    readmes = {}
    for name in README_NAMES:
        if args.live:
            content, _ = read_url(
                f"https://raw.githubusercontent.com/evanl666/chiefofstaff/main/{name}"
            )
            readmes[name] = content.decode()
        else:
            readmes[name] = (ROOT / name).read_text()
    result = crawl(None if args.live else args.site, readmes, args.extra_route)
    if args.report:
        args.report.write_text(json.dumps(result, indent=2) + "\n")
    print(
        f"{'FAIL' if result['failures'] else 'PASS'}: {result['checked']} internal resources, "
        f"{len(result['failures'])} broken links; HTML, sitemap, llms.txt and READMEs"
    )
    for failure in result["failures"]:
        print(f"  {failure['url']}: {failure['error']}")
    if result["failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
