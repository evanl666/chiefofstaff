"""Limits Chief of Staff's server and `chiefofstaff send` share, and what a guess from a long
text reads of it: nothing else here, as that command loads only the standard library
(send.py)."""

# The most characters one message the owner writes may hold: Home's box, a worker's chat, a
# task's or a team's note, a question's answer, a session continued here. Their page counts the
# same (static/composer.js MAX_CHARS). A log or a document they paste fits whole; an agent that
# can't take that much says why, and nothing is cut.
MAX_OWNER_TEXT = 200_000
# The most of the owner's words the Router reads whole (Runtime.router_reads). Past it, their
# first and last ROUTER_ENDS characters, and the message goes on to a worker whole by its ref:
# what the Router reads stays in its context, and each of its later turns pays for it again
# once Copilot's cache has expired (0.1.72's live lane, L-2: ~34 credits a turn for a
# 150,000-character paste, against under 1). What `chiefofstaff send` passes along has no ref
# to go on by: an item holds this much (as in 0.1.71), which the Router reads whole.
ROUTER_WHOLE = 20_000
ROUTER_ENDS = 2_000
# What a guess from a text reads of it (the owner's words' language, whether they ask for work
# in their own folder or for something a worker never does, the PRs a task acts on, the workers
# it is about, a question back...): all of a text up to twice this, else its first and last this
# many characters (heuristic_view). Each guess so reads at most what a whole message held in
# 0.1.71, whatever its rules: some read a run again for each place in it (0.1.72 RC3 QA). The
# text itself is kept, shown, delivered and passed on by its ref whole, and its links are found
# anywhere in it (threads.links).
HEURISTIC_ENDS = 10_000
# Between the start and the end a guess reads of a long text: a line of its own that no rule
# reads across. Not a space, a letter, a digit, a quote or a bracket: a rule's run of spaces or
# of a word stops at it, and so does one that reads to a line's end; one that reads a clause, a
# sentence or a line reads none across it. Words 180,000 characters apart were read as one ("gh
# pr" ending the start, "merge" starting the end: "gh pr merge", refused; 0.1.72 RC4 QA, R4-4).
# A rule that may read past any mark (a phrase with any words between, what comes right before
# a match, words in a row, a code block) reads each end on its own (heuristic_parts).
HEURISTIC_SEAM = "\n\u2026\n"


def heuristic_parts(text: str) -> tuple[str, ...]:
    """What a guess reads of `text` (HEURISTIC_ENDS), each part on its own: all of it, or its
    start and its end when it is longer than both."""
    if len(text) <= 2 * HEURISTIC_ENDS:
        return (text,)
    return text[:HEURISTIC_ENDS], text[-HEURISTIC_ENDS:]


def heuristic_view(text: str) -> str:
    """What a guess reads of `text`: its parts (heuristic_parts), the start and the end of a
    long one apart (HEURISTIC_SEAM)."""
    return HEURISTIC_SEAM.join(heuristic_parts(text))
