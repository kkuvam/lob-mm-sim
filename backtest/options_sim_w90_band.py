"""Options viability on the CURRENT feed stack: w90+t200, $300M-$2B band.

Re-runs the Black-Scholes option sim (IV = k x RV20, constant-IV marking) on
the band-filtered trades of the owner-selected stack, so the viability verdict
quoted in the feed reflects what the owner would actually trade.

LOCAL CACHES + EDGAR CACHE ONLY (no network if data_cache/edgar_shares is warm).
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "clustered_insider_engine"))
sys.path.insert(0, str(ROOT))

import backtest.options_viability as ov  # noqa: E402
from backtest.band_stack_stats import (  # noqa: E402
    COMBINED,
    MCAP_MAX,
    MCAP_MIN,
    run_backtest,
    stack_mask,
)
from backtest.marketcap import (  # noqa: E402
    SharesOutstandingStore,
    common_stock_filter,
    load_ticker_cik_map,
    market_cap_at,
)

OUT = ROOT / "results" / "options_sim_w90_band.parquet"


def build_band_stack() -> pd.DataFrame:
    df = pd.read_parquet(COMBINED)
    stack = df[stack_mask(df)].copy()
    cik_map = load_ticker_cik_map(ROOT / "data_cache" / "company_tickers.json")
    store = SharesOutstandingStore(ROOT / "data_cache" / "edgar_shares")
    kept, dropped = common_stock_filter(stack["ticker"].unique(), cik_map)
    if dropped:
        print(f"common-stock dedupe dropped: {dropped}")
    stack = stack[stack["ticker"].isin(kept)]
    stack["mcap"] = np.nan
    for t, g in stack.groupby("ticker"):
        if cik_map.get(t):
            stack.loc[g.index, "mcap"] = market_cap_at(store, cik_map, t, g["date"], g["close"])
    return stack[stack["mcap"].between(MCAP_MIN, MCAP_MAX)]


def main():
    band = build_band_stack()
    print(f"band stack rows: {len(band)}, tickers: {band['ticker'].nunique()}")

    all_out = []
    for holding in (30, 60, 90):
        trades = run_backtest(band, pd.Series(True, index=band.index), holding)
        print(f"\n--- {holding}td holds: {len(trades)} stock trades ---")
        all_out.append(ov.simulate_trade_file(holding, trades=trades))
    out = pd.concat(all_out, ignore_index=True)
    out.to_parquet(OUT, index=False)

    pd.set_option("display.width", 220)
    print("\n=== Option sim on w90+t200 BAND trades (IV = k x RV20) ===")
    print(ov.summarize(out).to_string(index=False, float_format=lambda x: f"{x:,.3f}"))

    g60 = out[(out["holding"] == 60) & (out["k"] == 1.25)]
    sr = g60["stock_ret"]
    print("\n=== Band-stack move distribution (60d, k=1.25) ===")
    for thr in (0.10, 0.15, 0.20, 0.30):
        print(f"  stock moved > +{thr:.0%}: {float((sr > thr).mean()):.1%}")
    print(f"  RV20 at entry: mean {g60['rv20'].mean():.1%}, median {g60['rv20'].median():.1%}")
    print(f"  avg premium paid: {g60['prem_pct'].mean():.1%} of spot")

    book = out[out["k"] == 1.25].copy()
    book["pnl_dollars"] = book["opt_ret"] * 1000.0
    print("\n=== Book view (k=1.25, $1,000 premium per trade) ===")
    for holding in (30, 60, 90):
        b = book[book["holding"] == holding]
        if b.empty:
            continue
        print(f"  {holding}td holds: n={len(b)}, total ${b['pnl_dollars'].sum():,.0f} "
              f"(${b['pnl_dollars'].sum()/len(b):,.0f}/trade), "
              f"best ${b['pnl_dollars'].max():,.0f}, worst ${b['pnl_dollars'].min():,.0f}")
    print(f"\nsaved {OUT}")


if __name__ == "__main__":
    main()