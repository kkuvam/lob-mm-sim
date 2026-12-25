"""Conviction-filter grid sweep — double-check the validated stack.

Re-enriches the universe at three cluster windows (40/62/90 trading days;
62 ~= 90 calendar days is the owner spec, the others are sensitivity) with
EXTENDED layer columns, then masks/backtests the full grid:

  window    : 40 / 62 / 90 trading days
  floor     : distinct buyers >= $10k / $25k / $50k each
  cluster $ : plan-free window value >= $100k / $250k / $500k
  exec mode : any top-exec (CEO/CFO/President) / strict (CEO/CFO only)
  trend     : none / close>SMA20 / close>SMA50 / close>SMA200 / SMA50 slope up

Primary evaluation at 60d holds; top variants re-run at 30d/90d.
Outputs: results/sweep/combined_w{40,62,90}.parquet, sweep_variants.csv

LOCAL CACHES ONLY — no API calls.
"""
from __future__ import annotations

import itertools
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "clustered_insider_engine"))
sys.path.insert(0, str(ROOT))

from backtester import EventBacktester  # noqa: E402
from backtest.run_high_conviction_backtest import (  # noqa: E402
    CONFIG,
    HC_EXEC_TITLE_RE,
    UNIVERSE_FILE,
    clean_buys,
    load_local_dataset,
)
from signal_engine import VectorizedSignalEngine  # noqa: E402

HC_EXEC_STRICT_RE = re.compile(r"\b(ceo|cfo|chief executive|chief financial)\b", re.IGNORECASE)
WINDOWS = [40, 62, 90]
FLOORS = {"nf10": 10_000.0, "nf25": 25_000.0, "nf50": 50_000.0}
SWEEP_DIR = ROOT / "results" / "sweep"


def _defaults(sig: pd.DataFrame) -> pd.DataFrame:
    """Ensure early-return paths still carry every layer column."""
    for c, v in {
        "hc_n_excl": 0, "hc_val_excl": 0.0, "hc_exec_any": False,
        "hc_exec_strict": False, "hc_nf10": 0, "hc_nf25": 0, "hc_nf50": 0,
    }.items():
        if c not in sig.columns:
            sig[c] = v
    return sig


def enrich_window(ticker: str, engine: VectorizedSignalEngine, window: int) -> pd.DataFrame:
    """Per-ticker enrichment for one cluster window, with extended layers."""
    loaded = load_local_dataset(ticker)
    if loaded is None:
        return pd.DataFrame()
    price_df, insider_df, si_df = loaded
    if price_df.empty or len(price_df) < CONFIG.MIN_HISTORY_DAYS:
        return pd.DataFrame()
    if (
        price_df["close"].median() > CONFIG.MAX_MEDIAN_CLOSE
        or price_df["volume"].median() < CONFIG.MIN_MEDIAN_VOLUME
    ):
        return pd.DataFrame()

    fund_df = pd.DataFrame(columns=["date", "market_cap", "debt_to_equity"])
    sig = engine.generate_signals(price_df, insider_df, fund_df, si_df)
    if sig.empty:
        return pd.DataFrame()

    # Trend variants
    for n in (20, 50, 200):
        sig[f"hc_t{n}"] = sig["close"] > sig["close"].rolling(n, min_periods=n).mean()
    sma50 = sig["close"].rolling(50, min_periods=50).mean()
    sig["hc_slope50"] = sma50 > sma50.shift(20)

    buys = clean_buys(insider_df, engine)
    if buys.empty:
        return _defaults(sig)
    buys["is_plan"] = buys["is_10b5_1"].fillna(False).astype(bool)
    buys["is_exec_any"] = buys["officer_title"].fillna("").map(
        lambda t: bool(HC_EXEC_TITLE_RE.search(t))
    )
    buys["is_exec_strict"] = buys["officer_title"].fillna("").map(
        lambda t: bool(HC_EXEC_STRICT_RE.search(t))
    )

    trading_days = sig[["date"]].sort_values("date").reset_index(drop=True)
    buys = pd.merge_asof(
        buys.sort_values("filing_date"),
        trading_days.rename(columns={"date": "trading_date"}),
        left_on="filing_date",
        right_on="trading_date",
        direction="forward",
    ).dropna(subset=["trading_date"])
    if buys.empty:
        return _defaults(sig)

    cand_mask = sig["rolling_insider_cluster"] >= CONFIG.MIN_DISTINCT_INSIDERS
    cand_dates = sorted(set(sig.loc[cand_mask, "date"]))
    if not cand_dates:
        return _defaults(sig)

    td_series = pd.Series(
        np.arange(len(trading_days)), index=pd.DatetimeIndex(trading_days["date"])
    )
    buys = buys.assign(td_idx=buys["trading_date"].map(td_series)).dropna(subset=["td_idx"])
    buys["td_idx"] = buys["td_idx"].astype(int)

    rows = {}
    for d in cand_dates:
        i = td_series.get(pd.Timestamp(d))
        if i is None:
            continue
        lo = max(0, int(i) - window + 1)
        w = buys[(buys["td_idx"] >= lo) & (buys["td_idx"] <= int(i))]
        if w.empty:
            rows[d] = (0, 0.0, False, False, 0, 0, 0)
            continue
        wf = w[~w["is_plan"]]
        rows[d] = (
            int(wf["insider_id"].nunique()),
            float(wf["value"].sum()),
            bool(w["is_exec_any"].any()),
            bool(w["is_exec_strict"].any()),
            int(w[w["value"] >= 10_000.0]["insider_id"].nunique()),
            int(w[w["value"] >= 25_000.0]["insider_id"].nunique()),
            int(w[w["value"] >= 50_000.0]["insider_id"].nunique()),
        )

    layer_df = pd.DataFrame(
        [
            {
                "date": d,
                "hc_n_excl": v[0], "hc_val_excl": v[1],
                "hc_exec_any": v[2], "hc_exec_strict": v[3],
                "hc_nf10": v[4], "hc_nf25": v[5], "hc_nf50": v[6],
            }
            for d, v in rows.items()
        ]
    )
    if layer_df.empty:
        return _defaults(sig)
    sig = sig.merge(layer_df, on="date", how="left")
    sig["hc_n_excl"] = sig["hc_n_excl"].fillna(0).astype(int)
    sig["hc_val_excl"] = sig["hc_val_excl"].fillna(0.0).astype(float)
    sig["hc_exec_any"] = sig["hc_exec_any"].astype("boolean").fillna(False).astype(bool)
    sig["hc_exec_strict"] = sig["hc_exec_strict"].astype("boolean").fillna(False).astype(bool)
    for c in ("hc_nf10", "hc_nf25", "hc_nf50"):
        sig[c] = sig[c].fillna(0).astype(int)
    return sig


def build_combined(window: int, workers: int = 8) -> pd.DataFrame:
    cfg = replace(CONFIG, CLUSTER_WINDOW_DAYS=window)
    engine = VectorizedSignalEngine(config=cfg)
    universe = pd.read_parquet(UNIVERSE_FILE)["ticker"].tolist()
    universe = [t for t in universe if "." not in t]
    t0 = time.time()
    frames, done = [], 0
    errors = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(enrich_window, t, engine, window): t for t in universe}
        for fut in as_completed(futs):
            done += 1
            try:
                df = fut.result()
            except Exception as exc:
                key = f"{type(exc).__name__}: {exc}"
                errors[key] = errors.get(key, 0) + 1
                df = pd.DataFrame()
            if not df.empty and df["signal_valid"].any():
                df["ticker"] = futs[fut]
                frames.append(df)
            if done % 1000 == 0:
                print(f"  w{window}: [{done}/{len(universe)}] {time.time()-t0:.0f}s", flush=True)
    if errors:
        top = sorted(errors.items(), key=lambda kv: -kv[1])[:5]
        print(f"  w{window}: {sum(errors.values())} ticker errors, top: {top}", flush=True)
    if not frames:
        raise SystemExit(f"w{window}: no frames produced — refusing to continue")
    combined = pd.concat(frames, ignore_index=True)
    print(f"  w{window}: {len(combined)} rows, {combined['ticker'].nunique()} tickers, "
          f"{int(combined['signal_valid'].sum())} signal days ({time.time()-t0:.0f}s)", flush=True)
    return combined


def run_variant(df: pd.DataFrame, mask: pd.Series, holding: int) -> dict:
    sub = df[mask]
    bt = EventBacktester(
        holding_period_days=holding,
        stop_loss_pct=CONFIG.STOP_LOSS_PCT,
        take_profit_pct=CONFIG.TAKE_PROFIT_PCT,
        trailing_stop=CONFIG.TRAILING_STOP,
        transaction_cost_pct=CONFIG.TRANSACTION_COST_PCT,
        trail_activation_pct=CONFIG.TRAIL_ACTIVATION_PCT,
        trail_pct=CONFIG.TRAIL_PCT,
    )
    btd = bt.execute_trades(sub)
    tr = btd[btd["entry_trade"] & (btd["trade_return"] <= CONFIG.MAX_TRADE_RETURN_CAP)]
    if tr.empty:
        return {"n": 0, "tickers": 0, "win": np.nan, "mean": np.nan, "med": np.nan,
                "gt15": np.nan, "gt20": np.nan, "pf": np.nan}
    r = tr["trade_return"]
    pf = r[r > 0].sum() / abs(r[r < 0].sum()) if (r < 0).any() else np.inf
    return {
        "n": len(tr), "tickers": tr["ticker"].nunique(),
        "win": float((r > 0).mean()), "mean": float(r.mean()), "med": float(r.median()),
        "gt15": float((r > 0.15).mean()), "gt20": float((r > 0.20).mean()), "pf": float(pf),
    }


def main():
    SWEEP_DIR.mkdir(parents=True, exist_ok=True)
    combined = {}
    for w in WINDOWS:
        out = SWEEP_DIR / f"combined_w{w}.parquet"
        if out.exists():
            combined[w] = pd.read_parquet(out)
        else:
            combined[w] = build_combined(w)
            combined[w].to_parquet(out, index=False)

    rows = []
    for w in WINDOWS:
        df = combined[w]
        for floor_col, _ in FLOORS.items():
            for cv in (100_000.0, 250_000.0, 500_000.0):
                for exec_col in ("hc_exec_any", "hc_exec_strict"):
                    for trend_col in ("none", "hc_t20", "hc_t50", "hc_t200", "hc_slope50"):
                        mask = (
                            df["signal_valid"]
                            & (df["hc_n_excl"] >= 3)
                            & (df["hc_val_excl"] >= cv)
                            & df[exec_col]
                            & (df[f"hc_{floor_col}"] >= 3)
                        )
                        if trend_col != "none":
                            mask = mask & df[trend_col]
                        m = run_variant(df, mask, 60)
                        rows.append({
                            "window": w, "floor": floor_col, "cluster_value": cv,
                            "exec": exec_col.replace("hc_exec_", ""), "trend": trend_col,
                            **m,
                        })
    sweep = pd.DataFrame(rows)
    sweep.to_csv(SWEEP_DIR / "sweep_variants.csv", index=False)

    meaningful = sweep[sweep["n"] >= 200].copy()
    meaningful["score"] = meaningful["mean"] * np.sqrt(np.clip(meaningful["n"], 0, None))
    pd.set_option("display.width", 220)
    print("\n=== TOP 20 variants by mean*sqrt(n) (60d holds, n>=200) ===")
    cols = ["window", "floor", "cluster_value", "exec", "trend", "n", "tickers",
            "win", "mean", "med", "gt15", "gt20", "pf"]
    print(meaningful.nlargest(20, "score")[cols].to_string(index=False))
    print("\n=== Baseline (w62, nf25, 100k, any, hc_t50) for reference ===")
    base = sweep[(sweep["window"] == 62) & (sweep["floor"] == "nf25") &
                 (sweep["cluster_value"] == 100_000) & (sweep["exec"] == "any") &
                 (sweep["trend"] == "hc_t50")]
    print(base[cols].to_string(index=False))
    print("\n=== Bottom 5 (n>=200) ===")
    print(meaningful.nsmallest(5, "score")[cols].to_string(index=False))
    print(f"\nSaved: {SWEEP_DIR/'sweep_variants.csv'}")


if __name__ == "__main__":
    main()