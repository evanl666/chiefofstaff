# Public product pages

Version 6 — 2027-01-02, pages for what developers search for, and honest comparisons.

Changelog v6: 24 public pages. Home and the titles now say what Chief does (run Claude Code, Codex
and Copilot in parallel) in the words people type. New guides cover multiple Claude Code agents,
Claude Code with Codex, and git worktrees; a Compare section covers Conductor, Vibe Kanban and
Claude Squad; Chinese gets a guide index and two guides. Structured data adds breadcrumbs and
article dates, the sitemap adds `lastmod`, screenshots are WebP, and links have their own preview
card. Home keeps every section it had.

Changelog v5: merge the current main before publication. Website permission descriptions now
match its README, worker prompts and policy: ordinary GitHub work can include merges; replies
and PR reviews still wait for approval, with additional prompts in ask-before-changing mode.
Historical model-run records remain explicitly tied to 0.1.73; page metadata uses the current
package version automatically.

Changelog v4: 14 public pages, Chinese installation/first-task guides, paired language links,
shared-decision case with a real model-run summary, PR follow-up guides, public opt-in feedback,
and IndexNow notifications only after successful Pages deployment. Controlled real Chief trials
passed the shared-decision and shopping-cart scenarios. No telemetry or user-growth claim added.

Changelog v3: installation now links a downloadable, intentionally buggy training repository.
Its three standard-library tests and the known fix are checked in a separate temporary Git
worktree before deployment. This is not a claim that an actual model run has been verified.

Changelog v2: the owner selected `chiefofstaff-agent.com`. Canonicals, discovery files, README
and package links now use that domain. Root-hosted checks are the default; the old project
prefix is also testable. DNS, Pages binding and HTTPS were verified during the first site release.

The product site and the offline report viewer share GitHub Pages, but have separate styles
and security policies. The product pages are static HTML: headings, copy, navigation and FAQs
work without JavaScript. No analytics or third-party assets are loaded.

## Edit and verify

- Reviewed page copy, titles and descriptions: `scripts/marketing_site.py`, `scripts/growth_copy.py`,
  `scripts/guide_copy.py` and `scripts/compare_copy.py`. When you change a page's words, set its
  `updated` date: readers, structured data and the sitemap all show it.
- WebP screenshots and link-preview cards: `scripts/site_images.py` makes them from the PNGs. Run
  `uv run --no-project --with pillow --with playwright python scripts/site_images.py` after a
  screenshot changes, and commit the result.
- Product styles: `site/assets/marketing.css`; application styles remain independent.
- Product screenshots and the scripted demo: `docs/images/`, copied locally at build time.
- Installation, security and feature facts: keep consistent with the README and guide.
- `pyproject.toml` supplies the software version; do not hardcode another version in metadata.

```bash
uv sync --locked --extra dev
uv run python scripts/build_site.py _site
uv run python scripts/first_task_check.py --site _site
uv run python scripts/indexnow_notify.py --site _site
uv run python scripts/check_site_links.py --site _site
uv run --with playwright python -m playwright install chromium
uv run --with playwright python scripts/marketing_check.py --site _site
uv run --extra dev --with playwright python scripts/viewer_check.py --site _site
```

The marketing check serves at the domain root by default. Add `--prefix /chiefofstaff` to
exercise the previous project-prefix layout. It checks
all public pages at desktop and small-phone sizes, light/dark, with JavaScript disabled;
resolves local links and fragments; verifies metadata; exercises keyboard navigation and FAQs;
and rejects third-party requests. Screenshots are in `browser-shots/marketing/`.

`check_site_links.py` additionally crawls absolute same-site links, sitemap locations,
llms.txt and both README website links. `--live` checks the deployed site and READMEs on main.
Missing pages and HTML fragments fail the check. Do not put a newly authored page in a public
draft until that exact live URL returns successfully; a passing local build is not deployment.

## Publication

The existing Pages workflow builds and checks the site on main, then deploys only when Pages
is configured to publish from GitHub Actions. The normal PR checks run the product-page browser
check too. Building locally does not publish, update PyPI, or request search indexing.

The build creates:

- 24 public pages: Home, install, the first task, guides and comparisons, with Chinese versions of
  the most useful ones. `tests/test_marketing_site.py` checks that titles and descriptions are unique
  and fit a search result, and that every page is linked from another.
- A `404.html` that leads to the pages people want, kept out of search.
- A first-task ZIP from the reviewed sources in `docs/first-task/`. No private project, GitHub
  account or external test dependencies are needed. Real agent work still uses the user's plan.
- A sitemap of public pages only. Shared reports and the viewer are excluded. The viewer keeps
  its own `noindex, nofollow` and its existing CSP.
- Canonical URLs, reciprocal language links, social metadata and JSON-LD: a versioned
  SoftwareApplication on every page, breadcrumbs below Home, and TechArticle with dates on articles.
  No ratings or reviews: there are none to quote. The JSON-LD is allowed by its exact CSP hash; there is no executable site JavaScript.
- A small `llms.txt` index for clients that choose to read it. It is optional, not an indexing
  mechanism or a promise of AI recommendations.

The canonical public URL is `https://chiefofstaff-agent.com/`, defined as `BASE_URL`. The build
also emits root `robots.txt` with a sitemap URL and normal crawl access. On a project-path
preview that file is not the host's robots policy. Shared reports retain their page-level
noindex; do not disallow `/s/` and prevent crawlers seeing that directive.

## Comparison pages

Decided 2027-01-02: Home stays about Chief; comparisons have pages of their own. People who search
“Conductor alternative” or “Vibe Kanban alternative” are choosing a tool that day, and other
vendors' lists answered them without Chief. The rules, also in `scripts/compare_copy.py`:

- Say that we make Chief, and the day the facts were checked.
- State only what the other tool's own site, docs or repository says, and link it. Leave out what
  can't be confirmed there.
- Say when the other tool is the better choice, and what Chief doesn't have.
- No rankings, scores or claims to be the only one.
- Check the facts again whenever one of the tools changes owner, licence, platforms or status, and
  at least every three months. Then update `CHECKED` and the page's `updated` date.

## Connect the domain

The domain uses Cloudflare nameservers. At the initial check it had no apex A/AAAA record,
no www CNAME, and HTTPS could not resolve. The existing Pages site had no custom-domain binding.

Prepare a coordinated change after the site branch is deployed. In GitHub repository Settings
→ Pages, set the custom domain to `chiefofstaff-agent.com`; then configure Cloudflare DNS:

| Type | Name | Target | Proxy |
| --- | --- | --- | --- |
| A | @ | 185.199.108.153 | DNS only |
| A | @ | 185.199.109.153 | DNS only |
| A | @ | 185.199.110.153 | DNS only |
| A | @ | 185.199.111.153 | DNS only |
| CNAME | www | evanl666.github.io | DNS only |

TTL may stay Auto. These are GitHub's documented Pages addresses, not a private server.
Custom Actions deployment uses the Pages domain setting; a CNAME file is not required and
would not configure that setting. The owner must provide access to DNS or apply the records.

Do not bind Pages prematurely: this site also serves existing share links. After the coordinated
DNS change, confirm both apex and www HTTPS, enable Enforce HTTPS when the certificate is ready,
and verify the old GitHub Pages `/chiefofstaff/s/` link still reaches the viewer with its URL
fragment preserved. Keep the viewer's noindex and encryption checks. Confirm each old public page
permanently redirects to its corresponding new URL; do not assume redirects work from local tests.

Sources: [GitHub custom domains](https://docs.github.com/en/pages/configuring-a-custom-domain-for-your-github-pages-site/managing-a-custom-domain-for-your-github-pages-site),
[Google URL migrations](https://developers.google.com/search/docs/crawling-indexing/site-move-with-url-changes).

## Review responses

- Owner asks for more people to find the site and install (2027-01-02): titles, first screen and new
  pages follow the phrases people type into Google (its autocomplete, 33 starting phrases). Those
  show wording, not how many people search.
- “Without comparison pages” in the earlier round is superseded by the Comparison pages section.

- Continue improving adoption: give new users a reproducible first real task after the scripted
  demo. The archive starts red intentionally, and instructions make that explicit. In v4 it
  also passed a controlled live Router/worker trial; it remains an exercise, not a real user.

- Domain supplied by the owner: canonical domain, DNS and HTTPS verified for the first release.
- Emphasize Chief, not competitors: original stories and seven pages retained, now expanded to
  14 pages without comparison pages. Original homepage sections and eight highlights remain.
- Keep existing functionality: share viewer remains separate; check old live links during cutover.
- Review after main advanced: remove outdated promises that every merge requires an approval
  card or that every push to main/master is categorically refused; link to current SECURITY.md.
- Owner asks to proceed with all growth work: implement the next content/onboarding pass;
  prepare distribution drafts, with no public posts or outreach sent as the owner.

## Search change notifications

`site/f594cabc01cb4e8ea04afaf968fa347a.txt` is an intentionally public IndexNow ownership
file, not an API token. PR checks validate the sitemap and key without network submission.
After a successful Pages deployment, the workflow verifies the live key and submits the live
public sitemap to IndexNow. A notification failure is visible but does not fail the site
deployment. HTTP acceptance does not mean pages were indexed. Google Search Console and Bing
Webmaster Tools verification still use the owner's own accounts; IndexNow needs neither account.
Never include `/s/` reports in sitemap or notifications.

## Growth measurement and distribution

See [growth operations](growth-operations.md) for the 30-tester pilot, consent, weekly scorecard,
channel rules and distinction between user activity and installations/stars. No user identifiers,
tracking script, cookies or automatic follow-up messages have been added.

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
5. Publish a useful new guide when real questions recur. Comparisons follow their own rules above;
   the site makes no competitor rankings or exclusivity claims.

No paid SEO/GEO service or application telemetry is needed. The domain is already owned;
Search Console's Domain property can be verified with its real Google-issued TXT record in Cloudflare.
Do not make up verification strings or treat an unresolvable domain as indexed.
