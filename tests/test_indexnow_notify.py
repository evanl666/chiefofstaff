"""Discovery notifications must never include foreign URLs or private report viewers."""

import importlib.util
import pathlib

import pytest

SPEC = importlib.util.spec_from_file_location(
    "indexnow_notify", pathlib.Path(__file__).resolve().parents[1] / "scripts/indexnow_notify.py"
)
assert SPEC and SPEC.loader
indexnow = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(indexnow)


@pytest.mark.parametrize("urls", [[], [""], "https://chiefofstaff-agent.com/"])
def test_empty_or_non_sequence_urls_are_rejected(urls):
    with pytest.raises(ValueError, match=r"Provide|owned public"):
        indexnow.payload(urls, indexnow.KEY)


def test_one_page_and_duplicate_pages():
    url = indexnow.ORIGIN + "/"
    assert indexnow.payload([url], indexnow.KEY)["urlList"] == [url]
    assert indexnow.payload([url, url], indexnow.KEY)["urlList"] == [url]


def test_multiple_public_pages_round_trip():
    urls = [indexnow.ORIGIN + "/", indexnow.ORIGIN + "/zh/install/"]
    xml = (
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        + "".join(f"<url><loc>{url}</loc></url>" for url in urls)
        + "</urlset>"
    )
    data = indexnow.payload(indexnow.sitemap_urls(xml.encode()), indexnow.KEY)
    assert data["urlList"] == urls
    assert data["keyLocation"] == f"{indexnow.ORIGIN}/{indexnow.KEY}.txt"


@pytest.mark.parametrize(
    "path", ["/s", "/s/", "/s/#private", "/?token=private", "/#private", "/../s/", "/install"]
)
def test_non_public_page_variants_are_rejected(path):
    with pytest.raises(ValueError, match="owned public"):
        indexnow.payload([indexnow.ORIGIN + path], indexnow.KEY)


@pytest.mark.parametrize(
    "url",
    [
        "http://chiefofstaff-agent.com/",
        "https://example.com/",
        "https://chiefofstaff-agent.com.evil.test/",
    ],
)
def test_foreign_origins_are_rejected(url):
    with pytest.raises(ValueError, match="owned public"):
        indexnow.payload([url], indexnow.KEY)


def test_invalid_key_and_oversized_batch_are_rejected():
    with pytest.raises(ValueError, match="key"):
        indexnow.payload([indexnow.ORIGIN + "/"], "../not-a-key")
    with pytest.raises(ValueError, match="10,000"):
        indexnow.payload([indexnow.ORIGIN + "/"] * (indexnow.MAX_URLS + 1), indexnow.KEY)
