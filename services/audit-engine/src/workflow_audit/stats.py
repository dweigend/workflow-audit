from collections.abc import Callable, Sequence
from itertools import groupby
from math import sqrt
from random import Random
from statistics import StatisticsError, correlation, mean, median, quantiles
from typing import TypedDict


class Rate(TypedDict):
    k: int
    n: int
    rate: float | None
    low: float | None
    high: float | None


def wilson(k: int, n: int) -> Rate:
    if n == 0:
        return Rate(k=k, n=n, rate=None, low=None, high=None)
    z = 1.959963984540054
    rate = k / n
    denominator = 1 + z**2 / n
    center = (rate + z**2 / (2 * n)) / denominator
    half = z * sqrt((rate * (1 - rate) + z**2 / (4 * n)) / n) / denominator
    return Rate(
        k=k,
        n=n,
        rate=rate,
        low=0.0 if k == 0 else max(0.0, center - half),
        high=1.0 if k == n else min(1.0, center + half),
    )


def _bootstrap_ci[T](
    values: Sequence[T], measure: Callable[[Sequence[T]], float | None]
) -> tuple[float | None, float | None]:
    if not values:
        return None, None
    rng = Random(42)
    distribution = [
        estimate
        for _ in range(500)
        if (estimate := measure(rng.choices(values, k=len(values)))) is not None
    ]
    if len(distribution) < 2:
        return None, None
    limits = quantiles(distribution, n=40, method="inclusive")
    return limits[0], limits[-1]


def bootstrap_median_ci(values: Sequence[float]) -> tuple[float | None, float | None]:
    return _bootstrap_ci(values, median)


def paired_mean_delta_ci(
    pairs: Sequence[tuple[float, float]],
) -> tuple[float | None, float | None]:
    return _bootstrap_ci([later - earlier for earlier, later in pairs], mean)


def _ranks(values: Sequence[float]) -> list[float]:
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    start = 0
    for _, ties in groupby(order, key=values.__getitem__):
        indexes = list(ties)
        stop = start + len(indexes)
        for index in indexes:
            ranks[index] = (start + stop - 1) / 2
        start = stop
    return ranks


def _rho(pairs: Sequence[tuple[float, float]]) -> float | None:
    if len(pairs) < 2:
        return None
    x, y = zip(*pairs, strict=True)
    try:
        return correlation(_ranks(x), _ranks(y))
    except StatisticsError:
        return None


def spearman(
    pairs: Sequence[tuple[float, float]],
) -> tuple[float | None, float | None, float | None]:
    rho = _rho(pairs)
    low, high = _bootstrap_ci(pairs, _rho) if rho is not None else (None, None)
    return rho, low, high
