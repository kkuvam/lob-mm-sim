"""Can we detect, in real time, that the high of day is in and price will fall?

Event: from 10:00 to 14:30, a 1m close at least PULL*ADR below the running RTH
high. Each running high can fire once. Short the next open, stop at the high +
0.05*ADR, flat at 15:55. Lows are the mirror image, used as a replication check.
All features use only bars up to the trigger. ADR = mean RTH range, prior 20 days.
"""
import numpy as np
import pandas as pd

from backtest import FEE, FLAT, PV, RISK, SLIP, prop_sim
from null_check import scramble
from study import DATA, OUT, load_days

PULL, BUF, FIRST, LAST = 0.15, 0.05, 30, 300
FILTERS = {                                   # fixed before looking at results
    "swept_overnight": lambda e: e.swept_on == 1,
    "swept_prior_day": lambda e: e.swept_pd == 1,
    "gap_toward>0.25": lambda e: e.gap > 0.25,
    "wrong_side_vwap": lambda e: e.vwap_dist < 0,
    "stretched_vwap": lambda e: e.stretch > 0.30,
    "range_used>0.75": lambda e: e.range_used > 0.75,
    "volume_climax": lambda e: e.climax > 1.5,
    "lost_OR_mid": lambda e: e.or_pos < 0.5,
    "beyond_prior_close": lambda e: e.vs_pclose < 0,
    "against_20d_trend": lambda e: e.trend20 < 0,
}
FEATS = ["swept_on", "swept_pd", "gap", "vwap_dist", "stretch", "range_used", "climax", "or_pos", "vs_pclose", "trend20"]
GEOM = ["left", "speed"]                      # time left, bars since the extreme


def context():
    dates, a, _ = load_days()
    df = pd.read_parquet(DATA)
    m = df.ts.dt.hour * 60 + df.ts.dt.minute
    rth = df[(m >= 570) & (m < 960)].assign(m=m - 570)
    rth["d"] = pd.to_datetime(rth.ts.dt.date)
    vol = rth.pivot(index="d", columns="m", values="volume").reindex(columns=range(390)).fillna(0)
    g = rth.groupby("d")
    day = g.agg(hi=("high", "max"), lo=("low", "min"), cl=("close", "last"), con=("contract", "first"))
    day["adr"] = (day.hi - day.lo).rolling(20).mean().shift(1)
    day["phi"], day["plo"], day["pcl"], day["pcon"] = day.hi.shift(), day.lo.shift(), day.cl.shift(), day.con.shift()
    day["ma"] = day.cl.rolling(20).mean().shift(1)
    s = pd.to_datetime((df.ts + pd.Timedelta(hours=6)).dt.date)
    on = df[(m >= 1080) | (m < 570)].assign(d=s)
    on = on[on.contract == on.d.map(day.con)].groupby("d").agg(onh=("high", "max"), onl=("low", "min"))
    ctx = day.join(on).reindex(dates)
    v = vol.reindex(dates).to_numpy()
    typ = vol.rolling(20).mean().shift(1).reindex(dates).to_numpy()
    ok = (ctx.adr.notna() & (ctx.con == ctx.pcon) & ctx.onh.notna()).to_numpy()
    return dates[ok], a[ok], v[ok], typ[ok], ctx[ok]


def events(dates, a, v, typ, ctx, side):
    rows = []
    for d in range(len(a)):
        x, k = a[d], ctx.iloc[d]
        lv = dict(on=k.onh, pd=k.phi, pc=k.pcl, ma=k.ma)
        if side == "low":
            x = -x[:, [0, 2, 1, 3]]
            lv = dict(on=-k.onl, pd=-k.plo, pc=-k.pcl, ma=-k.ma)
        o, h, l, c = x.T
        adr = k.adr
        rh, rl = np.maximum.accumulate(h), np.minimum.accumulate(l)
        vw = (((h + l + c) / 3) * v[d]).cumsum() / np.maximum(v[d].cumsum(), 1)
        orh, orl = h[:30].max(), l[:30].min()
        used = -np.inf
        for i in range(FIRST, LAST):
            H = rh[i]
            if H <= used or c[i] > H - PULL * adr:
                continue
            used = H
            j = int(h[:i + 1].argmax())
            e = i + 1
            fill, stop = o[e] - SLIP, H + BUF * adr
            risk = stop + SLIP - fill
            if o[e] >= H:
                continue
            hit = np.flatnonzero(h[e:FLAT] >= stop)
            if len(hit):
                s = e + hit[0]
                out = max(stop, o[s]) + SLIP
            else:
                out = o[FLAT] + SLIP
            w = slice(max(0, j - 2), min(i, j + 2) + 1)
            rows.append(dict(date=dates[d], i=i, held=float(h[i + 1:].max() <= H), R=(fill - out - FEE / PV) / risk,
                             risk=risk, pts=fill - out, left=(FLAT - i) / 390, speed=np.log1p(i - j),
                             swept_on=float(H > lv["on"] > c[i]), swept_pd=float(H > lv["pd"] > c[i]),
                             gap=(o[0] - lv["pc"]) / adr, vwap_dist=(c[i] - vw[i]) / adr, stretch=(H - vw[j]) / adr,
                             range_used=(H - rl[i]) / adr, climax=v[d][w].sum() / max(typ[d][w].sum(), 1),
                             or_pos=(c[i] - orl) / (orh - orl), vs_pclose=(c[i] - lv["pc"]) / adr,
                             trend20=(lv["pc"] - lv["ma"]) / adr))
    return pd.DataFrame(rows)


def tstat(e, col="R"):
    """Mean and t clustered by day."""
    if len(e) < 5:
        return np.nan, np.nan
    mu = e[col].mean()
    u = (e[col] - mu).groupby(e.date).sum()
    return mu, mu / np.sqrt((u ** 2).sum()) * len(e)


def lift_t(e, k):
    a, b = tstat(e[k]), tstat(e[~k])
    return (a[0] - b[0]) / np.sqrt((a[0] / a[1]) ** 2 + (b[0] / b[1]) ** 2)


def auc(y, p):
    r = pd.Series(p).rank().to_numpy()
    n1 = y.sum()
    return (r[y == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * (len(y) - n1))


def ridge(X, y, Xt, lam=50.0):
    mu, sd = X.mean(0), X.std(0) + 1e-9
    Z, Zt = np.clip((X - mu) / sd, -3, 3), np.clip((Xt - mu) / sd, -3, 3)
    w = np.linalg.solve(Z.T @ Z + lam * np.eye(Z.shape[1]), Z.T @ (y - y.mean()))
    return y.mean() + Zt @ w


def walk_forward(e, days, warm=160, step=20):
    out = []
    for s in range(warm, len(days), step):
        tr, te = e[e.date < days[s]], e[(e.date >= days[s]) & (e.date <= days[min(s + step, len(days)) - 1])].copy()
        if te.empty:
            continue
        te["p_geom"] = ridge(tr[GEOM].to_numpy(), tr.held.to_numpy(), te[GEOM].to_numpy())
        te["p_full"] = ridge(tr[GEOM + FEATS].to_numpy(), tr.held.to_numpy(), te[GEOM + FEATS].to_numpy())
        f = lambda z: ridge(tr[GEOM + FEATS].to_numpy(), tr.R.clip(-1, 4).to_numpy(), z[GEOM + FEATS].to_numpy())
        te["r_hat"] = f(te)
        te["take"] = te.r_hat > max(0, np.quantile(f(tr), 2 / 3))
        te["take_p"] = te.p_full > np.quantile(ridge(tr[GEOM + FEATS].to_numpy(), tr.held.to_numpy(), tr[GEOM + FEATS].to_numpy()), 2 / 3)
        out.append(te)
    return pd.concat(out)


def main():
    dates, a, v, typ, ctx = context()
    print(f"{len(dates)} usable days {dates[0].date()} -> {dates[-1].date()}")
    ev = {s: events(dates, a, v, typ, ctx, s) for s in ("high", "low")}
    nul = pd.concat([events(dates, scramble(a, k), v, typ, ctx, "high").assign(w=k) for k in range(8)])
    print(f"random-market baseline: held {nul.held.mean():.1%}, avg R {nul.R.mean():+.3f}")
    rng = np.random.default_rng(3)
    for s, e in ev.items():
        mu, t = tstat(e)
        print(f"\n=== {s.upper()} === {len(e)} signals on {e.date.nunique()} days | held {e.held.mean():.1%} | avg R {mu:+.3f} (t {t:+.2f}) | median risk {e.risk.median():.0f} pts")
        cut = dates[int(len(dates) * .6)]
        days = e.date.unique()
        first = e.groupby("date").head(1)
        maxt = []
        for _ in range(300):        # shuffle outcomes across days, keep feature rows
            q = first.copy(); q["R"] = rng.permutation(q.R.to_numpy())
            maxt.append(np.nanmax([lift_t(q, f(q)) for f in FILTERS.values()]))
        for n, f in FILTERS.items():
            k = f(e); m, t = tstat(e[k])
            kf = f(first); lt = lift_t(first, kf)
            print(f"  {n:19} n={k.sum():4d} held {e[k].held.mean():.0%} vs {e[~k].held.mean():.0%} | R {m:+.3f} (t {t:+.2f}) vs {e[~k].R.mean():+.3f}"
                  f" | early {e[k & (e.date < cut)].R.mean():+.3f} late {e[k & (e.date >= cut)].R.mean():+.3f} | lift t {lt:+.2f} adj p {np.mean(np.array(maxt) >= lt):.2f}")
        w = walk_forward(e, dates)
        y = w.held.to_numpy()
        print(f"  WALK-FORWARD {w.date.min().date()}..{w.date.max().date()} n={len(w)}: AUC(high holds) geometry only {auc(y, w.p_geom):.3f}, with filters {auc(y, w.p_full):.3f}")
        w["b"] = pd.qcut(w.p_full, 3, labels=["low", "mid", "high"])
        for b, z in w.groupby("b", observed=True):
            print(f"    predicted-hold {b:4}: n={len(z)} predicted {z.p_full.mean():.0%} actual {z.held.mean():.0%} avg R {z.R.mean():+.3f}")
        alld = pd.DatetimeIndex(dates[160:])
        for nm, z in [("every signal", w), ("model: expects profit", w[w["take"]]), ("model: high will hold", w[w["take_p"]])]:
            z = z.groupby("date").head(1)
            ct = np.floor(RISK / (z.risk * PV + FEE)).clip(0, 50)
            pnl = (ct * (z.pts * PV - FEE)).groupby(z.date).sum().reindex(alld, fill_value=0).to_numpy()
            m, t = tstat(z)
            eq = np.r_[0, pnl.cumsum()]
            pr = prop_sim(pnl)
            print(f"    {nm:22} n={len(z)} skipped(size) {(ct == 0).sum()} win {(z.pts > 0).mean():.0%} R {m:+.3f} (t {t:+.2f}) $ {pnl.sum():+.0f} maxDD {(np.maximum.accumulate(eq) - eq).max():.0f} | prop pass/bust {pr[0]:.0%}/{pr[1]:.0%}")
        e.to_csv(OUT / f"detector_events_{s}.csv", index=False)
        w.to_csv(OUT / f"detector_walkforward_{s}.csv", index=False)


if __name__ == "__main__":
    main()
