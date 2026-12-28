# quant

Market-microstructure research workspace.

## cpp_lob_sim — BTCUSDT L2 order book & market-making simulator (main project)

Deterministic, latency-aware C++20 replay simulator driven by **live-recorded
Binance Spot BTCUSDT** data: conservative-FIFO queue modeling, configurable
order latency (10 µs – 10 ms sweeps), and adverse-selection markouts at
+100ms/+1s/+5s/+30s per fill. Strategies: SymmetricQuoter baseline,
Avellaneda-Stoikov, ToxicityAwareAS (OBI skew + trade-flow defense).
Replays at ~7.1M events/s (median 83 ns / p99 375 ns per-event engine
processing); 8 unit tests.

→ **[cpp_lob_sim/README.md](cpp_lob_sim/README.md)** — full docs, quickstart,
charts, and results.

## lob_mm_sim — supporting tooling

- `recorder/record_btcusdt.py` — live BTCUSDT recorder (WS `depth@100ms` +
  `aggTrade`, REST depth-1000 snapshots every 300 s) writing crash-safe JSONL
  and hourly zstd Parquet tables.
- Rust crate (`lobmm`) — earlier synthetic-flow order book / MM engine
  (xorshift64* RNG, BTCUSDT-calibrated flow), kept for reference; 25 tests.

## Layout

```
cpp_lob_sim/        C++20 replay simulator (build/, scripts/, src/, tests/)
lob_mm_sim/         Rust synthetic engine + live data recorder
  data/             recorded market data (gitignored; Parquet + JSONL)
libs/               dependency catalog + pinned requirements for .venv
  CATALOG.md        what's installed, why, and how to prune it
.venv/              single Python 3.12 environment (gitignored)
.venv-qlib/         isolated QLib + RD-Agent environment (gitignored)
results/, nq_hod/   legacy experiments from earlier studies
```

All Python packages live in a gitignored `.venv/` at the repo root, plus an
isolated `.venv-qlib/` for QLib/RD-Agent (dependency-isolated from `.venv/`);
see **libs/CATALOG.md** for the package-by-package catalog and cleanup
commands.
