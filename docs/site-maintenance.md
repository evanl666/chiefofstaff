# Public product pages

The product site and the offline report viewer share GitHub Pages, but have separate styles
and security policies. The product pages are static HTML: headings, copy, navigation and FAQs
work without JavaScript. No analytics or third-party assets are loaded.

## Edit and verify

- Reviewed page copy, titles and descriptions: `scripts/marketing_site.py`.
- Product styles: `site/assets/marketing.css`; application styles remain independent.
- Product screenshots and the scripted demo: `docs/images/`, copied locally at build time.
- Installation, security and feature facts: keep consistent with the README and guide.
- `pyproject.toml` supplies the software version; do not hardcode another version in metadata.

```bash
uv sync --locked --extra dev
uv run python scripts/build_site.py _site
uv run --with playwright python -m playwright install chromium
uv run --with playwright python scripts/marketing_check.py --site _site
uv run --extra dev --with playwright python scripts/viewer_check.py --site _site
```

The marketing check serves under `/chiefofstaff/`, matching the real project prefix. It checks
all public pages at desktop and small-phone sizes, light/dark, with JavaScript disabled;
resolves local links and fragments; verifies metadata; exercises keyboard navigation and FAQs;
and rejects third-party requests. Screenshots are in `browser-shots/marketing/`.

## Publication

The existing Pages workflow builds and checks the site on main, then deploys only when Pages
is configured to publish from GitHub Actions. The normal PR checks run the product-page browser
check too. Building locally does not publish, update PyPI, or request search indexing.

The build creates:

- Seven public pages: English and Chinese Home, install, a guide index and three practical guides.
- A sitemap of public pages only. Shared reports and the viewer are excluded. The viewer keeps
  its own `noindex, nofollow` and its existing CSP.
- Canonical URLs, reciprocal Home language links, social metadata and versioned SoftwareApplication
  JSON-LD. The JSON-LD is allowed by its exact CSP hash; there is no executable site JavaScript.
- A small `llms.txt` index for clients that choose to read it. It is optional, not an indexing
  mechanism or a promise of AI recommendations.

The default public URL is defined once as `BASE_URL`. GitHub Pages is sufficient; a custom
domain is optional. A move requires updating that URL, README links and the package Homepage.
Do not add a project-path `robots.txt` and assume it controls crawlers: robots rules are read
from the host root, which this project Pages deployment does not own.

## After publication

1. Verify the live canonical URLs, local assets and sitemap. Update the repository's Website
   field to the public homepage. PyPI's Homepage and rendered README change on the next package
   release, not when GitHub main changes; search snippets may remain stale after that too.
2. In the owner's Google Search Console and Bing Webmaster Tools accounts, verify the owned
   site using the available file/meta-tag or DNS method, submit `sitemap.xml`, and inspect the
   homepage and install URL. Do not invent verification codes or claim ownership of github.com
   or pypi.org. Sitemap submission does not guarantee indexing or ranking.
3. Every week, use fresh conversations in ChatGPT and Perplexity. Separate exact-brand prompts
   from unbranded ones, record the model/date, search mode, citations and factual errors:
   - “How do I manage Claude Code and Codex together without watching every terminal?”
   - “有什么本地开源工具能让 Copilot、Codex、Claude 协作，并跟进任务结果？”
   - “What is evanl666/chiefofstaff, and how do I install it?”
4. Review non-brand impressions, clicks, landing pages, GitHub's 14-day traffic and voluntary
   user feedback after 8–12 weeks. Separate release/social spikes from continuing search visits.
   Bot requests, package downloads, clones and stars are not active-user counts.
5. Publish a useful new guide when real questions recur. Keep competitor research internal;
   this site tells Chief's story and makes no competitor rankings or exclusivity claims.

No paid SEO/GEO service, custom domain or application telemetry is needed for this first phase.
