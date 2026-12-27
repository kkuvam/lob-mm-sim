"""Fade the opening-range (09:30-10:00) extreme for the rest of the day.

Entries (short the OR high; long the OR low is the mirror):
  now      10:00 open, only if price sits in the nearer half of the range
  retest   limit at extreme minus 25% of range, first touch after 10:00
  sweep    extreme is broken, then a 1m close back inside -> next open
Stop: beyond the extreme (sweep: beyond the sweep extreme) by buf * range.
Target: R multiple, or none (hold). Everything is flat at 15:55 ET.

Fills are pessimistic: stop wins ties, stops gap to the bar open, no target on
the entry bar. Costs: 0.5pt slippage on every market/stop fill, $1.50 per MNQ RT.
Parameters are chosen on the first 60% of days and reported once on the last 40%.
"""
import itertools

import numpy as np
import pandas as pd

from study import OUT, load_days

OR, FLAT = 30, 385           # minutes after 09:30; 385 = 15:55
SLIP, FEE, PV = 0.5, 1.50, 2.0   # points, $/MNQ round trip, $/pt MNQ
RISK, MAX_LOSS_DAY, MAX_CT = 250.0, 1000.0, 50
LAST_ENTRY = 330             # 15:00
GRID = list(itertools.product(["now", "retest", "sweep"], ["high", "low", "both"], [0.05, 0.25], [1.0, 2.0, None]))


def trade(day, entry, side, buf, rr):
    """One day, one side. Returns (entry_minute, pnl_pts, risk_pts) or None."""
    # Mirror the day for longs so that all logic below is a short.
    o, h, l, c = day.T if side == "high" else (-day[:, [0, 2, 1, 3]]).T
    top, bot = h[:OR].max(), l[:OR].min()
    rng = top - bot
    ext, limit = top, False
    if entry == "now":
        i, px = OR, o[OR]
        if (px - bot) / rng < 0.5 or px >= top:
            return None
    elif entry == "retest":
        lvl = top - 0.25 * rng
        hit = np.flatnonzero(h[OR:LAST_ENTRY] >= lvl)
        if not len(hit):
            return None
        i = OR + hit[0]
        px, limit = max(lvl, o[i]), True
        if px >= top:
            return None
    else:
        brk = np.flatnonzero(h[OR:LAST_ENTRY] > top)
        if not len(brk):
            return None
        b = OR + brk[0]
        back = np.flatnonzero(c[b:LAST_ENTRY] < top)
        if not len(back):
            return None
        i = b + back[0] + 1
        px, ext = o[i], h[OR:i].max()
    stop = ext + buf * rng
    fill = px if limit else px - SLIP
    risk = stop + SLIP - fill
    if risk <= 0:
        return None
    tgt = -np.inf if rr is None else fill - rr * risk
    s = np.flatnonzero(h[i:FLAT] >= stop)
    t = np.flatnonzero(l[i + 1:FLAT] <= tgt - 0.25)     # must trade through
    si = i + s[0] if len(s) else 10**6
    ti = i + 1 + t[0] if len(t) else 10**6
    if si == ti == 10**6:
        x = o[FLAT] + SLIP
    elif si <= ti:
        x = max(stop, o[si] if si > i else stop) + SLIP
    else:
        x = tgt
    return i, fill - x, risk, min(si, ti, FLAT)


def run(a, entry, side, buf, rr):
    """First signal of the day only -> array of ($ pnl, R, traded) per day."""
    out = np.zeros((len(a), 3))
    for d, day in enumerate(a):
        c = [t for s in (["high", "low"] if side == "both" else [side]) if (t := trade(day, entry, s, buf, rr))]
        if not c:
            continue
        _, pts, risk, _ = min(c, key=lambda t: t[0])
        n = min(int(RISK // (risk * PV + FEE)), MAX_CT)
        if n < 1:
            continue         # one MNQ already exceeds the risk budget
        out[d] = n * (pts * PV - FEE), pts / risk, 1
    return out


def stats(x):
    t = x[x[:, 2] == 1]
    if len(t) < 2:
        return dict(n=len(t), win=np.nan, avgR=np.nan, t=np.nan, pf=np.nan, pnl=0.0, maxdd=0.0, worst=0.0)
    p = t[:, 0]
    eq = np.r_[0, p.cumsum()]
    return dict(n=len(t), win=(p > 0).mean() * 100, avgR=t[:, 1].mean(), t=p.mean() / (p.std(ddof=1) / np.sqrt(len(p))),
                pf=p[p > 0].sum() / max(1e-9, -p[p < 0].sum()), pnl=p.sum(),
                maxdd=(np.maximum.accumulate(eq) - eq).max(), worst=p.min())


def prop_sim(daily, target=3000.0, trail=2000.0, reps=5000, horizon=250, seed=1):
    """Bootstrap 5-day blocks through a generic 50K evaluation: +3000 target,
    2000 end-of-day trailing drawdown that locks at breakeven, 1000 daily limit."""
    rng = np.random.default_rng(seed)
    st = rng.integers(0, len(daily) - 5, (reps, horizon // 5))
    x = daily[(st[:, :, None] + np.arange(5)).reshape(reps, -1)]
    eq = x.cumsum(1)
    peak = np.maximum.accumulate(np.c_[np.zeros(reps), eq], axis=1)[:, :-1]
    bust = (eq <= np.minimum(peak - trail, 0)) | (x <= -MAX_LOSS_DAY)
    win = eq >= target
    fb = np.where(bust.any(1), bust.argmax(1), 10**6)
    fw = np.where(win.any(1), win.argmax(1), 10**6)
    return (fw < fb).mean(), (fb < fw).mean(), (fb == fw).mean()


def main():
    dates, a, _ = load_days()
    cut = int(len(a) * 0.6)
    print(f"train {dates[0].date()}..{dates[cut-1].date()} ({cut}) | test {dates[cut].date()}..{dates[-1].date()} ({len(a)-cut})")
    rows, runs = [], {}
    for g in GRID:
        x = runs[g] = run(a, *g)
        rows.append({**dict(zip(["entry", "side", "buf", "rr"], g)),
                     **{f"tr_{k}": v for k, v in stats(x[:cut]).items()}, **{f"te_{k}": v for k, v in stats(x[cut:]).items()}})
    t = pd.DataFrame(rows)
    t["rr"] = t.rr.astype(object).where(t.rr.notna(), "hold")
    t.to_csv(OUT / "grid.csv", index=False)
    show = ["entry", "side", "buf", "rr"] + [f"{p}_{k}" for p in ("tr", "te") for k in ("n", "win", "avgR", "t", "pf", "pnl", "maxdd")]
    print(t.sort_values("tr_t", ascending=False)[show].round(2).to_string(index=False))
    ok = t[t.tr_n >= 60]
    best = GRID[ok.tr_t.idxmax()]
    print("\nprofitable variants: train", (t.tr_pnl > 0).sum(), "test", (t.te_pnl > 0).sum(), "of", len(t),
          "| train/test t corr %.2f" % t.tr_t.corr(t.te_t))
    print("SELECTED ON TRAIN:", best)
    for nm, x in [("train", runs[best][:cut]), ("TEST", runs[best][cut:]), ("all", runs[best])]:
        print(f"  {nm:5}", {k: round(float(v), 2) for k, v in stats(x).items()})
        print("        prop eval pass/bust/unresolved: %.0f%% / %.0f%% / %.0f%%" % tuple(100 * v for v in prop_sim(x[:, 0])))
    x = runs[best]
    pd.DataFrame({"date": dates, "pnl": x[:, 0], "R": x[:, 1], "traded": x[:, 2], "split": np.where(np.arange(len(a)) < cut, "train", "test")}).to_csv(OUT / "best_daily.csv", index=False)


if __name__ == "__main__":
    main()
