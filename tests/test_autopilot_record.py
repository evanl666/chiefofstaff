"""What Autopilot's record, its Stop and its copy say of what it took back, and why it followed up
(HC35-L1, HC35-I1, HC35-I3, HC34-L2 and r82-autopilot-md-withdrawn)."""

import pytest
from conftest import settle
from test_autopilot_followups import (
    FOLLOWED,
    check,
    entries,
    idle,
    owner_said,
    queued,
    ran,
    started,
)

from chiefofstaff.autopilot import followups, view
from chiefofstaff.autopilot.core import withdrawn_words


async def test_a_withdrawn_follow_up_says_so_and_why_everywhere(harness, monkeypatch):
    """The page's row said "(withdrawn)" without its reason, Copy as Markdown not even that, and
    the run's header counted it as something Autopilot did."""
    runtime, made, item = await queued(harness, monkeypatch)
    await runtime.task_actions.cancel(made["task_id"], "")
    monkeypatch.undo()
    await runtime.autopilot.dispatch()
    await settle(runtime)
    run = item["run_id"]
    [row] = [r for r in view.actions(runtime.autopilot, run) if r["kind"] == FOLLOWED]
    assert (row["state"], row["state_why"]) == ("withdrawn", followups.GONE)
    said = view.markdown(runtime.autopilot, run)
    assert f"{row['text']} (withdrawn)\n  - withdrawn: {followups.GONE}\n" in said
    [later] = view.entry(runtime.autopilot, row["id"])["later"]
    assert later["why"] == followups.GONE
    [header] = view.runs(runtime.autopilot)["runs"]
    assert header["actions"] == 0 == runtime.autopilot.state()["done"]


async def test_one_that_went_out_says_no_state(harness):
    runtime, made = await started(harness)
    await idle(harness, made)
    await check(harness, 11)
    run = runtime.autopilot.run()["id"]
    [row] = [r for r in view.actions(runtime.autopilot, run) if r["kind"] == FOLLOWED]
    assert row["state"] == row["state_why"] == ""
    assert "withdrawn" not in view.markdown(runtime.autopilot, run)
    assert view.runs(runtime.autopilot)["runs"][0]["actions"] == 1


async def test_a_follow_ups_why_says_why_and_whose_words(harness):
    """Its Why said "Nothing more was recorded for it.": it says what its worker did, and quotes
    the owner's words each step was learned from."""
    runtime, made = await started(harness)
    await owner_said(runtime, harness, "Run the tests.", "Looks good, run the tests again.")
    await idle(harness, made)
    ran(harness, made["session_id"], "git commit -am 'Part one'")
    await check(harness, 11)
    [entry] = entries(runtime, FOLLOWED)
    why = view.entry(runtime.autopilot, entry["id"])["why"]
    assert why["reason"] == followups.BECAUSE["idle"]
    assert [cite["quote"] for cite in why["basis"]] == ["Looks good, run the tests again."]
    said = view.markdown(runtime.autopilot, entry["run_id"])
    assert "because you said “Looks good, run the tests again.”" in said


async def test_stop_says_what_it_took_back(harness, monkeypatch):
    """ "1 answer not yet delivered withdrawn", for a follow-up."""
    runtime, _, _ = await queued(harness, monkeypatch)
    said = (await runtime.autopilot.stop(by="you", why="you pressed Stop"))["said"]
    assert said.endswith("1 follow-up not yet sent withdrawn") and "answer" not in said


@pytest.mark.parametrize(
    ("items", "said"),
    [
        ([], []),
        ([{"kind": "router-note"}, {"kind": "summary"}], []),
        ([{"kind": "worker", "payload": {}}] * 2, ["2 answers not yet delivered withdrawn"]),
        ([{"kind": "slack-reply"}], ["1 Slack reply not yet sent withdrawn"]),
        (
            [{"kind": "slack-reply"}] * 2
            + [{"kind": "worker", "payload": {"followup": True}}]
            + [{"kind": "worker", "payload": {}}],
            ["1 answer not yet delivered withdrawn", "1 follow-up not yet sent withdrawn",
             "2 Slack replies not yet sent withdrawn"],
        ),
    ],
)  # fmt: skip
def test_what_was_taken_back_is_named_by_what_it_was(items, said):
    assert withdrawn_words(items) == said
