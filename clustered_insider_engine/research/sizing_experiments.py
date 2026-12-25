"""
Sizing experiments: given the trade set produced by a filter config, compare
position-sizing rules on the same trades.

Rules (all applied entry-ordered, no lookahead -- size depends only on equity
realized before the trade's own entry):
  flat          : house-money base size for every trade (current production)
  conv_linear   : base * clip(weight / mean_weight, 0.5, 2.0)
  conv_tiers    : weight >= 3 -> 2.0x, >= 2 -> 1.5x, >= 1.5 -> 1.2x, else 1.0x
  cluster_tiers : distinct insiders >= 6 -> 1.5x, >= 4 -> 1.2x, else 1.0x
  dtc_tilt      : days_to_cover >= 5 -> 1.3x, else 1.0x
  conv_x_cluster: conv_tiers multiplier * cluster_tiers multiplier (capped 3x)

Usage: python3 research/sizing_experiments.py [combo_name]   (default: base)
Reads: data/research/confidence_sweep_trades.parquet (from sweep_confidence.py)
"""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
import pandas as pd

from config import StrategyConfig, DATA_DIR

BASE = StrategyConfig()
SPLIT = pd.Timestamp("2024-01-01")


def house_money_size(equity: float) -> float:
    safe_base = min(equity, BASE.INITIAL_CAPITAL)
    cushion = max(equity - BASE.INITIAL_CAPITAL, 0.0)
    return safe_base * BASE.POSITION_SIZE_PCT + cushion * BASE.HOUSE_MONEY_AGGRESSIVE_PCT


def run_entry_ordered(trades: pd.DataFrame, multiplier_fn) -> pd.DataFrame:
    """trades sorted by entry date; multiplier_fn(row, equity, peak, n_open) -> size multiplier."""
    trades = trades.sort_values("date")
    equity = BASE.INITIAL_CAPITAL
    peak = BASE.INITIAL_CAPITAL
    open_positions = []
    daily_pnl = {}

    for _, tr in trades.iterrows():
        still_open = []
        for exit_date, size, ret in open_positions:
            if exit_date <= tr["date"]:
                pnl = ret * size
                equity += pnl
                peak = max(peak, equity)
                daily_pnl[exit_date] = daily_pnl.get(exit_date, 0.0) + pnl
            else:
                still_open.append((exit_date, size, ret))
        open_positions = still_open

        base = house_money_size(equity)
        size = base * multiplier_fn(tr, equity, peak, len(open_positions))
        open_positions.append((tr["exit_date"], size, tr["trade_return"]))

    for exit_date, size, ret in open_positions:
        pnl = ret * size
        daily_pnl[exit_date] = daily_pnl.get(exit_date, 0.0) + pnl

    curve = pd.DataFrame(sorted(daily_pnl.items()), columns=["date", "daily_pnl"])
    curve["equity"] = BASE.INITIAL_CAPITAL + curve["daily_pnl"].cumsum()
    return curve


RULES = {
    "flat": lambda tr, eq, pk, n: 1.0,
    "conv_linear": lambda tr, eq, pk, n: float(np.clip(tr["_w_norm"], 0.5, 2.0)),
    "conv_tiers": lambda tr, eq, pk, n: (
        2.0 if tr["trade_position_weight"] >= 3
        else 1.5 if tr["trade_position_weight"] >= 2
        else 1.2 if tr["trade_position_weight"] >= 1.5
        else 1.0
    ),
    "cluster_tiers": lambda tr, eq, pk, n: (
        1.5 if tr["rolling_insider_cluster"] >= 6
        else 1.2 if tr["rolling_insider_cluster"] >= 4
        else 1.0
    ),
    "dtc_tilt": lambda tr, eq, pk, n: 1.3 if (tr["days_to_cover"] or 0) >= 5 else 1.0,
    "conv_x_cluster": lambda tr, eq, pk, n: min(
        RULES["conv_tiers"](tr, eq, pk, n) * RULES["cluster_tiers"](tr, eq, pk, n), 3.0
    ),
}


def curve_metrics(curve: pd.DataFrame) -> dict:
    if curve.empty:
        return {}
    curve = curve.sort_values("date")
    idx = pd.date_range(curve["date"].iloc[0], curve["date"].iloc[-1], freq="D")
    eq = curve.set_index("date")["equity"].reindex(idx).ffill()
    eq.iloc[0] = BASE.INITIAL_CAPITAL
    years = max((idx[-1] - idx[0]).days, 1) / 365.25
    ret = eq.pct_change().dropna()
    cagr = (eq.iloc[-1] / BASE.INITIAL_CAPITAL) ** (1 / years) - 1
    sharpe = ret.mean() / ret.std() * np.sqrt(365) if ret.std() > 0 else 0.0
    dd = ((eq - eq.cummax()) / eq.cummax()).min()
    return {
        "final_equity": eq.iloc[-1],
        "cagr_pct": cagr * 100,
        "sharpe_cal": sharpe,
        "max_dd_pct": dd * 100,
    }


def main():
    combo = sys.argv[1] if len(sys.argv) > 1 else "base"
    path = DATA_DIR / "research" / "confidence_sweep_trades.parquet"
    trades_all = pd.read_parquet(path)
    trades = trades_all[trades_all["combo"] == combo].copy()
    if trades.empty:
        print(f"No trades for combo '{combo}'. Available: {sorted(trades_all['combo'].unique())}")
        return

    # normalize conviction weight against this combo's own mean (neutral = 1.0x)
    mean_w = trades["trade_position_weight"].mean()
    trades["_w_norm"] = trades["trade_position_weight"] / mean_w if mean_w > 0 else 1.0

    rows = []
    for n in sorted(trades["holding_period"].unique()):
        t = trades[trades["holding_period"] == n]
        for window, wg in [("full", t), ("train", t[t["date"] < SPLIT]), ("oos", t[t["date"] >= SPLIT])]:
            if wg.empty:
                continue
            for rule, fn in RULES.items():
                m = curve_metrics(run_entry_ordered(wg, fn))
                rows.append({"hold": n, "window": window, "rule": rule, **m})

    out = pd.DataFrame(rows)
    out_dir = DATA_DIR / "research"
    out.to_csv(out_dir / f"sizing_experiments_{combo}.csv", index=False)
    pd.set_option("display.width", 200)
    for n in sorted(out["hold"].unique()):
        for window in ["full", "train", "oos"]:
            s = out[(out["hold"] == n) & (out["window"] == window)].set_index("rule").round(3)
            if s.empty:
                continue
            print(f"\n=== hold {n}d | {window} ===")
            print(s.to_string())


if __name__ == "__main__":
    main()
