"""High-conviction signal feeds — the handoff artifacts for manual review.

Two SEPARATE tracks on the same core stack (owner-selected 2026-12-25):

CORE STACK (w90+t200):
  - >= 3 distinct non-10b5-1 insiders buying within 90 TRADING days
    (~126 calendar days; wider than the original 90-calendar-day spec by
    owner choice — fatter tail, higher mean, fewer trades)
  - plan-free cluster value >= $100k
  - >= 1 top-exec title in the window (CEO / CFO / President)
  - >= 3 distinct buyers each buying >= $25k
  - close > 200-day SMA (long-term stabilization gate)
  - common-stock dedupe (shortest ticker per EDGAR CIK)

TRACKS (differ only in the market-cap / liquidity treatment):
  band       mcap at signal date in [$300M, $2B]
  satellite  mcap < $300M AND 20d avg dollar volume >= $1M/day
             (the sub-$300M bucket is the statistically strongest — mean +8.3%,
             PF 2.83 — but option chains there are thin; the DV floor kills
             warrants and dead micro-caps. Manual gates still apply:
             strike OI >= 100, spread <= 8% of mid.)

Source frame: results/sweep/combined_w90.parquet (enriched at w90).
Outputs (under results/feeds/), one pair per track:
  feed_<data_end>_<track>.csv   machine-readable shortlist
  feed_<data_end>_<track>.md    review sheet: top names by cluster conviction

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

from backtest.band_stack_stats import SMA_DEV_CAP  # noqa: E402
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
OPT_SIM_FILES = {
    "band": ROOT / "results" / "options_sim_w90_band.parquet",
    "satellite": ROOT / "results" / "options_sim_w90_satellite.parquet",
}
W90_WINDOW = 90  # trading days
MCAP_MIN, MCAP_MAX = 300e6, 2e9          # band track
SAT_MCAP_MAX = 300e6                      # satellite track ceiling
SAT_DV_FLOOR = 1e6                        # satellite track: $1M/day 20d avg $ volume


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


def load_stats_line(track: str) -> str:
    """Quote track stock-level stats if band_stack_stats.py has been run."""
    if not STACK_STATS.exists():
        return "Stack stats: run `backtest/band_stack_stats.py` to populate stack_stats.json."
    s = json.loads(STACK_STATS.read_text())
    key = "band_300M_2B" if track == "band" else "satellite_lt300M_dv1M"
    v = s.get(key, {})
    if not v.get("n", 0):
        return "Stack stats: (empty)"
    return (f"n={v['n']}, win {v['win']:.1%}, mean {v['mean']:+.2%}, "
            f"{v['gt20']:.0%} of trades >+20% in 60d, PF {v['pf']:.2f}")


def load_opts_line(track: str) -> str:
    """Quote the track's options sim if options_sim_w90_band.py has been run."""
    path = OPT_SIM_FILES.get(track)
    if not path or not path.exists():
        return ""
    sim = pd.read_parquet(path)
    g = sim[(sim["holding"] == 60) & (sim["k"] == 1.25)]
    if g.empty:
        return ""
    r = g["opt_ret"]
    verdict = "viable" if r.mean() > 0.05 else ("viable but thin" if r.mean() > 0 else "NOT viable at rich IV")
    return (f"Options sim on {track} trades (60d holds, IV=1.25xRV20, constant-IV marking): "
            f"opt mean {r.mean():+.1%}, win {float((r>0).mean()):.0%}, "
            f"{float((r>1).mean()):.0%} double, {float((r<-0.8).mean()):.0%} lose >80% "
            f"of premium, EV {r.mean()*100:+.1f}c/$. Verdict: {verdict}.")


def build_feed(track: str, window_days: int = 90, top_n: int = 25) -> Path:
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

    # Common-stock dedupe before enrichment.
    kept, dropped = common_stock_filter(agg["ticker"].tolist(), cik_map)
    agg = agg[agg["ticker"].isin(kept)]

    rows = []
    for _, r in agg.iterrows():
        detail = cluster_detail(r["ticker"], r["last_signal"], engine)
        ctx = price_context(r["ticker"], r["last_signal"])
        mcap = np.nan
        cik = cik_map.get(r["ticker"])
        if cik:
            shares = store.shares_as_of(cik, pd.Timestamp(r["last_signal"]))
            if shares and pd.notna(r["close"]):
                mcap = shares * float(r["close"])
        rows.append({
            "ticker": r["ticker"],
            "track": track,
            "last_signal": r["last_signal"].date(),
            "signal_days_in_window": int(r["signal_days"]),
            "market_cap": mcap,
            **detail,
            **ctx,
            "avg_dollar_volume_20d": r["avg_dollar_volume_20d"],
            "days_to_cover": r["days_to_cover"],
        })
    feed = pd.DataFrame(rows)

    # Track assignment.
    if track == "band":
        feed["track_pass"] = feed["market_cap"].between(MCAP_MIN, MCAP_MAX)
    elif track == "satellite":
        feed["track_pass"] = (
            feed["market_cap"].notna()
            & (feed["market_cap"] < SAT_MCAP_MAX)
            & (feed["avg_dollar_volume_20d"] >= SAT_DV_FLOOR)
        )
    else:
        raise ValueError(f"unknown track {track}")

    feed = feed.sort_values("plan_free_value", ascending=False).reset_index(drop=True)
    pass_df = feed[feed["track_pass"]]
    fail_df = feed[~feed["track_pass"]]

    out_dir = ROOT / "results" / "feeds"
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = data_end.strftime("%Y%m%d")
    csv_path = out_dir / f"feed_{tag}_{track}.csv"
    feed.to_csv(csv_path, index=False)

    stats_line = load_stats_line(track)
    if track == "band":
        stack_desc = (
            "**Stack (w90+t200+devcap, band track):** >=3 distinct non-10b5-1 insiders in "
            "90 trading days (~126 cal days) | plan-free cluster >= $100k | top-exec title "
            "(CEO/CFO/President) | >=3 buyers each >= $25k | close > 200-day SMA, deviation "
            "<= +200% (runup gate) | "
            "**market cap at signal in $0.3B-$2.0B**. Window: last "
            f"{window_days} days of cached data."
        )
    else:
        stack_desc = (
            "**Stack (w90+t200+devcap, SATELLITE track):** same core stack as the band feed, "
            "**market cap at signal < $0.3B AND 20d avg dollar volume >= $1M/day** "
            "(liquidity floor; warrants and dead micro-caps fail it). The sub-$300M "
            "bucket is the strongest in the grid (mean +8.3%, PF 2.83 pre-floor) but "
            f"option chains are thin — manual gates below are MANDATORY here. Window: "
            f"last {window_days} days of cached data."
        )

    md = [
        f"# High-Conviction Cluster Feed — {track.upper()} track — signals through {data_end.date()}",
        "",
        stack_desc,
        "",
        f"Track performance (60d holds, 2021-2025): {stats_line}",
        "",
    ]
    opts_line = load_opts_line(track)
    if opts_line:
        md += [opts_line, ""]
    dropped_note = (
        f" ({len(dropped)} non-common-stock duplicates dropped: "
        + ", ".join(f"{k}\u2192{v}" for k, v in dropped.items()) + ")"
        if dropped else ""
    )
    md += [
        f"**{len(pass_df)} names pass**{dropped_note}. "
        f"{len(fail_df)} stack names fail the track filter (see appendix).",
        "Sorted by plan-free cluster value. Forward returns are raw close-to-close, "
        "observable only where cached history extends past the signal (— = unresolved).",
        "",
        f"## Top {min(top_n, len(pass_df))} by cluster conviction",
        "",
        "| Ticker | Mkt cap | 20d $Vol | Last signal | Buyers (plan-free) | Cluster $ (plan-free) | Exec titles | "
        "Top buyer | Close | vs SMA200 | DTC | Fwd 30/60/90d |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for _, r in pass_df.head(top_n).iterrows():
        fwd = "/".join(
            f"{r[c]:+.0%}" if pd.notna(r[c]) else "—" for c in ["fwd_30d", "fwd_60d", "fwd_90d"]
        )
        sma = f"{r['sma200_dist_pct']:+.1%}" if pd.notna(r["sma200_dist_pct"]) else "—"
        dv = f"${r['avg_dollar_volume_20d']/1e6:.1f}M" if pd.notna(r["avg_dollar_volume_20d"]) else "—"
        dtc = f"{r['days_to_cover']:.1f}" if pd.notna(r["days_to_cover"]) else "—"
        mc = f"${r['market_cap']/1e9:.2f}B" if pd.notna(r["market_cap"]) else "unknown"
        md.append(
            f"| {r['ticker']} | {mc} | {dv} | {r['last_signal']} | {r['buyers_total']} ({r['buyers_plan_free']}) | "
            f"${r['plan_free_value']:,.0f} | {r['exec_titles'] or '—'} | {r['top_buyer'] or '—'} | "
            f"${r['close']:.2f} | {sma} | {dtc} | {fwd} |"
        )

    if len(fail_df):
        md += ["", "## Appendix — stack names failing the track filter", ""]
        for _, r in fail_df.head(30).iterrows():
            mc = f"${r['market_cap']/1e9:.2f}B" if pd.notna(r["market_cap"]) else "unknown mcap"
            dv = f"${r['avg_dollar_volume_20d']/1e6:.2f}M/d" if pd.notna(r["avg_dollar_volume_20d"]) else "?"
            reason = []
            if pd.isna(r["market_cap"]):
                reason.append("mcap unknown")
            elif track == "band":
                reason.append("mcap outside $0.3B-$2B")
            else:
                if r["market_cap"] >= SAT_MCAP_MAX:
                    reason.append("mcap >= $0.3B (belongs to band feed)")
                if pd.notna(r["avg_dollar_volume_20d"]) and r["avg_dollar_volume_20d"] < SAT_DV_FLOOR:
                    reason.append(f"DV ${r['avg_dollar_volume_20d']/1e6:.2f}M < $1M floor")
            md.append(f"- **{r['ticker']}** ({mc}, {dv}, last signal {r['last_signal']}, "
                      f"cluster ${r['plan_free_value']:,.0f}) — {'; '.join(reason) or 'fail'}")

    if track == "band":
        checklist = [
            "## Before buying options (checklist per name)",
            "1. Deep read: why is it cheap, what breaks, what catalyzes (STRATEGY.md §3).",
            "2. IV check: current chain — compute the ATM call's breakeven move at your target "
            "DTE; require it to be beatable given the stack's historical move distribution "
            "(~21-23% of band-track trades moved >15-20% within 60d).",
            "3. Liquidity: strike OI >= 100, spread <= 8-10% of mid; limit orders at mid — "
            "small/mid-cap option spreads are wide and the viability sim priced at mid.",
            "4. Structure: long-dated calls (6-18mo, delta .4-.6) primary; spreads when IV rank "
            "is elevated. Never naked puts (stock obligation).",
            "5. Size so any single position can go to zero (~8% of band-track trades lost >80% "
            "of premium in the sim); correlated clusters = one basket.",
        ]
    else:
        checklist = [
            "## Before buying options — SATELLITE gates (MANDATORY, chains are thin)",
            "1. Deep read: why is it cheap, what breaks, what catalyzes (STRATEGY.md §3). "
            "Micro-cap turnarounds die faster — scrutinize survival (cash runway, debt).",
            "2. Chain existence: if no listed options at all, SKIP (the signal may still be "
            "right for a watchlist, but this track is options-only).",
            "3. Liquidity gates: strike OI >= 100 AND spread <= 8% of mid AND underlying "
            "20d $Vol >= $1M (pre-filtered, but re-check at trade time). Limit orders at mid "
            "or better — NEVER market orders; the viability sim priced at mid and real fills "
            "will be worse here than anywhere else.",
            "4. IV check: breakeven move at target DTE vs the satellite move distribution "
            "(fattest tail in the grid: ~32% of pre-floor sub-$300M trades moved >20% in 60d). "
            "If IV is rich (IV rank > 70), prefer debit spreads to cut premium outlay.",
            "5. Structure: long-dated calls (6-18mo, delta .4-.6); debit spreads when IV rich. "
            "Never naked puts (stock obligation).",
            "6. Size: smallest of all — assume any position goes to zero (~8% lost >80% of "
            "premium in the sim); correlated micro-cap clusters = one basket; total satellite "
            "book should be a small fraction of the band book.",
        ]
    md += [""] + checklist + [
        "",
        "_Feed generated from local caches + EDGAR (sec.gov) only — no Massive API calls. "
        "Re-run when fresh Form 4 data lands: "
        "`.venv/bin/python backtest/build_signal_feed.py --window-days 90`_",
    ]
    md_path = out_dir / f"feed_{tag}_{track}.md"
    md_path.write_text("\n".join(md))
    print(f"[{track}] Feed: {len(pass_df)} pass (+{len(fail_df)} fail) | "
          f"CSV {csv_path.name} | MD {md_path.name}")
    return csv_path


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--window-days", type=int, default=90)
    ap.add_argument("--top-n", type=int, default=25)
    ap.add_argument("--track", choices=["band", "satellite", "both"], default="both")
    args = ap.parse_args()
    tracks = ["band", "satellite"] if args.track == "both" else [args.track]
    for t in tracks:
        build_feed(track=t, window_days=args.window_days, top_n=args.top_n)