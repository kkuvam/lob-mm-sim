# Dependency catalog

Everything Python lives in **one environment**: `.venv/` at the repo root
(gitignored, ~653 MB). Browse it with `.venv/bin/pip list`; the full pinned
snapshot is [`requirements.txt`](requirements.txt) (68 packages).

## Recreate from scratch

```bash
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -r libs/requirements.txt
```

(or with plain venv: `python3.12 -m venv .venv && .venv/bin/pip install -r libs/requirements.txt`)

The interpreter itself is a uv-managed standalone CPython 3.12.13
(`~/.local/share/uv/python/`, outside the repo).

## Top-level packages — what each is for, and what breaks if you remove it

| Package | Version | Purpose | Used by | Remove if... |
|---|---|---|---|---|
| `cmake` | 4.5.2 | C++ build system | `cpp_lob_sim` build (`cmake -B build ...`) | you never rebuild the C++ sim |
| `pyarrow` | 27.0.0 | Parquet read/write | recorder, `prep_data.py` | you stop using Parquet data |
| `pandas` | 3.1.2 | tabular analysis | `prep_data.py` (generic CSV/Parquet inputs), `analyze_results.py` | you drop the analysis scripts |
| `numpy` | 2.5.5 | numerics | `analyze_results.py`, transitive dep of several | (most things — dep of pandas/matplotlib) |
| `matplotlib` | 3.11.2 | charts | `analyze_results.py` (`docs/images/*.png`) | you stop generating charts |
| `lxml` | 6.2.x | XML/HTML parsing | yfinance dependency (research scripts) | you remove yfinance |
| `python-dotenv` | 1.2.x | `.env` loading | research scripts / credentials | you don't use `.env` |
| `yfinance` | 1.9.0 | market data fetch | NQ / research scripts | you stop fetching Yahoo data |
| `gs-quant` | 2.5.1 | Goldman Sachs quant library | experiments (offline layer only — pricing/data need GS API credentials) | you don't have/want GS access |
| `quantlib` | 1.44.1 | fixed-income analytics (curves, bonds, swaps) — fully offline | experiments | you don't need bond/swap math |

Everything else in `requirements.txt` is a transitive dependency of the
above. Notable quant-relevant pulls: `scipy` 1.18, `statsmodels` 0.15,
(econometrics/statistical models), `lmfit` 1.3 + `asteval`/`uncertainties`
(least-squares model fitting), `formulaic`/`patsy` (model formula
term-specification), `websockets` 17.4 (streaming clients), `curl-cffi` +
`beautifulsoup4` (yfinance scraping stack), `peewee` (gs-quant caching ORM).
Prune with:

```bash
uv pip uninstall --python .venv/bin/python <package>   # or .venv/bin/pip uninstall
```

After removing anything, re-freeze the snapshot:
`uv pip freeze --python .venv/bin/python > libs/requirements.txt`

## Version notes

- **yfinance jumped 1.2.0 → 1.9.0** during the 2026-12-28 consolidation
  (Python 3.9 → 3.12 migration). If older research scripts misbehave, check
  the yfinance changelog or pin `yfinance==1.2.0` (may not support 3.12).
- The previous split (`.venv` on Python 3.9 + `.venv312` on 3.12) was
  merged into this single 3.12 environment; gs-quant requires ≥ 3.10.

## What lives OUTSIDE `.venv/` (and how to reclaim space)

| Location | What | Size | Cleanup |
|---|---|---|---|
| `lob_mm_sim/data/` | recorded BTCUSDT market data (Parquet + in-progress JSONL), gitignored | ~16 MB | delete freely — regenerable only by re-recording |
| `cpp_lob_sim/build/` | C++ build artifacts | ~12 MB | `rm -rf cpp_lob_sim/build` |
| `cpp_lob_sim/results/` | backtest outputs (trades.csv, bench.json), gitignored | variable | `rm -rf cpp_lob_sim/results` |
| `lob_mm_sim/target/` | Rust build artifacts | ~48 MB | `cargo clean --manifest-path lob_mm_sim/Cargo.toml` |
| `~/.cargo/` | Rust crate registry/cache (shared, global — not repo-local) | global | `rm -rf ~/.cargo` (re-downloads on next build) |
| `~/.local/share/uv/python/` | uv-managed CPython interpreters | ~100 MB | `uv python uninstall 3.12` (breaks `.venv`) |

## Data-coverage caveat (2026-12-28)

The recorder ran ~20 h wall-clock (Dec 27 07:36 → Dec 28 03:38) but the
machine slept most of the night: only ~2.5 h of actual market data was
captured (dense: Dec 27 07:36–08:57; the rest are short wake-bursts, mostly
REST snapshots). For clean backtests, prefer the dense window or filter
gaps.

**Recommended recorder launch** (survives idle sleep via caffeinate):

```bash
cd lob_mm_sim && nohup caffeinate -i -m -s ../.venv/bin/python \
    recorder/record_btcusdt.py >> recorder/recorder.log 2>&1 &
```

`caffeinate` cannot override three things, so for continuous recording:

1. **Plug in power** — macOS force-sleeps at low battery (~10%) regardless
   of caffeinate.
2. **Keep the lid open** (or attach an external display + power) —
   clamshell sleep overrides caffeinate. For lid-closed running:
   `sudo pmset -a sleep 0` (and `sudo pmset -b disablesleep 1` for battery,
   not recommended).
3. Watch for `keepalive ping timeout` reconnects in `recorder.log` — they
   mark sleep/network blips; gaps between hourly Parquet files confirm them.
