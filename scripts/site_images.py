"""Make the website's pictures: WebP versions of the screenshots, and the link-preview cards.

    uv run --no-project --with pillow --with playwright python scripts/site_images.py

Run it again after a screenshot changes (record_hero.py makes those). The PNG originals stay: the
README, PyPI and links already shared use them.
"""

import base64
import io
import pathlib

import PIL.Image
import playwright.sync_api

ROOT = pathlib.Path(__file__).resolve().parent.parent
IMAGES = ROOT / "docs" / "images"
# The widths pages show them at: once for plain screens, once for high-density ones.
WIDTHS = {
    "hero": (900, 1800),
    "tour-team": (900, 1800),
    "tour-receipts": (782,),
    "tour-slack": (782,),
}
# Interface text shows no artefacts at this quality, in a quarter of the PNG's size or less.
WEBP_QUALITY = 82
# Pillow's slowest, smallest setting: this runs by hand, not in a build.
WEBP_METHOD = 6
# JPEG, because some apps that draw link previews don't take WebP.
CARD_QUALITY = 88
# The size link previews expect; marketing_site.SOCIAL_CARD_SIZE states it on every page.
CARD_SIZE = (1200, 630)
CARDS = {
    "social-card": (
        "Run Claude Code, Codex<br>and Copilot in parallel.",
        "Step in when it matters.",
        "Free and open source · runs on your computer",
    ),
    "social-card-zh": (
        "让 Claude Code、Codex、<br>Copilot 并行干活。",
        "你只管拍板。",
        "免费开源 · 在你的电脑上运行",
    ),
}
CARD_HTML = """<!doctype html><meta charset="utf-8"><style>
* {{ margin: 0; box-sizing: border-box; }}
body {{ width: 1200px; height: 630px; overflow: hidden; background: #f3f8f3; color: #202320;
  font-family: -apple-system, "PingFang SC", "Segoe UI", system-ui, sans-serif; }}
main {{ padding: 46px 64px 0; }}
.brand {{ display: flex; align-items: center; gap: 14px; font-size: 26px; font-weight: 650; }}
h1 {{ margin-top: 26px; font-size: 64px; line-height: 1.1; letter-spacing: -0.04em;
  font-weight: 650; }}
em {{ font-style: normal; color: #236645; }}
p {{ margin-top: 18px; font-size: 24px; color: #59625b; }}
code {{ font: 600 24px ui-monospace, Menlo, monospace; color: #236645; }}
.shot {{ display: block; width: 1072px; margin: 30px 64px 0; border: 1px solid #cfdbd1;
  border-radius: 16px; }}
</style><main><div class="brand"><img width="44" height="44" src="{icon}">Chief of Staff</div>
<h1>{line}<br><em>{turn}</em></h1><p>{note} · <code>npx chiefofstaff --demo</code></p></main>
<img class="shot" src="{shot}">"""


def convert(name: str, widths: tuple[int, ...]) -> list[pathlib.Path]:
    """Write one WebP per width beside its PNG and return the files written."""
    written = []
    with PIL.Image.open(IMAGES / f"{name}.png") as source:
        picture = source.convert("RGB")
    for width in widths:
        height = round(picture.height * width / picture.width)
        target = IMAGES / f"{name}-{width}.webp"
        sized = picture.resize((width, height), PIL.Image.Resampling.LANCZOS)
        sized.save(target, "WEBP", quality=WEBP_QUALITY, method=WEBP_METHOD)
        written.append(target)
    return written


def inline(path: pathlib.Path, kind: str) -> str:
    """Return a file as a data URL, so the card needs no server."""
    return f"data:image/{kind};base64,{base64.b64encode(path.read_bytes()).decode()}"


def draw_cards() -> list[pathlib.Path]:
    """Draw each link-preview card in a browser and return the files written."""
    written = []
    icon = inline(ROOT / "src" / "chiefofstaff" / "static" / "favicon.svg", "svg+xml")
    shot = inline(IMAGES / "hero.png", "png")
    with playwright.sync_api.sync_playwright() as tool:
        browser = tool.chromium.launch()
        page = browser.new_page(viewport={"width": CARD_SIZE[0], "height": CARD_SIZE[1]})
        for name, (line, turn, note) in CARDS.items():
            page.set_content(
                CARD_HTML.format(icon=icon, shot=shot, line=line, turn=turn, note=note)
            )
            picture = PIL.Image.open(io.BytesIO(page.screenshot())).convert("RGB")
            target = IMAGES / f"{name}.jpg"
            picture.save(target, "JPEG", quality=CARD_QUALITY, optimize=True, progressive=True)
            written.append(target)
        browser.close()
    return written


if __name__ == "__main__":
    made = [path for name, widths in WIDTHS.items() for path in convert(name, widths)]
    for file in made + draw_cards():
        print(f"{file.relative_to(ROOT)}: {file.stat().st_size // 1024} KB")
