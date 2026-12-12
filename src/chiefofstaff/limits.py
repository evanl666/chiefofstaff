"""Limits Chief of Staff's server and `chiefofstaff send` share: nothing else here, as that
command loads only the standard library (send.py)."""

# The most characters one message the owner writes may hold: Home's box, a worker's chat, a
# task's or a team's note, a question's answer, a session continued here, `chiefofstaff send`.
# Their page counts the same (static/composer.js MAX_CHARS). A log or a document they paste fits
# whole; an agent that can't take that much says why, and nothing is cut.
MAX_OWNER_TEXT = 200_000
