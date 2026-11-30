// Ready-made watches (watchtemplates.py runs them): what each checks, how often and what it
// does, in plain words. None sends anything in the owner's name.

export const WATCH_TEMPLATES = {
  replies: {
    name: "Replies you owe",
    kind: "scan",
    short: "Slack asks left unanswered for 4 hours, with a draft reply",
    checks: "Slack DMs and mentions that ask you something and that you haven't answered.",
    does: "Drafts a reply in your voice for your OK; one it brought you already is listed as owed. Never sends.",
    needs: "Slack: connected here, or a Slack tool your agent has.",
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
  issues: {
    name: "New issues on your repos",
    kind: "scan",
    gh: true,
    checks: "New issues, and comments on issues, by others on your repositories.",
    does: "Hands each to the Router: a worker looks, and a reply is drafted for your OK. Nothing is posted without it.",
    needs: "gh, signed in, that can read them.",
  },
};
export const TEMPLATE_ORDER = ["replies", "unreviewed", "standup", "release", "issues"];
// Where a repository goes in a template's words until the owner names it.
export const REPO_PLACEHOLDER = "owner/name";

// How a watch runs: one the owner wrote is a scan.
export function watchKind(watch) {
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
