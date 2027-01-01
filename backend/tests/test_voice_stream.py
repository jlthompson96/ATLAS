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
