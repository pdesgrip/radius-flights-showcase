"""Scoring engine.

The agreed model:

* Score = weighted blend of four components, each normalized to 0..1
  **within the current result set** (relative scoring).
* Default weights: cost 50, time 30, comfort 10, directness 20.
  Weights are normalized by their sum, so any positive numbers work.
* Cost and time are normalized with **outlier clamping** (Tukey fences:
  quartiles ± 1.5×IQR) so one absurd outlier can't compress everyone
  else's scores. Plain 10th/90th percentile clamping fails on the small
  result sets typical here (5–15 flights) — interpolation lets the
  outlier stretch the range anyway.
* Directness is non-linear: direct = 1.0, one stop = 0.4, two+ = 0.0.
  A layover carries risk beyond the minutes it adds.
* Filters are hard constraints applied BEFORE scoring — weights rank
  the acceptable options, filters define what's acceptable.
"""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_WEIGHTS = {"cost": 50.0, "time": 30.0, "comfort": 10.0, "directness": 20.0}

DIRECTNESS_BY_STOPS = {0: 1.0, 1: 0.4}
IQR_FENCE = 1.5


@dataclass(frozen=True)
class Scorable:
    """The minimal facts the engine needs about one option."""

    key: str
    true_cost_eur: float
    door_to_door_minutes: int
    comfort: float  # 1.0 .. 5.0
    directness: float  # 0..1 component, averaged across legs for round trips


def directness_component(stops: int) -> float:
    return DIRECTNESS_BY_STOPS.get(stops, 0.0)


def _percentile(sorted_values: list[float], q: float) -> float:
    """Linear-interpolated percentile of an already-sorted list."""
    if len(sorted_values) == 1:
        return sorted_values[0]
    pos = q * (len(sorted_values) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = pos - lo
    return sorted_values[lo] * (1 - frac) + sorted_values[hi] * frac


def normalize(values: list[float], value: float, lower_is_better: bool) -> float:
    """Normalize ``value`` to 0..1 against the outlier-clamped spread of ``values``.

    The range is min..max of the set, but fenced at quartiles ± 1.5×IQR
    (Tukey's rule). An extreme outlier is pinned to the fence instead of
    stretching the scale for everyone else; without outliers this is a
    plain min-max.

    If every option is identical on this axis, the axis is uninformative
    and everyone gets 1.0 (neutral — it neither helps nor hurts anyone
    relative to the others).

    If the values differ but the fence collapses to a single point — the
    exact condition is Q1 == Q3 while the raw minimum and maximum differ
    (four equal values out of five do it; three out of four do not) — the
    fence is useless, not the axis:
    normalising against it would score every option 1.0 and hide a real
    difference (a 600 beside four 100s; one airline dominating a result
    set on comfort). The range then falls back to the raw min..max, which
    keeps the ordering; without a spread there is no outlier to protect
    the others from.
    """
    s = sorted(values)
    if s[0] == s[-1]:
        return 1.0
    q1 = _percentile(s, 0.25)
    q3 = _percentile(s, 0.75)
    iqr = q3 - q1
    lo = max(s[0], q1 - IQR_FENCE * iqr)
    hi = min(s[-1], q3 + IQR_FENCE * iqr)
    if hi == lo:
        lo, hi = s[0], s[-1]
    clamped = min(max(value, lo), hi)
    n = (clamped - lo) / (hi - lo)
    return 1.0 - n if lower_is_better else n


def score_options(
    options: list[Scorable],
    weights: dict[str, float] | None = None,
) -> dict[str, tuple[float, dict[str, float]]]:
    """Score a set of options against each other.

    Returns ``{key: (score_0_to_100, component_breakdown)}``.
    Scores are only meaningful within this set — that is by design.
    """
    if not options:
        return {}

    w = dict(DEFAULT_WEIGHTS)
    if weights:
        w.update({k: float(v) for k, v in weights.items() if k in w and float(v) >= 0})
    total_w = sum(w.values())
    if total_w <= 0:
        w, total_w = dict(DEFAULT_WEIGHTS), sum(DEFAULT_WEIGHTS.values())

    costs = [o.true_cost_eur for o in options]
    times = [float(o.door_to_door_minutes) for o in options]
    comforts = [o.comfort for o in options]

    out: dict[str, tuple[float, dict[str, float]]] = {}
    for o in options:
        components = {
            "cost": normalize(costs, o.true_cost_eur, lower_is_better=True),
            "time": normalize(times, float(o.door_to_door_minutes), lower_is_better=True),
            "comfort": normalize(comforts, o.comfort, lower_is_better=False),
            "directness": o.directness,
        }
        score = 100.0 * sum(w[k] * components[k] for k in w) / total_w
        out[o.key] = (round(score, 1), {k: round(v, 3) for k, v in components.items()})
    return out
