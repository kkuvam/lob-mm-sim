"""When does NQ print its RTH (09:30-16:00 ET) high and low of day?

Compares observed timing with a null that keeps each day's own 1-minute returns
but randomises their signs. Any driftless path with this intraday volatility shape
puts highs near the edges (arcsine law), so only the excess over the null is
informative about direction.
"""
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data_cache" / "nq_hod" / "NQ_1m.parquet"
OUT = ROOT / "results" / "nq_hod"
N = 390


def load_days():
    """-> dates, array (days, 390, 4) of OHLC for full regular sessions only."""
    df = pd.read_parquet(DATA)
    m = df.ts.dt.hour * 60 + df.ts.dt.minute - 570
    df = df[(m >= 0) & (m < N) & (df.ts.dt.dayofweek < 5)].assign(m=m)
    dates, arr, dropped = [], [], []
    for d, g in df.groupby(df.ts.dt.date):
        if len(g) < 380 or g.m.iloc[0] != 0 or g.m.iloc[-1] < N - 2:
            dropped.append((str(d), len(g)))
            continue
        g = g.set_index("m")[["open", "high", "low", "close"]].reindex(range(N))
        c = g.close.ffill()
        g = g.apply(lambda s: s.fillna(c))
        dates.append(pd.Timestamp(d)); arr.append(g.to_numpy(float))
    return pd.DatetimeIndex(dates), np.stack(arr), dropped


def null_shares(a, reps=200, seed=7):
    """Mean share of highs per 30-min bucket under random signs (close-to-close)."""
    rng = np.random.default_rng(seed)
    closes = np.concatenate([a[:, :1, 0], a[:, :, 3]], axis=1)
    r = np.abs(np.diff(np.log(closes), axis=1))
    tot = np.zeros(13)
    for _ in range(reps):
        p = np.cumsum(r * rng.choice([-1.0, 1.0], r.shape), axis=1)
        tot += np.bincount(p.argmax(1) // 30, minlength=13)
    return tot / tot.sum()


def label(b):
    t = 570 + 30 * b
    return f"{t//60:02d}:{t%60:02d}"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    dates, a, dropped = load_days()
    n = len(a)
    hi, lo = a[:, :, 1].argmax(1), a[:, :, 2].argmin(1)
    hb, lb = hi // 30, lo // 30
    null = null_shares(a)
    t = pd.DataFrame({
        "bucket": [label(b) for b in range(13)],
        "high_pct": np.bincount(hb, minlength=13) / n * 100,
        "low_pct": np.bincount(lb, minlength=13) / n * 100,
        "null_pct": null * 100,
    })
    t["se_pct"] = np.sqrt(t.null_pct * (100 - t.null_pct) / n)
    t["high_z"] = (t.high_pct - t.null_pct) / t.se_pct
    t["low_z"] = (t.low_pct - t.null_pct) / t.se_pct
    t.to_csv(OUT / "timing_30m.csv", index=False)
    print(f"{n} full sessions {dates[0].date()} -> {dates[-1].date()}; dropped {len(dropped)}: {dropped}")
    print(t.round(2).to_string(index=False))

    first, last = hb == 0, hb == 12
    lfirst, llast = lb == 0, lb == 12
    print(f"\nHIGH first30 {first.mean():.1%} last30 {last.mean():.1%} either {(first|last).mean():.1%} (null {null[0]+null[12]:.1%})")
    print(f"LOW  first30 {lfirst.mean():.1%} last30 {llast.mean():.1%} either {(lfirst|llast).mean():.1%}")
    print(f"first30 holds high OR low: {(first|lfirst).mean():.1%}; both: {(first&lfirst).mean():.1%}")
    for h in (dates.year.unique()):
        k = dates.year == h
        print(h, k.sum(), f"high first30 {first[k].mean():.1%} last30 {last[k].mean():.1%} | low first30 {lfirst[k].mean():.1%} last30 {llast[k].mean():.1%}")

    print("\nTradable view: at 10:00, was the opening-range high already the day's high?")
    orh, orl, c10 = a[:, :30, 1].max(1), a[:, :30, 2].min(1), a[:, 29, 3]
    pos = (c10 - orl) / (orh - orl)
    after = a[:, -1, 3] - a[:, 30, 0]
    for q0, q1 in [(0, .25), (.25, .5), (.5, .75), (.75, 1.001)]:
        k = (pos >= q0) & (pos < q1)
        print(f"  10:00 close in {q0:.2f}-{q1:.2f} of OR: n={k.sum()} high held {first[k].mean():.1%} low held {lfirst[k].mean():.1%}"
              f" | mean 10:00->16:00 {after[k].mean():+.1f} pts (t={after[k].mean()/(after[k].std(ddof=1)/np.sqrt(k.sum())):+.2f})")
    pd.DataFrame({"date": dates, "high_min": hi, "low_min": lo, "or_pos": pos, "post10_pts": after}).to_csv(OUT / "days.csv", index=False)


if __name__ == "__main__":
    main()
