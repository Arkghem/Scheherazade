from __future__ import annotations

import math

import pytest

from scripts import economics as eco


def test_matches_plan_example():
    # PLAN.md: T=30, mttf=10, s=0.5, d=0.7 -> k=1 costs 6.13, k=16 costs 0.46
    assert eco.expected_cost(30, 1, 10, 0.5, 0.7) == pytest.approx(6.13, abs=0.01)
    assert eco.expected_cost(30, 16, 10, 0.5, 0.7) == pytest.approx(0.458, abs=0.005)
    k_star = eco.optimal_k(30, 10, 0.5)
    assert k_star == pytest.approx(15.0, abs=0.2)


def test_closed_form_matches_grid_search():
    for T, mttf, s in [(30, 10, 0.5), (600, 300, 2.0), (60, 30, 0.05)]:
        k_star = eco.optimal_k(T, mttf, s)
        grid = range(1, 5000)
        best = min(grid, key=lambda k: eco.expected_cost(T, k, mttf, s))
        assert abs(best - k_star) <= max(2.0, 0.01 * k_star)


def test_zero_startup_cost_means_finer_is_free():
    assert math.isinf(eco.optimal_k(30, 10, 0.0))
    assert eco.minimum_cost(30, 10, 0.0, 0.0) == 1.0


def test_break_even_discount():
    # At k*, cost == (1-d)*min_cost, so spot wins iff d > 1 - 1/min_cost.
    T, mttf, s = 30, 10, 0.5
    min_cost = eco.minimum_cost(T, mttf, s)
    assert eco.break_even_discount(T, mttf, s) == pytest.approx(1 - 1 / min_cost)
    assert eco.expected_cost(T, eco.optimal_k(T, mttf, s), mttf, s, 0.7) < 1.0


def test_sweep_is_monotone_in_k_at_the_ends():
    rows = eco.sweep(30, 10, 0.5, 0.7, 1, 512, 20)
    assert rows[0]["k"] == 1
    assert rows[-1]["k"] <= 512
    assert rows[0]["E"] > rows[len(rows) // 2]["E"]
    assert rows[len(rows) // 2]["E"] <= rows[-1]["E"]


def test_validation():
    with pytest.raises(ValueError):
        eco.expected_cost(0, 1, 10, 0.5)
    with pytest.raises(ValueError):
        eco.expected_cost(30, 1, 10, -1)
    with pytest.raises(ValueError):
        eco.expected_cost(30, 1, 10, 0.5, discount=1.0)
