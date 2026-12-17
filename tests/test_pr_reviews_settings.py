"""Reviews of others' PRs in one place (0.1.75; Settings → General → Pull requests): settings an
earlier version saved, GitHub reviews (Connections) and Also review others' PRs in, carried into
one list and a choice of When your review is requested or Every new PR, never reviewing more than
before nor posting more by itself, and saying once what changed; saved so that 0.1.74 reads them
as it understood them; the old fields from an older page or script, saved as before or refused
in words."""

import json

import pytest
from conftest import Harness
from test_web import ORIGIN, app_client, sign_in  # noqa: F401 (app_client: a fixture)

from chiefofstaff.models import AS_SAVED, Settings


def earlier(store, **values) -> dict:
    """Settings as 0.1.74 saved them (no pr_review_scope, no pr_review_list)."""
    saved = json.loads(Settings().model_dump_json(context={"stored": True}))
    for key in ("pr_review_scope", "pr_review_list"):
        saved.pop(key, None)
    saved |= {"github_enabled": False, "github_repos": [], "pr_review_repos": [],
              "pr_reviews": "confirm", "proactive": True}  # fmt: skip
    saved |= values
    store.execute("INSERT OR REPLACE INTO settings VALUES (1, ?)", (json.dumps(saved),))
    store.cached = None
    return saved


MIGRATION = {
    # The owner's own: GitHub reviews off with none listed, Pull requests on, no review list.
    "owner": ({}, ([], "requested", "confirm"), ""),
    "lists equal": (
        {
            "github_enabled": True,
            "github_repos": ["acme/web"],
            "pr_review_repos": ["acme/web"],
            "pr_reviews": "automatic",
        },
        (["acme/web"], "every", "automatic"),
        "acme/web was in both lists, so each PR there now gets one review, not two.",
    ),
    "lists differ": (
        {
            "github_enabled": True,
            "github_repos": ["acme/app"],
            "pr_review_repos": ["acme/web"],
            "pr_reviews": "automatic",
        },
        (["acme/web", "acme/app"], "requested", "confirm"),
        "New PRs in acme/web are no longer reviewed for being new. Reviews wait for your OK now. "
        "As in 0.1.74, a review request in acme/web starts no review by itself. Choose Review "
        "requests there too, under the list, to have them reviewed. Adding or removing a "
        "repository, or choosing Every new PR, also ends this.",
    ),
    "github reviews in fewer repositories": (
        {
            "github_enabled": True,
            "github_repos": ["acme/web"],
            "pr_review_repos": ["acme/web", "acme/api"],
            "pr_reviews": "automatic",
        },
        (["acme/web", "acme/api"], "every", "automatic"),
        "acme/web was in both lists, so each PR there now gets one review, not two. As in 0.1.74, "
        "a review request in acme/api starts no review by itself; Every new PR still reviews new "
        "PRs and new commits there. Choose Review requests there too, under the list, to have "
        "them reviewed as well. Adding or removing a repository also ends this, as does choosing "
        "When your review is requested, which then reviews only the PRs where your review is "
        "requested.",
    ),
    "github reviews only": (
        {"github_enabled": True, "github_repos": ["acme/app"]},
        (["acme/app"], "requested", "confirm"),
        "review requests in acme/app are reviewed under Pull requests now, one worker per PR.",
    ),
    "github reviews only, pull requests off": (
        {"github_enabled": True, "github_repos": ["acme/app"], "proactive": False},
        (["acme/app"], "requested", "confirm"),
        "Review requests in acme/app aren't reviewed now: GitHub reviews moved under Pull "
        "requests, which is off.",
    ),
    "review list only": (
        {"pr_review_repos": ["acme/web"], "pr_reviews": "automatic"},
        (["acme/web"], "every", "automatic"),
        "As in 0.1.74, a review request in acme/web starts no review by itself; Every new PR "
        "still reviews new PRs and new commits there. Choose Review requests there too, under the "
        "list, to have them reviewed as well. Adding or removing a repository also ends this, as "
        "does choosing When your review is requested, which then reviews only the PRs where your "
        "review is requested.",
    ),
    "github reviews listed, off": (
        {"github_repos": ["acme/app"]},
        ([], "requested", "confirm"),
        "Your GitHub reviews list (acme/app; watching was off) wasn't carried over.",
    ),
}


@pytest.mark.parametrize("case", list(MIGRATION))
async def test_an_upgrade_carries_both_lists_into_one(tmp_path, case):
    values, carried, notice = MIGRATION[case]
    harness = Harness(tmp_path / "data")
    saved = earlier(harness.store, **values)
    settings = harness.store.settings()
    assert (settings.pr_review_repos, settings.pr_review_scope, settings.pr_reviews) == carried
    assert settings.proactive is values.get("proactive", True), "never changed"
    runtime = await harness.connect()
    runtime.shepherd.upgrade_reviews(saved)
    runtime.shepherd.tell_reviews_moved()
    said = [
        m["text"] for m in harness.store.messages(harness.router_id)
        if m["text"].endswith("Settings → General → Pull requests.")
    ]  # fmt: skip
    assert len(said) == (1 if notice else 0) and all(notice in text for text in said), said
    stored = json.loads(harness.store.one("SELECT value FROM settings WHERE id=1")["value"])
    assert stored["pr_review_scope"] == carried[1], "saved as carried, once"
    runtime.shepherd.upgrade_reviews()
    runtime.shepherd.tell_reviews_moved()
    again = harness.store.messages(harness.router_id)
    assert len([m for m in again if m["text"] in said]) == len(said)


def test_settings_saved_now_read_the_same_here_and_in_0_1_74():
    """0.1.74 forbids fields it doesn't know: it drops the new ones (Store.read_settings keeps
    what is valid) and reads its own as it understood them: When your review is requested as its
    review-request watch, Every new PR as its own list. Never both, so never two reviews."""
    repos = [f"acme/r{n}" for n in range(12)]
    for which, legacy in (
        ("requested", {"github_enabled": True, "github_repos": repos[:10], "pr_review_repos": []}),
        ("every", {"github_enabled": False, "github_repos": repos[:10], "pr_review_repos": repos}),
    ):
        settings = Settings(pr_review_repos=repos, pr_review_scope=which)
        stored = json.loads(settings.model_dump_json(context={"stored": True}))
        assert {key: stored[key] for key in legacy} == legacy, which
        assert (stored["pr_review_list"], stored["pr_review_scope"]) == (repos, which)
        back = Settings.model_validate(stored, context=AS_SAVED)
        assert (back.pr_review_repos, back.pr_review_scope) == (repos, which)
        # As 0.1.74 saves them again (the new fields dropped): the same choice comes back, for
        # as many repositories as 0.1.74 keeps (10 for review requests).
        older = {k: v for k, v in stored.items() if k not in {"pr_review_list", "pr_review_scope"}}
        back = Settings.model_validate(older, context=AS_SAVED)
        kept = repos[:10] if which == "requested" else repos
        assert (back.pr_review_repos, back.pr_review_scope) == (kept, which)


def save(http, **changes):
    return http.post("/api/settings", json=changes, headers=ORIGIN)


def test_the_one_list_and_which_prs_save_from_settings(app_client):  # noqa: F811
    sign_in(app_client)
    saved = save(
        app_client, pr_review_repos=["https://github.com/Acme/Web", "acme/api"],
        pr_review_scope="every",
    )  # fmt: skip
    assert saved.status_code == 200, saved.text
    settings = saved.json()["settings"]
    assert (settings["pr_review_repos"], settings["pr_review_scope"]) == (
        ["acme/web", "acme/api"],
        "every",
    )
    # As an earlier version reads them, beside: no review-request watch, every new PR.
    assert (settings["github_enabled"], settings["github_repos"]) == (
        False,
        ["acme/web", "acme/api"],
    )
    forty = [f"acme/r{n}" for n in range(40)]
    assert save(app_client, pr_review_repos=forty).status_code == 200
    refused = save(app_client, pr_review_repos=[*forty, "acme/more"])
    assert refused.status_code == 422
    assert refused.json()["detail"][0]["msg"] == "At most 40 repositories whose PRs it reviews."


def test_an_older_page_or_script_saving_github_reviews_fails_clearly(app_client):  # noqa: F811
    sign_in(app_client)
    refused = save(app_client, github_enabled=True, github_repos=["acme/app"])
    assert refused.status_code == 422, refused.text
    problems = refused.json()["detail"]
    assert {tuple(problem["loc"]) for problem in problems} == {
        ("body", "github_enabled"),
        ("body", "github_repos"),
    }
    assert all(
        problem["msg"] == "GitHub reviews moved to Settings → General → Pull requests: choose "
        "pr_review_repos and pr_review_scope there."
        for problem in problems
    ), problems
    assert app_client.get("/api/state").json()["settings"]["pr_review_repos"] == []


def test_an_older_page_that_left_github_reviews_alone_still_saves(app_client):  # noqa: F811
    """A page from before the upgrade (it reloads once it sees the new version) sends GitHub
    reviews as it showed them: kept as carried over, and its other changes are saved."""
    sign_in(app_client)
    assert save(
        app_client, pr_review_repos=["acme/web", "acme/app"], pr_review_scope="requested"
    ).status_code == 200  # fmt: skip
    shown = {
        key: value
        for key, value in app_client.get("/api/state").json()["settings"].items()
        if key != "pr_review_scope"
    }
    shown |= {"github_enabled": True, "github_repos": ["acme/app"], "pr_review_repos": []}
    saved = save(app_client, **{**shown, "max_workers": 6, "base": shown})
    assert saved.status_code == 200, saved.text
    settings = saved.json()["settings"]
    assert settings["max_workers"] == 6
    assert (settings["pr_review_repos"], settings["pr_review_scope"]) == (
        ["acme/web", "acme/app"],
        "requested",
    )


def test_review_requests_there_too_from_settings(app_client):  # noqa: F811
    """HC13-1: the action under the review list. Requests in the repositories carried over from
    0.1.74 are reviewed from now on, all of them (the line names them in one sentence; the list
    itself says which repositories), and it says so once; nothing else of the settings changes."""
    sign_in(app_client)
    assert (
        save(app_client, pr_review_repos=["acme/web"], pr_review_scope="every").status_code == 200
    )
    store = app_client.app.state.store
    store.set("prwork:unwatched", json.dumps(["acme/web"]))
    assert app_client.app.state.runtime.shepherd.snapshot()["reviews"]["carried"] == ["acme/web"]
    done = app_client.post("/api/shepherd/review-requests", headers=ORIGIN)
    assert done.status_code == 200, done.text
    assert done.json()["said"] == "Review requests in acme/web are reviewed from now on."
    assert "carried" not in done.json()["shepherd"]["reviews"]
    assert not store.get("prwork:unwatched")
    assert store.settings().pr_review_scope == "every"
    again = app_client.post("/api/shepherd/review-requests", headers=ORIGIN)
    assert again.status_code == 200 and again.json()["said"] == ""
