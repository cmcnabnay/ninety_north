"""Monte Carlo simulator for Ninety North.

A player is modelled by how deeply they reach into each prompt's prescored answer list:

    P(rank = k) = (1 - q) * q**(k-1),   q = exp(-1 / tau),   k = 1..N

Rank 1 is the most obvious answer (lowest niche score), rank N the most obscure. `tau` is the
knowledge-depth knob: larger tau means the player reaches further down the list.

The simulation picks 5 random prompts, draws one rank per prompt, looks up that answer's niche
score, converts it with the same curve as app.py, and repeats many times. Pass rate is the share
of runs whose 5-round total reaches GOAL_DEG.

Examples:
    uv run python simulate.py --top-k 20 --miss-rate 0.08
    uv run python simulate.py --tau 11.5 --miss-rate 0.08
    uv run python simulate.py --target-niche 25 --runs 200000
    uv run python simulate.py --selection uniform --top-k 10 --miss-rate 0.08

`--top-k` uses the mean niche score of each prompt's first K answers as the target, then solves
for the tau whose expected niche equals that target. That is a calibration to an assumption, not
an estimate from real players. To estimate tau from real play, record the rank of every answer
and fit q = 1 - 1 / mean(rank), tau = -1 / log(q).
"""
from __future__ import annotations

import argparse
import json
import math
import random
import statistics

import answer_bank
from app import EXPONENTS, GOAL_DEG, ROUNDS, degrees_for

PROMPTS: list[str] = json.loads((answer_bank.HERE / "prompts.json").read_text())
BANKS = [(p, answer_bank.get(p)) for p in PROMPTS]
BANKS = [(p, b) for p, b in BANKS if b is not None]


def sample_rank(rng: random.Random, n: int, tau: float) -> int:
    """Draw k in 1..n from the truncated geometric distribution with parameter tau."""
    if tau <= 0:
        return 1
    q = math.exp(-1.0 / tau)
    if q >= 1.0 - 1e-12:
        return rng.randrange(n) + 1
    u = rng.random()
    k = int(math.log(1.0 - u * (1.0 - q ** n)) / math.log(q)) + 1
    return max(1, min(n, k))


def expected_niche(tau: float) -> float:
    """Mean niche score per round under tau, averaged over the prompt pool."""
    total = 0.0
    for _, bank in BANKS:
        q = math.exp(-1.0 / tau)
        weights = [q ** i for i in range(len(bank.entries))]
        z = sum(weights)
        total += sum(w * e["niche"] for w, e in zip(weights, bank.entries)) / z
    return total / len(BANKS)


def tau_for_target(target: float) -> float:
    """Solve for the tau whose expected niche score equals target (bisection)."""
    lo, hi = 1e-3, 1000.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if expected_niche(mid) < target:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def top_k_target(k: int) -> float:
    """Mean niche of the first k answers, averaged over every prompt."""
    means = []
    for _, bank in BANKS:
        entries = bank.entries[:k]
        means.append(sum(e["niche"] for e in entries) / len(entries))
    return statistics.mean(means)


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, int(round(p * (len(ordered) - 1)))))]


def simulate(tau: float, runs: int, rounds: int, miss_rate: float, seed: int,
             uniform_top: int | None = None, exponent: float = EXPONENTS[0]) -> dict:
    rng = random.Random(seed)
    totals: list[float] = []
    niches: list[float] = []
    for _ in range(runs):
        total = 0.0
        for prompt, bank in rng.sample(BANKS, rounds):
            if rng.random() < miss_rate:
                niches.append(0.0)
                continue
            n = len(bank.entries)
            if uniform_top is not None:
                k = rng.randrange(min(n, uniform_top)) + 1
            else:
                k = sample_rank(rng, n, tau)
            niche = bank.entries[k - 1]["niche"]
            niches.append(niche)
            total += degrees_for(niche, exponent)
        totals.append(total)
    passed = sum(t >= GOAL_DEG for t in totals)
    return {
        "pass_rate": passed / runs,
        "tries": runs / passed if passed else float("inf"),
        "mean_total": statistics.mean(totals),
        "median_total": statistics.median(totals),
        "p10_total": percentile(totals, 0.10),
        "p90_total": percentile(totals, 0.90),
        "mean_niche": statistics.mean(niches),
        "totals": totals,
    }


def histogram(totals: list[float], width: int = 30) -> str:
    bins: dict[int, int] = {}
    for t in totals:
        bins[int(t // width) * width] = bins.get(int(t // width) * width, 0) + 1
    lines = []
    for lo in sorted(bins):
        pct = bins[lo] / len(totals) * 100
        marker = "  <-- pole" if lo <= GOAL_DEG < lo + width else ""
        lines.append(f"  {lo:3d}-{lo + width - 1:3d}°  {'#' * round(pct / 2):50s} {pct:4.1f}%{marker}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--tau", type=float, help="explicit geometric depth parameter")
    group.add_argument("--top-k", type=int, help="calibrate tau to the mean niche of the top K answers")
    group.add_argument("--target-niche", type=float, help="calibrate tau to this expected niche score")
    ap.add_argument("--selection", choices=("geometric", "uniform"), default="geometric",
                    help="geometric = rank 1 most likely; uniform = every rank in 1..top-k equally likely")
    ap.add_argument("--runs", type=int, default=100_000)
    ap.add_argument("--rounds", type=int, default=ROUNDS)
    ap.add_argument("--miss-rate", type=float, default=0.0,
                    help="chance per round of an invalid/blank answer (scores 0)")
    ap.add_argument("--exponent", type=float, default=EXPONENTS[0],
                    help="scoring curve exponent (attempt 1: 1.0, then 0.8, 0.6, 0.4, 0.2)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--hist", action="store_true", help="print the distribution of run totals")
    args = ap.parse_args()

    if args.selection == "uniform":
        if not args.top_k:
            ap.error("--selection uniform needs --top-k")
        tau, target = 0.0, top_k_target(args.top_k)
        label = f"uniform over ranks 1..{args.top_k}"
    elif args.tau is not None:
        tau, target = args.tau, expected_niche(args.tau)
        label = f"geometric tau={tau:.2f}"
    elif args.top_k:
        target = top_k_target(args.top_k)
        tau = tau_for_target(target)
        label = f"geometric tau={tau:.2f} (calibrated to top-{args.top_k} mean niche)"
    elif args.target_niche is not None:
        target = args.target_niche
        tau = tau_for_target(target)
        label = f"geometric tau={tau:.2f} (calibrated to target niche)"
    else:
        ap.error("pick one of --tau, --top-k, --target-niche")
        raise SystemExit(2)

    result = simulate(tau, args.runs, args.rounds, args.miss_rate, args.seed,
                      args.top_k if args.selection == "uniform" else None, args.exponent)
    print(f"Selection: {label}")
    print(f"Target mean niche/round: {target:.2f}")
    print(f"Runs: {args.runs:,}  rounds/run: {args.rounds}  miss/round: {args.miss_rate:.0%}  exponent: {args.exponent}")
    print(f"Pass rate: {result['pass_rate'] * 100:.1f}%  (about 1 in {result['tries']:.1f} runs)")
    print(f"Mean niche/answer: {result['mean_niche']:.1f}")
    print(f"Total degrees: mean {result['mean_total']:.1f}°, median {result['median_total']:.1f}°, "
          f"p10 {result['p10_total']:.1f}°, p90 {result['p90_total']:.1f}°")
    if args.hist:
        print("\nDistribution of 5-round totals:")
        print(histogram(result["totals"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
