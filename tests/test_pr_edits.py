"""Ordinary worker tools and owner cards with the offline GitHub transport."""

import json
import sys
from types import ModuleType, SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from conftest import Harness, call_tool, settle
from test_round7_split import run, shell
from test_round9_ui import module
from test_round11_pr import spawn
from test_ui_text import run_js

from chiefofstaff import ingress, policy
from chiefofstaff.models import DraftDecision, Settings
from chiefofstaff.store import now

REPO = "example/widget"
HEAD = "work/docs"
URL = f"https://github.com/{REPO}/pull/7"
CREATE = f"gh pr create --repo {REPO} --head {HEAD} --base main --fill"


class Pulls:
    """Only transport is fake. Router, worker, command receipts, cards and database are real."""

    def __init__(self, harness):
        self.login = "writer"
        self.expected_branch = HEAD
        self.user_id = 31
        self.allowed = True
        self.writes = []
        self.fail_after_write = False
        self.fail_comment = False
        self.fail_edit = False
        self.after_edit = None
        self.thread_pr = 7
        self.comments = []
        self.labels = ["old-label"]
        self.reviewers = ["old-reviewer"]
        self.permission = "WRITE"
        self.pull = {
            "number": 7, "node_id": "PR_seven", "html_url": URL, "state": "open",
            "title": "Original", "body": "Original body", "updated_at": "2026-01-02T03:04:05Z",
            "user": {"login": "writer", "id": 31},
            "head": {"ref": HEAD, "repo": {"full_name": REPO}, "sha": "abc"},
            "base": {"ref": "main", "repo": {"full_name": REPO}},
        }  # fmt: skip
        self.listed = [self.pull]
        self.other = harness.runtime.github.raw
        harness.runtime.github.raw = self

    async def __call__(self, *args, payload=None, token=""):
        if args[:2] == ("auth", "status"):
            return json.dumps({"hosts": {"github.com": [
                {"login": self.login, "state": "success", "active": True}
            ]}})  # fmt: skip
        if args[:2] == ("auth", "token"):
            assert args[-1] == self.login
            return "synthetic"
        if args[:2] == ("api", "user"):
            assert token in {"", "synthetic"}
            return json.dumps({"login": self.login, "id": self.user_id})
        if args[:2] == ("api", f"repos/{REPO}"):
            return json.dumps({"full_name": REPO, "default_branch": "main"})
        if args[0] == "api" and args[1].startswith(f"repos/{REPO}/pulls?"):
            assert token == "synthetic"
            query = parse_qs(urlsplit(args[1]).query)
            assert query.get("base", ["main"]) == ["main"]
            assert query["head"] == [f"example:{self.expected_branch}"]
            return json.dumps(self.listed)
        if args[:2] == ("api", f"repos/{REPO}/pulls/comments/17"):
            assert token == "synthetic"
            return json.dumps(
                {
                    "id": 17,
                    "node_id": "thread1",
                    "body": "Please update.",
                    "path": "docs.md",
                    "user": {"login": "reader"},
                    "updated_at": "2026-01-02T03:04:05Z",
                    "pull_request_url": f"https://api.github.com/repos/{REPO}/pulls/{self.thread_pr}",
                }
            )
        if args[0] == "api" and args[1] in {
            f"repos/{REPO}/issues/7/comments",
            f"repos/{REPO}/pulls/7/comments",
            f"repos/{REPO}/pulls/7/comments/17/replies",
        }:
            assert token == "synthetic"
            if "--method=POST" in args:
                body = payload["body"]
                threaded = args[1].endswith("/17/replies")
                self.writes.append({"reply": body} | ({"in_reply_to": 17} if threaded else {}))
                self.comments.append(
                    {
                        "id": 55,
                        "html_url": f"{URL}#issuecomment-55",
                        "body": body,
                        "user": self.pull["user"] | {"login": self.login},
                        "created_at": now(),
                        "in_reply_to_id": 17 if threaded else None,
                    }
                )
                if self.fail_comment:
                    raise RuntimeError("Reply response lost")
                return json.dumps(self.comments[-1])
            return json.dumps(self.comments)
        if args[:2] == ("api", "graphql"):
            assert token == "synthetic"
            p = self.pull
            query, variables = payload["query"], payload["variables"]
            if "label(name:" in query:
                name = variables["value"]
                label = {"id": f"L_{name}", "name": name} if name == "docs" else None
                return json.dumps({"data": {"repository": {"nameWithOwner": REPO, "label": label}}})
            if "user(login:" in query:
                name = variables["value"]
                return json.dumps({"data": {"user": {"id": f"U_{name}", "login": name}}})
            if "addLabelsToLabelable(" in query:
                assert variables["input"] == {"labelableId": p["node_id"], "labelIds": ["L_docs"]}
                self.labels.append("L_docs")
                self.writes.append({"add_labels": ["docs"]})
                return json.dumps(
                    {"data": {"addLabelsToLabelable": {"labelable": {"id": p["node_id"]}}}}
                )
            if "requestReviews(" in query:
                assert variables["input"] == {
                    "pullRequestId": p["node_id"],
                    "userIds": ["U_reader"],
                    "union": True,
                }
                self.reviewers.append("U_reader")
                self.writes.append({"request_reviewers": ["reader"]})
                return json.dumps(
                    {"data": {"requestReviews": {"pullRequest": {"id": p["node_id"]}}}}
                )
            if "mutation" in payload["query"]:
                fields = dict(payload["variables"]["input"])
                assert fields.pop("pullRequestId") == p["node_id"]
                assert self.allowed and set(fields) <= {"title", "body"}
                if self.fail_edit:
                    raise RuntimeError("GitHub refused the edit")
                self.writes.append(fields)
                p.update(fields)
                if self.after_edit:
                    self.after_edit()
                if self.fail_after_write:
                    self.fail_after_write = False
                    raise RuntimeError("Response lost")
                return json.dumps({"data": {"updatePullRequest": {"pullRequest": {
                    "id": p["node_id"], "title": p["title"], "body": p["body"]
                }}}})  # fmt: skip
            assert variables == {"owner": "example", "name": "widget", "number": 7}
            page = {"hasNextPage": False}
            pull = {
                "id": p["node_id"], "number": p["number"], "url": p["html_url"],
                "state": p["state"].upper(), "title": p["title"], "body": p["body"],
                "updatedAt": p["updated_at"], "author": {"login": p["user"]["login"]},
                "headRefOid": p["head"]["sha"], "headRefName": p["head"]["ref"],
                "headRepository": {"nameWithOwner": p["head"]["repo"]["full_name"]},
                "baseRefName": p["base"]["ref"], "viewerCanUpdate": self.allowed,
                "labels": {"nodes": [{"id": i} for i in self.labels], "pageInfo": page},
                "reviewRequests": {"nodes": [{"requestedReviewer": {"id": i}}
                                              for i in self.reviewers], "pageInfo": page},
                "locked": False,
            }  # fmt: skip
            return json.dumps(
                {
                    "data": {
                        "repository": {
                            "nameWithOwner": REPO,
                            "viewerPermission": self.permission,
                            "pullRequest": pull,
                        }
                    }
                }
            )
        return await self.other(*args, payload=payload, token=token)


@pytest.fixture
async def work(harness):
    runtime = await harness.connect()
    worker, task = await spawn(runtime, harness.router_id, "Document setup")
    return runtime, worker, task, Pulls(harness)


@pytest.fixture
def checkout(work, tmp_path):
    runtime, worker, _, _ = work
    checkout = {"remote": REPO, "repo": str(tmp_path), "path": str(tmp_path), "branch": HEAD}
    runtime.update_session(worker, repos=json.dumps([checkout]))


async def edit(work, **fields):
    rt, worker, _, _ = work
    result = await call_tool(rt, "propose_pr_update", worker, repo=REPO, number=7, **fields)
    assert result.result_type == "success", result.text_result_for_llm
    return result.text_result_for_llm


def test_refusal_explains_the_actual_route(tmp_path):
    """0.1.73: a PR's edit is ordinary work and runs (0.1.77: one its tasks opened); a push to the
    default branch waits for the owner's OK, and says the usual way that needs none (a branch of
    its own, gh pr create)."""
    row = {"role": "worker", "cwd": str(tmp_path), "slack": 0}
    ask = SimpleNamespace(kind="shell", full_command_text=f"gh pr edit 7 -R {REPO} --title Summary")
    assert policy.floor_denial(row, ask, [HEAD], prs=[f"{REPO}#7"]) is None
    ask.full_command_text = "git push origin main"
    why = policy.floor_denial(row, ask, [HEAD])
    assert why and "Waiting for the owner's OK" in why and "gh pr create" in why, why
    ask.full_command_text = CREATE
    assert policy.floor_denial(row, ask, [HEAD]) is None


def test_literal_document_uses_file_edit_not_a_shell_exception(tmp_path):
    """A document that names gh's commands is text a heredoc writes, not a command (0.1.73: the
    floor reads commands as the shell runs them); the edit tool writes it too."""
    row = {"role": "worker", "cwd": str(tmp_path), "slack": 0}
    for text in (
        "The command gh pr comment publishes a comment.",
        "Run gh repo delete acme/x --yes to delete it.",
    ):
        # Only the policy reads this string. No command, GitHub or otherwise, is run.
        line = f"cat > notes.md <<'END'\n{text}\nEND"
        assert (
            policy.floor_denial(row, SimpleNamespace(kind="shell", full_command_text=line)) is None
        )
    write = SimpleNamespace(kind="write", file_name="notes.md", content=text)
    assert policy.floor_denial(row, write) is None
    assert policy.permission_denial(row, write) is None


@pytest.mark.usefixtures("checkout")
async def test_successful_create_without_url_links_only_the_exact_match(work, harness):
    rt, worker, task, gh = work
    shell(harness, worker, "create", CREATE, "Pull request created")
    await settle(rt)
    assert URL in rt.task_actions.pr_urls(task)
    await edit(work, title="Proposal")
    assert harness.store.drafts()[0]["kind"] == "pr_edit" and not gh.writes


async def test_plain_create_in_a_fresh_own_checkout_uses_its_real_head(tmp_path, git_repo):
    run("git", "remote", "add", "origin", f"https://github.com/{REPO}.git", cwd=git_repo)
    harness = Harness(tmp_path / "data", Settings(projects=[str(git_repo)]))
    rt = await harness.connect()
    worker, task = await spawn(
        rt, harness.router_id, "Document setup", project=str(git_repo), isolate=True
    )
    gh = Pulls(harness)
    row = rt.store.session(worker)
    gh.expected_branch = run("git", "branch", "--show-current", cwd=row["cwd"]).strip()
    gh.pull["head"]["ref"] = gh.expected_branch
    shell(harness, worker, "plain", "gh pr create --fill", "Created")
    await settle(rt)
    assert rt.task_actions.pr_urls(task) == [URL]
    assert not rt.task_actions.opened_prs(task["id"]) and not gh.writes


async def test_unverified_ownership_dedups_and_owner_edits(work, harness):
    rt, worker, task, gh = work
    await call_tool(rt, "follow_thread", worker, thread=f"github:{REPO}#7")
    rt.task_actions.remember_prs(task["id"], f"I opened {URL}")
    await rt.owner_send(worker, f"Here are the pasted notes: {URL}.")
    await edit(work, title="First proposal")
    await edit(work, body="Second proposal")
    [card] = [d for d in harness.store.drafts() if d["kind"] == "pr_edit"]
    assert not gh.writes
    await rt.drafts.resolve(card["id"], DraftDecision(action="send", pr_text={"title": "Approved"}))
    assert gh.writes == [{"title": "Approved"}]
    assert gh.pull["body"] == "Original body"


async def test_one_preview_renders_the_exact_plan_and_its_editable_text(work):
    rt, _, _, gh = work
    await edit(
        work,
        body="    Code example\n",
        add_labels=["docs"],
        request_reviewers=["reader"],
        reply="Done.",
    )
    [card] = rt.store.drafts()
    shown = run_js(
        module("drafts.js")
        + "window.ResizeObserver = class { observe() {} };\n"
        + f"const nodes = walk(m.draftCard({json.dumps(card)}));\n"
        + """return { fields: nodes.filter(n => n.tag === "textarea").map(n => n.value),
                     actions: nodes.filter(n => n.tag === "button").map(n => n.textContent),
                     words: nodes.map(n => n.textContent).filter(Boolean),
                     href: nodes.find(n => n.tag === "a").attrs.href };"""
    )
    assert shown["fields"] == ["    Code example\n", "Done."]
    assert shown["href"] == URL and shown["actions"].count("Apply plan") == 1
    assert {"Add labels: docs", "Request reviewers: reader"} <= set(shown["words"])
    assert not gh.writes


@pytest.fixture
def shared_mode(monkeypatch):
    """0.1.65 integration port. A fake shared resolver, not another settings implementation."""
    module = ModuleType("chiefofstaff.prwork")
    calls = []

    async def publication(runtime, repo, number, what, *, texts=(), author=None, task_id=""):
        calls.append((repo, number, what, author, task_id, list(texts)))
        return ("automatic", "") if author == "writer" else ("confirm", "not enrolled")

    monkeypatch.setattr(module, "publication", publication, raising=False)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return calls


async def test_automatic_depends_on_shared_pr_mode_not_local_ownership(work, shared_mode):
    rt, _, task, gh = work
    await edit(work, title="New title")
    await edit(work, title="New title")
    await edit(work, body="")
    assert gh.writes == [{"title": "New title"}, {"body": ""}]
    assert not rt.store.drafts()
    assert (REPO, 7, "change", "writer", task["id"], ["New title"]) in shared_mode
    gh.pull["user"]["login"] = "elsewhere"
    await edit(work, body="Proposal only")
    assert len(gh.writes) == 2 and len(rt.store.drafts()) == 1


async def test_card_snapshot_preserves_intervening_changes_and_rechecks_account(work):
    rt, _, _, gh = work
    await edit(work, title="Proposal")
    [card] = rt.store.drafts()
    send = DraftDecision(action="send")
    gh.pull["body"] = "Someone else's newer description"
    with pytest.raises(ValueError, match="changed"):
        await rt.drafts.resolve(card["id"], send)
    gh.pull["body"] = card["target"]["expected"]["body"]
    gh.allowed = False
    with pytest.raises(ValueError, match="permission"):
        await rt.drafts.resolve(card["id"], send)
    gh.allowed, gh.user_id = True, 44
    with pytest.raises(ValueError, match="account"):
        await rt.drafts.resolve(card["id"], send)
    assert not gh.writes


async def test_lost_response_retried_without_second_mutation_or_sticky_grant(work):
    rt, _, _, gh = work
    await edit(work, title="Proposal", body="Proposal body")
    [card] = rt.store.drafts()
    markdown = "    indented Markdown\n"
    send = DraftDecision(action="send", pr_text={"body": markdown})
    gh.fail_after_write = True
    with pytest.raises(RuntimeError, match="Response lost"):
        await rt.drafts.resolve(card["id"], send)
    await rt.drafts.resolve(card["id"], send)
    assert gh.writes == [{"title": "Proposal", "body": markdown}]
    await edit(work, body="Different intent")
    assert len(gh.writes) == 1 and len(rt.store.drafts()) == 1


async def test_lost_response_and_deliberate_revert_never_replays_or_sends_done(work):
    rt, _, _, gh = work
    await edit(work, title="Proposal", reply="Done.")
    [card] = rt.store.drafts()
    gh.fail_after_write = True
    with pytest.raises(RuntimeError, match="Response lost"):
        await rt.drafts.resolve(card["id"], DraftDecision(action="send"))
    gh.pull["title"] = "Original"
    with pytest.raises(ValueError, match="not writing it again"):
        await rt.drafts.resolve(card["id"], DraftDecision(action="send"))
    assert gh.pull["title"] == "Original" and gh.writes == [{"title": "Proposal"}]


@pytest.mark.parametrize("mismatch", ["ambiguous", "author", "fork", "base", "head", "repo"])
@pytest.mark.usefixtures("checkout")
async def test_create_recovery_refuses_nonexact_matches(work, harness, mismatch):
    rt, worker, task, gh = work
    if mismatch == "ambiguous":
        gh.listed.append({**gh.pull, "number": 8, "html_url": URL[:-1] + "8"})
    elif mismatch == "author":
        gh.pull["user"] = {"login": "elsewhere", "id": 32}
    elif mismatch in {"repo", "fork"}:
        gh.pull["base" if mismatch == "repo" else "head"]["repo"]["full_name"] = "example/other"
    else:
        gh.pull[mismatch]["ref"] = "different"
    shell(harness, worker, "create", CREATE, "Pull request created")
    await settle(rt)
    assert rt.task_actions.pr_urls(task) == [] and not gh.writes


async def test_single_owner_confirmation_for_metadata_and_completion_reply(work):
    rt, worker, _, gh = work
    gh.pull["user"] = {"login": "contributor", "id": 722}
    await edit(
        work, title="Summary", add_labels=["docs"], request_reviewers=["reader"], reply="Done."
    )
    [card] = rt.store.drafts()
    assert not gh.writes
    with ingress.through(ingress.PAGE):
        await rt.owner_send(worker, f"Confirm PR plan {card['id']}", typed=True)
    assert gh.writes == [
        {"title": "Summary"},
        {"add_labels": ["docs"]},
        {"request_reviewers": ["reader"]},
        {"reply": "Done."},
    ]
    assert gh.labels == ["old-label", "L_docs"] and gh.reviewers == ["old-reviewer", "U_reader"]
    assert not rt.store.drafts()


async def test_mismatched_metadata_permission_sends_neither_edit_nor_reply(work):
    rt, _, _, gh = work
    await edit(work, body="Different", add_labels=["docs"], reply="Updated.")
    [card] = rt.store.drafts()
    gh.permission = "READ"
    with pytest.raises(ValueError, match="permission"):
        await rt.drafts.resolve(card["id"], DraftDecision(action="send"))
    assert gh.writes == []


async def test_auto_reply_after_success_only_and_retry_never_duplicates(work, shared_mode):
    rt, _, _, gh = work
    gh.fail_comment = True
    result = await call_tool(
        rt, "propose_pr_update", work[1], repo=REPO, number=7, body="Updated", reply="Done."
    )
    assert result.result_type == "failure"
    [card] = rt.store.drafts()
    await rt.drafts.resolve(card["id"], DraftDecision(action="send"))
    assert gh.writes == [{"body": "Updated"}, {"reply": "Done."}]


async def test_edit_refused_never_replies_and_schema_does_not_expose_other_writes(work):
    rt, worker, _, gh = work
    for bad in [{"state": "closed"}, {"base": "next"}, {"grant": True}, {"endpoint": "other"}]:
        result = await call_tool(
            rt, "propose_pr_update", worker, repo=REPO, number=7, title="Proposed", **bad
        )
        assert result.result_type == "failure"
    assert not rt.store.drafts()
    await edit(work, body="Updated", reply="Done.")
    [card] = rt.store.drafts()
    gh.fail_edit = True
    with pytest.raises(RuntimeError, match="refused the edit"):
        await rt.drafts.resolve(card["id"], DraftDecision(action="send"))
    assert not gh.writes


async def test_thread_reply_stays_on_its_pr_and_only_after_edit(work, shared_mode):
    rt, worker, _, gh = work
    gh.thread_pr = 19
    result = await call_tool(
        rt,
        "propose_pr_update",
        worker,
        repo=REPO,
        number=7,
        title="Ready",
        reply="Done.",
        in_reply_to=17,
    )
    assert result.result_type == "failure" and not gh.writes
    gh.thread_pr = 7
    await edit(work, title="Ready", reply="Done.", in_reply_to=17)
    assert gh.writes == [{"title": "Ready"}, {"reply": "Done.", "in_reply_to": 17}]


@pytest.mark.parametrize("confirmation", ["Yes, apply it.", "OK"])
async def test_chat_confirmation_needs_owner_and_exact_visible_plan(work, confirmation):
    rt, worker, _, gh = work
    await edit(work, title="Requested")
    [card] = rt.store.drafts()
    for channel in (ingress.SLACK, ingress.SEND, ingress.AWAY):
        with ingress.through(channel):
            assert (
                await rt.pr_edits.chat(
                    rt.store.session(worker), f"Confirm PR plan {card['id']}", "", ""
                )
                is None
            )
    with ingress.through(ingress.PAGE):
        await rt.owner_send(worker, confirmation, typed=True)
    assert gh.writes == [{"title": "Requested"}]
    await edit(work, title="Later")
    rt.add_message(worker, "notice", "Different question: retry the check?")
    with ingress.through(ingress.PAGE):
        await rt.owner_send(worker, "Yes", typed=True)
    assert gh.writes == [{"title": "Requested"}]


async def test_one_pending_plan_per_pr_even_across_tasks(work):
    rt, _, _, gh = work
    await edit(work, title="Original request")
    [original] = rt.store.drafts()
    worker, task = await spawn(rt, rt.router_id(), "Second request")
    answer = await edit((rt, worker, task, gh), body="Different intent")
    assert original["id"] in answer
    assert rt.store.drafts() == [original] and not gh.writes
    with ingress.through(ingress.PAGE), pytest.raises(ValueError, match="exact pending"):
        await rt.owner_send(worker, f"Confirm PR plan {original['id']}", typed=True)


async def test_preexisting_receipts_and_another_workers_handoff_do_not_enable_auto(work):
    rt, worker, task, gh = work
    rt.task_actions.record_opened(task["id"], [URL])
    rt.store.set(f"handed:github:{REPO}#7", task["id"])
    await edit(work, body="Please check")
    [card] = rt.store.drafts()
    assert not gh.writes
    await rt.drafts.resolve(card["id"], DraftDecision(action="reject"))
    assert not gh.writes and card["session_id"] == worker


async def test_batch_does_not_restore_a_label_removed_between_operations(work):
    rt, _, _, gh = work
    gh.labels.append("L_docs")
    await edit(work, title="Ready", add_labels=["docs"], reply="Done.")
    [card] = rt.store.drafts()
    gh.after_edit = lambda: gh.labels.remove("L_docs")
    with pytest.raises(ValueError, match="removed"):
        await rt.drafts.resolve(card["id"], DraftDecision(action="send"))
    assert gh.writes == [{"title": "Ready"}] and gh.labels == ["old-label"]


async def test_release_integration_with_actual_pr_automation_modes(work, monkeypatch):
    """Runs with simplify-prs; the peeled tag by itself intentionally has no settings resolver."""
    pytest.importorskip("chiefofstaff.prwork")
    rt, _, _, gh = work
    settings = rt.store.settings()
    assert settings.pr_changes == "confirm"
    await edit(work, title="First")
    [card] = rt.store.drafts()
    assert not gh.writes
    await rt.drafts.resolve(card["id"], DraftDecision(action="send"))
    voices = {"writer": False}

    async def participants(repo, number):
        assert repo == REPO and number == 7
        return voices

    monkeypatch.setattr(rt.github, "voices", participants)
    rt.store.save_settings(
        settings.model_copy(update={"pr_changes": "automatic", "proactive": True})
    )
    await edit(work, body="Setup details.", reply="Updated the description.")
    assert gh.writes == [
        {"title": "First"},
        {"body": "Setup details."},
        {"reply": "Updated the description."},
    ]
    assert not rt.store.drafts()
    voices["outsider"] = False
    await edit(work, title="Held")
    [card] = rt.store.drafts()
    assert "outsider" in card["outcome"] and len(gh.writes) == 3
