"""High-conviction clustered-insider backtest — LOCAL DATA ONLY.

Runs entirely off the Parquet caches pulled in from clustered_insider_engine
(no API calls: another machine owns the Massive quota). Re-runs the engine's
signal logic with the owner's updated cluster parameters, then layers
high-conviction filters on top and measures how each layer changes the
trade distribution — with special attention to the right tail, because the
owner trades OPTIONS in these names and must beat the IV fee embedded in
mid-cap premiums (proxy: share of trades clearing +20% / +30% within the
holding window).

Cluster parameters (owner-specified):
  - >= 3 distinct insiders (unchanged from engine default)
  - 90-day cluster window -> 62 TRADING days (~90 calendar days at 252/yr;
    the engine's rolling window counts trading days)
  - $300M-$2B market-cap band: DEFERRED (no local market-cap data; the
    fundamentals caches are empty and pulling is paused). Dollar-volume
    context columns are emitted instead so the edge's size distribution is
    visible; marketcap.py is ready for when the data lands.

Conviction layers (cumulative; each stage = previous stage + this layer):
  S0 base        engine signal_valid: cluster>=3 in 62td, cluster value
                 >= $100k, opportunistic (routine-buy exclusion),
                 self-relative conviction >= 1.5x, days-to-cover >= 2,
                 no price/dollar-volume caps (MAX_DOLLAR_VOLUME removed —
                 its $2.5M ceiling was a mega-cap-exclusion proxy for the
                 old micro-cap tilt and would gut a $300M-$2B universe)
  S1 no_10b5_1   cluster still holds when scheduled-plan (10b5-1) buys are
                 excluded: >= 3 distinct non-plan buyers AND >= $100k of
                 non-plan value in the window
  S2 exec        >= 1 buyer in the window holds a top-executive title
                 (CEO / CFO / President, case-insensitive keyword match
                 on Form 4 officer_title)
  S3 floor       >= 3 distinct buyers in the window each bought >= $25k
                 (per-buyer whale floor; cluster median buy is ~$57k)
  S4 trend       close > 50-day SMA on the signal day (stabilization:
                 not catching a falling knife)
  S5 mcap        market cap at signal date in [$300M, $2B] — DEFERRED,
                 see module docstring

Usage:
  .venv/bin/python backtest/run_high_conviction_backtest.py [--workers 8]
      [--tickers N] [--out results/]

Outputs (under --out, default results/hc62_2021-2026/):
  signals/<ticker>.parquet     checkpointed enriched per-ticker frames
  stage_summary.csv            metrics per stage x holding period
  trades_<stage>_<N>d.parquet  trade logs per stage
  context_stats.csv            dollar-volume / price context buckets
"""
from __future__ import annotations

import argparse
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = ROOT / "clustered_insider_engine"
sys.path.insert(0, str(ENGINE_DIR))
sys.path.insert(0, str(ROOT))

from backtester import EventBacktester  # noqa: E402
from config import DATA_DIR, StrategyConfig  # noqa: E402
from signal_engine import VectorizedSignalEngine  # noqa: E402

# ----------------------------------------------------------------------
# Owner-specified configuration overrides
# ----------------------------------------------------------------------
TRADING_DAYS_PER_CAL_90 = 62  # 90 calendar days * 252/365 ~= 62 trading days

CONFIG = replace(
    StrategyConfig(),
    MIN_DISTINCT_INSIDERS=3,
    CLUSTER_WINDOW_DAYS=TRADING_DAYS_PER_CAL_90,
    MAX_DOLLAR_VOLUME=None,  # remove mega-cap proxy; market-cap band deferred
)

# High-conviction layer parameters
HC_MIN_BUYER_VALUE = 25_000.0  # S3: per-buyer whale floor
HC_EXEC_TITLE_RE = re.compile(
    r"\b(ceo|cfo|chief executive|chief financial|president)\b", re.IGNORECASE
)
HC_MIN_CLUSTER_VALUE = CONFIG.MIN_CLUSTER_VALUE  # S1 dollar floor, non-plan buys

UNIVERSE_FILE = (
    DATA_DIR / "universe_cache" / "market_candidates_2021-01-01_2026-01-01.parquet"
)
START_DATE, END_DATE = "2021-01-01", "2026-01-01"


# ----------------------------------------------------------------------
# Local cache loading (no API — read the Parquet files directly)
# ----------------------------------------------------------------------
def load_local_dataset(ticker: str):
    """Read cached price/insider/short-interest frames; None if unavailable."""
    try:
        price_df = pd.read_parquet(DATA_DIR / "raw_prices" / f"{ticker}_prices.parquet")
        insider_df = pd.read_parquet(DATA_DIR / "raw_insider" / f"{ticker}_insider.parquet")
        si_df = pd.read_parquet(
            DATA_DIR / "raw_short_interest" / f"{ticker}_short_interest.parquet"
        )
    except FileNotFoundError:
        return None
    return price_df, insider_df, si_df


def clean_buys(insider_df: pd.DataFrame, engine: VectorizedSignalEngine) -> pd.DataFrame:
    """Replicate the engine's buy-cleaning pipeline exactly (code P, dedupe,
    feed-error hygiene, routine-buy exclusion, self-relative conviction),
    so layer statistics are computed on the same buys that can fire the
    cluster. Returns buys with filing_date + shares/value/title/plan flags.
    """
    if insider_df is None or insider_df.empty:
        return pd.DataFrame()
    df = insider_df.copy()
    df["filing_date"] = pd.to_datetime(df["filing_date"]).dt.tz_localize(None)
    if "transaction_date" in df.columns:
        df["transaction_date"] = pd.to_datetime(
            df["transaction_date"], errors="coerce"
        ).dt.tz_localize(None)
    if "transaction_code" in df.columns:
        df = df[df["transaction_code"] == "P"].copy()
    if "value" not in df.columns or df["value"].isna().all():
        df["value"] = df["shares"] * df["price"]
    else:
        df["value"] = df["value"].fillna(df["shares"] * df["price"])
    df = df.drop_duplicates(
        subset=["insider_id", "filing_date", "transaction_date", "shares", "price"]
    )
    df = df[df["value"].notna() & (df["value"] <= CONFIG.MAX_INSIDER_TXN_VALUE)].copy()
    df = engine._flag_opportunistic(df)
    df = df[df["is_opportunistic"]].copy()
    df = engine._flag_high_conviction(df)
    df = df[df["is_high_conviction"]].copy()
    return df


# ----------------------------------------------------------------------
# Per-ticker enrichment: base signals + conviction-layer columns
# ----------------------------------------------------------------------
def _add_default_layers(sig: pd.DataFrame) -> pd.DataFrame:
    """Ensures every returned frame carries all layer columns with defaults."""
    defaults = {
        "hc_n_excl": 0,
        "hc_val_excl": 0.0,
        "hc_has_exec": False,
        "hc_n_floor": 0,
    }
    for col, val in defaults.items():
        if col not in sig.columns:
            sig[col] = val
    return sig


def enrich_ticker(ticker: str, engine: VectorizedSignalEngine) -> pd.DataFrame:
    """Returns enriched signal frame for one ticker, or empty frame.

    Layer columns (per row/day):
      hc_n_excl, hc_val_excl   distinct non-10b5-1 buyers / their $ value in window
      hc_has_exec              top-exec title among window buyers
      hc_n_floor               distinct window buyers each buying >= HC_MIN_BUYER_VALUE
      hc_trend                 close > 50-day SMA
      avg_dollar_volume_20d    context (size proxy while mcap band is deferred)
    """
    loaded = load_local_dataset(ticker)
    if loaded is None:
        return pd.DataFrame()
    price_df, insider_df, si_df = loaded

    if price_df.empty or len(price_df) < CONFIG.MIN_HISTORY_DAYS:
        return pd.DataFrame()
    # Sanity gates inherited from the engine's runner (corrupt legacy files)
    if (
        price_df["close"].median() > CONFIG.MAX_MEDIAN_CLOSE
        or price_df["volume"].median() < CONFIG.MIN_MEDIAN_VOLUME
    ):
        return pd.DataFrame()

    fund_df = pd.DataFrame(columns=["date", "market_cap", "debt_to_equity"])
    sig = engine.generate_signals(price_df, insider_df, fund_df, si_df)
    if sig.empty:
        return pd.DataFrame()

    sma50 = sig["close"].rolling(50, min_periods=50).mean()
    sig["hc_trend"] = sig["close"] > sma50

    buys = clean_buys(insider_df, engine)
    if buys.empty:
        return _add_default_layers(sig)

    # Map each buy's filing_date forward to the next trading day (engine semantics)
    trading_days = sig[["date"]].sort_values("date").reset_index(drop=True)
    buys = pd.merge_asof(
        buys.sort_values("filing_date"),
        trading_days.rename(columns={"date": "trading_date"}),
        left_on="filing_date",
        right_on="trading_date",
        direction="forward",
    ).dropna(subset=["trading_date"])
    if buys.empty:
        return _add_default_layers(sig)

    buys["is_exec"] = buys["officer_title"].fillna("").map(
        lambda t: bool(HC_EXEC_TITLE_RE.search(t))
    )
    buys["is_plan"] = buys["is_10b5_1"].fillna(False).astype(bool)

    # Candidate days: base cluster threshold met (before other filters) —
    # layers only matter where the cluster can fire.
    cand_mask = sig["rolling_insider_cluster"] >= CONFIG.MIN_DISTINCT_INSIDERS
    cand_dates = sorted(set(sig.loc[cand_mask, "date"]))
    if not cand_dates:
        return _add_default_layers(sig)

    # Position of each trading date in the sorted price frame (Series-based
    # lookup avoids dict hashing between Timestamp and datetime64)
    date_to_idx = pd.Series(
        np.arange(len(trading_days)), index=pd.DatetimeIndex(trading_days["date"])
    )
    buys = buys.assign(td_idx=buys["trading_date"].map(date_to_idx)).dropna(
        subset=["td_idx"]
    )
    buys["td_idx"] = buys["td_idx"].astype(int)

    window = CONFIG.CLUSTER_WINDOW_DAYS
    rows = {}
    for d in cand_dates:
        i = date_to_idx.get(pd.Timestamp(d))
        if i is None:
            continue
        lo = max(0, int(i) - window + 1)
        w = buys[(buys["td_idx"] >= lo) & (buys["td_idx"] <= int(i))]
        if w.empty:
            rows[d] = (0, 0.0, False, 0)
            continue
        w_plan_free = w[~w["is_plan"]]
        n_excl = w_plan_free["insider_id"].nunique()
        val_excl = float(w_plan_free["value"].sum())
        has_exec = bool(w["is_exec"].any())
        big_buyers = w[w["value"] >= HC_MIN_BUYER_VALUE]["insider_id"].nunique()
        rows[d] = (n_excl, val_excl, has_exec, int(big_buyers))

    layer_df = pd.DataFrame(
        [
            {
                "date": d,
                "hc_n_excl": v[0],
                "hc_val_excl": v[1],
                "hc_has_exec": v[2],
                "hc_n_floor": v[3],
            }
            for d, v in rows.items()
        ]
    )
    if layer_df.empty:
        return _add_default_layers(sig)
    sig = sig.merge(layer_df, on="date", how="left")
    sig["hc_n_excl"] = sig["hc_n_excl"].fillna(0).astype(int)
    sig["hc_val_excl"] = sig["hc_val_excl"].fillna(0.0).astype(float)
    sig["hc_has_exec"] = sig["hc_has_exec"].fillna(False).astype(bool)
    sig["hc_n_floor"] = sig["hc_n_floor"].fillna(0).astype(int)
    return sig


# ----------------------------------------------------------------------
# Stage masks and metrics
# ----------------------------------------------------------------------
def stage_masks(df: pd.DataFrame) -> dict:
    """Cumulative stage masks over the combined signal frame."""
    s0 = df["signal_valid"]
    s1 = s0 & (df["hc_n_excl"] >= CONFIG.MIN_DISTINCT_INSIDERS) & (
        df["hc_val_excl"] >= HC_MIN_CLUSTER_VALUE
    )
    s2 = s1 & df["hc_has_exec"]
    s3 = s2 & (df["hc_n_floor"] >= CONFIG.MIN_DISTINCT_INSIDERS)
    s4 = s3 & df["hc_trend"]
    return {"S0_base": s0, "S1_no10b5_1": s1, "S2_exec": s2, "S3_floor": s3, "S4_trend": s4}


def trade_metrics(trades: pd.DataFrame, holding: int) -> dict:
    if trades.empty:
        return {
            "holding_period": holding, "total_trades": 0, "distinct_tickers": 0,
            "win_rate": np.nan, "mean_return": np.nan, "median_return": np.nan,
            "pct_gt_20pct": np.nan, "pct_gt_30pct": np.nan, "sharpe": np.nan,
            "profit_factor": np.nan, "max_loss": np.nan, "mean_hold_days": np.nan,
        }
    r = trades["trade_return"]
    gains = r[r > 0].sum()
    losses = abs(r[r < 0].sum())
    dur = trades["trade_holding_days"].mean() if "trade_holding_days" in trades else holding
    ann = np.sqrt(252.0 / max(dur, 1.0))
    std = r.std()
    return {
        "holding_period": holding,
        "total_trades": int(len(trades)),
        "distinct_tickers": int(trades["ticker"].nunique()),
        "win_rate": float((r > 0).mean()),
        "mean_return": float(r.mean()),
        "median_return": float(r.median()),
        "pct_gt_20pct": float((r > 0.20).mean()),
        "pct_gt_30pct": float((r > 0.30).mean()),
        "sharpe": float(r.mean() / std * ann) if std > 0 else np.nan,
        "profit_factor": float(gains / losses) if losses > 0 else np.nan,
        "max_loss": float(r.min()),
        "mean_hold_days": float(dur) if pd.notna(dur) else np.nan,
    }


def run_stage_backtests(combined: pd.DataFrame, out_dir: Path) -> pd.DataFrame:
    masks = stage_masks(combined)
    rows = []
    for stage, mask in masks.items():
        stage_df = combined[mask].copy()
        if stage_df.empty:
            for n in CONFIG.HOLDING_PERIODS:
                rows.append({"stage": stage, **trade_metrics(pd.DataFrame(), n)})
            continue
        stage_df.to_parquet(out_dir / f"signals_{stage}.parquet", index=False)
        for n in CONFIG.HOLDING_PERIODS:
            bt = EventBacktester(
                holding_period_days=n,
                stop_loss_pct=CONFIG.STOP_LOSS_PCT,
                take_profit_pct=CONFIG.TAKE_PROFIT_PCT,
                trailing_stop=CONFIG.TRAILING_STOP,
                transaction_cost_pct=CONFIG.TRANSACTION_COST_PCT,
                trail_activation_pct=CONFIG.TRAIL_ACTIVATION_PCT,
                trail_pct=CONFIG.TRAIL_PCT,
            )
            bt_df = bt.execute_trades(stage_df)
            trades = bt_df[bt_df["entry_trade"]].copy()
            # Anomaly guard inherited from the engine's reporting
            trades = trades[trades["trade_return"] <= CONFIG.MAX_TRADE_RETURN_CAP]
            trades.to_parquet(out_dir / f"trades_{stage}_{n}d.parquet", index=False)
            rows.append({"stage": stage, **trade_metrics(trades, n)})
    return pd.DataFrame(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--tickers", type=int, default=0, help="debug: limit universe size")
    ap.add_argument("--out", default=str(ROOT / "results" / "hc62_2021-2026"))
    args = ap.parse_args()
    out_dir = Path(args.out)
    sig_dir = out_dir / "signals"
    sig_dir.mkdir(parents=True, exist_ok=True)

    universe = pd.read_parquet(UNIVERSE_FILE)["ticker"].tolist()
    # Mirror the engine's runner: warrants (.WS), units (.U), rights (.RT) and
    # other dot-suffixed derivative share classes are a noisier signal than
    # common-stock cluster buying (config.EXCLUDE_DERIVATIVE_TICKERS).
    if CONFIG.EXCLUDE_DERIVATIVE_TICKERS:
        universe = [t for t in universe if "." not in t]
    if args.tickers:
        universe = universe[: args.tickers]
    print(f"Universe: {len(universe)} tickers | window {CONFIG.CLUSTER_WINDOW_DAYS} trading days "
          f"(~90 cal) | min insiders {CONFIG.MIN_DISTINCT_INSIDERS}")

    engine = VectorizedSignalEngine(config=CONFIG)
    t0 = time.time()
    done = 0
    frames = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(enrich_ticker, t, engine): t for t in universe}
        for fut in as_completed(futs):
            ticker = futs[fut]
            done += 1
            try:
                df = fut.result()
            except Exception as exc:
                print(f"  [warn] {ticker}: {type(exc).__name__}: {exc}")
                df = pd.DataFrame()
            if not df.empty:
                df["ticker"] = ticker
                df.to_parquet(sig_dir / f"{ticker}.parquet", index=False)
                if df["signal_valid"].any():
                    frames.append(df)
            if done % 500 == 0:
                print(f"  [{done}/{len(universe)}] {time.time()-t0:.0f}s elapsed, "
                      f"{len(frames)} tickers with signals so far")

    if not frames:
        print("No signals generated.")
        return
    combined = pd.concat(frames, ignore_index=True)
    print(f"\nCombined: {len(combined)} rows, {combined['ticker'].nunique()} tickers, "
          f"{int(combined['signal_valid'].sum())} base signal days "
          f"({time.time()-t0:.0f}s)")

    summary = run_stage_backtests(combined, out_dir)
    summary.to_csv(out_dir / "stage_summary.csv", index=False)
    pd.set_option("display.width", 200)
    print("\n=== Stage summary (trade-level, after engine exits) ===")
    print(summary.to_string(index=False))

    # Context: where does the base signal live by dollar-volume bucket?
    ctx = combined[combined["signal_valid"]].copy()
    ctx["dv_bucket"] = pd.cut(
        ctx["avg_dollar_volume_20d"],
        bins=[0, 250_000, 1_000_000, 2_500_000, 10_000_000, np.inf],
        labels=["<$250k", "$250k-1M", "$1M-2.5M", "$2.5M-10M", ">$10M"],
    )
    ctx_stats = (
        ctx.groupby("dv_bucket", observed=True)
        .agg(signal_days=("date", "count"), tickers=("ticker", "nunique"))
        .reset_index()
    )
    ctx_stats.to_csv(out_dir / "context_stats.csv", index=False)
    print("\n=== Base-signal context by 20d avg dollar volume (size proxy; mcap band deferred) ===")
    print(ctx_stats.to_string(index=False))
    print(f"\nOutputs in {out_dir}")


if __name__ == "__main__":
    main()