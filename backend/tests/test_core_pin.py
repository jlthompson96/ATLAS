"""HUD pin suffix: transcript stays the user's words; the planner gets a $VAR."""

from __future__ import annotations

from atlas.core.pin import attach_pin, pin_for_turn, split_pin, valid_pin


def test_split_pin_strips_a_mail_suffix() -> None:
    text, pin = split_pin("Summarize this\n[[atlas-pin:gmail:msg/aabbcc01]]")
    assert text == "Summarize this"
    assert pin == "gmail:msg/aabbcc01"


def test_split_pin_leaves_ordinary_text() -> None:
    assert split_pin("Summarize this") == ("Summarize this", None)


def test_valid_pin_rejects_a_body() -> None:
    assert valid_pin("Lunch tomorrow?") is None
    assert valid_pin("gmail:msg/aabbcc01") == "gmail:msg/aabbcc01"
    assert valid_pin("gcal:event/h" + "ab" * 20) == "gcal:event/h" + "ab" * 20


def test_attach_pin_fits_the_text_limit() -> None:
    out = attach_pin("hello", "gmail:msg/aabbcc01")
    assert out.endswith("[[atlas-pin:gmail:msg/aabbcc01]]")
    assert split_pin(out) == ("hello", "gmail:msg/aabbcc01")


def test_privacy_drops_a_typed_pin_suffix() -> None:
    text = "Summarize this\n[[atlas-pin:gmail:msg/aabbcc01]]"
    assert pin_for_turn(text, None, privacy=True) == ("Summarize this", None)
    assert pin_for_turn(text, None, privacy=False) == ("Summarize this", "gmail:msg/aabbcc01")
    assert pin_for_turn("Summarize this", "gmail:msg/aabbcc01", privacy=True) == ("Summarize this", None)
