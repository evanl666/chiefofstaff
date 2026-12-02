"""Expected edits to the *baseline*, never learned from the candidate's capture.

The scripted scenario has no PRs, Jira tickets or delegated Slack thread. Launch
changes what is offered, not the workers' tool calls or what actually got sent.
"""

# Exact DOM and prompt text includes long lines and typographic punctuation.
# ruff: noqa: E501, RUF001

import ast
import re
import sqlite3
from copy import deepcopy
from functools import cache

BASE = "v0.1.64"
BASE_COMMIT = "e502a5f5900091d6ba5308723ef4f0ddbf4ec523"

OLD_EMPTY = "No PRs, docs or flows yet."
NEW_EMPTY = "No PRs, documents, flows or Jira tickets yet."
ARTIFACT_REGION = '''details#tasks-artifacts.panel-section.area [open :open]
  summary [data-tip="What your tasks delivered (PRs they opened, pushed to or reviewed, docs they wrote, flows they ran), with where each stands now: a PR as GitHub has it, the rest as its worker last said"]
    h2.title "Artifacts"
    span.count
  div.items
  p.empty-hint "No PRs, docs or flows yet."'''
ARTIFACT_TABLE = '''details#tasks-artifacts.panel-section.area [open :open]
  summary [data-tip="PRs, documents and runs from your tasks, plus the Jira tickets they work on."]
    h2.title "Artifacts"
    span.count
  div.artifact-filters [aria-label="Filter artifacts" hidden role="group"]
    select [aria-label="Item type" data-filter="kind" :value=""]
      option [value] "All types"
      option [value="PR"] "PR"
      option [value="Doc"] "Document"
      option [value="Flow"] "Flow"
      option [value="Ticket"] "Jira ticket"
    select [aria-label="Status" data-filter="status" data-options="[]" :value=""]
      option [value] "All statuses"
    select [aria-label="PR ownership" data-filter="owner" :value=""]
      option [value] "All PR owners"
      option [value="mine"] "My PRs"
      option [value="other"] "Others’ PRs"
      option [value="reviewed"] "Others’ PRs I reviewed"
      option [value="unknown"] "Owner unknown"
    button.link [hidden type="button"] "Clear filters"
  div.items
    table.artifact-table [aria-label="Artifacts" hidden]
      thead
        tr
          th.type-col [scope="col"] "Type"
          th [scope="col"] "Item"
          th.status-col [scope="col"] "Status"
          th.action-col [scope="col"]
            span.visually-hidden "Actions"
      tbody
  p.empty-hint "No PRs, documents, flows or Jira tickets yet."'''


def once(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f"Expected one baseline anchor: {old!r}")
    return text.replace(old, new, 1)


def expected_dom(doms):
    def indented(block):
        return "\n".join("          " + line for line in block.splitlines())

    return {
        view: once(text, indented(ARTIFACT_REGION), indented(ARTIFACT_TABLE))
        if re.fullmatch(r"home-(800|1024|1280|1440)", view)
        else text
        for view, text in doms.items()
    }


ACK_OLD = """  there (the owner approves it, or it goes out at once when they let it). Pass `ack` with the
  task: a few words, in the thread's language, that Chief of Staff posts there at once (what
  will happen: "Got it: asking you the port, then the log level."). In a thread others are in,
  it goes out as the owner's own words: say it as they would. Its thread is then the owner's"""
ACK_NEW = """  there (anything to others waits for the owner's OK; in their own thread, it goes out at once
  when they let it). Pass `ack` with the task: a few words, in the thread's language, that
  Chief of Staff posts there (what will happen: "Got it: asking you the port, then the log
  level."). In a thread others are in, it is the owner's own words and waits on a card for their
  OK like any reply to others: say it as they would. Its thread is then the owner's"""
CHECK_OLD = (
    "  say you cannot watch something. A message to a worker in a long step (a query, a build, a"
)
CHECK_NEW = """  say you cannot watch something. Workers also check back at a set time (check_back, up to a
  week ahead): for "look again tomorrow at 9:15", have a worker set one; it is woken then.
  A message to a worker in a long step (a query, a build, a"""
WORKER_RULE = """- For requested changes to an existing PR's title, description, labels or reviewers, use
  propose_pr_update with the exact repository and PR number. Include any requested completion
  reply in that plan; never separately post that it is done. A chat confirmation can authorize
  the plan, never the shell command. For literal documentation, use your agent's file edit tool
  in your writable checkout; do not try to get a refused shell command through."""
PR_RULE = (
    "- Pull requests is on: Chief of Staff keeps the owner's own PRs moving (failing CI and "
    "review comments are fixed in their worker, and Chief of Staff itself publishes each fix "
    "with its replies as the owner chose; workers never publish them). When the owner asks you "
    "to keep one of their PRs moving, pass it as shepherd (owner/repo#n) on spawn_worker or "
    "message_session. Its attempts and plans are never yours to report or act on."
)
SHEPHERD_ARG = {
    "default": "",
    "title": "Shepherd",
    "type": "string",
    "description": "A PR of the owner's to keep moving (owner/repo#n), when they ask for "
    "that: its failing CI and review comments are then fixed in this worker, and Chief of "
    "Staff publishes the fix as the owner chose",
}


@cache
def baseline_literal(git, module, name):
    """Unchanged opt-in contracts from the pinned *released* source; execute no product code."""
    source = git("show", f"{BASE_COMMIT}:src/chiefofstaff/{module}.py")
    body = ast.parse(source).body
    if "." in name:
        owner, name = name.split(".")
        (body,) = (n.body for n in body if isinstance(n, ast.ClassDef) and n.name == owner)
    (node,) = (
        n
        for n in body
        if isinstance(n, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == name for t in n.targets)
    )
    return ast.literal_eval(node.value)


@cache
def schema(git, module, name):
    db = sqlite3.connect(":memory:")
    try:
        db.executescript(baseline_literal(git, module, name))
        return dict(db.execute("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL"))
    finally:
        db.close()


def nullable(title, description, **field):
    return {
        "title": title,
        "description": description,
        "default": None,
        "anyOf": [field, {"type": "null"}],
    }


PR_TOOL = {
    "name": "propose_pr_update",
    "description": "Apply or preview a concrete PR metadata update under the owner's PR mode. "
    "Include any requested completion reply; it is posted only after success.",
    "parameters": {
        "title": "PRUpdate",
        "type": "object",
        "additionalProperties": False,
        "required": ["repo", "number"],
        "properties": {
            "repo": {
                "description": "Exact GitHub repository, owner/name",
                "maxLength": 210,
                "title": "Repo",
                "type": "string",
            },
            "number": {
                "title": "Number",
                "type": "integer",
                "exclusiveMinimum": 0,
                "maximum": 2**31 - 1,
            },
            "title": nullable("Title", "Omit to keep the title", type="string", maxLength=256),
            "body": nullable("Body", "Omit to keep; '' clears", type="string", maxLength=65536),
            **{
                name: {"items": {"type": "string"}, "maxItems": 10, "title": title, "type": "array"}
                for name, title in [
                    ("add_labels", "Add Labels"),
                    ("request_reviewers", "Request Reviewers"),
                ]
            },
            "reply": nullable(
                "Reply",
                "Requested PR reply, posted after the changes",
                type="string",
                maxLength=65536,
            ),
            "in_reply_to": nullable(
                "In Reply To",
                "Review-thread root comment id; omit to reply in the PR conversation",
                type="integer",
                exclusiveMinimum=0,
            ),
        },
    },
}
AUTOPILOT_TOOL = {
    "name": "autopilot_log",
    "description": "What Autopilot did, from its record: each entry "
    "(when, what, why, its link), newest last, with counts. The only source for what Autopilot did.",
    "parameters": {
        "title": "AutopilotLog",
        "type": "object",
        "properties": {
            k: {"title": k.title(), "type": "string", "default": "", "description": desc}
            for k, desc in [
                ("since", "ISO time or date to start from (default: a day)"),
                ("until", "ISO time or date to end at (default: now)"),
                (
                    "kind",
                    "Only these: answered, decided, accepted, released, nudged, parked, "
                    "not-done, after, started, ended (comma separated)",
                ),
            ]
        },
    },
}


def expected_options(role, options, upgrade, gains, git):
    tools = options["tools"]
    named = {t["name"]: t for t in tools}
    msg = options["system_message"]
    if upgrade and role in {"worker", "slack"}:
        artifacts = named["report"]["parameters"]["properties"]["artifacts"]
        artifacts["description"] = once(
            artifacts["description"],
            "each with a short name and its status now; whenever",
            "or a Jira issue it worked on (its /browse/KEY-123 link). Give its name and known status whenever",
        )
        item = artifacts["items"]
        if item["required"] != ["url", "name", "status"]:
            raise ValueError("Unexpected v0.1.64 report artifact requirements")
        item["required"] = ["url"]
        for key in ("name", "status"):
            item["properties"][key]["default"] = ""
        item["properties"]["status"]["description"] += (
            "; a Jira ticket's actual status if known, otherwise leave empty"
        )
    if upgrade and role == "worker":
        anchor = "- Never merge PRs, force-push, push to the default branch,"
        msg["content"] = once(msg["content"], anchor, WORKER_RULE + "\n" + anchor)
        reference = named["draft_github_review"]
        tools.insert(tools.index(reference) + 1, {**reference, **deepcopy(PR_TOOL)})
        options["tool_search"]["defer_threshold"] += 1
    if role != "router":
        return
    text = msg["content"]
    if upgrade:
        text = once(once(text, ACK_OLD, ACK_NEW), CHECK_OLD, CHECK_NEW)
        ack = named["spawn_worker"]["parameters"]["properties"]["ack"]
        ack["description"] = once(
            ack["description"],
            "in its thread at once,",
            "in its thread (at once in the owner's "
            "own thread; in one others are in, after the owner's OK on its card),",
        )
    if "proactive" in gains:
        for name in ("spawn_worker", "message_session"):
            named[name]["parameters"]["properties"]["shepherd"] = dict(SHEPHERD_ARG)
    if "autopilot" in gains:
        tools.append({**named["read_team_thread"], **deepcopy(AUTOPILOT_TOOL)})
        options["available_tools"].append("autopilot_log")
        options["tool_search"]["defer_threshold"] += 1
    # Rules are inserted in this order, before later rules already present (Codex setup).
    for key, rule, later in (
        ("proactive", PR_RULE, ('- from="capture"', "- Workers can run on ", "- Autopilot can ")),
        (
            "send_to_chief",
            lambda: baseline_literal(git, "prompts", "SEND_RULE"),
            ("- Workers can run on ", "- Autopilot can "),
        ),
        ("autopilot", lambda: baseline_literal(git, "prompts", "AUTOPILOT_RULE"), ()),
    ):
        if key in gains:
            anchor = next(
                line
                for line in text.splitlines()
                if line.startswith((*later, "</chiefofstaff_role>"))
            )
            text = once(
                text, "\n" + anchor, "\n" + (rule() if callable(rule) else rule) + "\n" + anchor
            )
    msg["content"] = text


EMPTY_TABLES = {
    "actions": {},
    "ledger_events": [],
    "pr_claims": {},
    "shepherd_steps": {},
    "verdicts": [],
}
PR_SETTINGS = {"pr_changes": "confirm", "pr_reviews": "confirm", "pr_review_repos": []}


def pr_state():
    return {
        "on": True,
        "prepared": {"rows": [], "more": 0, "all": [], "read": 0, "followups": []},
        "steps_here": "This computer has no sandbox, so Chief of Staff can't prepare fixes here.",
        "spent": {"settled": 0, "reserved": 0, "clicked": 0, "started": 0.0, "cap": 100.0},
    }


def expected_data(before, *, upgrade, settings, action, git):
    """Mutate a copy of the baseline using *requested* settings, not observed candidate values."""
    expected = deepcopy(before)
    old = before["steps"]["boot"]["api"]["/api/state"]["settings"]
    changes = {k: v for k, v in settings.items() if old.get(k) != v}
    if upgrade:
        changes.update({k: settings.get(k, v) for k, v in PR_SETTINGS.items() if k not in old})
        if "proactive" not in settings and not old["proactive"]:
            changes["proactive"] = True  # New, not a migrated or previously-used data store.
    gains = {key for key, value in changes.items() if value is True and old.get(key) is False}
    repos = changes.get("pr_review_repos", []) if "proactive" in gains else []
    agent = {"agents_drained": "codex", "claude_drained": "claude"}.get(action)
    for step, snap in expected["steps"].items():
        state, db = snap["api"]["/api/state"], snap["db"]
        state["settings"].update(changes)
        db["settings"]["1"]["value"].update(changes)
        if upgrade:
            db["kv"]["pullrequests:upgraded"] = {"value": "<T+0m>"}
        if "proactive" in gains:
            state["shepherd"] = pr_state()
            db.update(EMPTY_TABLES)
            db["_schema"].update(schema(git, "control", "TABLES"))
            if step in {"tick", "page"}:
                db["kv"]["proactive:pruned"] = {"value": "2026-11-10"}
                db["kv"]["prwork:read"] = {"value": "<T+79m>.0"}
                for repo in repos:
                    db["kv"][f"prwatch:{repo}"] = {"value": "<T+79m>"}
        if "autopilot" in gains:
            state["autopilot"] = {
                "run": None,
                "spent": 0.0,
                "record": False,
                "morning": "09:00",
                "deciding": [],
                "set_aside": {},
            }
            if step == "page":
                snap["bus"]["state"] += 1
        if "other_sessions" in gains and step == "page":
            snap["bus"]["others"] = "some"
        if agent:
            db["kv"][f"agentoffer:{agent}"] = {"value": "settings"}
            db["kv"]["agents"] = {"value": {agent: {"enabled": False}, "new_workers": "copilot"}}
            db["_schema"].update(schema(git, "store", "Store.AGENT_USAGE"))
            db["agent_usage"] = []
            if agent == "claude":
                db["kv"]["claudesetup:<install-1>"] = {
                    "value": {"ok": None, "tries": 1, "at": "<T+0m>"}
                }
            if step == "boot":
                (router,) = (s for s in state["sessions"] if s["role"] == "router")
                router["live"] = snap["api"][f"/api/sessions/{router['id']}"]["live"] = False
            else:
                snap["bus"]["session"] += 1
    if "other_sessions" in gains:
        expected["page"]["requests"] = sorted([*expected["page"]["requests"], "GET /api/others"])
    if "proactive" in gains:
        expected["gh"] = sorted(
            [
                *expected["gh"],
                *(["auth status --json hosts"] * (2 + bool(repos))),
                *(f"api repos/{repo}/pulls?state=open&per_page=30" for repo in repos),
            ]
        )
    fields = expected["page"]["settings"]["fields"]
    if upgrade:
        del fields["fork_busy"]
    if "autopilot" in gains:
        fields.update(
            autopilot_credits="input:number:100",
            autopilot_scope="select:select-one:all",
            autopilot_repos="textarea:textarea:",
        )
    for key, value in changes.items():
        if key in {"pr_changes", "pr_reviews"}:
            fields[key] = "select:select-one:" + value
        elif key == "pr_review_repos":
            fields[key] = "textarea:textarea:" + "\n".join(value)
        elif key in fields and isinstance(value, bool):
            fields[key] = "input:checkbox:" + str(value).lower()
        if key in expected["page"]["settings"]["sent"] or key in PR_SETTINGS:
            expected["page"]["settings"]["sent"][key] = value
    sessions = expected["backend"]["sessions"]
    for name, opens in sessions.items():
        for opened in opens:
            expected_options(name.partition(":")[0], opened["options"], upgrade, gains, git)
    if agent:
        router = sessions["router:Router"]
        router.append({**deepcopy(router[0]), "call": "resume", "name": "", "step": "ask"})
    return expected


def install_identity(data):
    """Only for the explicit enable/disable Claude action. The 16-hex hash identifies the
    version + reason + Python environment or side-install path. Preserve distinct identities
    and their lifetime and payload, not a digest of a different ephemeral install path."""
    data = deepcopy(data)
    identities = {}
    for snap in data["steps"].values():
        kv = snap["db"]["kv"]
        for key in list(kv):
            if key.startswith("claudesetup:<install-"):
                raise ValueError(f"Unexpected literal setup key: {key}")
            if re.fullmatch(r"claudesetup:[0-9a-f]{16}", key):
                alias = identities.setdefault(key, f"claudesetup:<install-{len(identities) + 1}>")
                if alias in kv:
                    raise ValueError(f"Unexpected setup key collision: {alias}")
                kv[alias] = kv.pop(key)
    return data
