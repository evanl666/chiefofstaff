"""What search engines, assistants and link previews read on the public pages has to hold up."""

import importlib.util
import json
import pathlib
import re
import sys
import xml.etree.ElementTree as ET

import pytest

SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / "scripts"
# Search results cut titles and descriptions at about these lengths, counted in Latin letters.
TITLE_LIMIT = 65
DESCRIPTION_LIMIT = 170
# A Chinese character takes about twice the width of a Latin letter.
WIDE = re.compile(r"[\u3000-\u9fff\uff00-\uffef]")


@pytest.fixture(scope="module")
def site():
    """Load the generator with its copy modules, which import each other by name."""
    sys.path.insert(0, str(SCRIPTS))
    try:
        spec = importlib.util.spec_from_file_location(
            "marketing_site", SCRIPTS / "marketing_site.py"
        )
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules["marketing_site"] = module
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.path.remove(str(SCRIPTS))
        sys.modules.pop("marketing_site", None)


@pytest.fixture(scope="module")
def built(site, tmp_path_factory):
    """Build the public pages once into a folder of their own."""
    out = tmp_path_factory.mktemp("site")
    site.build(out)
    return out


def width(text: str) -> int:
    """Measure text the way a search result does, with Chinese characters counted double."""
    return len(text) + len(WIDE.findall(text))


def graph(built: pathlib.Path, path: str) -> dict[str, dict]:
    """Return a page's structured data by type."""
    page = (built / path / "index.html").read_text()
    found = re.search(r'<script type="application/ld\+json">(.*?)</script>', page, re.DOTALL)
    assert found, path
    return {item["@type"]: item for item in json.loads(found[1])["@graph"]}


def test_titles_and_descriptions_are_unique_and_fit_a_search_result(site):
    for field, limit in (("title", TITLE_LIMIT), ("description", DESCRIPTION_LIMIT)):
        values = [getattr(page, field) for page in site.PAGES]
        assert len(set(values)) == len(values), field
        assert not [value for value in values if width(value) > limit], field


def test_every_page_is_linked_from_another(site, built):
    for target in site.PAGES:
        linked = [
            page.path
            for page in site.PAGES
            if page is not target
            and any(
                (built / page.path / href).resolve() == (built / target.path).resolve()
                for href in re.findall(
                    r'<a [^>]*href="([^":#]+)"', (built / page.path / "index.html").read_text()
                )
            )
        ]
        assert linked, f"Nothing links to {target.path}"


def test_language_pairs_name_pages_in_each_language_once(site):
    languages = {page.path: page.lang for page in site.PAGES}
    for english, chinese in site.LANGUAGE_PAIRS:
        assert (languages[english], languages[chinese]) == ("en", "zh-CN")
    paired = [path for pair in site.LANGUAGE_PAIRS for path in pair]
    assert len(set(paired)) == len(paired)
    # A Chinese page without its counterpart would leave the language link pointing at Home.
    assert {path for path, lang in languages.items() if lang == "zh-CN"} <= set(paired)


def test_home_describes_the_software_and_claims_no_ratings(site, built):
    home = graph(built, "")
    assert home["SoftwareApplication"]["offers"]["price"] == "0"
    assert "BreadcrumbList" not in home and "TechArticle" not in home
    assert not any(
        "aggregateRating" in (built / page.path / "index.html").read_text() for page in site.PAGES
    )


def test_an_article_carries_its_trail_and_dates(site, built):
    path = "compare/conductor-alternative/"
    page = next(page for page in site.PAGES if page.path == path)
    data = graph(built, path)
    trail = [item["item"] for item in data["BreadcrumbList"]["itemListElement"]]
    assert trail == [site.BASE_URL, site.BASE_URL + "compare/", site.BASE_URL + path]
    assert data["TechArticle"]["dateModified"] == page.updated >= page.published
    assert f'<time datetime="{page.updated}">' in (built / path / "index.html").read_text()


def test_a_chinese_trail_stays_in_chinese(site, built):
    path = "zh/guides/run-multiple-claude-code-agents/"
    steps = graph(built, path)["BreadcrumbList"]["itemListElement"]
    assert [step["item"] for step in steps] == [
        site.BASE_URL + "zh/",
        site.BASE_URL + "zh/guides/",
        site.BASE_URL + path,
    ]


def test_sitemap_dates_and_llms_index_cover_every_page(site, built):
    entries = {
        url[0].text: url[1].text
        for url in ET.parse(built / "sitemap.xml").getroot()  # noqa: S314 — built just above
    }
    assert entries == {site.BASE_URL + page.path: page.updated for page in site.PAGES}
    index = (built / "llms.txt").read_text()
    assert all(index.count(f"({site.BASE_URL}{page.path})") == 1 for page in site.PAGES)


def test_the_missing_page_works_from_any_depth_and_stays_out_of_search(site, built):
    page = (built / "404.html").read_text()
    assert 'content="noindex"' in page and 'rel="canonical"' not in page
    assert 'href="/assets/marketing.css"' in page and 'href="/install/"' in page
    assert "404.html" not in (built / "sitemap.xml").read_text()
