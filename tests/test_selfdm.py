"""Requests from me (0.1.74): the prefix as the owner writes it (selfdm.py), and the watch's own
settings."""

import pytest
from pydantic import ValidationError

from chiefofstaff import selfdm
from chiefofstaff.models import Settings, Watch

SELF = "D0SELF12345"
OWNER = "U0OWNER1234"
WHAT = "Requests I write to Chief of Staff in my Slack self-DM"


def requests_watch(**fields) -> Watch:
    return Watch(what=WHAT, template="requests", channel=SELF, **fields)


def test_the_prefix_as_the_owner_writes_it():

    assert selfdm.request_of("chiefofstaff: research X", "chiefofstaff:") == "research X"
    assert selfdm.request_of("  ChiefOfStaff research X", "chiefofstaff:") == "research X"
    assert selfdm.request_of("@chiefofstaff research X", "chiefofstaff:") == "research X"
    assert selfdm.request_of("*chiefofstaff:* research X", "chiefofstaff:") == "research X"
    assert selfdm.request_of("chiefofstaff\uff1a\u7814\u7a76 X", "chiefofstaff:") == (
        "\u7814\u7a76 X"
    )
    assert selfdm.request_of("cos: research X", "@cos") == "research X"
    for text in ("chiefofstaffing: x", "please chiefofstaff: x", "> chiefofstaff: x"):
        assert selfdm.request_of(text, "chiefofstaff:") is None, text


def test_settings_check_a_requests_watch():
    """Its self-DM's channel id is optional and must be a DM's (D…); the user id is optional;
    the prefix defaults to chiefofstaff:. Saved, its own fields stay beside the watches, where
    an earlier version keeps them whole (its watch waits for an update)."""
    assert Watch(what=WHAT, template="requests").channel == "", "blank: learned"
    with pytest.raises(ValidationError, match="starts with D"):
        Watch(what=WHAT, template="requests", channel="C0CHANNEL12")
    with pytest.raises(ValidationError, match="user id"):
        requests_watch(user="evan")
    with pytest.raises(ValidationError, match="prefix"):
        requests_watch(prefix="chief of staff:")
    watch = Watch(what=WHAT, template="requests", channel=" d0self12345 ")
    assert (watch.channel, watch.prefix, watch.user) == (SELF, "chiefofstaff:", "")
    plain = Watch(what="Mentions of me", channel=SELF, prefix="x:")
    assert (plain.channel, plain.prefix) == ("", ""), "only a Requests from me watch has them"
    settings = Settings(watches=[requests_watch(user=OWNER), Watch(what="Mentions of me")])
    stored = settings.model_dump(context={"stored": True})
    assert stored["watches"][0] == {"what": WHAT, "how": "", "enabled": True}
    assert stored["watch_kinds"]["0"] == {"template": "requests", "waited": 0, "at": "",
                                          "channel": SELF, "user": OWNER,
                                          "prefix": "chiefofstaff:"}  # fmt: skip
    assert "1" not in stored["watch_kinds"]
    again = Settings.model_validate(stored)
    assert again.watches[0] == settings.watches[0]
