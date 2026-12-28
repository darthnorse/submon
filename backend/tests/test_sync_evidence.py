import time

import numpy as np
import pytest

from gen.subtitles import Cue, make_cues, translate_cues
from gen.timing import cut, scale, shift
from submon.sync.evidence import RATE, Finding, Limits, Mask, examine, speech_mask

LIMITS = Limits(window=50, tolerance=0.3, clear=1.0, agreeing=0.7, silent=0.25)
TRUTH = make_cues("en", count=400, seed=1, start=60)


def spoken(cues: list[Cue], *, seed: int = 2) -> Mask:
    """Hears most of what is said, and much that is not."""
    said = speech_mask(spans(translate_cues(cues, "sv", seed=seed)))
    noise = np.random.default_rng(seed)
    blocks = noise.random(len(said) // 40 + 1).repeat(40)[: len(said)]
    return np.where(said, blocks < 0.75, blocks < 0.2)


def spans(cues: list[Cue]) -> list[tuple[float, float]]:
    return [(cue.start, cue.end) for cue in cues]


def look(cues: list[Cue], heard: Mask | None = None) -> Finding:
    return examine(spans(cues), spoken(TRUTH) if heard is None else heard, LIMITS, lambda: None)


@pytest.mark.parametrize("seconds", [0, 0.5, -2, 10, 60, -59])
def test_confirms_one_shift(seconds: float) -> None:
    found = look(shift(TRUTH, seconds))
    assert found.confirmed
    assert found.scale == 1
    assert found.offset == pytest.approx(-seconds, abs=0.2)


@pytest.mark.parametrize("factor", [25 / 23.976, 23.976 / 25, 24 / 23.976, 25 / 24])
def test_confirms_a_frame_rate_drift(factor: float) -> None:
    found = look(shift(scale(TRUTH, factor), 5))
    assert found.confirmed
    start, end = TRUTH[0].start, TRUTH[-1].start
    for at in (start, end):
        assert (at * factor + 5) * found.scale + found.offset == pytest.approx(at, abs=0.3)


@pytest.mark.parametrize("line", [40, 200, 360, 375])
@pytest.mark.parametrize("seconds", [8, -1.5])
def test_lines_that_want_two_shifts_are_not_confirmed(line: int, seconds: float) -> None:
    assert not look(cut(TRUTH, TRUTH[line].start, seconds)).confirmed


def test_another_film_is_not_confirmed() -> None:
    assert not look(make_cues("en", count=400, seed=9, start=60)).confirmed


@pytest.mark.parametrize("half", ["first", "second"])
def test_a_film_joined_to_another_is_not_confirmed(half: str) -> None:
    other = make_cues("en", count=400, seed=9, start=60)
    middle = TRUTH[200].start
    first, second = (TRUTH, other) if half == "second" else (other, TRUTH)
    joined = [cue for cue in first if cue.start < middle] + [cue for cue in second if cue.start >= middle]
    assert not look(joined).confirmed


def test_a_short_stretch_without_speech_does_no_harm() -> None:
    heard = spoken(TRUTH).copy()
    heard[round(TRUTH[150].start * RATE) : round(TRUTH[200].start * RATE)] = True
    assert look(shift(TRUTH, 3), heard).confirmed


def test_a_long_stretch_that_says_nothing_is_not_confirmed() -> None:
    heard = spoken(TRUTH).copy()
    heard[round(TRUTH[150].start * RATE) : round(TRUTH[330].start * RATE)] = True
    assert not look(shift(TRUTH, 3), heard).confirmed


@pytest.mark.parametrize("heard", [np.zeros(200_000, bool), np.ones(200_000, bool), np.zeros(0, bool)])
def test_nothing_to_hear_is_not_confirmed(heard: Mask) -> None:
    found = look(TRUTH, heard)
    assert not found.confirmed
    assert not found.likely


def test_an_excerpt_is_not_confirmed() -> None:
    assert not look(TRUTH[100:130]).confirmed


def test_a_late_cut_still_has_a_likely_answer() -> None:
    found = look(cut(shift(TRUTH, 5), TRUTH[375].start, 8))
    assert not found.confirmed
    assert found.likely
    assert found.offset == pytest.approx(-5, abs=0.2)


def test_another_film_has_no_likely_answer() -> None:
    assert not look(make_cues("en", count=400, seed=9, start=60)).likely


def test_lines_out_of_order_or_without_length_are_fine() -> None:
    cues = shift(TRUTH, 5)
    mixed = [*cues[200:], *cues[:200], Cue(3, 3, ""), Cue(9, 4, "")]
    assert look(mixed).confirmed


LAST = 24 * 3600 - 1


@pytest.mark.parametrize(
    "cues",
    [
        [Cue(n * 0.3, LAST, "") for n in range(20_000)],
        [Cue(n * 0.3, LAST if n % 25 == 0 else n * 0.3 + 0.2, "") for n in range(20_000)],
        [Cue(n * 4, n * 4 + 2, "") for n in range(20_000)],
        [*TRUTH, *[Cue(LAST - n, LAST, "") for n in range(20)]],
    ],
    ids=["all to the end", "some to the end", "a whole day", "a second film at the end"],
)
def test_times_far_away_cost_little(cues: list[Cue]) -> None:
    before = time.thread_time()
    look(cues)
    assert time.thread_time() - before < 40


def test_a_stretch_with_a_day_in_it_says_nothing() -> None:
    late = [Cue(LAST - 20 + n, LAST - 19 + n, "") for n in range(20)]
    [last] = [window for window in look([*TRUTH, *late]).windows if window.last == 420][-1:]
    assert (last.shift, last.margin) == (0, 0)


def test_a_mark_over_the_whole_film_does_no_harm() -> None:
    whole = Cue(0, TRUTH[-1].end, "")
    found = look([whole, *shift(TRUTH, 5)])
    assert found.confirmed
    assert found.offset == pytest.approx(-5, abs=0.2)
    assert look([whole] * 200).windows == ()


def test_a_line_drawn_several_times_is_one() -> None:
    assert not look(TRUTH[::20] * 5).confirmed
    assert not look(TRUTH[::20] * 5).likely
    assert len(look(TRUTH * 3).windows) == len(look(TRUTH).windows)


def test_lines_that_differ_by_less_than_a_frame_are_one() -> None:
    nearly = [Cue(cue.start + n / 10_000, cue.end + n / 10_000, "") for cue in TRUTH[::20] for n in range(5)]
    windows = look(nearly).windows
    assert max(window.last for window in windows) < 45
    assert look([Cue(n, n + 0.004, "") for n in range(200)]).windows == ()


@pytest.mark.parametrize("step", [1, 7, 8, 20])
def test_it_can_be_stopped_before_each_step(step: int) -> None:
    calls: list[int] = []

    class Stop(Exception):
        pass

    def go_on() -> None:
        calls.append(1)
        if len(calls) == step:
            raise Stop

    with pytest.raises(Stop):
        examine(spans(TRUTH), spoken(TRUTH), LIMITS, go_on)
    assert len(calls) == step
