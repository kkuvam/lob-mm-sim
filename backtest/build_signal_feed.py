"""High-conviction signal feed — the handoff artifact for manual review.

STACK (owner-selected 2026-12-25): w90+t200 — the sweep's best-scoring variant:
  - >= 3 distinct non-10b5-1 insiders buying within 90 TRADING days
    (~126 calendar days; wider than the original 90-calendar-day spec by
    owner choice — fatter tail, higher mean, fewer trades)
  - plan-free cluster value >= $100k
  - >= 1 top-exec title in the window (CEO / CFO / President)
  - >= 3 distinct buyers each buying >= $25k
  - close > 200-day SMA (long-term stabilization gate)
  - market cap at signal date in [$300M, $2B] (EDGAR shares outstanding;
    tickers with unknown mcap are listed separately, not silently dropped)

Source frame: results/sweep/combined_w90.parquet (enriched at w90).
One row per ticker whose most recent qualifying cluster fired within the feed
window (default: last 90 days of cached data), enriched with cluster detail
(buyer counts, plan-free $, exec titles, biggest buyer), price context
(SMA50/SMA200 distance, 52w position), days-to-cover, market cap, and
observable forward returns.

Outputs (under results/feeds/):
  feed_<data_end>.csv   machine-readable shortlist (band-pass + band columns)
  feed_<data_end>.md    review sheet: top names by cluster conviction

LOCAL CACHES + EDGAR ONLY (sec.gov, throttled, cached) — no Massive API calls.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "clustered_insider_engine"))
sys.path.insert(0, str(ROOT))

from backtest.marketcap import SharesOutstandingStore, common_stock_filter, load_ticker_cik_map  # noqa: E402
from backtest.run_high_conviction_backtest import (  # noqa: E402
    CONFIG,
    HC_EXEC_TITLE_RE,
    clean_buys,
    load_local_dataset,
)
from signal_engine import VectorizedSignalEngine  # noqa: E402

SOURCE_FRAME = ROOT / "results" / "sweep" / "combined_w90.parquet"
STACK_STATS = ROOT / "results" / "sweep" / "stack_stats.json"
OPT_SIM = ROOT / "results" / "options_sim_w90_band.parquet"
W90_WINDOW = 90  # trading days
MCAP_MIN_DEFAULT, MCAP_MAX_DEFAULT = 300e6, 2e9


def stack_mask(df: pd.DataFrame) -> pd.Series:
    return (
        df["signal_valid"]
        & (df["hc_n_excl"] >= 3)
        & (df["hc_val_excl"] >= 100_000)
        & df["hc_exec_any"]
        & (df["hc_nf25"] >= 3)
        & df["hc_t200"]
    )


def cluster_detail(ticker: str, as_of: pd.Timestamp, engine: VectorizedSignalEngine,
                   window: int = W90_WINDOW) -> dict:
    """Rebuild the `window`-trading-day buyer window as of `as_of` from the raw
    insider cache (engine-faithful: filing_date mapped forward to trading days)."""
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

    trading_days = price_df["date"].sort_values().reset_index(drop=True)
    td_series = pd.Series(np.arange(len(trading_days)), index=pd.DatetimeIndex(trading_days))
    pos_i = td_series.get(pd.Timestamp(as_of))
    if pos_i is None:
        pos_i = trading_days.searchsorted(pd.Timestamp(as_of), side="right") - 1
    if pos_i is None or int(pos_i) < 0:
        return out
    pos_i = int(pos_i)
    lo = max(0, pos_i - window + 1)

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

    w_free = w[~w["is_plan"]]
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
    """Close, SMA distances, 52w position, and observable forward returns."""
    out = {
        "close": np.nan, "sma50_dist_pct": np.nan, "sma200_dist_pct": np.nan,
        "pos_vs_52w_high_pct": np.nan, "pos_vs_52w_low_pct": np.nan,
        "fwd_30d": np.nan, "fwd_60d": np.nan, "fwd_90d": np.nan,
    }
    loaded = load_local_dataset(ticker)
    if loaded is None:
        return out
    price_df = loaded[0]
    px = price_df.sort_values("date").reset_index(drop=True)
    px["date"] = pd.to_datetime(px["date"])
    pos = int(px["date"].searchsorted(pd.Timestamp(as_of), side="right")) - 1
    if pos < 0:
        return out
    close = float(px.iloc[pos]["close"])
    out["close"] = close

    hist = px.iloc[: pos + 1]
    for n, key in [(50, "sma50_dist_pct"), (200, "sma200_dist_pct")]:
        if len(hist) >= n:
            sma = hist["close"].rolling(n).mean().iloc[-1]
            out[key] = close / sma - 1.0
    yr = hist.tail(252)
    out["pos_vs_52w_high_pct"] = close / yr["high"].max() - 1.0
    out["pos_vs_52w_low_pct"] = close / yr["low"].min() - 1.0

    for n, col in [(30, "fwd_30d"), (60, "fwd_60d"), (90, "fwd_90d")]:
        if pos + n < len(px):
            out[col] = float(px.iloc[pos + n]["close"]) / close - 1.0
    return out


def load_stats_line() -> str:
    """Quote band-filtered stack stats if band_stack_stats.py has been run."""
    if not STACK_STATS.exists():
        return ("Stack stats: run `backtest/band_stack_stats.py` to populate "
                "results/sweep/stack_stats.json.")
    s = json.loads(STACK_STATS.read_text())
    parts = []
    for key, label in [("unband", "unband"), ("band_300M_2B", "$300M-$2B band")]:
        v = s.get(key, {})
        if v.get("n", 0):
            parts.append(
                f"{label}: n={v['n']}, win {v['win']:.1%}, mean {v['mean']:+.2%}, "
                f"{v['gt20']:.0%} of trades >+20% in 60d, PF {v['pf']:.2f}"
            )
    return " | ".join(parts) if parts else "Stack stats: (empty)"


def load_opts_line() -> str:
    """Quote the band-stack options sim if options_sim_w90_band.py has been run."""
    if not OPT_SIM.exists():
        return ""
    sim = pd.read_parquet(OPT_SIM)
    g = sim[(sim["holding"] == 60) & (sim["k"] == 1.25)]
    if g.empty:
        return ""
    r = g["opt_ret"]
    return (f"Options sim on band trades (60d holds, IV=1.25xRV20, constant-IV marking): "
            f"opt mean {r.mean():+.1%}, win {float((r>0).mean()):.0%}, "
            f"{float((r>1).mean()):.0%} double, {float((r<-0.8).mean()):.0%} lose >80% "
            f"of premium, EV {r.mean()*100:+.1f}¢/$. Verdict: viable but thin — the band "
            f"excludes the <\$300M tail that powers option EV (see STRATEGY.md §10).")


def build_feed(window_days: int = 90, top_n: int = 25,
               mcap_min: float = MCAP_MIN_DEFAULT, mcap_max: float = MCAP_MAX_DEFAULT,
               band: bool = True) -> Path:
    df = pd.read_parquet(SOURCE_FRAME)
    df = df[stack_mask(df)].copy()
    if df.empty:
        raise SystemExit("No stack signals in the w90 frame.")
    df["date"] = pd.to_datetime(df["date"])
    data_end = df["date"].max()
    feed_start = data_end - pd.Timedelta(days=window_days)
    df = df[df["date"] >= feed_start]
    if df.empty:
        raise SystemExit(f"No stack signals in the last {window_days} days of cached data.")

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
    cik_map = load_ticker_cik_map(ROOT / "data_cache" / "company_tickers.json")
    store = SharesOutstandingStore(ROOT / "data_cache" / "edgar_shares")

    # Common-stock dedupe: drop preferred / when-issued / warrant duplicates
    # (e.g. SIGIP->SIGI, MBINN->MBIN, ONMDW->ONMD) before enrichment.
    kept, dropped = common_stock_filter(agg["ticker"].tolist(), cik_map)
    agg = agg[agg["ticker"].isin(kept)]

    rows = []
    for _, r in agg.iterrows():
        detail = cluster_detail(r["ticker"], r["last_signal"], engine)
        ctx = price_context(r["ticker"], r["last_signal"])
        # Market cap at signal date (EDGAR shares outstanding x close)
        mcap = np.nan
        cik = cik_map.get(r["ticker"])
        if cik:
            shares = store.shares_as_of(cik, pd.Timestamp(r["last_signal"]))
            if shares and pd.notna(r["close"]):
                mcap = shares * float(r["close"])
        rows.append({
            "ticker": r["ticker"],
            "last_signal": r["last_signal"].date(),
            "signal_days_in_window": int(r["signal_days"]),
            "market_cap": mcap,
            "band_pass": bool(pd.notna(mcap) and mcap_min <= mcap <= mcap_max) if band else True,
            **detail,
            **ctx,
            "avg_dollar_volume_20d": r["avg_dollar_volume_20d"],
            "days_to_cover": r["days_to_cover"],
        })
    feed = pd.DataFrame(rows)
    feed = feed.sort_values("plan_free_value", ascending=False).reset_index(drop=True)

    out_dir = ROOT / "results" / "feeds"
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = data_end.strftime("%Y%m%d")
    csv_path = out_dir / f"feed_{tag}.csv"
    feed.to_csv(csv_path, index=False)

    band_df = feed[feed["band_pass"]] if band else feed
    unknown_df = feed[feed["market_cap"].isna()] if band else feed.iloc[0:0]
    out_df_df = feed[(~feed["band_pass"]) & feed["market_cap"].notna()] if band else feed.iloc[0:0]

    stats_line = load_stats_line()
    md = [
        f"# High-Conviction Cluster Feed — signals through {data_end.date()}",
        "",
        f"**Stack (w90+t200, owner-selected):** >=3 distinct non-10b5-1 insiders in "
        f"90 trading days (~126 cal days) | plan-free cluster >= $100k | top-exec title "
        f"(CEO/CFO/President) | >=3 buyers each >= $25k | close > 200-day SMA"
        + (f" | **market cap at signal in ${mcap_min/1e9:.1f}B-${mcap_max/1e9:.1f}B**" if band else "")
        + f". Window: last {window_days} days of cached data.",
        "",
        f"Stack performance (60d holds, 2021-2025): {stats_line}",
        "",
    ]
    opts_line = load_opts_line()
    if opts_line:
        md += [opts_line, ""]
    md += [
        f"**{len(band_df)} names in band**"
        + (f" ({len(out_df_df)} out-of-band, {len(unknown_df)} unknown-mcap — see appendix"
           + (f", {len(dropped)} non-common-stock duplicates dropped: "
              + ", ".join(f"{k}\u2192{v}" for k, v in dropped.items()) if dropped else "")
           + ")." if band and (len(out_df_df) or len(unknown_df) or dropped) else "."),
        "Sorted by plan-free cluster value. Forward returns are raw close-to-close, "
        "observable only where cached history extends past the signal (— = unresolved).",
        "",
        f"## Top {min(top_n, len(band_df))} by cluster conviction",
        "",
        "| Ticker | Mkt cap | Last signal | Buyers (plan-free) | Cluster $ (plan-free) | Exec titles | "
        "Top buyer | Close | vs SMA200 | 20d $Vol | DTC | Fwd 30/60/90d |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for _, r in band_df.head(top_n).iterrows():
        fwd = "/".join(
            f"{r[c]:+.0%}" if pd.notna(r[c]) else "—" for c in ["fwd_30d", "fwd_60d", "fwd_90d"]
        )
        sma = f"{r['sma200_dist_pct']:+.1%}" if pd.notna(r["sma200_dist_pct"]) else "—"
        dv = f"${r['avg_dollar_volume_20d']/1e6:.1f}M" if pd.notna(r["avg_dollar_volume_20d"]) else "—"
        dtc = f"{r['days_to_cover']:.1f}" if pd.notna(r["days_to_cover"]) else "—"
        mc = f"${r['market_cap']/1e9:.2f}B" if pd.notna(r["market_cap"]) else "—"
        md.append(
            f"| {r['ticker']} | {mc} | {r['last_signal']} | {r['buyers_total']} ({r['buyers_plan_free']}) | "
            f"${r['plan_free_value']:,.0f} | {r['exec_titles'] or '—'} | {r['top_buyer'] or '—'} | "
            f"${r['close']:.2f} | {sma} | {dv} | {dtc} | {fwd} |"
        )

    if band and (len(out_df_df) or len(unknown_df)):
        md += ["", "## Appendix — not in band", ""]
        for _, r in pd.concat([out_df_df, unknown_df]).head(30).iterrows():
            mc = f"${r['market_cap']/1e9:.2f}B" if pd.notna(r["market_cap"]) else "unknown"
            md.append(f"- **{r['ticker']}** ({mc}, last signal {r['last_signal']}, "
                      f"cluster ${r['plan_free_value']:,.0f})")

    md += [
        "",
        "## Before buying options (checklist per name)",
        "1. Deep read: why is it cheap, what breaks, what catalyzes (STRATEGY.md §3).",
        "2. IV check: current chain — compute the ATM call's breakeven move at your target "
        "DTE; require it to be beatable given the stack's historical move distribution "
        "(~23% of band-stack trades moved >15% within 60d; ~21% >20%).",
        "3. Liquidity: strike OI >= 100, spread <= 8-10% of mid; limit orders at mid — "
        "small/mid-cap option spreads are wide and the viability sim priced at mid.",
        "4. Structure: long-dated calls (6-18mo, delta .4-.6) primary; spreads when IV rank "
        "is elevated. Never naked puts (stock obligation).",
        "5. Size so any single position can go to zero (~8% of band-stack trades lost >80% "
        "of premium in the sim); correlated clusters = one basket.",
        "",
        "_Feed generated from local caches + EDGAR (sec.gov) only — no Massive API calls. "
        "Re-run when fresh Form 4 data lands: "
        "`.venv/bin/python backtest/build_signal_feed.py --window-days 90`_",
    ]
    md_path = out_dir / f"feed_{tag}.md"
    md_path.write_text("\n".join(md))
    print(f"Feed: {len(band_df)} in-band names "
          f"(+{len(out_df_df)} out-of-band, +{len(unknown_df)} unknown) | "
          f"CSV {csv_path} | MD {md_path}")
    return csv_path


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--window-days", type=int, default=90)
    ap.add_argument("--top-n", type=int, default=25)
    ap.add_argument("--mcap-min", type=float, default=MCAP_MIN_DEFAULT)
    ap.add_argument("--mcap-max", type=float, default=MCAP_MAX_DEFAULT)
    ap.add_argument("--no-band", action="store_true", help="disable the market-cap band")
    args = ap.parse_args()
    build_feed(
        window_days=args.window_days,
        top_n=args.top_n,
        mcap_min=args.mcap_min,
        mcap_max=args.mcap_max,
        band=not args.no_band,
    )