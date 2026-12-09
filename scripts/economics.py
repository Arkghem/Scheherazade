"""Closed-form granularity cost model.

Model (from PLAN.md), all times in the same unit (seconds):

    E(k) = (1 - d) * (T + k*s) / ((1 - P_k) * T)
    P_k  = 1 - exp(-T / (k * mttf))

``T`` is the uninterrupted render time of the frame, ``k`` the number of
chunks it is split into, ``s`` the per-invocation startup cost (scene parse +
BVH build), ``mttf`` the mean time to interruption and ``d`` the spot
discount.  ``E`` is the expected cost relative to rendering on-demand.

Substituting ``a = s / mttf`` and ``x = T / (k * mttf)``:

    E = (1 - d) * e^x * (1 + a/x)

whose derivative vanishes at

    x^2 + a*x - a = 0   ->   x* = (sqrt(a^2 + 4a) - a) / 2

so the optimal granularity is closed form:

    k* = T / (x* * mttf)

Spot is worth it iff ``E(k*) < 1`` (equivalently, measured recovery overhead
``R < 1/(1-d)``).
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from pathlib import Path


def interrupt_probability(T: float, k: int, mttf: float) -> float:
    if T <= 0 or k <= 0 or mttf <= 0:
        raise ValueError("T, k, mttf must be positive")
    return 1.0 - math.exp(-T / (k * mttf))


def expected_cost(
    T: float, k: float, mttf: float, s: float, discount: float = 0.0
) -> float:
    """Expected cost relative to on-demand (1.0 == no worse than on-demand)."""
    if T <= 0 or k <= 0 or mttf <= 0:
        raise ValueError("T, k, mttf must be positive")
    if s < 0:
        raise ValueError("s must be >= 0")
    if not 0.0 <= discount < 1.0:
        raise ValueError("discount must be in [0, 1)")
    survival = math.exp(-T / (k * mttf))
    if survival <= 0.0:
        return math.inf
    return (1.0 - discount) * (T + k * s) / (survival * T)


def optimal_x(a: float) -> float:
    """Argmin of ``e^x * (1 + a/x)`` for ``a > 0``."""
    if a <= 0:
        raise ValueError("a must be positive")
    return (math.sqrt(a * a + 4.0 * a) - a) / 2.0


def optimal_k(T: float, mttf: float, s: float) -> float:
    """Unconstrained optimal chunk count (k >= 1).

    With zero startup cost, finer is always better and this returns inf.
    """
    if T <= 0 or mttf <= 0:
        raise ValueError("T and mttf must be positive")
    if s <= 0:
        return math.inf
    x = optimal_x(s / mttf)
    return T / (x * mttf)


def minimum_cost(T: float, mttf: float, s: float, discount: float = 0.0) -> float:
    k = optimal_k(T, mttf, s)
    if math.isinf(k):
        return 1.0 - discount
    return expected_cost(T, k, mttf, s, discount)


def break_even_discount(T: float, mttf: float, s: float) -> float:
    """Discount at which spot breaks even against on-demand.

    Spot cost is ``(1-d) * E_min`` in on-demand units, so it wins iff
    ``d > 1 - 1/E_min``.
    """
    return 1.0 - 1.0 / minimum_cost(T, mttf, s, discount=0.0)


def sweep(
    T: float,
    mttf: float,
    s: float,
    discount: float,
    k_min: int = 1,
    k_max: int = 512,
    points: int = 40,
) -> list[dict]:
    ks = sorted({max(1, int(round(math.exp(u)))) for u in _logspace(k_min, k_max, points)})
    return [
        {
            "k": k,
            "E": expected_cost(T, k, mttf, s, discount),
            "P_k": interrupt_probability(T, k, mttf),
        }
        for k in ks
    ]


def _logspace(lo: float, hi: float, n: int) -> list[float]:
    if n <= 1:
        return [math.log(lo)]
    lo, hi = math.log(lo), math.log(hi)
    return [lo + (hi - lo) * i / (n - 1) for i in range(n)]


def _write_csv(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _plot(path: Path, rows: list[dict], k_star: float, title: str) -> bool:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(6, 4))
    ax.plot([r["k"] for r in rows], [r["E"] for r in rows], marker="o", ms=3)
    if math.isfinite(k_star):
        ax.axvline(k_star, ls="--", color="tab:red", label=f"k* = {k_star:.1f}")
        ax.legend()
    ax.axhline(1.0, ls=":", color="tab:gray", label="on-demand")
    ax.set_xscale("log", base=2)
    ax.set_xlabel("chunks k")
    ax.set_ylabel("expected cost vs on-demand")
    ax.set_title(title)
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--T", type=float, required=True, help="frame time, uninterrupted")
    parser.add_argument("--mttf", type=float, required=True)
    parser.add_argument("--s", type=float, required=True, help="per-chunk startup cost")
    parser.add_argument("--d", type=float, default=0.0, help="spot discount, e.g. 0.7")
    parser.add_argument("--kmax", type=int, default=512)
    parser.add_argument("--csv", type=Path, default=None)
    parser.add_argument("--png", type=Path, default=None)
    args = parser.parse_args(argv)

    k_star = optimal_k(args.T, args.mttf, args.s)
    e_min = minimum_cost(args.T, args.mttf, args.s, args.d)
    rows = sweep(args.T, args.mttf, args.s, args.d, 1, args.kmax)

    print(f"T={args.T} mttf={args.mttf} s={args.s} d={args.d}")
    print(f"k* = {k_star:.2f}   E(k*) = {e_min:.4f}")
    print(f"break-even discount: {break_even_discount(args.T, args.mttf, args.s):.4f}")
    print(f"spot wins iff measured overhead R < {1 / (1 - args.d):.3f}")

    for row in rows:
        if row["k"] in (1, 4, 16, 64, 256) or abs(row["k"] - k_star) < 0.5:
            print(f"  k={row['k']:4d}  E={row['E']:.4f}  P_k={row['P_k']:.3f}")

    if args.csv:
        _write_csv(args.csv, rows)
        print(f"wrote {args.csv}")
    if args.png:
        ok = _plot(args.png, rows, k_star, f"T={args.T} mttf={args.mttf} s={args.s} d={args.d}")
        print(f"wrote {args.png}" if ok else "matplotlib not installed; skipped plot")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
