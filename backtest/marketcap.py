"""EDGAR market-cap pipeline: historical shares outstanding -> market cap at date.

Why EDGAR instead of the Massive reference endpoint:
  - The free Massive tier rate-limits at ~5 requests/minute and the bulk
    tickers endpoint does not return market_cap at all (per-ticker only).
  - EDGAR's XBRL company-concept API is free, allows 10 requests/second with
    a proper User-Agent, and returns the FULL HISTORY of
    dei:EntityCommonStockSharesOutstanding (cover-page share counts from
    10-K/10-Q filings). That lets us compute market cap AT SIGNAL DATE
    (shares outstanding as of the latest filing on/before the signal *
    price on the signal date), instead of leaking today's market cap into a
    2021-2025 backtest.

Coverage caveat: dei:EntityCommonStockSharesOutstanding is a US-domestic
filing tag. Foreign private issuers (20-F) and some shells do not report it;
those tickers get market_cap = NaN and are reported separately (the band
filter treats NaN as "unknown", not "out of band").
"""
from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path
from typing import Dict, Optional

import numpy as np
import pandas as pd

EDGAR_UA = "quant-research kuvam@example.com"  # SEC requires a UA with contact info
COMPANY_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
COMPANY_CONCEPT_URL = (
    "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/dei/EntityCommonStockSharesOutstanding.json"
)
SHARES_TAG = "EntityCommonStockSharesOutstanding"


def load_ticker_cik_map(cache_path: Path) -> Dict[str, str]:
    """ticker -> 10-digit CIK string, from EDGAR's company_tickers.json."""
    if not cache_path.exists():
        req = urllib.request.Request(COMPANY_TICKERS_URL, headers={"User-Agent": EDGAR_UA})
        with urllib.request.urlopen(req, timeout=30) as resp:
            cache_path.write_bytes(resp.read())
    with open(cache_path) as f:
        data = json.load(f)
    return {v["ticker"].upper(): str(v["cik_str"]).zfill(10) for v in data.values()}


def common_stock_filter(tickers, cik_map: Dict[str, str]):
    """Keep one ticker per CIK — the shortest is the common-stock proxy.

    Preferred (SIGIP vs SIGI), when-issued (MBINN vs MBIN) and warrant (ONMDW
    vs ONMD) tickers share the issuer's CIK with the common stock and are
    longer. Tickers with no CIK mapping are kept (cannot be classified).
    Returns (kept_list, dropped_dict {dropped: kept}).
    """
    from collections import defaultdict

    cik_groups = defaultdict(list)
    for t in tickers:
        cik = cik_map.get(str(t).upper())
        if cik:
            cik_groups[cik].append(t)
    kept, dropped = [], {}
    for ts in cik_groups.values():
        ts_sorted = sorted(ts, key=lambda x: (len(x), str(x)))
        kept.append(ts_sorted[0])
        for t in ts_sorted[1:]:
            dropped[t] = ts_sorted[0]
    mapped = {t for ts in cik_groups.values() for t in ts}
    for t in tickers:
        if t not in mapped:
            kept.append(t)
    return kept, dropped


class SharesOutstandingStore:
    """Fetches + caches dei:EntityCommonStockSharesOutstanding series per CIK.

    Each cached file holds a sorted list of (end_date, shares) pairs: the
    cover-page share count as of each filing. Lookups return the latest
    value with end_date <= query date (no lookahead).
    """

    def __init__(self, cache_dir: Path, min_interval: float = 0.12):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.min_interval = min_interval
        self._last_call = 0.0
        self.missing: list = []

    def _throttle(self) -> None:
        wait = self.min_interval - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.monotonic()

    def get_series(self, cik: str) -> Optional[pd.DataFrame]:
        """Returns DataFrame[end_date, shares] sorted by end_date, or None."""
        cache_file = self.cache_dir / f"{cik}.json"
        if cache_file.exists():
            try:
                rows = json.loads(cache_file.read_text())
                df = pd.DataFrame(rows)
                if not df.empty:
                    df["end_date"] = pd.to_datetime(df["end_date"])
                    return df.sort_values("end_date").reset_index(drop=True)
                return None
            except Exception:
                cache_file.unlink(missing_ok=True)

        self._throttle()
        url = COMPANY_CONCEPT_URL.format(cik=cik)
        req = urllib.request.Request(url, headers={"User-Agent": EDGAR_UA})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                payload = json.load(resp)
        except Exception:
            self.missing.append(cik)
            return None

        units = payload.get("units", {}).get("shares", [])
        if not units:
            self.cache_dir.joinpath(f"{cik}.json").write_text("[]")
            return None
        rows = []
        seen = set()
        for u in units:
            end, val = u.get("end"), u.get("val")
            if end is None or val is None:
                continue
            key = (end, val)
            if key in seen:
                continue
            seen.add(key)
            rows.append({"end_date": end, "shares": float(val)})
        rows.sort(key=lambda r: r["end_date"])
        cache_file.write_text(json.dumps(rows))
        df = pd.DataFrame(rows)
        df["end_date"] = pd.to_datetime(df["end_date"])
        return df

    def shares_as_of(self, cik: str, date: pd.Timestamp) -> Optional[float]:
        df = self.get_series(cik)
        if df is None or df.empty:
            return None
        prior = df[df["end_date"] <= date]
        if prior.empty:
            return None
        return float(prior.iloc[-1]["shares"])


def market_cap_at(
    store: SharesOutstandingStore,
    cik_map: Dict[str, str],
    ticker: str,
    dates: pd.Series,
    closes: pd.Series,
) -> pd.Series:
    """Market cap per date = shares outstanding (latest filing <= date) * close.

    Returns a Series aligned with `dates`; NaN where unknown (no CIK mapping,
    no shares history yet, or missing close).
    """
    cik = cik_map.get(ticker.upper())
    if cik is None:
        return pd.Series(float("nan"), index=dates.index)
    df = store.get_series(cik)
    if df is None or df.empty:
        return pd.Series(float("nan"), index=dates.index)

    ends = df["end_date"].to_numpy()
    shares = df["shares"].to_numpy()
    date_values = pd.to_datetime(dates).to_numpy()
    # Position of each DATE within the sorted filing-end array (one per date).
    # side="right" -> count of filings with end_date <= signal date.
    idx_arr = np.searchsorted(ends, date_values, side="right") - 1
    out = pd.Series(shares[idx_arr], index=dates.index, dtype="float64")
    out[idx_arr < 0] = float("nan")
    return (out * pd.Series(closes).to_numpy()).set_axis(dates.index)