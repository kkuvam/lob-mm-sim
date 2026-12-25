"""
Research sweep: how do confidence/cluster filters affect trade quality and
portfolio outcomes, and what does that imply for sizing?

Loads the raw Parquet caches directly (no API calls), regenerates signals for
each ticker under a grid of filter configurations, backtests every resulting
trade, and reports per-trade + portfolio metrics split into train (< 2024)
and out-of-sample (>= 2024) windows.

Outputs:
  data/research/confidence_sweep_trades.csv  -- one row per simulated trade
  stdout summary tables

Caveats:
  - Insider caches are the legacy 2021+ files (API key expired), so the
    routine/conviction baselines are truncated; conviction-multiplier results
    are biased toward "more trades pass" until caches are refreshed.
  - Post-hoc filter subsets cannot capture the fact that a stricter filter
    would also change WHICH trades the entry/exit fast-forward logic picks;
    this sweep regenerates signals per config, so it does capture that.
"""
from __future__ import annotations

import dataclasses
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import numpy as np
import pandas as pd

from backtester import EventBacktester
from config import StrategyConfig, DATA_DIR
from signal_engine import VectorizedSignalEngine

BASE = StrategyConfig()
HOLDINGS = (30, 60, 90)
SPLIT = pd.Timestamp("2024-01-01")

COMBOS = [
    ("base", {}),
    ("conv1.0", {"CONVICTION_SIZE_MULTIPLIER": 1.0}),
    ("conv2.0", {"CONVICTION_SIZE_MULTIPLIER": 2.0}),
    ("conv3.0", {"CONVICTION_SIZE_MULTIPLIER": 3.0}),
    ("insiders2", {"MIN_DISTINCT_INSIDERS": 2}),
    ("insiders4", {"MIN_DISTINCT_INSIDERS": 4}),
    ("value500k", {"MIN_CLUSTER_VALUE": 500_000.0}),
    ("value2m", {"MIN_CLUSTER_VALUE": 2_000_000.0}),
    ("dtc_off", {"MIN_DAYS_TO_COVER": 0.0}),
    ("dtc4", {"MIN_DAYS_TO_COVER": 4.0}),
    ("px_floor1", {"MIN_PRICE": 1.0}),
    ("px_floor2", {"MIN_PRICE": 2.0}),
    ("dv_cap1m", {"MAX_DOLLAR_VOLUME": 1_000_000.0}),
    ("dv_cap10m", {"MAX_DOLLAR_VOLUME": 10_000_000.0}),
    ("strict_stack", {
        "CONVICTION_SIZE_MULTIPLIER": 2.0,
        "MIN_DISTINCT_INSIDERS": 4,
        "MIN_CLUSTER_VALUE": 500_000.0,
        "MIN_PRICE": 1.0,
    }),
]

ENGINES = {name: VectorizedSignalEngine(dataclasses.replace(BASE, **ov)) for name, ov in COMBOS}
BACKTESTERS = {
    n: EventBacktester(
        holding_period_days=n,
        stop_loss_pct=BASE.STOP_LOSS_PCT,
        take_profit_pct=BASE.TAKE_PROFIT_PCT,
        trailing_stop=BASE.TRAILING_STOP,
        transaction_cost_pct=BASE.TRANSACTION_COST_PCT,
        trail_activation_pct=BASE.TRAIL_ACTIVATION_PCT,
        trail_pct=BASE.TRAIL_PCT,
    )
    for n in HOLDINGS
}


def load_universe():
    cache = DATA_DIR / "universe_cache" / "market_candidates_2021-01-01_2026-01-01.parquet"
    return pd.read_parquet(cache)["ticker"].tolist()


def hygiene_ok(ticker: str, price_df: pd.DataFrame) -> bool:
    if BASE.EXCLUDE_DERIVATIVE_TICKERS and "." in ticker:
        return False
    if price_df.empty or len(price_df) < BASE.MIN_HISTORY_DAYS:
        return False
    if (
        price_df["close"].median() > BASE.MAX_MEDIAN_CLOSE
        or price_df["volume"].median() < BASE.MIN_MEDIAN_VOLUME
    ):
        return False
    return True


def process_ticker(ticker: str):
    """Returns {combo_name: [trade_row_dict, ...]} for one ticker."""
    result = {name: [] for name, _ in COMBOS}
    try:
        price_df = pd.read_parquet(DATA_DIR / "raw_prices" / f"{ticker}_prices.parquet")
        if not hygiene_ok(ticker, price_df):
            return result
        insider_df = pd.read_parquet(DATA_DIR / "raw_insider" / f"{ticker}_insider.parquet")
        si_df = pd.read_parquet(DATA_DIR / "raw_short_interest" / f"{ticker}_short_interest.parquet")

        empty_fund = pd.DataFrame(columns=["date", "market_cap", "debt_to_equity"])
        for name, _ in COMBOS:
            sig = ENGINES[name].generate_signals(price_df, insider_df, empty_fund, si_df)
            if not sig["signal_valid"].any():
                continue
            sig["ticker"] = ticker
            for n in HOLDINGS:
                bt = BACKTESTERS[n].execute_trades(sig)
                trades = bt[bt["entry_trade"]].copy()
                if trades.empty:
                    continue
                trades["combo"] = name
                trades["holding_period"] = n
                result[name].append(trades)
    except Exception as exc:
        print(f"  [warn] {ticker}: {type(exc).__name__}: {exc}")
    return result


def portfolio_metrics(trades: pd.DataFrame) -> dict:
    """House-money sizing, entry-ordered; CAGR/Sharpe on a calendar-day curve."""
    if trades.empty:
        return {"cagr_pct": np.nan, "sharpe_cal": np.nan, "max_dd_pct": np.nan, "final_equity": np.nan}
    from portfolio_simulator import PortfolioSimulator

    sim = PortfolioSimulator(BASE.INITIAL_CAPITAL, BASE.POSITION_SIZE_PCT)
    curve = sim.simulate_dynamic(trades, mode="house_money", aggressive_pct=BASE.HOUSE_MONEY_AGGRESSIVE_PCT)
    if curve.empty:
        return {"cagr_pct": np.nan, "sharpe_cal": np.nan, "max_dd_pct": np.nan, "final_equity": np.nan}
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
        "cagr_pct": cagr * 100,
        "sharpe_cal": sharpe,
        "max_dd_pct": dd * 100,
        "final_equity": eq.iloc[-1],
    }


def summarize(all_trades: pd.DataFrame):
    rows = []
    for (combo, n), g in all_trades.groupby(["combo", "holding_period"], sort=False):
        for window, wg in [("full", g), ("train", g[g["date"] < SPLIT]), ("oos", g[g["date"] >= SPLIT])]:
            if wg.empty:
                continue
            r = wg["trade_return"]
            dur = wg["trade_holding_days"].mean()
            ann = np.sqrt(252 / dur) if dur and dur > 0 else np.nan
            gains, losses = r[r > 0].sum(), abs(r[r < 0].sum())
            row = {
                "combo": combo, "hold": n, "window": window, "n_trades": len(wg),
                "mean_ret_pct": r.mean() * 100,
                "median_ret_pct": r.median() * 100,
                "win_rate": (r > 0).mean(),
                "trade_sharpe": (r.mean() / r.std() * ann) if r.std() > 0 else 0.0,
                "profit_factor": gains / losses if losses > 0 else np.nan,
            }
            row.update(portfolio_metrics(wg))
            rows.append(row)
    return pd.DataFrame(rows)


def main():
    universe = load_universe()
    print(f"Sweeping {len(COMBOS)} filter configs across {len(universe)} tickers...")

    collected = {name: [] for name, _ in COMBOS}
    with ThreadPoolExecutor(max_workers=20) as ex:
        futs = {ex.submit(process_ticker, t): t for t in universe}
        done = 0
        for fut in as_completed(futs):
            done += 1
            if done % 500 == 0:
                print(f"  {done}/{len(universe)} tickers")
            for combo, frames in fut.result().items():
                collected[combo].extend(frames)

    all_trades = pd.concat(
        [f.assign(combo=c) for c, frames in collected.items() for f in frames], ignore_index=True
    ) if any(collected.values()) else pd.DataFrame()
    if all_trades.empty:
        print("No trades generated.")
        return

    out_dir = DATA_DIR / "research"
    out_dir.mkdir(parents=True, exist_ok=True)
    keep_cols = [
        "combo", "holding_period", "ticker", "date", "exit_date", "trade_return",
        "trade_holding_days", "trade_position_weight", "rolling_insider_cluster",
        "rolling_cluster_value", "days_to_cover", "avg_dollar_volume_20d", "close",
        "exit_reason",
    ]
    all_trades[keep_cols].to_parquet(out_dir / "confidence_sweep_trades.parquet", index=False)
    print(f"\nSaved {len(all_trades)} trades to {out_dir/'confidence_sweep_trades.parquet'}")

    summary = summarize(all_trades)
    summary.to_csv(out_dir / "confidence_sweep_summary.csv", index=False)

    pd.set_option("display.width", 220)
    for n in HOLDINGS:
        s = summary[(summary["hold"] == n) & (summary["window"] == "full")]
        s = s.set_index("combo").round(3)
        cols = ["n_trades", "mean_ret_pct", "win_rate", "trade_sharpe", "profit_factor",
                "cagr_pct", "sharpe_cal", "max_dd_pct"]
        print(f"\n=== holding {n}d (full window) ===")
        print(s[cols].sort_values("trade_sharpe", ascending=False).to_string())

    print("\n=== train vs oos trade_sharpe (30d & 90d) ===")
    pv = summary[summary["hold"].isin([30, 90])].pivot_table(
        index="combo", columns="window", values="trade_sharpe"
    )
    print(pv.round(3).to_string())


if __name__ == "__main__":
    main()
