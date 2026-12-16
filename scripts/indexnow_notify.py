"""Validate the public sitemap; optionally notify IndexNow after a successful deploy.

The ownership key is intentionally served on the public site, not a Cloudflare/API token.
Submission acknowledges a change; it does not guarantee crawling, indexing or ranking.
"""

import argparse
import collections.abc
import json
import pathlib
import re
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parent.parent
ORIGIN = "https://chiefofstaff-agent.com"
KEY = "f594cabc01cb4e8ea04afaf968fa347a"
ENDPOINT = "https://api.indexnow.org/indexnow"
# One small request should finish promptly; a search service must not block deployment.
REQUEST_TIMEOUT_SECONDS = 20
MAX_URLS = 10_000  # IndexNow's documented maximum for a single submission.


def payload(urls: collections.abc.Sequence[str], key: str) -> dict:
    """Build a notification for a nonempty sized sequence of owned public page URLs.

    Reject foreign origins, report viewers and query/fragment URLs instead of submitting
    private or duplicate variants. Empty input and malformed keys raise ValueError.
    """
    if not urls or isinstance(urls, str) or len(urls) > MAX_URLS:
        raise ValueError("Provide between 1 and 10,000 public page URLs")
    if not re.fullmatch(r"[A-Za-z0-9-]{8,128}", key):
        raise ValueError("Invalid IndexNow ownership key")
    for url in urls:
        parsed = urllib.parse.urlsplit(url)
        if (
            f"{parsed.scheme}://{parsed.netloc}" != ORIGIN
            or parsed.query
            or parsed.fragment
            or any(part in {".", ".."} for part in parsed.path.split("/"))
            or urllib.parse.unquote(parsed.path) != parsed.path
            or parsed.path == "/s"
            or parsed.path.startswith("/s/")
            or not parsed.path.endswith("/")
        ):
            raise ValueError(f"Not an owned public page URL: {url}")
    return {
        "host": urllib.parse.urlsplit(ORIGIN).netloc,
        "key": key,
        "keyLocation": f"{ORIGIN}/{key}.txt",
        "urlList": list(dict.fromkeys(urls)),
    }


def sitemap_urls(source: bytes) -> list[str]:
    """Read locations from our generated sitemap, which contains public pages only."""
    root = ET.fromstring(source)  # noqa: S314 — our own generated or HTTPS-hosted sitemap
    return [element.text or "" for element in root.iter() if element.tag.endswith("}loc")]


def notify(data: dict) -> int:
    """Verify the deployed ownership file before sending the notification to IndexNow."""
    with urllib.request.urlopen(  # noqa: S310 — fixed HTTPS origin, validated public key
        data["keyLocation"], timeout=REQUEST_TIMEOUT_SECONDS
    ) as response:
        if response.read().decode().strip() != KEY:
            raise ValueError("The deployed ownership key does not match; nothing submitted")
    request = urllib.request.Request(
        ENDPOINT,
        data=json.dumps(data).encode(),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:  # noqa: S310
        return response.status


def main() -> None:
    """Dry-run against a local build by default; --submit reads only the live sitemap."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", type=pathlib.Path, default=ROOT / "_site")
    parser.add_argument("--submit", action="store_true")
    args = parser.parse_args()
    if args.submit:
        with urllib.request.urlopen(  # noqa: S310 — fixed HTTPS URL
            f"{ORIGIN}/sitemap.xml", timeout=REQUEST_TIMEOUT_SECONDS
        ) as response:
            source = response.read()
    else:
        source = (args.site / "sitemap.xml").read_bytes()
        if (args.site / f"{KEY}.txt").read_text().strip() != KEY:
            raise ValueError("The build is missing its public ownership file")
    data = payload(sitemap_urls(source), KEY)
    if args.submit:
        status = notify(data)
        print(
            f"IndexNow HTTP {status}: {len(data['urlList'])} URLs notified; indexing not guaranteed"
        )
    else:
        print(
            f"PASS: {len(data['urlList'])} owned public URLs and ownership file; nothing submitted"
        )


if __name__ == "__main__":
    main()
