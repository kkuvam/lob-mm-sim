"""Download ~2 years of front-month NQ 1-minute bars from Massive (/futures/v1).

The plan allows ~5 requests/minute, so requests are serial and paced. Each
contract is cached, so an interrupted run resumes. Any unexpected failure
aborts; gaps are never silent.

Roll: a contract is front month from the Monday of expiry week of the previous
contract until the Monday of its own expiry week. Prices are NOT back-adjusted:
the study and strategy are intraday only, so rolls never fall inside a trade.
"""
import os
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
import pandas as pd
import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data_cache" / "nq_hod"
BASE = "https://api.massive.com"
MIN_INTERVAL = 12.5
_last = [0.0]


def get(url, params, headers):
    for _ in range(6):
        time.sleep(max(0, _last[0] + MIN_INTERVAL - time.time()))
        _last[0] = time.time()
        r = requests.get(url, params=params, headers=headers, timeout=60)
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(15)
            continue
        r.raise_for_status()
        return r.json()
    raise RuntimeError("retries exhausted")


def roll_monday(year, month):
    """Monday of the week holding the third Friday."""
    first = pd.Timestamp(year, month, 1)
    third_friday = first + pd.Timedelta(days=(4 - first.weekday()) % 7 + 14)
    return third_friday - pd.Timedelta(days=4)


def contracts(start, end):
    out, prev = [], None
    for p in pd.period_range(start - pd.DateOffset(months=6), end + pd.DateOffset(months=6), freq="M"):
        if p.month not in (3, 6, 9, 12):
            continue
        roll = roll_monday(p.year, p.month)
        if prev is not None and roll > start and prev < end:
            code = f"NQ{ {3:'H',6:'M',9:'U',12:'Z'}[p.month] }{p.year % 10}"
            out.append((code, max(prev, start), min(roll, end)))
        prev = roll
    return out


def fetch_contract(code, lo, hi, headers):
    f = OUT / f"{code}_{lo.date()}_{hi.date()}.parquet"
    if f.exists():
        return pd.read_parquet(f)
    url = f"{BASE}/futures/v1/aggs/{code}"
    params = {"resolution": "1min", "limit": 50000,
              "window_start.gte": str(lo.date()), "window_start.lt": str(hi.date())}
    rows = []
    while url:
        j = get(url, params, headers)
        rows += j.get("results") or []
        url, params = j.get("next_url"), None
    df = pd.DataFrame(rows)
    print(code, lo.date(), hi.date(), len(df), flush=True)
    if len(df):
        df.to_parquet(f)
    return df


def main():
    load_dotenv(ROOT / ".env")
    OUT.mkdir(parents=True, exist_ok=True)
    headers = {"Authorization": "Bearer " + os.environ["MASSIVE_API_KEY"]}
    end = pd.Timestamp.now().normalize()
    start = end - pd.DateOffset(years=2)
    df = pd.concat([d.assign(contract=c) for c, lo, hi in contracts(start, end)
                    if len(d := fetch_contract(c, lo, hi, headers))])
    df["ts"] = pd.to_datetime(df["window_start"], utc=True).dt.tz_convert("America/New_York")
    df = df[["ts", "open", "high", "low", "close", "volume", "contract"]]
    df = df.drop_duplicates("ts").sort_values("ts").reset_index(drop=True)
    df.to_parquet(OUT / "NQ_1m.parquet")
    print("TOTAL", len(df), df.ts.min(), "->", df.ts.max())


if __name__ == "__main__":
    main()
