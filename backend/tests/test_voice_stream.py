"""The Kokoro worker sends a reply in pieces: as early as it can, without running dry."""

from __future__ import annotations

import pytest

from atlas.voice.kokoro_worker import SAMPLE_RATE, _can_start, _plan, _stream

REPLY = (
    "Oh, I hear you. Sounds like you've had quite the slog, sir. Those are the kind of days that leave you feeling "
    "like you've been through a proper whirlwind. Put the kettle on, and let the rest of it wait until morning."
)


class Engine:
    """Makes ``0.06 s`` of sound per letter plus ``0.4 s``, taking ``factor`` times as long as the sound lasts."""

    def __init__(self, factor: float) -> None:
        self.factor, self.now = factor, 0.0

    def create(self, unit: str, speed: float) -> tuple[int, bytes]:
        seconds = 0.4 + 0.06 * len(unit)
        self.now += self.factor * seconds
        return SAMPLE_RATE, unit[:1].encode() * 2 * int(SAMPLE_RATE * seconds)

    def run(self, text: str) -> tuple[float, float, float]:
        """(first sound, total time to make it all, silence the listener would hear between pieces)."""
        first, gap, heard_until = None, 0.0, 0.0
        for rate, pcm in _stream(_plan(text, 1.0), self.create, lambda: self.now):
            if first is None:
                first = heard_until = self.now
            gap += max(0.0, self.now - heard_until)
            heard_until = max(heard_until, self.now) + len(pcm) / 2 / rate
        assert first is not None
        return first, self.now, gap


@pytest.mark.parametrize("factor", [0.3, 0.85, 0.95])
def test_speech_starts_early_and_never_runs_dry(factor: float) -> None:
    first, total, gap = Engine(factor).run(REPLY)
    assert first < total * 0.6
    assert gap == 0.0


def test_a_slow_machine_holds_more_back_instead_of_stuttering() -> None:
    quick, slow = Engine(0.5).run(REPLY), Engine(1.4).run(REPLY)
    assert slow[2] == 0.0
    assert slow[0] / slow[1] > quick[0] / quick[1]


def test_the_pieces_add_up_to_the_whole_reply() -> None:
    def joined(factor: float) -> bytes:
        e = Engine(factor)
        return b"".join([s for _, s in _stream(_plan(REPLY, 1.0), e.create, lambda: e.now)])

    early, all_at_once = joined(0.3), joined(50.0)
    assert early == all_at_once


def test_one_phrase_is_sent_as_soon_as_it_exists() -> None:
    first, total, _ = Engine(0.9).run("Hello sir.")
    assert first == total


def test_nothing_measured_yet_means_wait() -> None:
    assert not _can_start(1.0, 0.0, 0.0, [], ["next"])
    assert _can_start(0.0, 0.0, 0.0, [], [])


# (letters, seconds to make, seconds of sound) per phrase of ten short replies: Kokoro on the Pi, 2027-01-01, with
# /proc/cpuinfo hidden as in atlas-voice.service.
PI_REPLIES = (
    ((13, 1.18, 1.22), (4, 0.73, 0.80), (19, 1.53, 1.60), (55, 2.63, 3.08)),
    ((21, 1.54, 1.69), (4, 0.73, 0.80), (44, 2.46, 2.71)),
    ((10, 1.00, 0.98), (4, 0.74, 0.80), (35, 1.87, 2.09), (37, 1.97, 2.10)),
    ((26, 1.95, 2.22), (18, 1.33, 1.43), (4, 0.75, 0.68), (36, 1.93, 2.04)),
    ((4, 0.89, 0.97), (6, 0.87, 0.78), (14, 1.25, 1.27), (57, 2.88, 3.46)),
    ((5, 0.81, 0.78), (4, 0.73, 0.80), (18, 1.38, 1.39), (55, 2.77, 3.17)),
    ((28, 1.71, 1.84), (4, 0.73, 0.80), (18, 1.28, 1.31), (36, 2.19, 2.29)),
    ((12, 1.19, 1.16), (7, 0.95, 0.89), (14, 1.25, 1.31), (17, 1.28, 1.42), (44, 2.22, 2.41)),
    ((10, 1.06, 1.08), (4, 0.74, 0.80), (30, 1.98, 2.25), (25, 1.87, 2.09), (46, 2.29, 2.51)),
    ((16, 1.44, 1.53), (4, 0.73, 0.80), (22, 1.64, 1.96), (16, 1.26, 1.20)),
)


def _play(reply: tuple[tuple[int, float, float], ...], slower: float) -> tuple[float, float, float]:
    """(first sound, total time, silence between pieces) when every phrase after the start takes ``slower`` times as long."""
    now, phrases = 0.0, iter(reply)
    first, gap, heard_until = None, 0.0, 0.0

    def create(unit: str, speed: float) -> tuple[int, bytes]:
        nonlocal now
        _, make, sound = next(phrases)
        now += make * (1.0 if first is None else slower)
        return SAMPLE_RATE, bytes(2 * int(SAMPLE_RATE * sound))

    for rate, pcm in _stream([("x" * n, 1.0, 0) for n, _, _ in reply], create, lambda: now):
        if first is None:
            first = heard_until = now
        gap += max(0.0, now - heard_until)
        heard_until = max(heard_until, now) + len(pcm) / 2 / rate
    assert first is not None
    return first, now, gap


@pytest.mark.parametrize("slower", [1.0, 1.15])
@pytest.mark.parametrize("reply", PI_REPLIES)
def test_short_replies_at_pi_speed_never_run_dry(reply: tuple[tuple[int, float, float], ...], slower: float) -> None:
    assert _play(reply, slower)[2] == 0.0


def test_a_short_opener_does_not_hold_the_reply_back() -> None:
    first, total, _ = _play(PI_REPLIES[0], 1.0)  # "Good evening, sir. ...": waited for the whole reply on release 41
    assert first < total * 0.6
