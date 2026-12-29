"""Scoring engine tests — each test pins one rule from the agreed spec."""

from app.scoring import DEFAULT_WEIGHTS, Scorable, directness_component, normalize, score_options


def opt(key, cost, minutes, comfort, stops):
    # Tests express directness as a stop count for readability; the engine
    # takes the 0..1 component (enrichment averages it across legs).
    return Scorable(
        key=key,
        true_cost_eur=cost,
        door_to_door_minutes=minutes,
        comfort=comfort,
        directness=directness_component(stops),
    )


def test_default_weights_match_agreed_spec():
    assert DEFAULT_WEIGHTS == {"cost": 50.0, "time": 30.0, "comfort": 10.0, "directness": 20.0}


def test_directness_is_nonlinear():
    assert directness_component(0) == 1.0
    assert directness_component(1) == 0.4
    assert directness_component(2) == 0.0
    assert directness_component(3) == 0.0


def test_cheaper_and_faster_direct_flight_wins():
    a = opt("good", cost=180, minutes=300, comfort=4.0, stops=0)
    b = opt("bad", cost=260, minutes=420, comfort=4.0, stops=1)
    scores = score_options([a, b])
    assert scores["good"][0] > scores["bad"][0]


def test_scores_are_relative_to_the_result_set():
    a = opt("a", 100, 300, 3.0, 0)
    b = opt("b", 200, 300, 3.0, 0)
    c = opt("c", 400, 300, 3.0, 0)
    with_outlier = score_options([a, b, c])
    without = score_options([a, b])
    # b's cost score changes when the set changes — by design.
    assert with_outlier["b"][1]["cost"] != without["b"][1]["cost"]


def test_identical_axis_is_neutral():
    a = opt("a", 150, 300, 3.0, 0)
    b = opt("b", 150, 360, 3.0, 0)
    scores = score_options([a, b])
    assert scores["a"][1]["cost"] == 1.0
    assert scores["b"][1]["cost"] == 1.0


def test_outlier_clamp_protects_normal_options():
    costs = [100.0, 110.0, 120.0, 130.0, 600.0]
    # 130 is the worst "normal" option; clamping means it shouldn't be
    # rated nearly-as-good-as-the-best just because 600 exists.
    n = normalize(costs, 130.0, lower_is_better=True)
    assert n < 0.8


def test_custom_weights_change_the_winner():
    cheap_slow = opt("cheap", cost=90, minutes=480, comfort=2.2, stops=0)
    fast_dear = opt("fast", cost=240, minutes=290, comfort=4.2, stops=0)
    default = score_options([cheap_slow, fast_dear])
    time_obsessed = score_options(
        [cheap_slow, fast_dear], weights={"cost": 5, "time": 90, "comfort": 5, "directness": 0}
    )
    assert default["cheap"][0] > default["fast"][0]
    assert time_obsessed["fast"][0] > time_obsessed["cheap"][0]


def test_weights_need_not_sum_to_100():
    a = opt("a", 100, 300, 3.0, 0)
    b = opt("b", 200, 400, 4.0, 1)
    normalized = score_options([a, b], weights={"cost": 50, "time": 30, "comfort": 10, "directness": 20})
    doubled = score_options([a, b], weights={"cost": 100, "time": 60, "comfort": 20, "directness": 40})
    assert normalized["a"][0] == doubled["a"][0]


def test_empty_input_returns_empty():
    assert score_options([]) == {}


def test_single_option_scores_cleanly():
    only = opt("only", 150, 320, 3.5, 0)
    scores = score_options([only])
    assert scores["only"][0] == 100.0


def test_scores_depend_on_relative_costs_not_on_their_scale():
    """Batch P: every option of one search is priced for the same party, so
    scoring needs no party awareness — it normalises within the set. Pinned
    here as a property: doubling every cost (outlier fences included)
    changes no score and no component."""
    opts = [opt("a", 180, 300, 3.5, 0), opt("b", 260, 420, 4.0, 1), opt("c", 410, 280, 3.0, 0),
            opt("d", 95, 600, 2.5, 2), opt("e", 2000, 310, 3.0, 0)]
    doubled = [Scorable(key=o.key, true_cost_eur=o.true_cost_eur * 2,
                        door_to_door_minutes=o.door_to_door_minutes, comfort=o.comfort,
                        directness=o.directness) for o in opts]
    assert score_options(doubled) == score_options(opts)


# --- a collapsed clamp range must not hide real differences -----------------
# When Q1 == Q3 while the raw minimum and maximum differ (four equal values
# out of five do it; three out of four do not), the Tukey fence collapses to
# one point. That used to score EVERY option 1.0 on the
# axis — a 600 looked the same as four 100s. The fix falls back to the raw
# min..max range whenever the values differ but the fence does not.

COST_ONLY = {"cost": 100, "time": 0, "comfort": 0, "directness": 0}
TIME_ONLY = {"cost": 0, "time": 100, "comfort": 0, "directness": 0}
COMFORT_ONLY = {"cost": 0, "time": 0, "comfort": 100, "directness": 0}


def test_four_equal_cheap_options_each_outrank_a_dear_one():
    """Cost as the only weight: four at 100 and one at 600 — the 600 must
    not score like the 100s because the clamp range collapsed."""
    cheap = [opt(f"c{i}", 100, 300, 3.0, 0) for i in range(4)]
    dear = opt("dear", 600, 300, 3.0, 0)
    scores = score_options(cheap + [dear], weights=COST_ONLY)
    for o in cheap:
        assert scores[o.key][0] > scores["dear"][0]
    assert scores["dear"][1]["cost"] == 0.0


def test_one_cheap_option_outranks_four_equal_dear_ones():
    """The opposite shape: four at 600 and one at 100 — the 100 wins."""
    dear = [opt(f"d{i}", 600, 300, 3.0, 0) for i in range(4)]
    cheap = opt("cheap", 100, 300, 3.0, 0)
    scores = score_options(dear + [cheap], weights=COST_ONLY)
    for o in dear:
        assert scores["cheap"][0] > scores[o.key][0]
    assert scores["cheap"][1]["cost"] == 1.0


def test_four_equal_fast_options_each_outrank_a_slow_one():
    """The same shape on the time axis (lower is better)."""
    fast = [opt(f"f{i}", 200, 300, 3.0, 0) for i in range(4)]
    slow = opt("slow", 200, 900, 3.0, 0)
    scores = score_options(fast + [slow], weights=TIME_ONLY)
    for o in fast:
        assert scores[o.key][0] > scores["slow"][0]


def test_one_comfortable_option_outranks_four_equal_plainer_ones():
    """The same shape on the comfort axis (higher is better) — the likeliest
    case in practice, since one airline can dominate a result set: one
    5-rated option beside four 3-rated ones must come out on top."""
    plain = [opt(f"p{i}", 200, 300, 3.0, 0) for i in range(4)]
    comfy = opt("comfy", 200, 300, 5.0, 0)
    scores = score_options(plain + [comfy], weights=COMFORT_ONLY)
    for o in plain:
        assert scores["comfy"][0] > scores[o.key][0]
    assert scores["comfy"][1]["comfort"] == 1.0


def test_a_small_difference_among_many_equal_values_is_not_erased():
    """Seven at 100 and one at 104: not all equal, so not all neutral — the
    seven stay tied with one another, and each outranks the 104."""
    values = [100.0] * 7 + [104.0]
    assert normalize(values, 100.0, lower_is_better=True) == 1.0
    assert normalize(values, 104.0, lower_is_better=True) == 0.0
    seven = [opt(f"s{i}", 100, 300, 3.0, 0) for i in range(7)]
    one = opt("one", 104, 300, 3.0, 0)
    scores = score_options(seven + [one], weights=COST_ONLY)
    tied = {scores[o.key][0] for o in seven}
    assert len(tied) == 1                                   # the seven are tied with one another
    for o in seven:
        assert scores[o.key][0] > scores["one"][0]          # and each outranks the 104
