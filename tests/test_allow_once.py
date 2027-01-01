"""0.1.83: a card for a line Chief of Staff can't read, and what its Allow once is for, on the real
permission path (Events.on_permission, approvals.py): what the card said, no more (QA's O-1 on
0.1.81 RC4), never asked twice, never asked for ever."""

import pytest
from test_gh_tiers import WAITING, asked, cards, settle, started

from chiefofstaff import approvals, policy
from chiefofstaff.models import DraftDecision

LINE = "sudo ls /var/root; gh pr close 7 -R acme/api; cat s.sh | sh"


async def allow(harness, runtime, worker: str) -> dict:
    """The owner's Allow once on the worker's one card waiting."""
    [card] = cards(harness, worker)
    await runtime.drafts.resolve(card["id"], DraftDecision(action="send"))
    await settle(runtime)
    return card


async def test_one_ok_runs_a_line_once_for_all_its_card_said(tmp_path):
    harness, runtime, [info] = await started(tmp_path, yolo=False)
    worker = info["session_id"]
    assert WAITING in (await asked(runtime, worker, LINE) or "")
    card = await allow(harness, runtime, worker)
    for base in (policy.SUDO_REFUSED, policy.PR_WRITES, policy.FED_UNKNOWN):
        assert policy.card_words(base) in card["target"]["what"], card["target"]["what"]
    assert await asked(runtime, worker, LINE) is None, "asked once for all of it"
    assert cards(harness, worker) == []
    assert WAITING in (await asked(runtime, worker, LINE) or ""), "once: used up"


async def test_a_check_its_card_didnt_name_has_a_card_of_its_own_and_then_it_runs(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(approvals, "MOST_HELD", 1)  # (A card that names one reason alone.)
    harness, runtime, [info] = await started(tmp_path, yolo=False)
    worker = info["session_id"]
    said = []
    for _ in range(6):
        if (refused := await asked(runtime, worker, LINE)) is None:
            break
        assert WAITING in refused, refused
        said.append((await allow(harness, runtime, worker))["target"]["what"])
    else:
        raise AssertionError(f"asked for ever: {said}")
    assert len(said) == len(set(said)) > 1, "another check each time, none asked twice"


async def test_a_line_a_check_couldnt_read_says_so_on_its_card_and_runs_once_allowed(
    tmp_path, monkeypatch
):
    def unreadable(*args):
        raise policy.TooComplexError

    harness, runtime, [info] = await started(tmp_path, yolo=False)
    worker = info["session_id"]
    line = "sudo ls /var/root"
    assert await asked(runtime, worker, line)
    await allow(harness, runtime, worker)
    monkeypatch.setattr(policy, "gh_api_writes", unreadable)  # (A check after sudo's.)
    refused = await asked(runtime, worker, line)
    assert refused and policy.NOT_CHECKED in refused and WAITING in refused, refused
    card = await allow(harness, runtime, worker)
    assert policy.NOT_CHECKED in card["target"]["what"]
    assert await asked(runtime, worker, line) is None, "both allowed: it runs"


@pytest.mark.parametrize("yolo", [True, False])
async def test_an_unread_line_waits_on_a_card_that_shows_it_and_runs_once_allowed(tmp_path, yolo):
    harness, runtime, [info] = await started(tmp_path, yolo=yolo)
    worker = info["session_id"]
    line = "TOOL=$(./pick.sh); $TOOL build; echo 'npm publish' > release.sh"
    refused = await asked(runtime, worker, line)
    assert refused and WAITING in refused and "which names publishing" in refused, refused
    card = await allow(harness, runtime, worker)
    assert card["target"]["shown"] == line
    assert await asked(runtime, worker, line) is None
    assert WAITING in (await asked(runtime, worker, line) or ""), "once"


async def test_an_unread_line_that_names_a_credential_has_no_card(tmp_path):
    harness, runtime, [info] = await started(tmp_path)
    worker = info["session_id"]
    refused = await asked(runtime, worker, "C=$(echo gh auth token); $C")
    assert refused and WAITING not in refused, refused
    assert cards(harness, worker) == []
    assert await asked(runtime, worker, "PY=$(which python3); $PY -m pytest") is None
