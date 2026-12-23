"""Metric arithmetic on hand-computed values. Nothing here is a measurement."""

import pytest

from backend.ai.evaluation import metrics as m


def test_confusion_and_ratios():
    c = m.confusion(["a", "b", "x", "x"], ["a", "b", "c"])
    assert (c.tp, c.fp, c.fn) == (2, 1, 1)
    assert m.precision(c) == m.recall(c) == m.f1(c) == pytest.approx(2 / 3)


def test_perfect_prediction():
    c = m.confusion(["a"], ["a"])
    assert m.precision(c) == m.recall(c) == m.f1(c) == 1


@pytest.mark.parametrize(
    "said, truth, expected",
    [
        ([], ["a"], (None, 0, 0)),  # nothing predicted: a miss, not perfect
        (["a"], [], (0, None, 0)),  # only false positives
        ([], [], (None, None, None)),  # nothing to find and nothing said
        (["x"], ["a"], (0, 0, 0)),
    ],
)
def test_zero_denominators(said, truth, expected):
    c = m.confusion(said, truth)
    assert (m.precision(c), m.recall(c), m.f1(c)) == expected


def test_latency_percentiles():
    assert m.median([]) is None and m.p95([]) is None
    assert m.median([4, 1, 3, 2]) == 2.5
    assert m.p95(list(range(1, 21))) == 19 and m.p95([5, 9, 1]) == 9


def test_missing_values_are_never_zero():
    assert m.total([]) is None and m.total([3, None]) is None
    assert m.total([0, 0]) == 0 and m.ratio(0, 0) is None
    assert m.ratio(None, 4) is None and m.mean([None]) is None
    assert m.mean([None, 1, 0]) == 0.5
