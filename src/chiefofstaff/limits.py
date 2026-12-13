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


def heuristic_view(text: str) -> str:
    """What a guess reads of `text` (HEURISTIC_ENDS): its start and its end on lines of their
    own, when it is longer than both."""
    if len(text) <= 2 * HEURISTIC_ENDS:
        return text
    return f"{text[:HEURISTIC_ENDS]}\n{text[-HEURISTIC_ENDS:]}"
