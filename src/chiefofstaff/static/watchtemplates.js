// Ready-made watches (watchtemplates.py runs them): what each checks, how often and what it
// does, in plain words. None sends anything in the owner's name.

export const WATCH_TEMPLATES = {
  replies: {
    name: "Replies you owe",
    kind: "scan",
    short: "Slack asks left unanswered for 4 hours, with a draft reply",
    checks: "Slack DMs and mentions that ask you something and that you haven't answered.",
    does: "Drafts a reply in your voice for your OK; one it brought you already is listed as owed. Never sends.",
    needs: "Slack, connected in Connections → Slack. Until then it waits, and spends nothing.",
  },
  unreviewed: {
    name: "Unreviewed agent work",
    kind: "record",
    short: "a reminder when a result waits over a day for you",
    checks: "Results your workers finished that wait for your Accept.",
    does: "Reminds you here once per result, with a notification.",
    needs: "Nothing more: Chief of Staff's own record, no model.",
  },
  standup: {
    name: "Standup",
    kind: "report",
    short: "your standup written for you to post, weekdays 9:30 AM",
    checks: "What finished, runs and waits since your last standup; with gh, your own PRs too.",
    does: "Writes your standup (Done, Next, Blocked) for you to post yourself, with Copy. Shown to you only.",
    needs: "Nothing more; gh adds your PRs.",
  },
  release: {
    name: "Release readiness",
    kind: "report",
    gh: true,
    checks: "A repository's open PRs (CI, reviews), CI on its default branch, and commits since the last release that the changelog misses.",
    does: "Posts a short readiness report to you here. Never comments, merges or tags.",
    needs: "gh, signed in, that can read the repository.",
  },
  requests: {
    name: "Requests from me",
    kind: "scan",
    short: "your requests written in your Slack self-DM, started for you",
    checks: "Messages you write in your own Slack self-DM that start with your prefix (chiefofstaff: …), read with whatever Slack tool Watch for you has: no Slack token needed.",
    does: "Starts each as your request, as if you asked here, once Chief of Staff finds the message itself in what that tool returned. The approvals your work always needs still hold.",
    needs: "A Slack tool here that returns each message's channel id and ts (an MCP server); your self-DM's channel id.",
  },
  issues: {
    name: "New issues on your repos",
    kind: "scan",
    gh: true,
    checks: "New issues, and comments on issues, by others on your repositories.",
    does: "Hands each to the Router: a worker looks, and a reply is drafted for your OK. Nothing is posted without it.",
    needs: "gh, signed in, that can read them.",
  },
};
export const TEMPLATE_ORDER = ["replies", "unreviewed", "standup", "release", "issues", "requests"];
// Slack connected here, as the server reads it (SlackSource.configured): on, with a token.
export const slackConnected = (snap) => Boolean(snap?.settings?.slack_enabled && (snap.slack?.token_saved || snap.slack?.token_source === "env"));
// What a watch that waits needs, and where to get it (connector.NEED_WORDS).
export const NEED_WORDS = { Slack: "connect it in Connections → Slack", gh: "trust Copilot's certificate from its row in Connections → Watches" };
// "4 hours", "a day".
const hoursWords = (hours) => (hours === 24 ? "a day" : hours === 1 ? "an hour" : `${hours} hours`);
// The repositories a watch's words name (none for the place left to fill in).
const reposIn = (what) => [...new Set(String(what).match(/[\w.-]+\/[\w.-]+/g) || [])].filter((repo) => repo !== REPO_PLACEHOLDER).join(", ");
// What a ready-made watch does, in a few words, from its row as written.
const DOING = {
  replies: (watch) => `drafts a reply to Slack asks left unanswered for ${hoursWords(watch.waited)}`,
  unreviewed: (watch) => `reminds you of results waiting over ${hoursWords(watch.waited)}`,
  standup: () => "writes your standup for you to post",
  release: (watch) => `checks ${reposIn(watch.what) || "a repository"}'s open PRs, CI and changelog`,
  issues: (watch) => `brings you new issues by others on ${reposIn(watch.what) || "your repositories"}`,
  requests: (watch) => `starts what you write after ${watch.prefix || "chiefofstaff:"} in your self-DM`,
};
// A ready-made watch in one line: when it runs, and what it does ("Weekdays at 10:15 AM ·
// writes your standup for you to post").
export function watchLine(watch, settings = {}) {
  const kind = watchKind(watch);
  const when = kind === "report"
    ? watch.at ? `Weekdays at ${clockWords(watch.at)}` : "Only on Run now"
    : kind === "record" ? "In work hours" : `Every ${settings.watch_minutes ?? 5} min in work hours`;
  return `${when} · ${DOING[watch.template]?.(watch) || ""}`;
}
// Where a repository goes in a template's words until the owner names it.
export const REPO_PLACEHOLDER = "owner/name";

// How a watch runs: one the owner wrote is a scan; one of a kind only a newer version knows
// ("newer": models.with_kind) runs not at all here.
export function watchKind(watch) {
  if (!watch?.template && Object.keys(watch?.kept || {}).length) return "newer";
  return WATCH_TEMPLATES[watch?.template]?.kind || "scan";
}
// "09:30" as the owner reads it: "9:30 AM".
export function clockWords(at) {
  const [hour, minute] = String(at).split(":").map(Number);
  return `${hour % 12 || 12}:${String(minute).padStart(2, "0")} ${hour < 12 ? "AM" : "PM"}`;
}
// How often a watch runs, in words ("weekdays at 9:30 AM, or Run now" with `lower`).
export function oftenWords(watch, settings = {}, lower = false) {
  const words = oftenPhrase(watch, settings);
  return lower ? words[0].toLowerCase() + words.slice(1) : words;
}
function oftenPhrase(watch, settings) {
  const kind = watchKind(watch);
  if (kind === "report") return watch.at ? `Weekdays at ${clockWords(watch.at)}, or Run now` : "Only when you click Run now";
  if (kind === "record") return "Every few minutes in work hours";
  return `Every ${settings.watch_minutes ?? 5} min in work hours, ${Number(settings.watch_after_hours_minutes ?? 30) > 0 ? `every ${settings.watch_after_hours_minutes ?? 30} after` : "not after hours"}`;
}
