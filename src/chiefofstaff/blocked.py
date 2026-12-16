"""A model call whose reply its provider blocked: Copilot's content filter, Claude Code's safety
refusal, Codex's safety policies. Such a reply is never its session's answer: nothing is filed
from it, no report is asked for after it, nothing of it is passed on (Events), and its chat says
what happened in one line with the call's reference for that provider's support, counted while
it repeats (Runtime.blocked_reply). A worker's task stays as it was, that line its status.

The owner decides what comes of it (each settles the line, and a worker's place under Needs you,
as does a turn that answers): another model (Switch model: a turn on it at once, on what was
blocked), or Leave it out, which takes the blocked exchange out of that conversation by its
agent's own means (Runtime.leave_out): their message that was blocked first stays out, kept in
the chat, marked so; the rest goes to it again, and it goes on. A Router blocked twice in a row
is told nothing more until then (Delivery.send_pending): each update would only be blocked
again; their own messages go.

Each is told from the call's outcome, never from its words:
- Copilot: the call's usage (assistant.usage as it runs; session.usage_record in its log, which
  the SDK has no type for) says finish_reason "content_filter" or content_filter_triggered, with
  the service's request id (the reference) and the call's id. Copilot then writes a stand-in reply
  of its own for that call, an ordinary assistant.message with the same api_call_id ("The model
  returned no content because the response was blocked by content filtering."). A helper agent's
  call says so too (its agent's id, initiator "sub-agent").
- Another agent's adapter says agent.blocked (model, ref, why; parent_tool_call_id for a helper's):
  Claude Code's stop_reason "refusal" (2.1.335's model_refusal_no_fallback says the request's
  id), Codex's codexErrorInfo cyberPolicy, bioPolicy or misalignmentPolicyViolation (no id).
"""

from __future__ import annotations

from typing import Any

FILTERED = "content_filter"
CONTENT_FILTER = "content filter"
REFUSAL = "safety refusal"
# Codex's policy blocks (codexErrorInfo), as the line says each.
CODEX_POLICIES = {
    "cyberPolicy": "cyber policy",
    "bioPolicy": "bio policy",
    "misalignmentPolicyViolation": "usage policy",
}
# How many of a session's filtered calls are remembered, to know their stand-in replies.
CALLS_KEPT = 50
# A Router's blocked turns in a row from which it holds what it is told (owner, 0.1.73).
HOLD_AFTER = 2


def said(usage: Any, name: str, logged: str) -> Any:
    """A field of a call's usage: as the SDK types it (snake_case), or as Copilot logs it."""
    if isinstance(usage, dict):
        return usage.get(logged, usage.get(name))
    return getattr(usage, name, None)


def filtered_call(usage: Any) -> dict | None:
    """A Copilot model call its content filter blocked, from its usage: its model (and its name
    as Copilot says it), the reference for support (the service's request id, else the call's),
    the call's id, why, and whether a helper agent made it. None for any other call."""
    if usage is None:
        return None
    if (
        said(usage, "finish_reason", "finishReason") != FILTERED
        and said(usage, "content_filter_triggered", "contentFilterTriggered") is not True
    ):
        return None
    call = str(said(usage, "api_call_id", "apiCallId") or "")
    return {
        "model": str(said(usage, "model", "model") or ""),
        "name": str(said(usage, "model_display_name", "modelDisplayName") or ""),
        "ref": str(said(usage, "service_request_id", "serviceRequestId") or call),
        "call": call,
        "why": CONTENT_FILTER,
        "helper": said(usage, "initiator", "initiator") == "sub-agent"
        or bool(said(usage, "parent_tool_call_id", "parentToolCallId")),
    }


def short_ref(ref: str) -> str:
    """A reference as the line shows it: its head (a UUID's first group), the whole one copied."""
    head = ref.split("-")[0][:12]
    return head if head == ref else f"{head}…"


def blocked_line(name: str, why: str, ref: str, count: int = 1, helper: bool = False) -> str:
    """ "Claude Opus 5.5 blocked its reply (content filter) · ref c28b0b85…"; "… blocked its reply
    again (…) · 3 times · ref …" once it repeats; a helper agent's reply, said as such."""
    if helper:
        text = f"{name} blocked a helper agent's reply ({why})"
    elif count > 1:
        text = f"{name} blocked its reply again ({why}) · {count} times"
    else:
        text = f"{name} blocked its reply ({why})"
    return f"{text} · ref {short_ref(ref)}" if ref else text


def holding_words(count: int) -> str:
    """What a blocked Router's line says while it holds what it is told (Delivery.send_pending)."""
    if count <= 0:
        return "Holding updates until you switch model or write"
    return f"Holding {count} update{'' if count == 1 else 's'} until you switch model or write"


def leave_question(name: str, left: int, again: int) -> str:
    """What Leave it out asks, once, before it acts, as true as what it does (Runtime.leave_plan):
    the owner's messages it leaves out (`left`), and how many others it takes out with them and
    gives again (`again`)."""
    talk = f"{name}'s conversation"
    if not left:
        if not again:
            return f"Take the blocked reply out of {talk}?"
        given = (
            "The message it was given is"
            if again == 1
            else f"The {again} messages it was given are"
        )
        return f"Take the blocked reply out of {talk}? {given} sent again."
    yours, they = (
        ("your message", "It stays") if left == 1 else (f"your {left} messages", "They stay")
    )
    text = f"Leave {yours} out of {talk}? {they} here, marked left out"
    if again:
        with_it = "it" if left == 1 else "them"
        others = (
            "the 1 other message taken out with {} is"
            if again == 1
            else f"the {again} other messages taken out with {{}} are"
        )
        text += f"; {others.format(with_it)} sent again"
    return f"{text}."


def cant_words(agent: str, why: str) -> str:
    """Why Leave it out could not take a message out of a conversation, and what goes instead."""
    return f"{agent} couldn't take it out of this conversation ({why}). Switch model to go on."
