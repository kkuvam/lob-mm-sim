#!/usr/bin/env python3
"""Generate publication charts + a Markdown summary from simulation results.

Default (turnkey) mode runs the replay binary on one event file for three
strategies — symmetric, av, tox-as (30s window, pull 0.8) — plus a latency
sweep for one strategy, then reads the resulting trades.csv / bench.json /
bench_sweep.json files and produces:

  docs/images/markout_curves.png   mean adverse-selection markout (bps,
                                   +/- 1 SE) at +100ms / +1s / +5s / +30s
  docs/images/latency_sweep.png    dual panel: MTM net PnL vs latency;
                                   inventory variance & fill count vs latency

and prints a Markdown summary table ready to paste into the README.

Markout convention (adverse selection): for a fill at price P with our order
on side s, markout_h = sign * (mid_{t+h} - P) / P in bps, where sign = +1 for
bid fills (we bought) and -1 for ask fills (we sold). Positive = favorable
(mid moved our way after the fill); negative = adverse (we were picked off).

Note: horizons that extend past the end of the replay clamp to the last
observed mid (see MetricsLogger::mid_at); with long runs this edge effect
is negligible.

Usage:
  python3 scripts/analyze_results.py --events build/events.bin
  python3 scripts/analyze_results.py --no-rerun          # reuse results/
  python3 scripts/analyze_results.py --sweep-strategy tox-as --latencies 10000,1000000

Requires: pandas, matplotlib (venv), and a built build/lobmm_sim.
"""
import argparse
import json
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Optional

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent          # cpp_lob_sim/scripts
PROJECT = HERE.parent                           # cpp_lob_sim

HORIZONS_S = [0.1, 1.0, 5.0, 30.0]
HORIZON_COLS = ["mid_plus_100ms", "mid_plus_1s", "mid_plus_5s", "mid_plus_30s"]
HORIZON_LABELS = ["+100ms", "+1s", "+5s", "+30s"]

# (slug, sim strategy args, display label, color)
STRATEGIES = [
    ("symmetric", ["--strategy", "symmetric"], "symmetric", "#1f77b4"),
    ("av", ["--strategy", "av"], "av", "#ff7f0e"),
    ("tox_as_30s_08",
     ["--strategy", "tox-as", "--tox-tfi-window-ms", "30000",
      "--tox-tfi-pull", "0.8"],
     "tox-as (30s, pull 0.8)", "#2ca02c"),
]

plt.rcParams.update({
    "figure.dpi": 120,
    "savefig.dpi": 200,
    "font.size": 11,
    "axes.grid": True,
    "grid.alpha": 0.3,
    "axes.spines.top": False,
    "legend.frameon": False,
})


def run_sim(sim_bin: Path, events: Path, out_dir: Path, extra_args: list,
            latency_sweep: Optional[str] = None) -> None:
    cmd = [str(sim_bin), "--events", str(events), "--out-dir", str(out_dir)]
    cmd += extra_args
    if latency_sweep:
        cmd += ["--latency-sweep", latency_sweep]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        sys.exit(f"sim failed ({' '.join(cmd)}):\n{proc.stderr}")


def markout_stats(trades: pd.DataFrame) -> list[tuple[float, float, int]]:
    """Per-horizon (mean bps, SE bps, n fills). Empty list if no fills."""
    if trades.empty:
        return []
    price = trades["fill_price"].to_numpy(dtype=float)
    sign = np.where(trades["side"].to_numpy() == "bid", 1.0, -1.0)
    out = []
    for col in HORIZON_COLS:
        mid = trades[col].to_numpy(dtype=float)
        bps = sign * (mid - price) / price * 1e4
        n = len(bps)
        mean = float(np.mean(bps))
        se = float(np.std(bps, ddof=1) / np.sqrt(n)) if n >= 2 else 0.0
        out.append((mean, se, n))
    return out


def chart_markouts(per_strategy: dict, out_png: Path) -> None:
    fig, ax = plt.subplots(figsize=(7, 4.5))
    for slug, _args, label, color in STRATEGIES:
        stats = per_strategy[slug]["markouts"]
        if not stats:
            print(f"warning: {label} has no fills; curve skipped", file=sys.stderr)
            continue
        means = [s[0] for s in stats]
        ses = [s[1] for s in stats]
        ns = [s[2] for s in stats]
        ax.errorbar(HORIZONS_S, means, yerr=ses, marker="o", capsize=3,
                    label=label, color=color, linewidth=1.8, markersize=5)
    ax.axhline(0.0, color="black", linewidth=0.8, linestyle="--")
    ax.set_xscale("log")
    ax.set_xticks(HORIZONS_S)
    ax.set_xticklabels(HORIZON_LABELS)
    ax.set_xlabel("Horizon after fill")
    ax.set_ylabel("Markout (bps)\npositive = favorable, negative = adverse")
    ax.set_title("Adverse-selection markouts by strategy")
    ax.legend()
    fig.tight_layout()
    fig.savefig(out_png)
    plt.close(fig)


def fmt_latency(ns: float) -> str:
    if ns < 1e6:
        return f"{ns / 1e3:g} \u00b5s"
    return f"{ns / 1e6:g} ms"


def chart_latency(sweep: list[dict], out_png: Path, strategy_label: str) -> None:
    lat = [s["order_latency_ns"] for s in sweep]
    mtm = [s["mtm_pnl_net_fees_usd"] for s in sweep]
    inv_var = [s["inventory_variance"] for s in sweep]
    fills = [s["total_fills"] for s in sweep]

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(7, 6.2), sharex=True)

    ax1.plot(lat, mtm, marker="o", color="#d62728", linewidth=1.8)
    ax1.set_ylabel("MTM net PnL (USD)")
    ax1.set_title(f"Latency sensitivity — {strategy_label}")
    ax1.axhline(0.0, color="black", linewidth=0.8, linestyle="--")

    ax2.plot(lat, inv_var, marker="s", color="#ff7f0e", linewidth=1.8,
             label="inventory variance (lots\u00b2)")
    ax2.set_ylabel("Inventory variance (lots\u00b2)", color="#ff7f0e")
    ax2.tick_params(axis="y", labelcolor="#ff7f0e")
    ax2b = ax2.twinx()
    ax2b.plot(lat, fills, marker="^", color="#1f77b4", linewidth=1.8,
              label="fills")
    ax2b.set_ylabel("Fills", color="#1f77b4")
    ax2b.tick_params(axis="y", labelcolor="#1f77b4")
    ax2b.spines["top"].set_visible(False)
    ax2b.grid(False)
    ax2.set_xlabel("Order latency")
    ax2.set_xticks(lat)
    ax2.set_xticklabels([fmt_latency(x) for x in lat])
    lines1, labels1 = ax2.get_legend_handles_labels()
    lines2, labels2 = ax2b.get_legend_handles_labels()
    ax2.legend(lines1 + lines2, labels1 + labels2, loc="upper right")

    fig.tight_layout()
    fig.savefig(out_png)
    plt.close(fig)


def markdown_table(per_strategy: dict, events_info: str) -> str:
    rows = [
        "| Strategy | Fills | Realized PnL | MTM net | Inv variance | "
        "Markout +100ms (bps) | Markout +1s (bps) |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for slug, _args, label, _color in STRATEGIES:
        d = per_strategy[slug]
        bench = d["bench"]
        m100 = d["markouts"][0] if d["markouts"] else (float("nan"),) * 3
        m1s = d["markouts"][1] if len(d["markouts"]) > 1 else (float("nan"),) * 3
        rows.append(
            f"| {label} | {bench['total_fills']} "
            f"| ${bench['realized_pnl_usd']:,.2f} "
            f"| ${bench['mtm_pnl_net_fees_usd']:,.2f} "
            f"| {bench['inventory_variance']:.3e} "
            f"| {m100[0]:+.2f} | {m1s[0]:+.2f} |")
    return "\n".join(rows)


def markdown_sweep_table(sweep: list[dict]) -> str:
    rows = [
        "| Latency | Fills | Realized PnL | MTM net | Inv variance |",
        "|---|---:|---:|---:|---:|",
    ]
    for s in sweep:
        rows.append(
            f"| {fmt_latency(s['order_latency_ns'])} | {s['total_fills']} "
            f"| ${s['realized_pnl_usd']:,.2f} "
            f"| ${s['mtm_pnl_net_fees_usd']:,.2f} "
            f"| {s['inventory_variance']:.3e} |")
    return "\n".join(rows)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--events", default=str(PROJECT / "build" / "events.bin"))
    ap.add_argument("--sim-bin", default=str(PROJECT / "build" / "lobmm_sim"))
    ap.add_argument("--results-dir", default=str(PROJECT / "results"))
    ap.add_argument("--out-dir", default=str(PROJECT / "docs" / "images"))
    ap.add_argument("--common-flags",
                    default="--fee-bps -2 --half-spread-ticks 2 "
                            "--order-latency-ns 100000",
                    help="flags applied to every run (shlex-parsed)")
    ap.add_argument("--latencies", default="10000,100000,500000,1000000,"
                                           "5000000,10000000",
                    help="comma-separated latencies in ns for the sweep")
    ap.add_argument("--sweep-strategy", default="av",
                    help="strategy args for the latency sweep "
                         "(symmetric | av | tox-as)")
    ap.add_argument("--no-rerun", action="store_true",
                    help="reuse existing results instead of re-running sims")
    args = ap.parse_args()

    sim_bin = Path(args.sim_bin)
    events = Path(args.events)
    results_dir = Path(args.results_dir)
    out_dir = Path(args.out_dir)

    if not sim_bin.exists():
        sys.exit(f"sim binary not found: {sim_bin} (build it first)")
    if not events.exists():
        sys.exit(f"events file not found: {events} (run scripts/prep_data.py)")

    common = shlex.split(args.common_flags)
    out_dir.mkdir(parents=True, exist_ok=True)

    # ---- chart 1 inputs: three strategies on the same event file --------
    per_strategy = {}
    for slug, strat_args, label, _color in STRATEGIES:
        run_dir = results_dir / slug
        if not args.no_rerun:
            print(f"running {label} ...", file=sys.stderr)
            run_sim(sim_bin, events, run_dir, common + strat_args)
        trades_path = run_dir / "trades.csv"
        bench_path = run_dir / "bench.json"
        if not trades_path.exists() or not bench_path.exists():
            sys.exit(f"missing results in {run_dir} (drop --no-rerun?)")
        trades = pd.read_csv(trades_path)
        bench = json.loads(bench_path.read_text())
        per_strategy[slug] = {
            "label": label,
            "trades": trades,
            "bench": bench,
            "markouts": markout_stats(trades),
        }

    chart_markouts(per_strategy, out_dir / "markout_curves.png")
    print(f"wrote {out_dir / 'markout_curves.png'}", file=sys.stderr)

    # ---- chart 2 inputs: latency sweep ----------------------------------
    sweep_strategy_args = {
        "symmetric": ["--strategy", "symmetric"],
        "av": ["--strategy", "av"],
        "tox-as": ["--strategy", "tox-as"],
    }[args.sweep_strategy]
    sweep_dir = results_dir / f"sweep_{args.sweep_strategy}"
    if not args.no_rerun:
        print(f"running latency sweep ({args.sweep_strategy}) ...",
              file=sys.stderr)
        run_sim(sim_bin, events, sweep_dir, common + sweep_strategy_args,
                latency_sweep=args.latencies)
    sweep_path = sweep_dir / "bench_sweep.json"
    if not sweep_path.exists():
        sys.exit(f"missing {sweep_path} (drop --no-rerun?)")
    sweep = json.loads(sweep_path.read_text())
    chart_latency(sweep, out_dir / "latency_sweep.png",
                  f"--strategy {args.sweep_strategy}")
    print(f"wrote {out_dir / 'latency_sweep.png'}", file=sys.stderr)

    # ---- Markdown summary ------------------------------------------------
    bench0 = per_strategy[STRATEGIES[0][0]]["bench"]
    context = (f"_Replay: `{events.name}`, {bench0['total_events']:,} events, "
               f"{bench0['wall_time_s']:.2f}s wall, "
               f"{bench0['throughput_msgs_per_s']/1e6:.1f}M msgs/s; "
               f"common flags: `{args.common_flags}`._")
    print()
    print(context)
    print()
    print(markdown_table(per_strategy, context))
    print()
    print(f"Latency sweep (--strategy {args.sweep_strategy}):")
    print()
    print(markdown_sweep_table(sweep))


if __name__ == "__main__":
    main()
