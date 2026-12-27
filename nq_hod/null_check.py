"""Run the full strategy grid on randomised days (each 1m bar randomly mirrored).

The randomised days keep real volatility and bar shapes but have no direction, so
grid averages should sit near zero minus costs. Large bias = simulator bug.
"""
from concurrent.futures import ProcessPoolExecutor

import numpy as np

from backtest import GRID, run, stats
from study import load_days


def scramble(a, seed):
    rng = np.random.default_rng(seed)
    s = rng.choice([-1.0, 1.0], a.shape[:2])
    prev = np.concatenate([a[:, :1, 0], a[:, :-1, 3]], axis=1)
    d = (a - prev[:, :, None]) * s[:, :, None]
    flip = s < 0
    d[flip] = d[flip][:, [0, 2, 1, 3]]
    base = a[:, :1, 0] + np.concatenate([np.zeros((len(a), 1)), d[:, :-1, 3].cumsum(1)], axis=1)
    return d + base[:, :, None]


def one(seed):
    a, cut = scramble(load_days()[1], seed), None
    cut = int(len(a) * 0.6)
    r = []
    for g in GRID:
        x = run(a, *g)
        r.append((stats(x)["avgR"], stats(x)["t"], stats(x[:cut])["t"]))
    return r


if __name__ == "__main__":
    with ProcessPoolExecutor(5) as ex:
        z = np.array(list(ex.map(one, range(40))))
    a = load_days()[1]
    print("null avgR by variant (mean over 40 worlds) vs real:")
    for i, g in enumerate(GRID):
        s = stats(run(a, *g))
        print(f"{str(g):34} null avgR {z[:,i,0].mean():+.3f} t {z[:,i,1].mean():+.2f} | real avgR {s['avgR']:+.3f} t {s['t']:+.2f} n {s['n']} pnl {s['pnl']:.0f}"
              f" | share of null worlds beating real {(z[:,i,1] >= s['t']).mean():.0%}")
    print("best full-sample t across grid, null worlds: median %.2f, 95th pct %.2f" % (np.median(z[:,:,1].max(1)), np.quantile(z[:,:,1].max(1), .95)))
