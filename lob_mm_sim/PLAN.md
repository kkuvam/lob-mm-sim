# LOB / Market-Making Simulator — Plan

## 0. Goal & scope

Build a discrete-event, tick-by-tick simulator with two coupled layers:

1. **LOB layer** — a limit order book with a matching engine, fed by a synthetic
   (or replayed) order-flow process that produces realistic spreads, depth,
   cancellations, and microprice dynamics.
2. **Market-maker layer** — one or more MM agents quoting inside the book,
   managing inventory, paying fees/earning rebates, and being exposed to
   adverse selection.

The end goal is an experiment harness: run strategies against varied market
regimes, and measure P&L, inventory risk, adverse selection, and queue-value
effects.

Decided defaults:
- **Language: Rust** (edition 2024, zero deps to start; criterion/proptest
  added as needed).
- **Crypto conventions**: prices and quantities as `u64` integers (price in
  tick units, qty in base-asset units e.g. 1e-8). No floats on the hot path.
- Single instrument, one book, no cross-market effects.
- Synthetic flow first; real-data replay (Binance/Bybit L2 or LOBSTER-format)
  is a later milestone, not a blocker.

---

## 1. Architecture

Event-driven simulation. A global clock advances through a priority queue of
timestamped events. Everything is a function of the event stream → fully
deterministic given an RNG seed.

**Event types**
- `NewOrder(side, price, qty, tif)` — may immediately match or rest in book
- `Cancel(order_id)`
- `Amend(order_id, qty)` (optional, phase 2)
- `Quote(mm_id, bid, ask)` / `CancelQuotes(mm_id)` — MM strategy output,
  translated into NewOrder/Cancel events (same queue position rules)
- `Timer(t)` — for time-based flow generators and periodic MM repricing
- `FairValueUpdate(t, mid)` — exogenous mid-price process driving the book

**Event loop** (`sim.py`):
```
while queue and t < horizon:
    t = pop earliest event (tie-break: deterministic order id)
    dispatch handler (book.update / mm.on_event / flow.step)
    emit any resulting events (fills, new flow) with t >= current t
```
Determinism rules: fixed RNG instance per component, stable tie-breaking on
equal timestamps, no wall-clock reads inside the loop.

## 2. Components

### 2.1 Order book + matching engine (`orderbook.py`)
- Price levels as sorted arrays (or dicts + sorted insert; keep simple first)
- FIFO within a level, price-time priority across levels
- Ops: add / cancel / match; partial fills emit Fill events
- Track best bid/ask, mid, microprice, depth schedule
- Book state exportable as a snapshot (for viz and metrics)
- Invariants to test: no negative quantities, qty conservation, FIFO order
  preserved, fills never at crossed prices

### 2.2 Synthetic flow generators (`flow.py`)
Compose several processes into one stream:
- **Mid-price process**: GBM or OU around an anchor; book quotes/hits follow
- **Passive limit orders**: Poisson arrivals at price offsets around mid,
  exponentially distributed lifetime (cancellations), size distribution
  (lognormal or Pareto)
- **Aggressive/market orders**: Poisson hits into the book; rate modulated by
  distance from fair value (closer = more likely, this creates realistic
  spread + adverse selection)
- **Informed flow**: a fraction of aggressive orders arrive with a drift
  signal (know fair value is moving); this is the adverse-selection knob
- Optional later: Hawkes-style clustering (order bursts), iceberg orders,
  hidden liquidity, order-book imbalance feedback

Knobs: tick size, base spread, arrival rates, cancellation intensity,
informed fraction, volatility.

### 2.3 Market-maker strategies (`strategies/`)
- `base.py`: interface — `on_book_snapshot()`, `on_fill()`, `on_timer()` →
  emits desired quotes; owns inventory and risk state
- `constant_spread.py`: baseline. Quote mid ± spread/2, size fixed, reprice
  on book updates. The "does the plumbing work" strategy.
- `avellaneda_stoikov.py`: reservation price `r = s - q*γ*σ²*(T-t)`,
  quote around `r ± (γσ²/2 + spread compensation)`; inventory-aware,
  terminal-time aware
- Later ideas: queue-position-aware quoting, adverse-selection response
  (widen on informed-flow detection), multi-strategy competition in one book

### 2.4 Accounting & execution (`accounting.py`)
- Per-MM ledger: fills, inventory, cash, realized/unrealized P&L
- Fee model: maker fee/rebate, taker fee, per-instrument config
- Latency model (phase 2): MM quotes act on a stale book snapshot with delay
  δ; fills can occur during δ (this matters a lot for realistic results)

### 2.5 Metrics (`metrics.py`)
- P&L decomposition: spread capture vs. inventory P&L vs. fees/rebates
- Inventory: mean, std, max abs, time-at-limit (fraction of time above cap)
- Adverse selection: fill-price vs. mid-at-quote-time, and vs. mid after Δt
- Quote quality: fill rate, quote-to-fill ratio, time-in-queue
- Sharpe / Sortino / max drawdown of the P&L curve
- Queue value: expected value of resting at position k (phase 3, optional)

### 2.6 Visualization (`viz.py`)
- Matplotlib: book heatmap over time, spread evolution, inventory path,
  cumulative P&L, fill markers
- Keep it offline (PNG output) first; TUI later if wanted

## 3. Milestones

| # | Deliverable | Definition of done |
|---|-------------|--------------------|
| M1 | Book + matching engine | Unit + property tests pass; matches reference FIFO book on random event streams |
| M2 | Synthetic flow + replay | Simulated book shows realistic spread/depth; mid follows configured process; seed-reproducible |
| M3 | Constant-spread MM end-to-end | Full sim run → P&L, inventory, fill stats; baseline numbers sane (no free lunch without adverse selection) |
| M4 | Avellaneda-Stoikov + fees/rebates | Parameter sweep harness; AS beats constant spread on risk-adjusted P&L in at least some regimes |
| M5 | Calibration + realism | Fit flow params to real data (LOBSTER sample or your own feed); latency + adverse-selection studies; writeup in `results/` |
| M6 (stretch) | Perf + extras | profile-guided opts (flat arrays/arena over BTreeMap), amendments, icebergs, multiple MMs competing, real L2 replay |

## 4. File layout

```
lob_mm_sim/
  PLAN.md
  Cargo.toml
  src/
    lib.rs
    events.rs          # Event / Side / OrderId types
    orderbook.rs       # book + matching engine
    flow.rs            # synthetic order-flow generators
    sim.rs             # event loop / simulator
    accounting.rs      # ledgers, fees, P&L
    metrics.rs
    strategies/
      mod.rs
      base.rs
      constant_spread.rs
      avellaneda_stoikov.rs
  examples/
    baseline.rs        # cargo run --example baseline
  tests/
    orderbook_tests.rs
    flow_tests.rs
    determinism_tests.rs
```

## 5. Decisions log

- Asset class -> **Crypto** (easiest data access: Binance/Bybit public
  feeds; LOBSTER-style datasets exist).
- Language -> **Rust** (speed ~ C++, better tooling/safety; `cargo test`,
  `criterion`, `proptest` out of the box).

## 6. Open decisions

1. **Real data later?** Binance/Bybit WebSocket L2 is free to capture --
   recommend a small recorder for M5 calibration.
2. **Latency in scope from day one?** Cheap to add now, painful to retrofit.
   Recommend: yes, as a configurable constant delay in M4.
3. **One MM vs. competing MMs?** One MM is fine for M3-M4; competing MMs
   (strategy interaction, spread dynamics) is M6.
