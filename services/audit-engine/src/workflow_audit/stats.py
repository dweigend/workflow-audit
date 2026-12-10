from collections import Counter
from collections.abc import Callable, Sequence
from math import sqrt
from random import Random
from statistics import fmean, median, quantiles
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
    values: Sequence[T],
    measure: Callable[[Sequence[T]], float | None],
    draws: int = 500,
) -> tuple[float | None, float | None]:
    if not values:
        return None, None
    rng = Random(42)
    distribution = [
        estimate
        for _ in range(draws)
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
    return _bootstrap_ci([later - earlier for earlier, later in pairs], fmean)


def _centered_ranks(counts: list[int], n: int) -> list[int]:
    # Twice the centered midrank keeps ties exact and avoids floating-point sums.
    before = -n
    ranks = []
    for count in counts:
        ranks.append(before + count)
        before += 2 * count
    return ranks


def spearman(
    pairs: Sequence[tuple[float, float]],
) -> tuple[float | None, float | None, float | None]:
    n = len(pairs)
    x_ids = {v: i for i, v in enumerate(sorted({x for x, _ in pairs}))}
    y_ids = {v: i for i, v in enumerate(sorted({y for _, y in pairs}))}
    if min(len(x_ids), len(y_ids)) < 2:
        return None, None, None
    indexed = [(x_ids[x], y_ids[y]) for x, y in pairs]

    def estimate(sample: Sequence[tuple[int, int]]) -> float | None:
        weights = Counter(sample)
        xs, ys = [0] * len(x_ids), [0] * len(y_ids)
        for (x, y), weight in weights.items():
            xs[x] += weight
            ys[y] += weight
        rx, ry = _centered_ranks(xs, n), _centered_ranks(ys, n)
        var_x = sum(w * r * r for w, r in zip(xs, rx))
        var_y = sum(w * r * r for w, r in zip(ys, ry))
        if not (var_x and var_y):
            return None
        covariance = sum(w * rx[x] * ry[y] for (x, y), w in weights.items())
        return covariance / sqrt(var_x * var_y)

    low, high = _bootstrap_ci(indexed, estimate, draws=160)
    return estimate(indexed), low, high
