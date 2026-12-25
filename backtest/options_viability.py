"""Options viability check — would buying calls on the S4 cluster signal have
beaten the IV fee? LOCAL DATA ONLY (cached price paths + Black-Scholes; no API).

Method
------
For every stock-level trade in the validated S4 stack (entry = next open after
the signal day, exit per the engine's 20% stop / 30% take-profit / trail rules):

  - Realized vol RV20 estimated from the 20 trading days ending at the signal
    day's close (no lookahead).
  - Implied vol for pricing = k x RV20, clipped [0.15, 2.5]. k sweeps the
    realistic range of the volatility risk premium in mid/small caps
    (k=1.0 fair, 1.25 typical, 1.5 rich).
  - Buy an ATM call at entry (strike = entry price), DTE matched to the
    holding bucket (30td->45cal, 60td->90cal, 90td->135cal), r=4%.
  - Mark at the stock trade's exit with remaining time value, constant IV
    (no crush model — conservative if IV spikes with the move, aggressive if
    IV crushes; stated as a limitation).
  - Option P&L = (V_exit - V_entry) / V_entry.

Also prints the ATM breakeven-move table (premium as % of spot) so the IV fee
can be compared against the historical post-cluster move distribution.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "clustered_insider_engine"))

from config import DATA_DIR  # noqa: E402

RESULTS = ROOT / "results" / "hc62_2021-2026"
R = 0.04
K_PREMIUMS = [1.0, 1.25, 1.5]
DTE_BY_HOLDING = {30: 45, 60: 90, 90: 135}  # trading-day hold -> calendar DTE
IV_FLOOR, IV_CAP = 0.15, 2.5


def norm_cdf(x):
    return 0.5 * (1.0 + np.vectorize(math.erf)(x / math.sqrt(2.0)))


def bs_call(S, K, T, sigma, r=R):
    if T <= 0 or sigma <= 0 or S <= 0:
        return max(S - K, 0.0)
    d1 = (math.log(S / K) + (r + 0.5 * sigma * sigma) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    return S * float(norm_cdf(d1)) - K * math.exp(-r * T) * float(norm_cdf(d2))


def rv20(price_df: pd.DataFrame, upto_idx: int) -> float:
    """Std of daily log returns over the 20 days ending at upto_idx (inclusive)."""
    if upto_idx < 21:
        return float("nan")
    window = price_df["close"].iloc[upto_idx - 20 : upto_idx + 1]
    rets = np.log(window / window.shift(1)).dropna()
    if len(rets) < 15:
        return float("nan")
    return float(rets.std() * math.sqrt(252))


def load_price(ticker: str):
    try:
        px = pd.read_parquet(DATA_DIR / "raw_prices" / f"{ticker}_prices.parquet")
        px["date"] = pd.to_datetime(px["date"])
        return px.sort_values("date").reset_index(drop=True)
    except FileNotFoundError:
        return None


def simulate_trade_file(holding: int, k_premiums=K_PREMIUMS,
                        trades: "pd.DataFrame | None" = None) -> pd.DataFrame:
    """Returns one row per (trade, k) with stock and option outcomes.
    `trades`: optional pre-built trade frame; default reads the S4 stack log."""
    if trades is None:
        path = RESULTS / f"trades_S4_trend_{holding}d.parquet"
        trades = pd.read_parquet(path)
    trades = trades[trades["trade_return"].notna()].copy()
    dte = DTE_BY_HOLDING[holding]

    by_ticker = {t: g for t, g in trades.groupby("ticker")}
    price_cache = {}
    rows, skipped = [], {"rv": 0, "v0": 0, "px": 0}
    for ticker, g in by_ticker.items():
        px = load_price(ticker)
        if px is None:
            skipped["px"] += len(g)
            continue
        price_cache[ticker] = px
        dates = px["date"]
        for _, tr in g.iterrows():
            # NOTE: trade-log rows are attached to the ENTRY row (the engine
            # records at entry_idx), so tr['date'] is the entry day; the
            # signal day is the previous trading day. RV20 must end at the
            # signal day's close — the entry day's close is unknown at entry.
            sig_date = pd.Timestamp(tr["date"]) - pd.Timedelta(days=1)
            pos = int(dates.searchsorted(sig_date, side="right")) - 1
            # step back to the last trading day strictly before the entry day
            while pos >= 0 and dates.iloc[pos] >= pd.Timestamp(tr["date"]):
                pos -= 1
            if pos < 0:
                skipped["px"] += 1
                continue
            rv = rv20(px, pos)
            if not np.isfinite(rv) or rv <= 0:
                skipped["rv"] += 1
                continue
            entry_p = float(tr["entry_price"])
            exit_p = float(tr["exit_price"])
            if entry_p <= 0 or not np.isfinite(exit_p) or exit_p <= 0:
                skipped["px"] += 1
                continue
            hold_days = float(tr["trade_holding_days"]) if pd.notna(tr["trade_holding_days"]) else float(holding)
            elapsed_cal = hold_days * 365.0 / 252.0
            t_rem = max((dte - elapsed_cal) / 365.0, 0.5 / 365.0)
            for k in k_premiums:
                iv = min(max(k * rv, IV_FLOOR), IV_CAP)
                v0 = bs_call(entry_p, entry_p, dte / 365.0, iv)
                if v0 <= 0:
                    if k == k_premiums[0]:
                        skipped["v0"] += 1
                    continue
                v1 = bs_call(exit_p, entry_p, t_rem, iv)
                rows.append({
                    "ticker": ticker, "k": k, "holding": holding,
                    "stock_ret": float(tr["trade_return"]),
                    "rv20": rv, "iv": iv, "prem_pct": v0 / entry_p,
                    "opt_ret": v1 / v0 - 1.0,
                })
    out = pd.DataFrame(rows)
    print(f"[{holding}d] trades used: {out[out['k']==k_premiums[0]].shape[0]}, "
          f"skipped: {skipped}")
    return out


def summarize(out: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for (holding, k), g in out.groupby(["holding", "k"]):
        r = g["opt_ret"]
        rows.append({
            "holding_td": holding, "k": k, "n": len(g),
            "stock_mean": g["stock_ret"].mean(),
            "opt_mean": r.mean(), "opt_med": r.median(),
            "opt_win": float((r > 0).mean()),
            "opt_gt_100pct": float((r > 1.0).mean()),
            "opt_lt_minus80": float((r < -0.8).mean()),
            "ev_per_dollar": r.mean(),
            "avg_prem_pct": g["prem_pct"].mean(),
            "avg_iv": g["iv"].mean(), "avg_rv": g["rv20"].mean(),
        })
    return pd.DataFrame(rows)


def breakeven_table() -> pd.DataFrame:
    rows = []
    for iv in (0.40, 0.50, 0.60, 0.70, 0.80, 1.00):
        row = {"IV": f"{iv:.0%}"}
        for dte in (45, 90, 135):
            prem = bs_call(100.0, 100.0, dte / 365.0, iv)
            row[f"{dte}d ATM prem %"] = prem / 100.0
        rows.append(row)
    return pd.DataFrame(rows)


def main():
    all_out = []
    for holding in (30, 60, 90):
        all_out.append(simulate_trade_file(holding))
    out = pd.concat(all_out, ignore_index=True)
    out.to_parquet(ROOT / "results" / "options_sim_trades.parquet", index=False)

    pd.set_option("display.width", 220)
    print("\n=== ATM breakeven: call premium as % of spot (r=4%) ===")
    print(breakeven_table().to_string(index=False))

    print("\n=== Option simulation on S4 trades (IV = k x RV20, constant-IV marking) ===")
    s = summarize(out)
    print(s.to_string(index=False, float_format=lambda x: f"{x:,.3f}"))

    print("\n=== Historical S4 move distribution vs breakevens (60d trades) ===")
    g60 = out[(out["holding"] == 60) & (out["k"] == 1.25)]
    sr = g60["stock_ret"]
    for thr in (0.10, 0.15, 0.20, 0.30):
        print(f"  stock moved > +{thr:.0%}: {float((sr > thr).mean()):.1%}")
    print(f"  RV20 at entry (60d, k=1.25): mean {g60['rv20'].mean():.1%}, "
          f"median {g60['rv20'].median():.1%}, p90 {g60['rv20'].quantile(0.9):.1%}")
    print(f"  avg premium paid (60d, k=1.25): {g60['prem_pct'].mean():.1%} of spot")

    # Simple book view: $1k premium per trade, equal weight
    book = out[out["k"] == 1.25].copy()
    book["pnl_dollars"] = book["opt_ret"] * 1000.0
    print("\n=== Book view (k=1.25, $1,000 premium per trade) ===")
    for holding in (30, 60, 90):
        b = book[book["holding"] == holding]
        if b.empty:
            continue
        print(f"  {holding}td holds: n={len(b)}, total P&L ${b['pnl_dollars'].sum():,.0f} "
              f"(${b['pnl_dollars'].sum()/len(b):,.0f}/trade), "
              f"best ${b['pnl_dollars'].max():,.0f}, worst ${b['pnl_dollars'].min():,.0f}")


if __name__ == "__main__":
    main()