"""Band-filtered stats for the w90+t200 feed stack.

Applies the owner's $300M-$2B market-cap band (historical, at signal date,
via EDGAR shares outstanding) to the sweep's best stack variant and reports
60d-hold trade metrics for: unband, in-band, and per-bucket breakdowns.
Writes results/sweep/stack_stats.json for the feed builder to quote.

LOCAL CACHES + EDGAR ONLY (sec.gov, throttled, cached under data_cache/).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "clustered_insider_engine"))
sys.path.insert(0, str(ROOT))

from backtester import EventBacktester  # noqa: E402
from backtest.marketcap import (  # noqa: E402
    SharesOutstandingStore,
    common_stock_filter,
    load_ticker_cik_map,
    market_cap_at,
)
from backtest.run_high_conviction_backtest import CONFIG  # noqa: E402

COMBINED = ROOT / "results" / "sweep" / "combined_w90.parquet"
OUT_JSON = ROOT / "results" / "sweep" / "stack_stats.json"
MCAP_MIN, MCAP_MAX = 300e6, 2e9
SAT_MCAP_MAX = 300e6   # satellite track: market cap below this
SAT_DV_FLOOR = 1e6     # satellite track: >= $1M/day 20d avg dollar volume
SMA_DEV_CAP = 2.0      # stack cap: close <= 3x the 200-day SMA (runup gate;
                       # validated 2026-12-25 — band stats improve, unband flat)
BUCKETS = [
    ("<300M", None, MCAP_MIN),
    ("300M-1B", MCAP_MIN, 1e9),
    ("1B-2B", 1e9, MCAP_MAX),
    (">2B", MCAP_MAX, None),
]


def stack_mask(df: pd.DataFrame) -> pd.Series:
    return (
        df["signal_valid"]
        & (df["hc_n_excl"] >= 3)
        & (df["hc_val_excl"] >= 100_000)
        & df["hc_exec_any"]
        & (df["hc_nf25"] >= 3)
        & df["hc_t200"]
        & (df["sma200_dist_pct"] <= SMA_DEV_CAP)
    )


def metrics(trades: pd.DataFrame) -> dict:
    if trades.empty:
        return {"n": 0}
    r = trades["trade_return"]
    pf = r[r > 0].sum() / abs(r[r < 0].sum()) if (r < 0).any() else float("nan")
    return {
        "n": int(len(trades)),
        "tickers": int(trades["ticker"].nunique()),
        "win": round(float((r > 0).mean()), 4),
        "mean": round(float(r.mean()), 4),
        "med": round(float(r.median()), 4),
        "gt15": round(float((r > 0.15).mean()), 4),
        "gt20": round(float((r > 0.20).mean()), 4),
        "pf": round(float(pf), 3),
    }


def run_backtest(df: pd.DataFrame, mask: pd.Series, holding: int = 60) -> pd.DataFrame:
    bt = EventBacktester(
        holding_period_days=holding,
        stop_loss_pct=CONFIG.STOP_LOSS_PCT,
        take_profit_pct=CONFIG.TAKE_PROFIT_PCT,
        trailing_stop=CONFIG.TRAILING_STOP,
        transaction_cost_pct=CONFIG.TRANSACTION_COST_PCT,
        trail_activation_pct=CONFIG.TRAIL_ACTIVATION_PCT,
        trail_pct=CONFIG.TRAIL_PCT,
    )
    btd = bt.execute_trades(df[mask])
    return btd[btd["entry_trade"] & (btd["trade_return"] <= CONFIG.MAX_TRADE_RETURN_CAP)]


def main():
    df = pd.read_parquet(COMBINED)
    stack = df[stack_mask(df)].copy()
    print(f"stack rows: {len(stack)}, tickers: {stack['ticker'].nunique()}")

    cik_map = load_ticker_cik_map(ROOT / "data_cache" / "company_tickers.json")
    store = SharesOutstandingStore(ROOT / "data_cache" / "edgar_shares")

    # Common-stock dedupe: drop preferred / when-issued / warrant duplicates.
    kept, dropped = common_stock_filter(stack["ticker"].unique(), cik_map)
    if dropped:
        print(f"common-stock dedupe dropped: {dropped}")
        stack = stack[stack["ticker"].isin(kept)]

    # Per-ticker historical market cap at each signal row's date.
    stack["mcap"] = np.nan
    tickers = stack["ticker"].unique()
    for i, t in enumerate(tickers):
        g = stack[stack["ticker"] == t]
        if cik_map.get(t):
            mc = market_cap_at(store, cik_map, t, g["date"], g["close"])
            stack.loc[g.index, "mcap"] = mc
        if (i + 1) % 200 == 0:
            print(f"  mcap: {i+1}/{len(tickers)} tickers", flush=True)

    in_band = stack["mcap"].between(MCAP_MIN, MCAP_MAX)
    unknown = stack["mcap"].isna()
    print(f"coverage: {int((~unknown).sum())}/{len(stack)} rows have mcap; "
          f"in-band rows: {int(in_band.sum())}; unknown: {int(unknown.sum())}")

    results = {"unband": metrics(run_backtest(stack, pd.Series(True, index=stack.index)))}
    results["band_300M_2B"] = metrics(run_backtest(stack, in_band))
    for label, lo, hi in BUCKETS:
        if lo is None:
            bmask = stack["mcap"] < hi
        elif hi is None:
            bmask = stack["mcap"] >= lo
        else:
            bmask = stack["mcap"].between(lo, hi)
        results[f"bucket_{label}"] = metrics(run_backtest(stack, bmask))
    results["unknown_mcap"] = metrics(run_backtest(stack, unknown))

    # Satellite track: sub-$300M + liquidity floor (warrants/illiquid names die here).
    sat = (
        stack["mcap"].notna()
        & (stack["mcap"] < SAT_MCAP_MAX)
        & (stack["avg_dollar_volume_20d"] >= SAT_DV_FLOOR)
    )
    results["satellite_lt300M_dv1M"] = metrics(run_backtest(stack, sat))

    print("\n=== w90+t200 stack, 60d holds, by market-cap treatment ===")
    for k, v in results.items():
        if v.get("n", 0) == 0:
            print(f"  {k:16s} no trades")
        else:
            print(f"  {k:16s} n={v['n']:5d} tick={v['tickers']:4d} win={v['win']:.1%} "
                  f"mean={v['mean']:+.2%} med={v['med']:+.2%} >15%={v['gt15']:.1%} "
                  f">20%={v['gt20']:.1%} pf={v['pf']:.2f}")

    OUT_JSON.write_text(json.dumps(results, indent=2))
    print(f"\nsaved {OUT_JSON}")
    if store.missing:
        print(f"EDGAR fetches that failed/empty: {len(store.missing)} CIKs")


if __name__ == "__main__":
    main()