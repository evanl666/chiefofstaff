"""The kinds of session Chief of Staff runs, and what a subagent inside one may call."""

ROUTER, SLACK, WORKER, WATCHDOG = "router", "slack", "worker", "watchdog"

# Chief of Staff's own tools a subagent of a worker may call (a helper the worker started:
# Copilot's background or task agents, Claude Code's subagents, Codex's child threads, whose
# calls reach Chief of Staff as their worker's, marked as theirs): those that only look
# something up. Every other one acts for the worker: it reports on or ends its task, asks or
# tells the owner, the Router or another worker, follows a thread, sets a check-back, drafts in
# the owner's voice, records a decision, changes its folders, or starts or changes tasks. Those
# are the worker's alone: it has its helpers' results and reports once the whole task is done
# (the owner's worker in 0.1.71: its helper reported its own part done, and the task ended
# while the worker went on merging).
SUBAGENT_LOOKUPS = frozenset(
    {
        "find_sessions",
        "list_sessions",
        "read_session",
        "check_prs",
        "read_team_thread",
        "autopilot_log",
        "read_owner_slack_dm",
    }
)
SUBAGENT_REFUSED = (
    "You're a helper inside a worker: give your result to the worker that started you; only it "
    "reports to Chief of Staff."
)


def subagent_refusal(tool: str) -> str:
    """What a subagent is told when it calls one of Chief of Staff's tools that is its worker's
    alone (`tool`, its name); "" for one it may call."""
    if tool in SUBAGENT_LOOKUPS:
        return ""
    if tool == "report":
        return SUBAGENT_REFUSED
    return (
        f"{SUBAGENT_REFUSED} Only it uses {tool or 'this tool'} too: say in your result what for."
    )
