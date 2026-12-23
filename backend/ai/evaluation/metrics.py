"""Deterministic metrics. ``None`` means not measured or undefined, never zero."""

import math
import statistics
from collections.abc import Iterable, Sequence

from backend.ai.contracts import Contract


class Counts(Contract):
    tp: int
    fp: int
    fn: int


def confusion(predicted: Iterable[str], truth: Iterable[str]) -> Counts:
    said, real = set(predicted), set(truth)
    return Counts(tp=len(said & real), fp=len(said - real), fn=len(real - said))


def ratio(part: float | None, whole: float | None) -> float | None:
    """Undefined when the denominator is zero or either side is unmeasured."""
    if part is None or whole is None or whole == 0:
        return None
    return part / whole


def precision(c: Counts) -> float | None:
    return ratio(c.tp, c.tp + c.fp)


def recall(c: Counts) -> float | None:
    return ratio(c.tp, c.tp + c.fn)


def f1(c: Counts) -> float | None:
    """2TP / (2TP+FP+FN): 0 for a complete miss, undefined only if both are empty."""
    return ratio(2 * c.tp, 2 * c.tp + c.fp + c.fn)


def mean(values: Iterable[float | None]) -> float | None:
    known = [v for v in values if v is not None]
    return sum(known) / len(known) if known else None


def median(values: Sequence[float]) -> float | None:
    return statistics.median(values) if values else None


def p95(values: Sequence[float]) -> float | None:
    """Nearest rank: the value at position ceil(0.95 n). Below n=20 it is the max."""
    if not values:
        return None
    return sorted(values)[math.ceil(0.95 * len(values)) - 1]


def total(values: Sequence[float | None]) -> float | None:
    """A sum only if every part was measured; a partial sum would mislead."""
    if not values or any(v is None for v in values):
        return None
    return sum(values)
