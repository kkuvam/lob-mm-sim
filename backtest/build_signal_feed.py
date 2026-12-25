"""High-conviction signal feed — the handoff artifact for manual review.

Reads the validated backtest's stage-S0 signal frame (which carries every
conviction-layer column), applies the validated stack, and emits one row
per ticker whose MOST RECENT qualifying cluster fired within the feed
window, enriched with:

  - cluster detail: distinct buyers (plan-free), combined $ (plan-free),
    top-exec titles in the window, biggest buyer, days since first/last buy
  - price context: close, 50-day SMA distance, 20d avg dollar volume,
    52-week high/low position
  - short interest: days-to-cover at signal
  - forward raw returns (+30/+60/+90 trading days) WHEN observable inside
    the cached price history — NaN for signals too recent to have resolved

Outputs (under results/feeds/):
  feed_<data_end>.csv   machine-readable shortlist
  feed_<data_end>.md    review sheet: top names by cluster conviction

NOTE: this runs entirely off local caches (no API). The caches end at the
last date the data-pull machine fetched; re-run this script when fresh
Form 4 data lands. The per-name IV check (option breakeven move vs. the
historical post-cluster move distribution) is the NEXT step once live
options chains are available — see STRATEGY.md §4.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "clustered_insider_engine"))
sys.path.insert(0, str(ROOT))

from backtest.run_high_conviction_backtest import (  # noqa: E402
    CONFIG,
    HC_EXEC_TITLE_RE,
    HC_MIN_BUYER_VALUE,
    TRADING_DAYS_PER_CAL_90,
    clean_buys,
    load_local_dataset,
)
from signal_engine import VectorizedSignalEngine  # noqa: E402

RESULTS_DIR = ROOT / "results" / "hc62_2021-2026"
S0_FRAME = RESULTS_DIR / "signals_S0_base.parquet"


def s4_mask(df: pd.DataFrame) -> pd.Series:
    """The validated high-conviction stack (S4)."""
    return (
        df["signal_valid"]
        & (df["hc_n_excl"] >= CONFIG.MIN_DISTINCT_INSIDERS)
        & (df["hc_val_excl"] >= CONFIG.MIN_CLUSTER_VALUE)
        & df["hc_has_exec"]
        & (df["hc_n_floor"] >= CONFIG.MIN_DISTINCT_INSIDERS)
        & df["hc_trend"]
    )


def cluster_detail(ticker: str, as_of: pd.Timestamp, engine: VectorizedSignalEngine) -> dict:
    """Rebuild the 62-trading-day buyer window as of `as_of` from the raw
    insider cache; returns cluster detail for the feed row."""
    out = {
        "buyers_total": 0, "buyers_plan_free": 0, "cluster_value": 0.0,
        "plan_free_value": 0.0, "exec_titles": "", "top_buyer": "",
        "first_buy_date": pd.NaT, "last_buy_date": pd.NaT,
    }
    loaded = load_local_dataset(ticker)
    if loaded is None:
        return out
    price_df, insider_df, _ = loaded
    buys = clean_buys(insider_df, engine)
    if buys.empty:
        return out
    buys["is_plan"] = buys["is_10b5_1"].fillna(False).astype(bool)

    # Engine-faithful window: map each filing_date forward to its trading day
    # (merge_asof), then window on trading-day positions. Direct date matching
    # would miss weekend/holiday filings AND break on the cached price frames'
    # 05:00 time component (UTC-midnight ET artifact in legacy caches).
    trading_days = price_df["date"].sort_values().reset_index(drop=True)
    td_series = pd.Series(
        np.arange(len(trading_days)), index=pd.DatetimeIndex(trading_days)
    )
    pos_i = td_series.get(pd.Timestamp(as_of))
    if pos_i is None:
        pos_i = trading_days.searchsorted(pd.Timestamp(as_of), side="right") - 1
    if pos_i is None or int(pos_i) < 0:
        return out
    pos_i = int(pos_i)
    lo = max(0, pos_i - TRADING_DAYS_PER_CAL_90 + 1)

    mapped = pd.merge_asof(
        buys.sort_values("filing_date"),
        trading_days.to_frame("trading_date"),
        left_on="filing_date",
        right_on="trading_date",
        direction="forward",
    ).dropna(subset=["trading_date"])
    mapped["td_idx"] = mapped["trading_date"].map(td_series)
    w = mapped[(mapped["td_idx"] >= lo) & (mapped["td_idx"] <= pos_i)]
    if w.empty:
        return out

    w_free = w[~w["is_plan"]] if "is_plan" in w.columns else w
    out["buyers_total"] = int(w["insider_id"].nunique())
    out["buyers_plan_free"] = int(w_free["insider_id"].nunique())
    out["cluster_value"] = float(w["value"].sum())
    out["plan_free_value"] = float(w_free["value"].sum())
    out["first_buy_date"] = w["filing_date"].min()
    out["last_buy_date"] = w["filing_date"].max()

    execs = w[w["officer_title"].fillna("").map(lambda t: bool(HC_EXEC_TITLE_RE.search(t)))]
    titles = sorted({t.strip().title() for t in execs["officer_title"].fillna("") if t.strip()})
    out["exec_titles"] = "; ".join(titles[:3])
    if not w.empty:
        top = w.loc[w["value"].idxmax()]
        title = str(top.get("officer_title", "") or "").strip()
        out["top_buyer"] = (
            f"{title or 'insider'} ${top['value']:,.0f} on {pd.Timestamp(top['filing_date']).date()}"
        )
    return out


def price_context(ticker: str, as_of: pd.Timestamp) -> dict:
    """Close, SMA50 distance, 52w position, and observable forward returns."""
    out = {
        "close": np.nan, "sma50_dist_pct": np.nan, "pos_vs_52w_high_pct": np.nan,
        "pos_vs_52w_low_pct": np.nan, "fwd_30d": np.nan, "fwd_60d": np.nan, "fwd_90d": np.nan,
    }
    loaded = load_local_dataset(ticker)
    if loaded is None:
        return out
    price_df = loaded[0]
    px = price_df.sort_values("date").reset_index(drop=True)
    px["date"] = pd.to_datetime(px["date"])
    pos = px["date"].searchsorted(pd.Timestamp(as_of), side="right") - 1
    if pos < 0:
        return out
    row = px.iloc[pos]
    close = float(row["close"])
    out["close"] = close

    hist = px.iloc[: pos + 1]
    if len(hist) >= 50:
        sma50 = hist["close"].rolling(50).mean().iloc[-1]
        out["sma50_dist_pct"] = close / sma50 - 1.0
    yr = hist.tail(252)
    out["pos_vs_52w_high_pct"] = close / yr["high"].max() - 1.0
    out["pos_vs_52w_low_pct"] = close / yr["low"].min() - 1.0

    for n, col in [(30, "fwd_30d"), (60, "fwd_60d"), (90, "fwd_90d")]:
        if pos + n < len(px):
            future_close = float(px.iloc[pos + n]["close"])
            out[col] = future_close / close - 1.0
    return out


def build_feed(window_days: int = 90, top_n: int = 25) -> Path:
    df = pd.read_parquet(S0_FRAME)
    df = df[s4_mask(df)].copy()
    if df.empty:
        raise SystemExit("No S4 signals in the frame.")
    df["date"] = pd.to_datetime(df["date"])
    data_end = df["date"].max()
    feed_start = data_end - pd.Timedelta(days=window_days)
    df = df[df["date"] >= feed_start]
    if df.empty:
        raise SystemExit(f"No S4 signals in the last {window_days} days of cached data.")

    # Latest signal per ticker + window aggregates
    agg = (
        df.sort_values("date")
        .groupby("ticker")
        .agg(
            last_signal=("date", "max"),
            signal_days=("date", "count"),
            first_signal=("date", "min"),
            close=("close", "last"),
            avg_dollar_volume_20d=("avg_dollar_volume_20d", "last"),
            days_to_cover=("days_to_cover", "last"),
            max_cluster=("rolling_insider_cluster", "max"),
            max_cluster_value=("rolling_cluster_value", "max"),
        )
        .reset_index()
    )

    engine = VectorizedSignalEngine(config=CONFIG)
    rows = []
    for _, r in agg.iterrows():
        detail = cluster_detail(r["ticker"], r["last_signal"], engine)
        ctx = price_context(r["ticker"], r["last_signal"])
        rows.append(
            {
                "ticker": r["ticker"],
                "last_signal": r["last_signal"].date(),
                "signal_days_in_window": int(r["signal_days"]),
                **detail,
                **ctx,
                "avg_dollar_volume_20d": r["avg_dollar_volume_20d"],
                "days_to_cover": r["days_to_cover"],
            }
        )
    feed = pd.DataFrame(rows)
    # Conviction ordering: plan-free cluster value first
    feed = feed.sort_values("plan_free_value", ascending=False).reset_index(drop=True)

    out_dir = ROOT / "results" / "feeds"
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = data_end.strftime("%Y%m%d")
    csv_path = out_dir / f"feed_{tag}.csv"
    feed.to_csv(csv_path, index=False)

    # Markdown review sheet
    md = [
        f"# High-Conviction Cluster Feed — signals through {data_end.date()}",
        "",
        f"Window: last {window_days} days of cached data | Stack: S4 validated "
        f"(3+ insiders / ~90-day window / $100k+ / opportunistic / conviction>=1.5x / "
        f"DTC>=2 / no-10b5-1 / exec title / $25k buyer floor / close>SMA50). "
        f"Market-cap band $300M-$2B: DEFERRED (pending data).",
        "",
        f"**{len(feed)} names.** Sorted by plan-free cluster value. "
        f"Forward returns are raw close-to-close and only observable where cached "
        f"history extends past the signal (NaN = unresolved).",
        "",
        f"## Top {min(top_n, len(feed))} by cluster conviction",
        "",
        "| Ticker | Last signal | Buyers (plan-free) | Cluster $ (plan-free) | Exec titles | Top buyer | "
        "Close | vs SMA50 | 20d $Vol | DTC | Fwd 30/60/90d |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for _, r in feed.head(top_n).iterrows():
        fwd = "/".join(
            f"{r[c]:+.0%}" if pd.notna(r[c]) else "—" for c in ["fwd_30d", "fwd_60d", "fwd_90d"]
        )
        sma = f"{r['sma50_dist_pct']:+.1%}" if pd.notna(r['sma50_dist_pct']) else "—"
        dv = f"${r['avg_dollar_volume_20d']/1e6:.1f}M" if pd.notna(r['avg_dollar_volume_20d']) else "—"
        dtc = f"{r['days_to_cover']:.1f}" if pd.notna(r['days_to_cover']) else "—"
        md.append(
            f"| {r['ticker']} | {r['last_signal']} | {r['buyers_total']} ({r['buyers_plan_free']}) | "
            f"${r['plan_free_value']:,.0f} | {r['exec_titles'] or '—'} | {r['top_buyer'] or '—'} | "
            f"${r['close']:.2f} | {sma} | {dv} | {dtc} | {fwd} |"
        )
    md += [
        "",
        "## Before buying options (checklist per name)",
        "1. Deep read: why is it cheap, what breaks, what catalyzes (STRATEGY.md §3).",
        "2. IV check: current chain (yfinance) — compute the ATM call's breakeven move at "
        "your target DTE; require it to be beatable given the historical post-cluster "
        "move distribution (~24% of validated S4 trades moved >15% within 60d).",
        "3. Liquidity: strike OI >= 100, spread <= 8-10% of mid; limit orders at mid.",
        "4. Structure: long-dated calls (6-18mo, delta .4-.6) primary; spreads when IV rank "
        "is elevated. Never naked puts (stock obligation).",
        "5. Size so any single position can go to zero; correlated clusters = one basket.",
        "",
        "_Feed generated from local caches only (no API calls). Re-run when fresh Form 4 "
        "data lands: `.venv/bin/python backtest/build_signal_feed.py --window-days 90`_",
    ]
    md_path = out_dir / f"feed_{tag}.md"
    md_path.write_text("\n".join(md))
    print(f"Feed: {len(feed)} names | CSV {csv_path} | MD {md_path}")
    return csv_path


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--window-days", type=int, default=90)
    ap.add_argument("--top-n", type=int, default=25)
    args = ap.parse_args()
    build_feed(window_days=args.window_days, top_n=args.top_n)