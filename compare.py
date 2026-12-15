#!/usr/bin/env python3
"""
Compare the average U-IPC of sampled experiments.

Every experiment is a timing.csv read with result.py's loader and slice flags. `pair` reports the
difference and ratio of the candidate against the baseline with confidence intervals; `chain` does
so for every consecutive step and for the whole chain, plus each step's share of the total change.
An estimate is adequate when its half-width is within --error of the estimate itself.

Exit code: 0 if every diff and ratio is adequate, -1 (255) if not.
"""

import argparse
import os
import statistics
import sys

import numpy as np
from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

import result

console = Console()


def main():
    parser = argparse.ArgumentParser(description="Compare the average U-IPC of sampled experiments from their timing.csv files")
    parser.add_argument("mode", choices=["pair", "chain"], help="pair: baseline candidate; chain: ordered list, consecutive steps + total + share of the total per step")
    parser.add_argument("timing_csvs", nargs="+", metavar="timing.csv")
    parser.add_argument("--names", nargs="+", help="Labels for the experiments (default: parent folder names)")
    parser.add_argument("--interval", type=int, default=result.INTERVAL, help="sys_cycles per timing.csv row (default: 100000)")
    parser.add_argument("-u", "--unit-size", type=int, default=1, help="Size of sampling unit in terms of INTERVAL (default: 1)")
    parser.add_argument("-i", "--index", type=int, default=2, help="Index of the sampling unit to analyze (default: 2)")
    parser.add_argument("--start-interval", type=int, default=None, help="Analyze the unit-size intervals starting at this interval instead of unit --index")
    parser.add_argument("-g", "--core-groups", help='Core groups to analyze separately (e.g., "0-7,8-15"). If not specified, all cores are one group.')
    parser.add_argument("--confidence", type=float, default=95.0, help="Confidence level (default: 95.0)")
    parser.add_argument("--error", type=float, default=0.05, help="Acceptable half-width relative to the estimate (default: 0.05)")
    parser.add_argument("--simultaneous", action="store_true", help="Bonferroni z: all diff statements hold together at the confidence level")
    args = parser.parse_args()
    result.INTERVAL = args.interval
    assert args.mode == "chain" or len(args.timing_csvs) == 2, "pair takes exactly two timing.csv files"
    assert len(args.timing_csvs) >= 2, "need at least two timing.csv files"
    names = args.names or [os.path.basename(os.path.dirname(os.path.abspath(p))) for p in args.timing_csvs]
    assert len(names) == len(args.timing_csvs), "--names must have one label per timing.csv"

    u_ipcs = []
    for path in args.timing_csvs:
        instructions_u, _ = result.load_sampling_unit(path, args.unit_size, args.index, args.start_interval)
        u_ipcs.append(instructions_u / (result.INTERVAL * args.unit_size * result.FREQ_GHZ))
    groups = result.parse_core_groups(args.core_groups) if args.core_groups else [list(range(u_ipcs[0].shape[1]))]

    count = len(u_ipcs)
    steps = [(k, k + 1) for k in range(count - 1)]
    statements = steps + ([(0, count - 1)] if count > 2 else [])
    if args.simultaneous:
        z = statistics.NormalDist().inv_cdf(1 - (1 - args.confidence / 100) / (2 * len(statements)))
    else:
        z = result.Z_SCORES.get(args.confidence, 1.96)
    if args.start_interval is not None:
        console.print(f"[green]Analyzing intervals [{args.start_interval}, {args.start_interval + args.unit_size}) ({args.unit_size} x {result.INTERVAL} cycles)[/green]")
    else:
        console.print(f"[green]Analyzing sampling unit {args.index} ({args.unit_size} x {result.INTERVAL} cycles)[/green]")
    console.print(f"[green]z = {z:.3f} ({'simultaneous' if args.simultaneous else 'individual'} {args.confidence:g} %), error {args.error}[/green]")

    all_adequate = True
    for group_idx, cores in enumerate(groups):
        samples = [u[:, cores].sum(axis=1) for u in u_ipcs]
        mu = np.array([s.mean() for s in samples])
        sd = np.array([s.std() for s in samples])
        n = np.array([len(s) for s in samples])
        var = sd**2 / n

        table = Table(title=f"Core Group {group_idx + 1}: cores {cores}", box=box.ROUNDED)
        for column in ("Experiment", "Valid snapshots", "Average U-IPC", "Standard deviation", "Coefficient of variation"):
            table.add_column(column, style="cyan" if column == "Experiment" else "green")
        for i in range(count):
            table.add_row(names[i], str(n[i]), f"{mu[i]:.4f}", f"{sd[i]:.4f}", f"{sd[i] / mu[i]:.4f}")
        console.print(table)

        # (label, estimate, half-width, |estimate| the half-width is relative to, units per run needed at equal n)
        rows = []
        for b, c in statements:
            diff = mu[c] - mu[b]
            rows.append((f"{names[b]} -> {names[c]} diff", diff, z * np.sqrt(var[b] + var[c]), abs(diff),
                         (z / (args.error * abs(diff)))**2 * (sd[b]**2 + sd[c]**2)))
            ratio = mu[c] / mu[b]
            rows.append((f"{names[b]} -> {names[c]} ratio", ratio, z * ratio * np.sqrt(var[b] / mu[b]**2 + var[c] / mu[c]**2), ratio,
                         (z / args.error)**2 * ((sd[b] / mu[b])**2 + (sd[c] / mu[c])**2)))
        if args.mode == "chain" and count > 2:
            total = np.zeros(count)
            total[0], total[-1] = -1, 1
            for b, c in steps:
                step = np.zeros(count)
                step[b], step[c] = -1, 1
                share = (step @ mu) / (total @ mu)
                # Delta method for a ratio of two correlated linear combinations of the means.
                var_share = (step**2 @ var - 2 * share * (step * total) @ var + share**2 * total**2 @ var) / (total @ mu)**2
                rows.append((f"{names[b]} -> {names[c]} share of {names[0]} -> {names[-1]}", share, z * np.sqrt(var_share), abs(share), None))

        table = Table(title=f"Core Group {group_idx + 1} Comparisons", box=box.ROUNDED)
        for column in ("Statement", "Estimate", "Half-width", "Relative", "Adequate", "Units per run needed"):
            table.add_column(column, style="cyan" if column == "Statement" else "green")
        for label, estimate, half_width, scale, needed in rows:
            adequate = half_width <= args.error * scale
            if needed is not None:
                all_adequate &= adequate
            table.add_row(label, f"{estimate:.4f}", f"{half_width:.4f}", f"{half_width / scale:.4f}",
                          Text("✓ Yes", style="green") if adequate else Text("✗ No", style="red"),
                          f"{needed:.1f}" if needed is not None else "-")
        console.print(table)

    if not all_adequate:
        console.print("[red]Error: Not all comparisons satisfy the error bound. Exiting with -1.[/red]")
        sys.exit(-1)


if __name__ == "__main__":
    main()
