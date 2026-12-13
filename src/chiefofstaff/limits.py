"""Limits Chief of Staff's server and `chiefofstaff send` share: nothing else here, as that
command loads only the standard library (send.py)."""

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
