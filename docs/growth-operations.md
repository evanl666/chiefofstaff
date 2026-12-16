# Growth operations

Version 1 — 2026-12-15 (Pacific). Goal: 10,000 weekly active people, reached through
useful discovery, successful first tasks and recurring use. This is a target, not a forecast.

## Start with one repeatable path

1. Lead with the shared-decision case, then link to the first-task page and installation.
2. A visitor may inspect the scripted demo without an agent sign-in. Demo engagement is not
   activation. The cart ZIP is a controlled training exercise, not a production task.
3. For activation, use one signed-in agent on a small real task in the visitor's own project.
   Review the commands, test scope, diff and result before accepting.
4. Offer the optional public first-task feedback form. GitHub sign-in is only for that form,
   never for using Chief itself. Do not ask for private repositories, tokens or launch URLs.
5. A maintainer may offer a follow-up in the same issue one week later only if the author
   explicitly checked the consent box. Prepare the reply for the owner to approve; do not
   automatically post it or contact anyone outside the issue.

## Initial two-week experiment

These are experiment targets, not achieved counts or guaranteed conversion rates.

| Stage | Work | Evidence |
| --- | --- | --- |
| First week | Publish the tested shared-decision case and Chinese onboarding; fix observed setup problems | Live canonical pages, successful downloads, actual task results |
| First distribution | Owner posts one case on X and the relevant Reddit showcase, and submits to chosen editors if not already submitted | Actual public URLs or sent/submitted confirmation |
| First cohort | Invite 30 voluntary testers through inbound responses; do not scrape or mass-DM | Consenting testers and their own task outcomes |
| Following week | Follow up with consenting testers; fix recurring setup and task failures | Same-cohort seven-day return, reasons for not returning |
| Next cycle | Expand the channel producing people who complete useful tasks and return | Source-attributed activation and return, not impressions alone |

Review the first cohort before purchasing promotion or scaling distribution. No paid spend
is authorized by this plan. There is no promised date for 100, 1,000 or 10,000 active users.

## Measurement

- **Activation:** a person completes at least one useful, non-demo task in their own project
  and receives its result. Record exercise completion separately.
- **WAU:** unique people completing at least one such task during a rolling seven-day window.
  Chief currently has no product telemetry, so total WAU is unknown.
- **Seven-day return:** a member of the activation cohort completes another real task in
  the following seven-day interval. Always show the denominator and cohort dates.
- **Source:** voluntarily supplied search, AI assistant, social, newsletter, referral or unknown.
  An attribution answer is self-reported evidence, not exhaustive analytics.
- Record unknowns as blank/null. Do not add together demo visits, GitHub stars, clones, PyPI
  downloads, installations and people. Installation identifiers would count installations,
  not necessarily people. A voluntary feedback sample is not the product's total WAU.
- No new analytics, persistent identifier, fingerprinting or data collection is added here.
  Any future product measurement needs a separate privacy and consent design.

Keep a private weekly scorecard with: week start, publication URLs, source, consenting
testers, real-task completions, next-week returns, setup failures, task failures, next action.
Do not commit tester identities or private issue content. Public feedback authors can still
decline follow-up. Do not treat silence as consent.

For scale planning only: in a simplified steady-state model, 80% weekly retention at 10,000
WAU requires about 2,000 new or reactivated active people per week. At a hypothetical 5%
visit-to-activation conversion, that means about 40,000 qualified visits/week. Neither rate
has been measured for Chief. Use observed cohorts to replace these assumptions.

## Search and AI discovery

Owner account steps, in parallel with content work:

1. GitHub repository About → Website: `https://chiefofstaff-agent.com/`. Package Homepage
   already uses it; PyPI changes when the next actual package release is uploaded.
2. Google Search Console: verify the Domain property `chiefofstaff-agent.com` with the real
   provider-issued DNS TXT value. Never invent a verification code. For a field without a
   fixed domain prefix submit `https://chiefofstaff-agent.com/sitemap.xml`; for a field with
   the site prefix already displayed enter `sitemap.xml`. Inspect the selected property if
   it says “Invalid sitemap address.” Do not share credentials.
3. Bing Webmaster Tools: import the verified Search Console site or use Bing's own verification
   method. Submit the same sitemap. IndexNow independently notifies participating engines
   after successful deployments; it does not complete account verification or guarantee indexing.
4. Weekly: record non-brand impressions/clicks and landing pages from the owner account, plus
   a fixed set of fresh AI search conversations. Record product/model, date, exact prompt,
   search enabled or not, cited URLs and factual errors. Branded knowledge and unprompted
   recommendations are separate measurements; do not coach the prompt to force a mention.

Suggested AI/search probes (diagnostic prompts, not measured keyword-volume claims):

- “How can I run Claude Code and Codex together without managing every session?”
- “How do I stop repeating product decisions to several coding agents?”
- “Can an agent follow a PR after CI fails?”
- “有什么本地开源工具能让 Copilot、Codex、Claude 协作？”
- “怎样在 Slack 交办编程任务并收到验证结果？”
- Separate branded probe: “What is evanl666/chiefofstaff and how do I install it?”

Use original, source-backed cases. Keep comparison research internal. Do not generate many
near-identical keyword pages, invent customer testimonials, buy backlinks or claim that
`llms.txt` guarantees AI recommendations. Keep prerequisites, supported agents and limits
consistent across the website, README and package metadata.

## Distribution rules and materials

Checked 2026-12-15 (Pacific); recheck before posting.

| Channel | Material | Rule / owner action |
| --- | --- | --- |
| X | Short shared-decision case, relevant image labeled scripted, link to the full case | Owner approves/copies the draft; publish the case link only after deployment; record actual URL |
| r/ClaudeCode | Maintainer-disclosed, concrete showcase comment with setup and test limits | Use the current weekly showcase; no repeated promotion or copied posts across communities |
| Console | Product facts, runnable demo, installation and the controlled-run evidence | Owner can email hello@console.dev; do not repeat an already-sent pitch; selection is editorial |
| PyCoder Weekly | Python project title, GitHub URL and factual summary | Use the linked official submission form; no guaranteed inclusion or repeated submissions |
| HN / Show HN | Source facts, runnable demo and measurements for the owner's own writing | No AI-generated posts or AI-edited comments; owner must write it themselves; no automated posting |
| V2EX | Chinese facts and first-task links for the owner's own writing | No AI-generated content; owner must write it themselves |

Approved copy is not proof of publication or acquisition. Do not send follow-up emails without
knowing whether the first message was sent and whether a response warrants it. Ask for real
publication links when tracking results, not passwords or long-lived tokens.

## Sources

- [Google AI search guidance](https://developers.google.com/search/docs/fundamentals/ai-optimization-guide)
- [Google localized pages](https://developers.google.com/search/docs/specialty/international/localized-versions)
- [IndexNow protocol](https://www.indexnow.org/documentation)
- [Bing site verification](https://www2.bing.com/webmasters/help/add-and-verify-site-12184f8b)
- [Reddit rules](https://www.reddit.com/r/ClaudeCode/about/rules.json)
- [Console editorial criteria](https://console.dev/selection-criteria)
- [PyCoder submissions](https://pycoders.com/submissions)
- [HN rules](https://news.ycombinator.com/newsguidelines.html)
- [V2EX rules](https://www.v2ex.com/about)
