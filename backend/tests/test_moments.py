from math import inf

import numpy as np
import pytest

from submon.sync.evidence import Mask
from submon.watch.moments import CLIP, Moment, moment_in, most_spoken, places_of


def said(*lines: tuple[float, float], length: float = 120) -> Mask:
    mask: Mask = np.zeros(round(length * 100), bool)
    for start, end in lines:
        mask[round(start * 100) : round(end * 100)] = True
    return mask


def talk(start: float, end: float, spoken: float, pause: float) -> list[tuple[float, float]]:
    return [(float(at), float(at) + spoken) for at in np.arange(start, end, spoken + pause)]


def start_of(mask: Mask) -> float | None:
    found = moment_in(mask, CLIP)
    return found and found.start


def test_it_begins_a_second_before_the_first_line() -> None:
    assert moment_in(said(*talk(40, 110, 2, 2)), CLIP) == Moment(39.0, 10.0, True)


def test_never_within_the_line_before() -> None:
    assert start_of(said((0.0, 39.6), *talk(40, 110, 2, 2))) == pytest.approx(39.6)


def test_a_short_pause_is_inside_a_line() -> None:
    assert start_of(said((0.0, 39.8), *talk(40, 110, 2, 2))) == pytest.approx(43.0)


def test_little_speech_is_passed_over_for_more() -> None:
    found = moment_in(said((5.0, 9.9), *talk(60, 110, 2, 2)), CLIP)
    assert found
    assert found.is_good
    assert found.start == 59.0


def test_nearly_all_speech_only_when_nothing_else_is_there() -> None:
    dense = talk(10, 119, 9.0, 0.5)
    found = moment_in(said(*dense), CLIP)
    assert found
    assert not found.is_good
    calm = said(*talk(10, 60, 9.0, 0.5), *talk(70, 119, 2, 2))
    chosen = moment_in(calm, CLIP)
    assert chosen
    assert chosen.is_good


@pytest.mark.parametrize(("spoken", "start"), [(2.9, None), (3.0, 49.0)])
def test_too_little_speech(spoken: float, start: float | None) -> None:
    assert start_of(said((50.0, 50.0 + spoken))) == start


def test_a_click_is_no_line() -> None:
    assert start_of(said((20.0, 20.1), *talk(40, 110, 2, 2))) == 39.0


def test_a_line_at_the_edge_is_no_beginning() -> None:
    assert start_of(said((0.0, 8.0))) is None
    assert start_of(said((105.0, 118.0))) is None
    assert moment_in(said(length=0), CLIP) is None


def test_a_video_that_begins_with_a_line() -> None:
    short = said((0, 6), (7, 13), (15, 22), length=25)
    assert moment_in(short, CLIP) is None
    assert moment_in(short, CLIP, is_beginning=True) == Moment(0.0, 17.0, False)


def test_where_the_most_speech_is() -> None:
    assert most_spoken(said((0, 120)), CLIP) == Moment(0.0, 20.0, False)
    assert most_spoken(said((0, 5), (90, 120)), CLIP) == Moment(90.0, 20.0, False)
    assert most_spoken(said((50, 52.9)), CLIP) is None
    assert most_spoken(said((0, 10), length=10), CLIP) is None


def test_places() -> None:
    assert places_of(7200) == {"start": (720, 3600), "middle": (3600, 6120), "end": (6120, 7200)}
    assert places_of(179) == {"start": (0, 179)}
    assert places_of(None) == {"start": (0, inf)}
