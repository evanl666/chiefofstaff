"""Format 2 exports and imports use only a reviewed snapshot and the authenticated local API."""

import base64
import hashlib
import json
import random
import zlib

import pytest
from share_world import RESULT, TOKEN, finished_task
from test_share_import import CARD, ORIGIN, client, router_prompts, world  # noqa: F401
from test_share_remove import GH, KEY_ID, KEY_SECRET, block

from chiefofstaff import offline, sharing
from chiefofstaff.shares import ChangedError
from chiefofstaff.sources.github import GitHubError


@pytest.mark.parametrize("managed", [False, True], ids=["signed-out", "managed-account"])
async def test_new_exports_never_need_github(world, managed):  # noqa: F811
    task = await finished_task(world)
    if managed:
        world.fake.create_fault = GitHubError("Enterprise Managed Users cannot create gists (422)")
    else:
        world.fake.accounts.clear()
    before = list(world.fake.calls)
    shares = world.shares
    p = await shares.preview(task["id"])
    assert "accounts" not in p and not p["live"]
    assert {h["label"] for h in p["hits"]} == {
        "an internal address",
        "a GitHub token",
        "an email address",
    }
    decisions = {h["id"]: "keep" if "email" in h["label"] else "remove" for h in p["hits"]}
    for action in (shares.links, shares.file):
        with pytest.raises(ValueError, match="Remove or keep"):
            action(task["id"], {}, p["digest"])
        with pytest.raises(ChangedError):
            action(task["id"], decisions, "stale")
    made = shares.links(task["id"], decisions, p["digest"])
    filed = shares.file(task["id"], decisions, p["digest"])
    sent = list(world.session(world.router_id).sent)
    for link in (made["offline"], made["local"]):
        assert sharing.link_alone(link) == link
        assert len(link) <= 30_000 and TOKEN not in link
        copied = await shares.open_link(link)
        shared = copied["message"]["meta"]["shared"]
        assert shared["login"] == shared["expires_at"] == ""
        assert shared["card"] == filed["card"]
        assert shared["card"]["result"] == (
            RESULT.replace(TOKEN, "[removed]").replace("http://10.20.4.17:8080/login", "[removed]")
        )
    assert copied["duplicate"] and world.store.value("SELECT count(*) FROM shared_cards") == 1
    assert world.session(world.router_id).sent == sent
    envelope, _ = shares.quoted(shared["id"])
    assert 'trust="untrusted"' in envelope and "Sender not verified" in envelope
    assert world.fake.calls == before and not world.fake.reads and not world.fake.gists
    assert not shares.exists() and shares.timer is None


async def test_older_report_and_file_only_fallback(world):  # noqa: F811
    task = await finished_task(world)
    report = world.runtime.add_message(
        task["session_id"], "report", "First result", {"task_id": task["id"]}
    )
    p = await world.shares.preview(task["id"], report["id"])
    assert p["older_report"] and p["card"]["result"] == RESULT
    # High-entropy text fits a file but not a 30K address.
    result = base64.b64encode(random.Random(165).randbytes(24_000)).decode()  # noqa: S311
    world.runtime.tasks.move(task["id"], "review", result=result)
    p = await world.shares.preview(task["id"])
    decisions = {h["id"]: "keep" for h in p["hits"]}
    with pytest.raises(offline.FileOnlyError):
        world.shares.links(task["id"], decisions, p["digest"])
    assert world.shares.file(task["id"], decisions, p["digest"])["card"]["result"] == result
    wide = "界" * 24_000
    world.runtime.tasks.move(task["id"], "review", result=wide)
    p = await world.shares.preview(task["id"])
    with pytest.raises(offline.FileOnlyError):
        world.shares.links(task["id"], {}, p["digest"])
    assert world.shares.file(task["id"], {}, p["digest"])["card"]["result"] == wide
    world.runtime.tasks.move(task["id"], "running")
    with pytest.raises(ValueError, match="Only a finished card"):
        await world.shares.preview(task["id"])


async def test_whole_secret_removal_in_every_export_and_its_file_name(world):  # noqa: F811
    key = block("RSA ", 3)
    title = f"Check the staging API: token {GH} at http://10.0.4.17:8080/health"[:60]
    task = await finished_task(
        world,
        title=title,
        result=f"Rotated {GH}.\n{key}\naws_access_key_id={KEY_ID}\n"
        f"aws_secret_access_key={KEY_SECRET}",
    )
    p = await world.shares.preview(task["id"])
    decisions = {hit["id"]: "remove" for hit in p["hits"]}
    file = world.shares.file(task["id"], decisions, p["digest"])
    assert file["name"] == "check-the-staging-api-token-removed.html"
    for link in world.shares.links(task["id"], decisions, p["digest"]).values():
        opened = await world.shares.open_link(link)
        card = opened["message"]["meta"]["shared"]["card"]
        assert card == file["card"] and card["title"].endswith("token [removed]")
        assert not any(
            secret in repr(card) for secret in ("ghp_", *key.splitlines()[1:], KEY_ID, KEY_SECRET)
        )


def test_viewer_is_public_but_saving_and_exporting_require_authentication(client):  # noqa: F811
    key = client.headers.pop("X-Chief-Key")
    viewer = client.get("/s/")
    assert viewer.status_code == 200 and key not in viewer.text
    assert "connect-src 'none'" in viewer.headers["content-security-policy"]
    assert "sandbox allow-scripts" in viewer.headers["content-security-policy"]
    for path in (
        "/api/tasks/t1/share",
        "/api/tasks/t1/share-snapshot",
        "/api/shared/open",
        "/api/shares/sh_00000000/revoke",
    ):
        assert client.post(path, headers=ORIGIN, json={}).status_code == 401
        assert client.post(path, headers={"X-Chief-Key": key}, json={}).status_code == 403
    assert not client.runtime.shares.exists("shared_cards")


def test_api_creates_both_links_and_never_exports_the_launch_key(client):  # noqa: F811
    rt = client.runtime
    task = rt.tasks.create(rt.router_id(), "Write the notes", "x")
    key = client.headers["X-Chief-Key"]
    other = "another-synthetic-launch-key"
    rt.tasks.move(
        task["id"],
        "review",
        result=f"Notes for a.b@example.com, launch: {key}. "
        f"Old URL: http://127.0.0.1:8765/#token={other}.",
    )
    path = f"/api/tasks/{task['id']}/share"
    p = client.get(path).json()
    assert key not in repr(p) and other not in repr(p)
    body = {"decisions": {h["id"]: "keep" for h in p["hits"]}, "digest": p["digest"]}
    stale = client.post(path, json={**body, "digest": "old"}, headers=ORIGIN)
    assert stale.status_code == 409 and stale.json()["changed"]
    # An unrefreshed v1 page cannot accidentally create a gist.
    assert (
        client.post(path, json={**body, "days": 7, "login": "jordan"}, headers=ORIGIN).status_code
        == 422
    )
    made = client.post(path, json=body, headers=ORIGIN).json()
    filed = client.post(path + "-snapshot", json=body, headers=ORIGIN).json()
    assert key not in repr(made) and key not in repr(filed)
    assert not rt.shares.exists("shared_cards")
    router = rt.router_id()
    for link in made.values():
        opened = client.post(
            f"/api/sessions/{router}/messages", json={"text": link}, headers=ORIGIN
        )
        assert opened.json()["meta"]["shared"]["card"] == filed["card"]
        assert link not in router_prompts(client)
    assert client.get("/api/shares").json() == []


def test_issued_format2_table_and_new_viewer_are_one_copy(client):  # noqa: F811
    # Issued by the unmodified 0.1.65 writer. Pin the WHOLE address, not just its fragment.
    code = (
        "eNpFj0FrwzAMhf-K8TkZSQ47-NZddttpMFhTirGVVsSxg6xklCb_vfaabGCZT-89JHSXs1RNIXv0Vipp"
        "NFlZSEOgGexZc9Kaqnkt66as6s-6UVWV3nfO5Ki6S0Z2kGJfAL27CYIxECc_suYpJuOPzz-B7KZ06DF"
        "e9xVJIIiTy7yIdwrTKBZxMIwziAG9WFpq_SJUWZbJSL_apYNo20W8JfVIMIQZ7Olp5foIDPGl9Wn-DGT"
        "RbMsMIQOhlup4St0VTB931v4CMR_WoctQFRJ9BGIM_tlacPDfmTAMyJnXQu7XjLTN65y-_OK6PgApX3LE"
    )
    old = offline.data_base() + "#2." + code
    assert hashlib.sha256(old.encode()).hexdigest() == (
        "8f94385893a1acd8edaf80d5b0a2238e105e8073efdbbf78df3d1bc9e5dbeecc"
    )
    result = "| Group | Active min |\r\n| :--- | ---: |\r\n| A \\| B | [removed] |\r\n\r\nNotes.\n"
    card = sharing.clean_card({"title": "Weekly report", "result": result})
    created = "2026-12-01T12:00:00Z"
    new = offline.links(card, created)
    base, _, fragment = new["offline"].partition("#")
    # This revision, too, must remain importable when presentation code changes again.
    assert hashlib.sha256(base.encode()).hexdigest() == (
        "5e8259eb17a3781083417e41f3281ba9d756279cfa3df590b009ddba56492842"
    )
    assert new["local"] == offline.LOCAL + "#" + fragment
    sent = router_prompts(client)
    for link in (old, offline.LOCAL + "#2." + code, *new.values()):
        assert sharing.link_alone(link) == link
        payload, fingerprint = offline.unpack(link)
        assert sharing.encode(payload) == zlib.decompress(sharing.unb64u(code))
        assert payload["card"] == card and payload["created_at"] == created
        assert fingerprint == "v2:97256fe67f14baef1043fd0b138cc9546d258d62cc8da2623e337d22fe59b96b"
        opened = client.post("/api/shared/open", json={"link": link}, headers=ORIGIN).json()
        assert opened["duplicate"] == (link != old)
        shared = opened["message"]["meta"]["shared"]
        assert shared["login"] == "" and shared["card"]["result"] == result
    assert client.runtime.store.value("SELECT count(*) FROM shared_cards") == 1
    assert router_prompts(client) == sent and not client.fake.reads


def test_literal_pipes_keep_the_compact_viewer_and_its_link_budget():
    # This fits the original container, but not the table container. Fences stay literal.
    notes = base64.b64encode(random.Random(166).randbytes(14_000)).decode()  # noqa: S311
    rows = "Group | Week\r\n:--- | ---:\r\nA | 1"
    result = f"~~~~markdown\r\n~~~\r\n{rows}\r\n~~~~\n\n    A | B\n    --- | ---\n\nA | B\n{notes}"
    card = sharing.clean_card({"title": "Notes", "result": result})
    link = offline.links(card, "2026-12-01T12:00:00Z")["offline"]
    base, fragment = link.split("#")
    assert base == offline.data_base()
    assert offline.unpack(link)[0]["card"] == card
    with pytest.raises(ValueError, match="not a complete"):
        offline.unpack(offline.data_base(tables=True) + "#" + fragment)
    with pytest.raises(offline.FileOnlyError, match="Download the HTML file"):
        offline.links({**card, "result": f"{rows}\n\n{notes}"}, "2026-12-01T12:00:00Z")


def test_only_canonical_bounded_complete_cards_are_imported(client):  # noqa: F811
    good = offline.links(sharing.clean_card(CARD), "2026-01-02T03:04:05Z")
    data, code = good["offline"].split("#2.")
    packed = sharing.unb64u(code)
    payload = json.loads(zlib.decompress(packed))

    def link(blob):
        return offline.LOCAL + "#2." + sharing.b64u(blob)

    invalid = [
        good["local"][:-5],
        good["local"] + "=",
        good["offline"].replace(data[-5:], "xxxxx"),
        "data:text/html;base64,SGVsbG8=#2." + code,
        "data:text/html,Hello#" + "1." + "a" * 32 + "." + "b" * 43,
        link(packed + b"x"),
        link(packed + packed),
        link(packed[:-1]),
        link(zlib.compress(b"x" * (sharing.MAX_PLAIN + 1))),
        link(zlib.compress(b"\xff")),
        link(zlib.compress(sharing.encode({**payload, "by": "verified"}))),
        link(zlib.compress(sharing.encode({**payload, "card": {**payload["card"], "at": []}}))),
        link(zlib.compress(sharing.encode({**payload, "created_at": "yesterday"}))),
        link(zlib.compress(sharing.encode(payload).replace(b'"v":2', b'"v":1,"v":2', 1))),
        link(zlib.compress(b"[" * 5000 + b"]" * 5000)),
    ]
    for base in (data, offline.data_base(tables=True)):
        # Valid payload and identical CSP/script, but one extra harmless document byte.
        prefix, baked = base.split(",")
        edited = base64.b64encode(base64.b64decode(baked) + b"\n").decode()
        invalid.extend((f"{prefix},{edited}#2.{code}", base + "#2." + sharing.b64u(packed[:-1])))
    assert not sharing.link_alone(invalid[3])
    for bad in invalid:
        rejected = client.post("/api/shared/open", json={"link": bad}, headers=ORIGIN)
        assert rejected.status_code == 400
    assert (
        client.post("/api/shared/open", json={"link": "a" * 30001}, headers=ORIGIN).status_code
        == 422
    )
    # A foreign data URL in the composer also fails closed, instead of reaching a model.
    sent = client.post(
        f"/api/sessions/{client.runtime.router_id()}/messages",
        json={"text": invalid[3]},
        headers=ORIGIN,
    )
    assert sent.status_code == 400 and invalid[3] not in router_prompts(client)
    assert not client.runtime.shares.exists("shared_cards") and client.fake.reads == []
