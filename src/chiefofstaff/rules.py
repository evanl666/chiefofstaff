"""The rules a session was given (0.1.75): its role's, from prompts.py, as its agent and settings
shape them (Runtime.session_rules). Live, on 0.1.74, a worker on Codex made under rules that said
never to merge a PR still held to them, though the rules since let it merge: Codex keeps the
developer instructions a thread started with (those thread/resume is given are not used), and
Claude Code the system prompt its session began with (one appended on --resume is not), as each
does live (offline probes, Codex 0.173.0, Claude Code 2.1.335). Copilot runs with the system
message each resume gives it (runtime 1.0.107 and 1.0.112).

So each session's record says which rules it has (their digest, and whether they came in a
message of its conversation); one on an agent that keeps its earlier rules, whose rules changed
since (an upgrade, a setting of the Router's), is given the current ones once, with its next
turn (Delivery.send_pending), then never again (a restart neither) until they change again, or
its conversation loses the message they came in (summed up, or rewound by Leave it out)."""

import hashlib
import json

from .envelope import wrap

KEY = "rules:"


def digest(rules: str) -> str:
    return hashlib.sha256(rules.encode()).hexdigest()[:16]


def record(text: str | None) -> dict:
    """A session's record (KEY): {"digest", "noted": whether they came in a message}; {} for
    one given its rules by an earlier version, which kept none."""
    try:
        found = json.loads(text or "{}")
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def note(prompt: str, version: str) -> str:
    """The instructions a session runs with now (its system prompt as a start would give it),
    for one whose agent keeps those it was given first."""
    return wrap(
        "system",
        "rules",
        f"Chief of Staff's rules for you were updated{f' ({version})' if version else ''}. "
        "They now are:\n\n"
        f"{prompt.strip()}\n\nFollow these, not the earlier ones.",
    )
