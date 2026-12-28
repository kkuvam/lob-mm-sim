# Dependency catalog

Most Python lives in **one environment**: `.venv/` at the repo root
(gitignored, ~653 MB). Browse it with `.venv/bin/pip list`; the full pinned
snapshot is [`requirements.txt`](requirements.txt) (68 packages).

A second, isolated environment — `.venv-qlib/` — holds QLib + RD-Agent (see
the section below). Their dependency trees conflict with the curated pins in
`.venv/`: a combined install would downgrade `python-dateutil` 4.0 → 2.9,
`pyarrow` 27 → 26 and `cachetools` 8 → 7, putting pandas 3.1 / gs-quant /
yfinance at risk.

## Recreate from scratch

```bash
uv venv .venv --python 3.12
uv pip install --python .venv/bin/python -r libs/requirements.txt
```

(or with plain venv: `python3.12 -m venv .venv && .venv/bin/pip install -r libs/requirements.txt`)

The interpreter itself is a uv-managed standalone CPython 3.12.13
(`~/.local/share/uv/python/`, outside the repo).

## `.venv-qlib/` — QLib + RD-Agent sandbox

Isolated Python 3.12 environment for **QLib** (`pyqlib` 0.9.7) and
**RD-Agent** (`rdagent` 1.0.0) — ~350 packages, 1.7 GB. Kept out of `.venv/`
because of the dependency conflicts noted above.

Run things with `.venv-qlib/bin/python` (or `source .venv-qlib/bin/activate`);
the `rdagent` CLI lives in `.venv-qlib/bin/`.

Recreate from scratch (pinned snapshot: [`requirements-qlib.txt`](requirements-qlib.txt)):

```bash
uv venv .venv-qlib --python 3.12
uv pip install --python .venv-qlib/bin/python -r libs/requirements-qlib.txt
```

Known quirks (full details in the `qlib-overview` pi skill,
`~/.agents/skills/qlib-overview/`):

- **lightgbm needs OpenMP.** `libomp.dylib` (23.1.8, extracted from the
  Homebrew bottle via GHCR because Homebrew is unusable for this user —
  `/opt/homebrew` is owned by another account) lives in the uv-Python lib
  dir: `~/.local/share/uv/python/cpython-3.12.13-macos-aarch64-none/lib/`.
  If the uv Python 3.12 is reinstalled, re-copy it or `import lightgbm`
  fails with `dlopen ... libomp.dylib`.
- QLib `model.fit()` needs `MLFLOW_ALLOW_FILE_STORE=true` — mlflow 3.x
  rejects the `./mlruns` file-store backend QLib defaults to.
- Scripts using expression features or handlers need an
  `if __name__ == "__main__":` guard (macOS spawn + joblib).

QLib sample data lives at `~/.qlib/qlib_data/us_data` (~777 MB, US daily,
**ends 2020-11-10**, quality dubious — bring your own data for real
research).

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
(least-squares model fitting), `formulaic`/`patsy` (statsmodels'
formula/term-specification stack), `websockets` 17.4 (streaming clients),
`curl-cffi` + `beautifulsoup4` (yfinance scraping stack), `peewee`
(yfinance's caching ORM).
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
| `~/.local/share/uv/python/` | uv-managed CPython interpreters | ~100 MB | `uv python uninstall 3.12` (breaks `.venv`, `.venv-qlib`, and the libomp.dylib fix — see `.venv-qlib` section) |
| `~/.qlib/qlib_data/us_data/` | QLib sample dataset (US daily, ends 2020-11-10) | ~777 MB | delete freely — re-download via `qlib.tests.data.GetData` |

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
