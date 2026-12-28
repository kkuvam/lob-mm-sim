# cpp_lob_sim — BTCUSDT L2 Order Book & Market-Making Simulator

A minimal, deterministic, latency-aware market-microstructure simulator: it
replays recorded Binance Spot BTCUSDT L2 depth deltas and public trades
through a conservative-FIFO order book, letting market-making strategies
react with configurable order latency. It exists to answer one question
honestly — how much of a quoting strategy's PnL survives adverse selection
once queue position and latency are accounted for — measured by markouts at
+100ms / +1s / +5s / +30s after every fill.

## At a glance

| | |
|---|---|
| **Dataset** | Binance Spot BTCUSDT, live-recorded (WS `depth@100ms` + `aggTrade`, REST depth-1000 snapshot every 300 s). Current sample: 58 min → **938,754 events** (903,252 book-level updates, 35,502 public trades; ~10.2 trades/s) |
| **Event format** | 26-byte packed POD, little-endian (`<qbbqq`): `ts_ns i64 \| type u8 \| side u8 \| price_tick i64 \| qty_lot i64`; fixed-point ($0.01 tick, 1e-6 BTC lot); strictly sorted by `ts_ns` |
| **Engine** | C++20, `-O3 -march=native`; price-sorted contiguous vectors (no `std::map` on the hot path), O(1) best bid/ask, O(log L) level lookup; latency-aware exchange sim; conservative FIFO fill model (Optimistic toggle) |
| **Performance** | **7.08M events/s** replay (~26,300× real-time); per-event engine processing **median 83 ns / p99 375 ns** |
| **Strategies** | SymmetricQuoter baseline → Avellaneda-Stoikov → ToxicityAwareAS (OBI skew + trade-flow toxicity defense); CLI latency sweep 10 µs – 10 ms |
| **Tests** | 8 unit tests: book invariants vs brute force, latency enforcement, queue priority, accounting conservation, strategy behavior |

## Quickstart (from a fresh clone)

Requires: C++20 compiler, Python ≥ 3.10. One-time environment setup from
the repo root (creates the single `.venv/` — see `libs/requirements.txt`):

```bash
uv venv .venv --python 3.12 && uv pip install --python .venv/bin/python -r libs/requirements.txt
```

Then, from `cpp_lob_sim/`:

```bash
# 1) Build + run the test suite (Release)
../.venv/bin/cmake -B build -DCMAKE_BUILD_TYPE=Release && ../.venv/bin/cmake --build build -j && ../.venv/bin/ctest --test-dir build

# 2) Record live BTCUSDT data (~30–60 min; Ctrl-C when done)
../.venv/bin/python ../lob_mm_sim/recorder/record_btcusdt.py

# 3) Convert recorded Parquet → binary events, regenerate charts + summary table
../.venv/bin/python scripts/prep_data.py \
    --recorder-parquet '../lob_mm_sim/data/parquet/btcusdt_depth_*.parquet' \
    --recorder-parquet '../lob_mm_sim/data/parquet/btcusdt_trades_*.parquet' \
    --out build/events.bin && \
../.venv/bin/python scripts/analyze_results.py --events build/events.bin
```

## Data prep

`scripts/prep_data.py` converts raw feeds into one timestamp-sorted flat
binary event file. Accepted inputs (each flag repeatable, globs supported):

```bash
# From the live recorder's Parquet output (preferred; quote the globs):
python3 scripts/prep_data.py \
    --recorder-parquet '../lob_mm_sim/data/parquet/btcusdt_depth_*.parquet' \
    --recorder-parquet '../lob_mm_sim/data/parquet/btcusdt_trades_*.parquet' \
    --out build/events.bin

# Or from raw recorder JSONL:
python3 scripts/prep_data.py --jsonl '../lob_mm_sim/data/ws/btcusdt_*.jsonl' \
    --out build/events.bin

# From Binance-style CSVs (trades + book deltas):
python3 scripts/prep_data.py --trades BTCUSDT-aggTrades-2024-01.zip \
    --book book_deltas.csv --out build/events.bin
```

The recorder (`../lob_mm_sim/recorder/record_btcusdt.py`) stores data as
hourly Parquet tables in `../lob_mm_sim/data/parquet/` (zstd-compressed,
~10× smaller than the raw JSONL log it converts from; the in-progress hour
is checkpointed every 60 s). Schemas:

- `btcusdt_depth_<hour>.parquet`: `ts_ns, recv_ms, source (diff|snapshot),
  side (0 bid / 1 ask), price, qty`
- `btcusdt_trades_<hour>.parquet`: `ts_ns, recv_ms, price, qty,
  is_buyer_maker, aggressor_side (0 buy taker / 1 sell)`

Binary event format (26 bytes, LE, Python `struct "<qbbqq"`):
`ts_ns i64 | type u8 (0=book, 1=trade) | side u8 (0=bid/buy, 1=ask/sell) |
price_tick i64 | qty_lot i64`. Book delta with `qty_lot == 0` removes the
level; `price_tick == INT64_MIN` clears the book (emitted before snapshots).
Trade `side` = aggressor side. Prices in ticks (default $0.01), qty in lots
(default 1e-6 BTC). Fixed-point throughout; `double` only in strategy math
and log output.

## Run

```bash
# Single run (SymmetricQuoter baseline):
./build/lobmm_sim --events build/events.bin --order-latency-ns 100000 \
    --fee-bps -2 --half-spread-ticks 2 --out-dir out

# Avellaneda-Stoikov:
./build/lobmm_sim --events build/events.bin --strategy av \
    --as-gamma 0.001 --as-horizon-s 600 --fee-bps -2 --half-spread-ticks 2

# ToxicityAwareAS (AS + OBI skew + trade-flow defense):
./build/lobmm_sim --events build/events.bin --strategy tox-as \
    --tox-obi-alpha 0.5 --tox-tfi-window-ms 30000 --tox-tfi-pull 0.8 \
    --fee-bps -2 --half-spread-ticks 2

# Latency sweep 10us .. 10ms (any strategy):
./build/lobmm_sim --events build/events.bin \
    --latency-sweep 10000,100000,1000000,10000000 --out-dir out
```

Key flags: `--strategy symmetric|av|tox-as`, `--order-latency-ns` (default
100 µs), `--queue-mode conservative|optimistic` (default conservative),
`--half-spread-ticks` (default 5), `--order-size-lots` (default 1000 =
0.001 BTC), `--max-inventory-lots` (default 50000 = 0.05 BTC), `--fee-bps`
(negative = rebate, default 0), `--tick-size`, `--lot-size`, `--out-dir`.

Avellaneda-Stoikov flags (also apply to `tox-as`): `--as-gamma` (risk
aversion, default 0.001), `--as-horizon-s` (terminal time from first event,
default 60), `--as-sigma-fallback` (USD/√s before the estimator warms up,
default 5), `--as-sigma-interval-ms` / `--as-sigma-window` (mid sampling for
σ, 1000 ms / 60 diffs). Pricing: `r = fair − q·γ·σ²·(T−t)`, spread = base
floor + `γ·σ²·(T−t)`; the paper's `2/γ` term is omitted (it explodes at
small γ).

ToxicityAwareAS flags: `--tox-obi-alpha` (fair-value shift per unit OBI,
default 0.5; `fair_mid = mid + α·obi(levels)·spread`), `--tox-obi-levels`
(default 5), `--tox-tfi-window-ms` (rolling trade-flow window, default
5000), `--tox-spread-scale` (half-spread × (1 + scale·|TFI|), default 1.0),
`--tox-tfi-pull` (|TFI| threshold for one-sided pull, default 0.5). TFI =
(buy−sell)/(buy+sell) over aggressor volume in the window. Note: on low
trade-rate data the default 5 s window makes |TFI| noisy — longer windows
(30–60 s) and higher pull thresholds (0.8+) trade fill count for protection.

Outputs: `trades.csv` (fills with markouts at +100ms/+1s/+5s/+30s for
adverse-selection analysis), `bench.json` (events, wall time, throughput,
latency median/p99, fills, realized PnL, inventory variance, MTM PnL net of
fees). Sweeps add `bench_sweep.json` + per-latency output dirs.

## Results

Regenerate the charts and the summary table below with:

```bash
python3 scripts/analyze_results.py --events build/events.bin
```

It re-runs `symmetric`, `av`, and `tox-as (30s, pull 0.8)` on the same event
file plus a latency sweep (`--sweep-strategy av` by default), writes the PNGs
below, and prints a paste-ready Markdown table (`--no-rerun` to reuse
`results/`). Current numbers — 938,754 events (58 min of BTCUSDT), common
flags `--fee-bps -2 --half-spread-ticks 2 --order-latency-ns 100000`:

| Strategy | Fills | Realized PnL | MTM net | Inv variance | Markout +100ms (bps) | Markout +1s (bps) |
|---|---:|---:|---:|---:|---:|---:|
| symmetric | 200 | $2,416.96 | $-4.46 | 2.397e+08 | -0.58 | -1.02 |
| av | 194 | $2,399.34 | $-4.19 | 2.833e+08 | -0.50 | -0.83 |
| tox-as (30s, pull 0.8) | 77 | $1,019.19 | $-1.24 | 4.275e+07 | -0.68 | -0.97 |

![Adverse-selection markout curves](docs/images/markout_curves.png)

![Latency sensitivity: MTM PnL, inventory variance, fills](docs/images/latency_sweep.png)

Reading the charts: markouts are negative (adverse selection) at every
horizon for all three strategies — passive quoting on this feed gets picked
off, and the toxicity defense buys inventory discipline (10× lower variance)
at the cost of ~3× fewer fills. The latency sweep is flat below ~1 ms
because Binance depth batches share one event timestamp — sub-millisecond
latencies always resolve against the same next event; denser trade data
smooths this out.

## Architecture

- `src/event.h` — POD event + binary layout contract with prep_data.py
- `src/order_book.{h,cpp}` — price-sorted contiguous vectors (no std::map on
  the hot path); `best_bid/ask`, `mid`, `spread`, `obi(levels)`
- `src/exchange_sim.{h,cpp}` — two clocks; orders/cancels activate at
  `ts + order_latency_ns` (pending cancels do NOT protect resting orders);
  conservative FIFO fill rule (`fill = max(0, q - queue_ahead)`,
  `queue_ahead -= q`); Optimistic mode scales `queue_ahead` on non-trade
  level decreases
- `src/strategy.h` — `Strategy` interface (swap point for new strategies)
- `src/symmetric_quoter.{h,cpp}` — baseline: 1 bid + 1 ask at mid ±
  half-spread, fixed size, hard inventory cap
- `src/avellaneda_stoikov.{h,cpp}` — reservation-price quoting with online
  σ estimation from the replayed mid; same one-clip-per-side mechanics;
  exposes protected pricing hooks (fair value, half-spread, side suppression)
- `src/toxicity_aware_as.{h,cpp}` — AS + OBI fair-value skew + rolling TFI
  (spread widening and one-sided quote pull); all mechanics inherited
- `src/accounting.h` — integer ledger; exact identity
  `gross_cash - fees == sum(fill_pnl)`
- `src/metrics.{h,cpp}`, `src/replay.{h,cpp}`, `src/config.{h,cpp}`,
  `src/main.cpp`

## Tests (tests/test_main.cpp)

1. No crossed book after every update (50k random deltas vs brute-force ref)
2. Latency enforcement: cancel at `t` does not block a trade at `t + latency/2`
3. Queue priority: trade < queue_ahead ⇒ zero fill, correct decrement;
   trade > order size ⇒ fill capped at remaining
4. Accounting conservation on a flat-inventory run
5. Book basics (levels, trades, obi, clear)
6. Optimistic queue-mode behavior
7. Avellaneda-Stoikov: γ=0 symmetry, inventory skew direction, σ estimator
   convergence on synthetic alternating-mid data
8. ToxicityAwareAS: positive OBI shifts both quotes up vs baseline AS with
   spread preserved; extreme ±TFI pulls only the exposed side (bid/ask stay
   active); TFI normalization and window expiry

## Known limitations & simplifications

1. **L2 only; queue position is inferred.** The diff stream gives per-level
   totals, not order IDs (no L3). Fills assume conservative FIFO position at
   the price level (Optimistic mode available); which resting orders a trade
   consumed is unknowable, so fill probability is an approximation.
2. **No sequence-ID / gap handling.** Binance `U`/`u`/`lastUpdateId` are
   recorded but not validated; dropped WebSocket messages leave the book
   silently stale until the next ≤300 s snapshot resets it (`kClearBook`).
3. **Exogenous replay, no self-impact.** Our quotes and fills never move the
   recorded book. Fine for ~$50 clips; the simulator cannot study market
   impact or our own footprint.
4. **Fixed latency parameter & timestamp batching.** One order-latency value
   (no jitter distribution); depth batches share one exchange timestamp, so
   sub-ms latencies resolve identically; events are ordered by exchange ts
   with observed-arrival tie-break. No network or clock-skew modeling.
5. **Flat fee model.** A single maker bps parameter (rebate or cost); no
   taker fee for our orders (we are always maker), no fee tiers. One clip
   per side (partial fills cancel the remainder); markout horizons clamp to
   the last observed mid when the recording ends.

## Experimenting

- Strategy comparison on the same recorded data:
  `--strategy symmetric|av|tox-as`, everything else equal.
- Toxicity defense sensitivity: sweep `--tox-tfi-window-ms`,
  `--tox-tfi-pull`, `--tox-spread-scale`; with pull > 1 and scale 0 the
  strategy reduces to plain AS + OBI skew.
- Latency sensitivity: `--latency-sweep 10000,...,10000000`.
- Adverse selection: `trades.csv` markout columns (mid at fill vs +100ms…+30s);
  average `mid_plus_Xs - fill_price` signed by side.
- Queue model: `--queue-mode optimistic` vs `conservative` changes how
  aggressively fills are assumed when others cancel.
- More data: the recorder in `../lob_mm_sim/recorder/` keeps appending
  hourly Parquet tables to `../lob_mm_sim/data/parquet/`; re-run
  prep_data.py over the glob (`--recorder-parquet`).
