# BTCUSDT L2 order book & market-making simulator

Deterministic, latency-aware C++20 replay simulator driven by **live-recorded
Binance Spot BTCUSDT** data: conservative-FIFO queue modeling, configurable
order latency (10 µs – 10 ms sweeps), and adverse-selection markouts at
+100ms/+1s/+5s/+30s per fill. Strategies: SymmetricQuoter baseline,
Avellaneda-Stoikov, ToxicityAwareAS (OBI skew + trade-flow defense).
Replays at ~7.1M events/s (median 83 ns / p99 375 ns per-event engine
processing); 8 unit tests.

→ **[cpp_lob_sim/README.md](cpp_lob_sim/README.md)** — full docs, quickstart,
charts, and results.

## Layout

```
cpp_lob_sim/            C++20 replay simulator (src/, tests/, scripts/, docs/)
lob_mm_sim/recorder/    live BTCUSDT recorder that produces the simulator's input
libs/requirements.txt   Python packages for the build, data prep and charts
```
