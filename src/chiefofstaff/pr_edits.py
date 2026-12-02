"""One concrete PR update and its optional completion reply, under the owner's PR mode."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import suppress
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from pydantic import BaseModel, ConfigDict, Field

from . import ingress
from .models import DraftDecision
from .policy import Separator, TooComplexError, shell_words
from .store import now
from .workspaces import checkout_git, origin_of

if TYPE_CHECKING:
    from .runtime import Runtime


class PRUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    repo: str = Field(max_length=210, description="Exact GitHub repository, owner/name")
    number: int = Field(strict=True, gt=0, le=2**31 - 1)
    title: str | None = Field(default=None, max_length=256, description="Omit to keep the title")
    body: str | None = Field(default=None, max_length=65536, description="Omit to keep; '' clears")
    add_labels: list[str] = Field(default_factory=list, max_length=10)
    request_reviewers: list[str] = Field(default_factory=list, max_length=10)
    reply: str | None = Field(
        default=None,
        max_length=65536,
        description="Requested PR reply, posted after the changes",
    )
    in_reply_to: int | None = Field(
        default=None,
        strict=True,
        gt=0,
        description="Review-thread root comment id; omit to reply in the PR conversation",
    )


def repository(text: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]*/[a-zA-Z0-9_.-]+", text) or (
        text.rsplit("/", 1)[-1] in {".", ".."}
    ):
        raise ValueError("Name the exact GitHub repository as owner/name.")
    return text.lower()


def fields(values: dict) -> dict:
    if not values.keys() <= {
        "title",
        "body",
        "add_labels",
        "request_reviewers",
        "reply",
        "in_reply_to",
    }:
        raise ValueError("Unsupported PR update field.")
    values = dict(values)
    for key, text in values.items():
        if key == "in_reply_to":
            if type(text) is not int or text <= 0 or "reply" not in values:
                raise ValueError("A review-thread id needs a completion reply.")
            continue
        if key in {"add_labels", "request_reviewers"}:
            if (
                not isinstance(text, list)
                or not 1 <= len(text) <= 10
                or any(
                    not isinstance(s, str)
                    or not s.strip()
                    or len(s) > 50
                    or not s.isprintable()
                    or (
                        key == "request_reviewers"
                        and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]*", s)
                    )
                    for s in text
                )
            ):
                raise ValueError(f"Supply 1 to 10 explicit names for {key}.")
            values[key] = list(dict.fromkeys(text))
            continue
        if not isinstance(text, str) or "\0" in text:
            raise ValueError(f"{key} must be text.")
        if key == "title" and (
            not text.strip()
            or len(text) > 256
            or len(text.splitlines()) != 1
            or "\n" in text
            or "\r" in text
        ):
            raise ValueError("Use a nonempty single-line title of at most 256 characters.")
        if key in {"reply", "body"} and len(text) > 65536:
            raise ValueError(f"{key} is too long.")
        if key == "reply" and not text.strip():
            raise ValueError("The reply is empty.")
    if not values.keys() - {"reply", "in_reply_to"}:
        raise ValueError("Supply the concrete PR change, not only a completion reply.")
    return values


READ = """
query($owner:String!, $name:String!, $number:Int!) {
  repository(owner:$owner, name:$name) {
    nameWithOwner viewerPermission
    pullRequest(number:$number) {
      id number url state title body updatedAt viewerCanUpdate author {login}
      headRefOid headRefName headRepository {nameWithOwner} baseRefName locked
      labels(first:100) {nodes {id name} pageInfo {hasNextPage}}
      reviewRequests(first:100) {
        nodes {requestedReviewer {... on User {id login}}} pageInfo {hasNextPage}
      }
    }
  }
}
"""
UPDATE = """
mutation($input:UpdatePullRequestInput!) {
  updatePullRequest(input:$input) {pullRequest {id title body}}
}
"""
LABEL = """query($owner:String!, $name:String!, $value:String!) {
  repository(owner:$owner,name:$name) { nameWithOwner label(name:$value) {id name} }
}"""
USER = """query($value:String!) {user(login:$value) {id login}}"""
ADD_LABELS = """mutation($input:AddLabelsToLabelableInput!) {
  addLabelsToLabelable(input:$input) {labelable {... on PullRequest {id}}}
}"""
REVIEWERS = """mutation($input:RequestReviewsInput!) {
  requestReviews(input:$input) {pullRequest {id}}
}"""


def create_refs(command: str, cwd: str = "") -> tuple[str, str, str, str] | None:
    """Positive receipt only, not a shell policy. One complete literal create, possibly in an
    explicitly named directory. Never infer a persistent shell's cwd from the worker's title."""
    if "gh pr create" not in command or len(command) > 65536 or re.search(r"[`$\n\r\\]", command):
        return None
    try:
        words = shell_words(command)
        if (
            len(words) > 3
            and words[0] == "cd"
            and Path(words[1]).is_absolute()
            and isinstance(words[2], Separator)
            and words[2] == "&&"
        ):
            cwd, words = words[1], words[3:]
        if words[:3] != ["gh", "pr", "create"] or any(type(w) is not str for w in words):
            return None
        args = iter(words[3:])
        values = {}
        names = {"-R": "--repo", "-H": "--head", "-B": "--base", "-t": "--title",
                 "-b": "--body", "-F": "--body-file"}  # fmt: skip
        for arg in args:
            name, sep, value = arg.partition("=")
            name = names.get(name, name)
            if name in {"--draft", "--fill", "--fill-first", "--fill-verbose"} and not sep:
                continue
            if name not in names.values() or name in values:
                return None
            value = value if sep else next(args)
            if not value or value.startswith("-"):
                return None
            if name in {"--base", "--head"} and not re.fullmatch(r"[a-zA-Z0-9._/-]+", value):
                return None
            values[name] = value
        repo = repository(values["--repo"]) if "--repo" in values else ""
        head = values.get("--head", "")
        if not (repo and head) and not Path(cwd).is_absolute():
            return None
        return repo, head, values.get("--base", ""), cwd
    except (ValueError, StopIteration, TooComplexError):
        return None


class PREdits:
    def __init__(self, runtime: Runtime):
        self.runtime = runtime
        self.store = runtime.store
        self.locks: dict[str, asyncio.Lock] = {}

    def lock(self, label: str) -> asyncio.Lock:
        return self.locks.setdefault(label, asyncio.Lock())

    async def account(self, repo: str, *, active: bool = False) -> tuple[str, int, str, dict]:
        gh = self.runtime.github
        args = ("api", f"repos/{repository(repo)}", "--hostname", "github.com")
        # A plain shell create uses gh's active identity, not CoS's alternate account routing.
        meta = {} if active else json.loads(await gh.gh(*args))
        # The routing read above chose the account. Don't let a mutation retry as another one.
        login = "" if active else self.store.get(f"ghaccount:{repo.split('/')[0]}") or ""
        if not login:
            me = json.loads(await gh.raw("api", "user", "--hostname", "github.com"))
            login = me.get("login") or ""
        token, uid = await gh.bound_user(login)
        if not token or uid <= 0:
            raise ValueError("GitHub did not confirm the acting account.")
        if active:
            meta = json.loads(await gh.raw(*args, token=token))
        if str(meta.get("full_name")).lower() != repo:
            raise ValueError("GitHub did not confirm the requested repository.")
        return login.lower(), uid, token, meta

    async def graphql(self, token: str, query: str, variables: dict) -> dict:
        reply = json.loads(
            await self.runtime.github.raw(
                "api",
                "graphql",
                "--hostname",
                "github.com",
                "--input=-",
                payload={"query": query, "variables": variables},
                token=token,
            )
        )
        if reply.get("errors") or not isinstance(reply.get("data"), dict):
            raise ValueError(
                "GitHub did not confirm the PR operation. Check the PR before retrying."
            )
        return reply["data"]

    async def snapshot(self, repo: str, number: int) -> tuple[dict, str]:
        login, uid, token, _ = await self.account(repo)
        owner, name = repo.split("/")
        data = await self.graphql(token, READ, {"owner": owner, "name": name, "number": number})
        parent = data.get("repository") or {}
        p = parent.get("pullRequest") or {}
        if (
            str(parent.get("nameWithOwner")).lower() != repo
            or p.get("number") != number
            or str(p.get("url")).lower() != f"https://github.com/{repo}/pull/{number}"
            or not p.get("id")
            or not p.get("updatedAt")
            or not p.get("headRefOid")
            or not isinstance(p.get("title"), str)
            or not isinstance(p.get("body"), str)
        ):
            raise ValueError("GitHub did not confirm the exact PR and its current text.")
        labels, reviews = p.get("labels") or {}, p.get("reviewRequests") or {}
        return {
            "login": login,
            "uid": uid,
            "id": p["id"],
            "title": p["title"],
            "body": p["body"],
            "state": p.get("state"),
            "updated": p["updatedAt"],
            "head": p["headRefOid"],
            "branch": p.get("headRefName"),
            "base": p.get("baseRefName"),
            "head_repo": ((p.get("headRepository") or {}).get("nameWithOwner") or "").lower(),
            "author": ((p.get("author") or {}).get("login") or "").lower(),
            "allowed": p.get("viewerCanUpdate") is True,
            "permission": parent.get("viewerPermission"),
            "locked": p.get("locked"),
            "labels": [r["id"] for r in labels.get("nodes") or []],
            "reviewers": [
                (r.get("requestedReviewer") or {}).get("id") for r in reviews.get("nodes") or []
            ],
            "all_labels": (labels.get("pageInfo") or {}).get("hasNextPage") is False,
            "all_reviewers": (reviews.get("pageInfo") or {}).get("hasNextPage") is False,
        }, token

    def worker(self, caller: str, task_id: str, *, on_turn: bool = True):
        row = self.store.session(caller)
        task = self.runtime.tasks.get(task_id)
        if (
            row["role"] != "worker"
            or row["closed_at"]
            or self.runtime.special(row)
            or self.runtime.shepherd.marked(caller)
            or task["session_id"] != caller
            or task["status"] in {"cancelled", "failed"}
            or (on_turn and self.current(caller) != task_id)
        ):
            raise ValueError("This worker cannot update the PR for that task now.")

    def current(self, caller: str) -> str:
        return self.runtime.turn_task(caller) or (self.runtime.tasks.current(caller) or {}).get(
            "id", ""
        )

    async def mode(self, target: dict) -> tuple[str, str]:
        """One mode resolver for PR automation. On 0.1.64 (no resolver) every plan waits."""
        try:
            prwork = import_module(".prwork", __package__)
        except ModuleNotFoundError as exc:
            if exc.name != f"{__package__}.prwork":
                raise
            return "confirm", ""
        if not (publish := getattr(prwork, "publication", None)):
            return "confirm", ""
        edit = target["edit"]
        mode, why = await publish(
            self.runtime,
            target["repo"],
            target["number"],
            "change",
            texts=[edit[k] for k in ("title", "body", "reply") if k in edit]
            + list(edit.get("add_labels", [])),
            author=target["expected"]["author"],
            task_id=target["task_id"],
        )
        if mode == "automatic" and "reply" in edit:
            from .sources.github import posted_text

            if posted_text(self.store, target["label"], edit["reply"]) and not target.get(
                "attempt"
            ):
                return "confirm", "a reply with this text was already attempted on the PR"
            if unpushed := getattr(self.runtime.drafts, "unpushed", None):
                task = self.runtime.tasks.get(target["task_id"])
                if why := await unpushed({"target": target, "session_id": task["session_id"]}):
                    return "confirm", why
        return mode, why

    async def propose(self, caller: str, params: PRUpdate) -> str:
        repo, n = repository(params.repo), params.number
        edit = fields(params.model_dump(exclude_unset=True, exclude={"repo", "number"}))
        task = self.current(caller)
        self.worker(caller, task)
        label = f"{repo}#{n}"
        async with self.lock(label):
            pending = self.store.one(
                "SELECT id FROM drafts WHERE kind='pr_edit' AND status='pending' "
                "AND json_extract(target, '$.label')=?",
                (label,),
            )
            if pending:
                return f"Card {pending['id']} for {label} already awaits the owner, unchanged."
            expected, token = await self.snapshot(repo, n)
            ids = await self.names(repo, token, edit)
            thread = {}
            if comment := edit.get("in_reply_to"):
                thread = await self.runtime.github.review_comment(repo, n, comment, token=token)
            self.worker(caller, task)
            target = {"task_id": task, "repo": repo, "number": n, "label": label,
                      "expected": expected, "edit": edit, "ids": ids}  # fmt: skip
            if thread:
                target.update(in_reply_to=comment, thread=thread)
            mode, why = await self.mode(target)
            for prior in self.store.all(
                "SELECT target FROM drafts WHERE kind='pr_edit' AND status='sent' "
                "AND json_extract(target, '$.task_id')=? AND json_extract(target, '$.label')=? "
                "ORDER BY created_at DESC",
                (task, label),
            ):
                old = json.loads(prior["target"])
                if old["edit"] != edit or any(
                    old["expected"][k] != expected[k] for k in ("id", "uid", "login")
                ):
                    continue
                applied = old.get("confirmed") or old["edit"]
                if all(
                    expected[k] == applied[k] for k in ("title", "body") if k in applied
                ) and all(
                    set(old["ids"][key]) <= set(expected[dest])
                    for key, dest in (("add_labels", "labels"), ("request_reviewers", "reviewers"))
                ):
                    return f"This task's plan for {label} was already applied. Nothing sent again."
                mode, why = "confirm", "a previously applied change no longer holds"
                break
            with self.store.transaction():
                card = self.store.create_draft(caller, "pr_edit", target, f"Update {label}")
                if mode == "automatic":
                    self.store.update_draft(card["id"], status="applying-pr")
            if mode == "automatic":
                try:
                    await self.apply(card, edit, direct=True)
                except asyncio.CancelledError:
                    self.store.update_draft(
                        card["id"],
                        status="pending",
                        outcome="Plan interrupted; inspect it before retrying.",
                    )
                    raise
                except Exception as exc:
                    self.store.update_draft(
                        card["id"], status="pending", outcome=f"Plan stopped: {exc}"
                    )
                    raise
                finally:
                    self.runtime.bus.publish("draft", self.store.draft(card["id"]))
                said = f"Updated {label} as {expected['login']}."
                self.runtime.handled.record(
                    "github-post",
                    said,
                    session_id=caller,
                    ref=card["id"],
                    data={"link": f"https://github.com/{repo}/pull/{n}"},
                )
                self.runtime.drafts.tell_router(card, said, display=said)
                return said
            if why:
                card = self.store.update_draft(card["id"], outcome=f"Not posted for you: {why}.")
            self.runtime.bus.publish("draft", card)
            preview = f"PR update for {label} as {expected['login']}:\n"
            self.runtime.add_message(
                caller,
                "notice",
                preview
                + json.dumps(edit, ensure_ascii=False)
                + f"\nTo apply: Confirm PR plan {card['id']}.",
                {"task_id": task, "pr_plan": card["id"]},
            )
            return f"Plan {card['id']} awaits confirmation. The owner can edit it on the card."

    async def decide(self, card: dict, decision: DraftDecision) -> dict:
        async with self.lock(card["target"]["label"]):
            card = self.store.draft(card["id"])
            if card["status"] != "pending":
                raise ValueError("This edit was already handled.")
            if decision.action == "reject":
                result = self.store.update_draft(card["id"], status="rejected", resolved_at=now())
            elif decision.action == "send":
                content = dict(decision.pr_text)
                edit = card["target"]["edit"]
                if decision.content or content.keys() - edit.keys():
                    raise ValueError("Only the previewed text may be edited on this plan.")
                try:
                    result = await self.apply(
                        card,
                        fields((card["target"].get("confirmed") or edit) | content),
                        direct=False,
                    )
                except (ValueError, RuntimeError) as exc:
                    self.runtime.bus.publish(
                        "draft", self.store.update_draft(card["id"], outcome=str(exc))
                    )
                    raise
            else:
                raise ValueError("Apply this edit or discard it.")
            self.runtime.bus.publish("draft", result)
            return result

    async def names(self, repo: str, token: str, edit: dict) -> dict:
        ids = {}
        owner, name = repo.split("/")
        for key in ("add_labels", "request_reviewers"):
            ids[key] = []
            for value in edit.get(key, []):
                if key == "add_labels":
                    data = await self.graphql(
                        token, LABEL, {"owner": owner, "name": name, "value": value}
                    )
                    found = data.get("repository") or {}
                    item = found.get("label") or {}
                    if str(found.get("nameWithOwner")).lower() != repo or item.get("name") != value:
                        raise ValueError(f"No exact label {value} in {repo}.")
                else:
                    item = (await self.graphql(token, USER, {"value": value})).get("user") or {}
                    if str(item.get("login")).lower() != value.lower():
                        raise ValueError(f"No exact GitHub user {value}.")
                if not item.get("id"):
                    raise ValueError(f"GitHub could not identify {value}.")
                ids[key].append(item["id"])
        return ids

    @staticmethod
    def check_permission(state: dict, edit: dict):
        if (
            state["state"] not in {"OPEN", "CLOSED", "MERGED"}
            or ("request_reviewers" in edit and state["state"] != "OPEN")
            or (edit.keys() & {"title", "body"} and not state["allowed"])
            or (
                "add_labels" in edit
                and state["permission"] not in {"ADMIN", "MAINTAIN", "WRITE", "TRIAGE"}
            )
            or (
                "request_reviewers" in edit
                and state["permission"] not in {"ADMIN", "MAINTAIN", "WRITE"}
            )
            or ("reply" in edit and state["locked"] is not False)
        ):
            raise ValueError("No verified current permission for this plan on the PR.")

    async def apply(self, card: dict, edit: dict, *, direct: bool) -> dict:
        t = card["target"]
        expected, task, label = t["expected"], t["task_id"], t["label"]
        if "confirmed" in t and edit != t["confirmed"]:
            raise ValueError("A write was attempted: retry the exact confirmed plan.")
        text = {k: v for k, v in edit.items() if k in {"title", "body"}}
        done = t.setdefault("done", [])
        steps = (["text"] if text else []) + [
            k for k in ("add_labels", "request_reviewers", "reply") if k in edit
        ]
        for step in steps:
            if step in done:
                continue
            settings = self.store.settings()
            if direct and (await self.mode(t))[0] != "automatic":
                raise ValueError("The PR automation mode changed. Review the remaining plan.")
            state, token = await self.snapshot(t["repo"], t["number"])
            if any(state[k] != expected[k] for k in ("id", "uid", "login")):
                raise ValueError("The account or PR identity changed. Discard and propose again.")
            if any(
                state[k] != expected[k]
                for k in ("state", "head", "branch", "head_repo", "base", "author")
            ):
                raise ValueError("The PR changed. Check what already ran and propose again.")
            if not done and not t.get("attempt") and state["updated"] != expected["updated"]:
                raise ValueError("The PR changed since preview. Discard and propose again.")
            self.check_permission(state, edit)
            intended = {k: expected[k] for k in ("title", "body")}
            if "text" in done:
                intended.update(text)
            inflight = t.get("attempt") == step
            completed_text = (
                inflight
                and step == "text"
                and all(state[k] == v for k, v in (intended | text).items())
            )
            if inflight and step == "text" and not completed_text:
                # The old value might be a deliberate revert of a write whose response was lost.
                raise ValueError(
                    "Earlier edit not confirmed. Inspect the PR; not writing it again."
                )
            if not completed_text and any(state[k] != v for k, v in intended.items()):
                raise ValueError("The PR text changed. Check what already ran and propose again.")
            ids = t["ids"]
            if any(
                not set(ids[key]) <= set(state[dest])
                for key, dest in (("add_labels", "labels"), ("request_reviewers", "reviewers"))
                if key in done
            ):
                raise ValueError("An applied change no longer holds; the reply was not posted.")
            query, args = "", {}
            if step == "text":
                if any(state[k] != v for k, v in text.items()):
                    query, args = UPDATE, {"pullRequestId": state["id"], **text}
            elif step in {"add_labels", "request_reviewers"}:
                labels = step == "add_labels"
                dest = "labels" if labels else "reviewers"
                if not state[f"all_{dest}"]:
                    raise ValueError(f"Cannot verify all current {dest}.")
                missing = [v for v in ids[step] if v not in state[dest]]
                if set(missing) & set(expected[dest]):
                    raise ValueError(f"Requested {dest} were removed after preview. Propose again.")
                if missing:
                    if inflight:
                        raise ValueError(
                            "An earlier request has an unknown outcome; inspect the PR first."
                        )
                    if await self.names(t["repo"], token, {step: edit[step]}) != {
                        "add_labels": ids[step] if labels else [],
                        "request_reviewers": [] if labels else ids[step],
                    }:
                        raise ValueError("A named label or reviewer changed. Propose again.")
                    query, args = (
                        (ADD_LABELS, {"labelableId": state["id"], "labelIds": missing})
                        if labels
                        else (
                            REVIEWERS,
                            {"pullRequestId": state["id"], "userIds": missing, "union": True},
                        )
                    )
            else:
                github = self.runtime.github
                comment = t.get("in_reply_to")
                if (
                    comment
                    and await github.review_comment(t["repo"], t["number"], comment, token=token)
                    != t["thread"]
                ):
                    raise ValueError("The review comment changed. The reply was not posted.")
                if inflight:
                    since = t["reply_since"]
                    if comment:
                        found = await github.find_reply(
                            t, edit["reply"], since=since, token=token, authors=[state["login"]]
                        )
                    else:
                        found = await github.find_conversation_reply(
                            t, edit["reply"], since, token=token, author=state["login"]
                        )
                    if not found:
                        raise ValueError(
                            "Reply delivery is uncertain. Check the PR; not reposting."
                        )
                else:
                    query = "reply"
                    t["reply_since"] = now()
            self.worker(card["session_id"], task, on_turn=direct)
            if direct and self.store.settings() != settings:
                raise ValueError("Settings changed while checking the PR. Review the plan.")
            if query:
                t.update(confirmed=edit, attempt=step)
                self.store.update_draft_target(card["id"], t)
                data = {} if query == "reply" else await self.graphql(token, query, {"input": args})
                if query == "reply":
                    github = self.runtime.github
                    send = (
                        github.publish_reply
                        if t.get("in_reply_to")
                        else github.publish_conversation_reply
                    )
                    await send(t, edit["reply"], token=token)
                    ok = True
                elif query == UPDATE:
                    p = (data.get("updatePullRequest") or {}).get("pullRequest") or {}
                    ok = p.get("id") == state["id"] and all(p.get(k) == v for k, v in text.items())
                else:
                    parent, child = (
                        ("addLabelsToLabelable", "labelable")
                        if query == ADD_LABELS
                        else ("requestReviews", "pullRequest")
                    )
                    ok = ((data.get(parent) or {}).get(child) or {}).get("id") == state["id"]
                if not ok:
                    raise ValueError(
                        "GitHub did not confirm the requested operation. Check the PR."
                    )
            done.append(step)
            t["confirmed"] = edit
            t.pop("attempt", None)
            self.store.update_draft_target(card["id"], t)
        return self.store.update_draft(
            card["id"],
            status="sent",
            resolved_at=now(),
            outcome=f"Applied to {label} as {expected['login']}.",
        )

    async def chat(self, row: dict, text: str, task_id: str, client_id: str) -> dict | None:
        if ingress.current() != ingress.PAGE:
            return None
        match = re.fullmatch(
            r"(?:confirm|apply) (?:the )?PR (?:plan|update)(?: (d[0-9a-f]{8}))?[.!]?",
            text.strip(),
            re.IGNORECASE,
        )
        yes = re.fullmatch(
            r"(?:(?:yes|ok(?:ay)?)(?:,? apply it)?|go ahead|apply it)[.!]?",
            text.strip(),
            re.IGNORECASE,
        )
        if not match and not yes:
            return None
        named = match[1].lower() if match and match[1] else ""
        cards = [
            c
            for c in self.store.drafts()
            if c["kind"] == "pr_edit"
            and (
                row["role"] == "router"
                or (
                    c["session_id"] == row["id"]
                    and (not task_id or c["target"]["task_id"] == task_id)
                )
            )
            and (not named or c["id"] == named)
        ]
        if len(cards) != 1:
            if yes:
                return None
            raise ValueError("Name the exact pending PR plan shown on the card.")
        card = cards[0]
        if not named:
            last = self.store.one(
                "SELECT meta FROM messages WHERE session_id=? ORDER BY id DESC", (row["id"],)
            )
            if not last or json.loads(last["meta"] or "{}").get("pr_plan") != card["id"]:
                if yes:
                    return None
                raise ValueError("Confirm the plan by its card id so the exact preview is clear.")
        result = await self.runtime.drafts.resolve(card["id"], DraftDecision(action="send"))
        message = self.runtime.add_message(
            row["id"], "owner", text, {"pr_confirmed": card["id"], "client_id": client_id}
        )
        self.runtime.add_message(row["id"], "notice", result["outcome"])
        return message

    async def recover(self, caller: str, task: str, refs: tuple[str, str, str, str]):
        from .task_actions import GITHUB_REMOTE

        repo, branch, base, cwd = refs
        matches = []
        for c in self.runtime.workspaces.checkouts(self.store.session(caller)):
            if c.get("shared") or not c.get("branch") or not c.get("repo"):
                continue
            if (
                not (repo and branch)
                and cwd
                and Path(cwd) not in [Path(p) for p in (c.get("path"), c.get("worktree")) if p]
            ):
                continue
            if branch and c["branch"] != branch:
                continue
            origin = origin_of(c)
            if not origin and c.get("worktree"):
                with suppress(ValueError):
                    origin = (
                        await checkout_git(c, c["repo"], "config", "--get", "remote.origin.url")
                    ).strip()
            match = GITHUB_REMOTE.fullmatch(origin)
            if not match or (repo and match[1].lower() != repo):
                continue
            if not branch:
                # Its shell explicitly used this checkout. Has it actually stayed on the branch
                # CoS made for it? The checkout record by itself is not evidence that it has.
                try:
                    actual = (await checkout_git(c, cwd, "symbolic-ref", "--short", "HEAD")).strip()
                except ValueError:
                    continue
                if actual != c["branch"]:
                    continue
            matches.append((match[1].lower(), c["branch"]))
        if len(matches) == 1:
            repo, branch = matches[0]
            with suppress(RuntimeError, ValueError):
                account = await self.account(repo, active=True)
                if url := await self.lookup(repo, branch, base, account):
                    self.runtime.task_actions.remember_prs(task, url)
                    self.runtime.task_actions.publish(self.runtime.tasks.get(task))
                    return
        self.runtime.add_message(
            caller,
            "notice",
            "PR creation reported success, but no exact PR could be verified. "
            "Check the PR number rather than creating another. A known PR can still be updated "
            "by repository and number.",
            {"task_id": task},
        )

    async def lookup(
        self,
        repo: str,
        head: str,
        base: str,
        account: tuple[str, int, str, dict] | None = None,
        *,
        before: bool = False,
    ) -> str:
        """Link only: not evidence that the worker opened a pre-existing PR."""
        login, uid, token, meta = account or await self.account(repo)
        expected_base = base or meta.get("default_branch") or ""
        if not expected_base:
            return ""
        query = urlencode(
            {
                "head": f"{repo.split('/')[0]}:{head}",
                **({"base": base} if base else {}),
                "state": "open",
                "per_page": 2,
            }
        )
        rows = json.loads(
            await self.runtime.github.raw(
                "api",
                f"repos/{repo}/pulls?{query}",
                "--hostname",
                "github.com",
                token=token,
            )
        )
        if not isinstance(rows, list) or len(rows) != 1:
            if before and rows != []:
                raise ValueError("GitHub did not confirm one exact open PR for this branch.")
            return ""
        p = rows[0]
        n = p.get("number")
        url = f"https://github.com/{repo}/pull/{n}"
        if not (
            type(n) is int
            and n > 0
            and str(p.get("html_url")).lower() == url
            and p.get("state") == "open"
            and (p.get("user") or {}).get("id") == uid
            and str((p.get("user") or {}).get("login")).lower() == login
            and all(
                (p.get(k) or {}).get("ref") == ref
                and str((p[k].get("repo") or {}).get("full_name")).lower() == repo
                for k, ref in [("head", head), ("base", expected_base)]
            )
        ):
            if before:
                raise ValueError("An existing PR does not match the branch and acting account.")
            return ""
        return url
