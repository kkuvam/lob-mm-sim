"""Add sma200_dist_pct (close / 200-day SMA - 1) to the w90 sweep frame.

One-time enrichment: reads each ticker's cached price path, computes the
rolling 200-day SMA deviation per signal row, writes the column back into
results/sweep/combined_w90.parquet. Idempotent (recomputes from prices).

Date handling: cached price dates carry a 05:00 time component; both sides
are normalized to midnight before mapping (daily bars, no intra-day meaning).
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backtest.run_high_conviction_backtest import load_local_dataset  # noqa: E402

FRAME = ROOT / "results" / "sweep" / "combined_w90.parquet"


def main():
    df = pd.read_parquet(FRAME)
    print(f"frame: {len(df)} rows, {df['ticker'].nunique()} tickers")
    df["_date"] = pd.to_datetime(df["date"]).dt.normalize()

    dev = pd.Series(np.nan, index=df.index, dtype="float64")
    done = 0
    for t, g in df.groupby("ticker"):
        loaded = load_local_dataset(t)
        if loaded is None:
            done += 1
            continue
        px = loaded[0].copy()
        px["date"] = pd.to_datetime(px["date"]).dt.normalize()
        px = px.sort_values("date")
        sma200 = px["close"].rolling(200).mean()
        d = (px["close"] / sma200 - 1.0)
        px["_dev"] = d.to_numpy()
        px = px.set_index("date")
        # map each frame row's date to the price path's deviation (exact day match)
        mapped = g["_date"].map(px["_dev"])
        dev.loc[g.index] = mapped.to_numpy()
        done += 1
        if done % 400 == 0:
            print(f"  {done} tickers...", flush=True)

    df["sma200_dist_pct"] = dev
    df = df.drop(columns=["_date"])
    n_nan = int(df["sma200_dist_pct"].isna().sum())
    print(f"deviation computed: {len(df) - n_nan}/{len(df)} rows (NaN = <200d history or no cache)")
    # sanity: stack rows must all have a deviation (hc_t200 requires SMA200 to exist)
    from backtest.band_stack_stats import stack_mask
    sm = stack_mask(df)
    print(f"stack rows: {int(sm.sum())}, of which NaN deviation: "
          f"{int(df[sm]['sma200_dist_pct'].isna().sum())}")
    df.to_parquet(FRAME, index=False)
    print(f"saved {FRAME}")


if __name__ == "__main__":
    main()