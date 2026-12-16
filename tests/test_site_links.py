"""Broken discovery, README and HTML links must fail before deployment."""

import importlib.util
import pathlib

import pytest

SPEC = importlib.util.spec_from_file_location(
    "check_site_links", pathlib.Path(__file__).resolve().parents[1] / "scripts/check_site_links.py"
)
assert SPEC and SPEC.loader
links = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(links)


def site(folder: pathlib.Path) -> None:
    """Create the smallest valid discovery-enabled site."""
    (folder / "index.html").write_text('<h1 id="top">Home</h1><a href="#top">Top</a>')
    (folder / "llms.txt").write_text("# Chief\n")
    (folder / "sitemap.xml").write_text(
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>{links.ORIGIN}/</loc></url></urlset>'
    )


def test_empty_text_and_valid_single_page(tmp_path):
    site(tmp_path)
    assert links.own_links("") == []
    assert links.crawl(tmp_path, {}, [])["failures"] == []


@pytest.mark.parametrize("source", ["html", "sitemap", "llms", "readme"])
def test_missing_page_in_each_discovery_source_is_rejected(tmp_path, source):
    site(tmp_path)
    missing = links.ORIGIN + "/guides/shared-decisions/"
    readmes = {}
    if source == "html":
        (tmp_path / "index.html").write_text(f'<a href="{missing}">Case</a>')
    elif source == "sitemap":
        (tmp_path / "sitemap.xml").write_text(f"<urlset><url><loc>{missing}</loc></url></urlset>")
    elif source == "llms":
        (tmp_path / "llms.txt").write_text(f"- [Case]({missing})")
    else:
        readmes = {"README.md": f"[Case]({missing})"}
    assert any(
        failure["url"] == missing for failure in links.crawl(tmp_path, readmes, [])["failures"]
    )
    target = tmp_path / "guides/shared-decisions"
    target.mkdir(parents=True)
    (target / "index.html").write_text("<h1>Case</h1>")
    assert links.crawl(tmp_path, readmes, [])["failures"] == []


def test_a_broken_fragment_is_rejected(tmp_path):
    site(tmp_path)
    (tmp_path / "index.html").write_text('<h1>Home</h1><a href="#missing">Missing</a>')
    assert links.crawl(tmp_path, {}, [])["failures"] == [
        {"url": links.ORIGIN + "/#missing", "error": "Missing HTML fragment"}
    ]
