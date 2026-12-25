"""Causal-classification robustness check (AUDIT 1 follow-up).

The inherited engine's routine-buy classifier flags an insider's calendar month
as "routine" when they bought in that month in >=3 distinct years ANYWHERE in
the cache — including FUTURE years relative to the buy being classified.
Audit measured a 9.06% disagreement rate vs. a strictly causal classifier
(only years <= the buy's own year count).

This script subclasses the engine with a causal classifier and re-runs the
full universe at w62, then compares the S0 base and the full S4 stack against
the inherited-classification results. If the edge survives, the lookahead was
not carrying it.

LOCAL CACHES ONLY.
"""
from __future__ import annotations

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
from backtest.run_high_conviction_backtest import CONFIG, UNIVERSE_FILE  # noqa: E402
from backtest.sweep_conviction import enrich_window  # noqa: E402  (extended layers)
from signal_engine import VectorizedSignalEngine  # noqa: E402

CAUSAL_CFG = replace(CONFIG, CLUSTER_WINDOW_DAYS=62, MAX_DOLLAR_VOLUME=None)


class CausalEngine(VectorizedSignalEngine):
    """Routine-buy classification using only history up to each buy's year."""

    def _flag_opportunistic(self, insider: pd.DataFrame) -> pd.DataFrame:
        df = insider.copy()
        date_col = "transaction_date"
        if date_col not in df.columns or df[date_col].isna().all():
            date_col = "filing_date"
        df["_date"] = df[date_col]
        df["_year"] = df["_date"].dt.year
        df["_month"] = df["_date"].dt.month

        # One row per distinct (insider, month, year); rank years within each
        # (insider, month). A buy is routine only if >=N distinct years with
        # buys in that month are <= its own year — no future leakage.
        triple = (
            df[["insider_id", "_month", "_year"]]
            .drop_duplicates()
            .sort_values(["insider_id", "_month", "_year"])
        )
        triple["cum_years"] = triple.groupby(["insider_id", "_month"]).cumcount() + 1
        df = df.merge(
            triple[["insider_id", "_month", "_year", "cum_years"]],
            on=["insider_id", "_month", "_year"],
            how="left",
        )
        df["is_opportunistic"] = df["cum_years"] < self.config.ROUTINE_MIN_YEARS
        return df.drop(columns=["_year", "_month", "_date", "cum_years"])


def enrich(ticker: str, engine: CausalEngine) -> pd.DataFrame:
    # Reuses the sweep's enrichment (extended layer columns: hc_n_excl,
    # hc_val_excl, hc_exec_any, hc_nf25, trend variants) at window 62.
    return enrich_window(ticker, engine, 62)


def main():
    engine = CausalEngine(config=CAUSAL_CFG)
    universe = pd.read_parquet(UNIVERSE_FILE)["ticker"].tolist()
    universe = [t for t in universe if "." not in t]
    t0 = time.time()
    frames, done = [], 0
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(enrich, t, engine): t for t in universe}
        for fut in as_completed(futs):
            done += 1
            try:
                df = fut.result()
            except Exception as exc:
                print(f"  [warn] {futs[fut]}: {type(exc).__name__}: {exc}", flush=True)
                df = pd.DataFrame()
            if not df.empty and df["signal_valid"].any():
                df["ticker"] = futs[fut]
                frames.append(df)
            if done % 1000 == 0:
                print(f"  [{done}/{len(universe)}] {time.time()-t0:.0f}s", flush=True)

    combined = pd.concat(frames, ignore_index=True)
    print(f"\ncausal combined: {len(combined)} rows, {combined['ticker'].nunique()} tickers, "
          f"{int(combined['signal_valid'].sum())} signal days ({time.time()-t0:.0f}s)")

    def metrics(mask, holding, label):
        sub = combined[mask]
        bt = EventBacktester(
            holding_period_days=holding,
            stop_loss_pct=CAUSAL_CFG.STOP_LOSS_PCT,
            take_profit_pct=CAUSAL_CFG.TAKE_PROFIT_PCT,
            trailing_stop=CAUSAL_CFG.TRAILING_STOP,
            transaction_cost_pct=CAUSAL_CFG.TRANSACTION_COST_PCT,
            trail_activation_pct=CAUSAL_CFG.TRAIL_ACTIVATION_PCT,
            trail_pct=CAUSAL_CFG.TRAIL_PCT,
        )
        btd = bt.execute_trades(sub)
        tr = btd[btd["entry_trade"] & (btd["trade_return"] <= CAUSAL_CFG.MAX_TRADE_RETURN_CAP)]
        if tr.empty:
            print(f"  {label:34s} no trades")
            return
        r = tr["trade_return"]
        pf = r[r > 0].sum() / abs(r[r < 0].sum()) if (r < 0).any() else np.nan
        print(f"  {label:34s} n={len(tr):5d} win={float((r>0).mean()):.1%} "
              f"mean={r.mean():+.2%} med={r.median():+.2%} >20%={float((r>0.20).mean()):.1%} "
              f"pf={pf:.2f}")

    # NOTE: trade-log `date` = ENTRY row (engine records at entry_idx); the
    # signal day is the prior trading day.
    s4 = (
        combined["signal_valid"]
        & (combined["hc_n_excl"] >= 3)
        & (combined["hc_val_excl"] >= 100_000)
        & combined["hc_exec_any"]
        & (combined["hc_nf25"] >= 3)
        & combined["hc_t50"]
    )
    print("\n=== CAUSAL classification, w62 (60d holds) ===")
    metrics(combined["signal_valid"], 60, "S0 base (causal)")
    metrics(s4, 60, "S4 full stack (causal)")
    print("\nReference (inherited classification):")
    print("  S0 base: n=5986 win=40.3% mean=-2.1% | S4: n=1034 win=60.2% mean=+3.2%")


if __name__ == "__main__":
    main()