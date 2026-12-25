# Cluster Insider-Buy Turnaround Options Strategy — Research Notes

**Thesis:** Find small/mid-cap companies that are (a) statistically cheap or distressed,
(b) showing *clustered open-market insider buying*, and (c) positioned for a plausible
turnaround. Take the upside through **options only — zero stock exposure**. Options turn a
slow-burn, high-variance thesis into a defined-risk, convex payoff.

Status: research draft. Parameters pending owner input (see §7).

---

## 1. Why clustered insider buying is the core signal

- Insiders as a class earn abnormal returns from *purchases* (Seyhun 1986/1991;
  Lakonishok & Lee 2001 meta-analysis). Buys are more informative than sells: selling has
  many innocent explanations (diversification, taxes, liquidity, 10b5-1 plans), while
  open-market buying is a concentrated expression of confidence — insiders are deploying
  their own money at the price the market is offering.
- **Clusters amplify the signal.** One insider buying is noise; the CEO + CFO + two
  directors buying within days of each other is coordinated. Multiple people with
  different information sources converging on "this is undervalued" is much harder to
  explain by luck. Practitioner tools (OpenInsider, WhaleWisdom) and academic work on
  insider *trade patterns* both support clusters as a stronger variant than single buys.
- **Small/mid caps are where it works best.** Low analyst and institutional coverage →
  insider information advantage is largest, mispricing is more persistent, and forced
  sellers (index deletions, margin calls, fund redemptions) can push prices below fair
  value temporarily — exactly the setup insiders buy into.
- **Buying into distress is the strongest variant.** Cluster buys that occur after a
  major drawdown, with high short interest or bad news behind the stock, historically
  have the best follow-through — insiders are buying what the market is panic-selling.
- **Caveats / failure modes:**
  - 10b5-1 pre-scheduled purchases are a weak signal (filter or down-weight via Form 4
    footnotes).
  - Option exercises/grants (transaction codes A, M, S to company) are NOT buys — only
    open-market purchases (code P) count.
  - Dollar-weight the signal: $10k buys by three directors ≠ $2M+ cluster.
  - Clusters can precede *more* decline (falling knife). Hence the balance-sheet survival
    screen (§3) and strict position sizing (§4).
  - The edge should be **validated on our own data**: EDGAR has Form 4s going back
    decades, free. A backtest module is planned (§6).

## 2. Universe definition (small/mid-cap deep value)

- Market cap band: ~$300M–$10B (configurable; owner to confirm split between "small"
  and "mid").
- Price ≥ ~$3 (below that, options are usually absent or untradeable).
- Listed ≥ 1 year (skip IPO noise), average daily dollar volume floor for the underlying
  stock (options liquidity correlates with it).
- Initially exclude: financials & REITs (ratio sets differ), possibly pre-revenue
  biotech (binary, though they are cluster-buy rich — owner call).
- Optional overlays: short interest % of float (squeeze fuel), 52-week drawdown depth
  (distress context), index deletions in last 12 months (forced-selling context).

## 3. Fundamental screen — deep value + survival + inflection

Three lenses, all computable from SEC EDGAR XBRL (`companyfacts`) — free, authoritative:

**A. Value (is it cheap?)**
- EV/EBIT, EV/Revenue (for unprofitable names), P/B, P/S, FCF yield, earnings yield.
- Compare against the company's own 5–10y history and sector, not just absolute levels.

**B. Survival (can it survive the turnaround?)** — critical for this strategy
- Net debt / EBITDA, interest coverage (EBIT / interest expense), current ratio.
- Altman Z-score (distress gauge; <1.8 = distress zone — acceptable *only* with a
  catalyst + insider cluster + runway).
- Cash runway: cash / (quarterly FCF burn); debt maturity wall: next-12mo maturities
  vs. cash + availability.
- Going-concern language: EDGAR full-text search on 10-K/10-Q ("going concern",
  "substantial doubt").

**C. Inflection (is the turnaround starting?)**
- Piotroski F-score components (profitability, leverage, efficiency trends).
- Margin trajectory: gross/operating margin trough → stabilization → expansion
  (QoQ/YoY second derivative).
- Revenue decline decelerating; working-capital normalization.
- Share count trend: SBC/dilution rate — avoid dilution machines and death-spiral
  converts; rising insider ownership % = alignment.

**D. Catalyst taxonomy (the "massive" gain trigger)**
- New management / board refresh; debt restructuring or refinancing completed;
  asset sale / spin-off; industry cycle bottoming (commodity prices, destocking cycles);
  cost-cut programs; regulatory relief; buyback initiation; high short interest +
  cluster buy = squeeze fuel.
- Source: earnings call/8-K via EDGAR FTS + news feed.

**Value-trap guards (reject criteria):**
- Secularly declining industry with no inflection evidence.
- Persistent negative FCF with no visible path to breakeven.
- Dilution machine (share count +20%/yr), repeated guidance misses, auditor going
  concern *without* offsetting cluster buys/catalysts.

## 4. The options leg — pure options, no stock

Turnarounds are slow; short-dated OTM calls are lottery tickets that decay. Structures,
best-fit first:

1. **Long-dated calls (LEAPS-style, ~6–18 mo DTE), delta ≈ 0.40–0.60, ATM to slightly
   ITM.** Primary vehicle. Enough time for the thesis to play out; convexity preserved;
   max loss = premium.
2. **Debit call spreads.** Use when IV rank is elevated (post-dump IV is often rich) or
   to hard-cap budget. Wide strikes to avoid capping the "massive" case. Caps upside —
   a trade-off against the thesis.
3. **PMCC (poor man's covered call):** long deep-ITM LEAPS + short short-dated OTM
   calls to finance carry. Cheap holding cost. ⚠️ Early assignment risk on the short
   call can create stock exposure — manage by keeping shorts well OTM and closing before
   expiry. Flag for owner: conflicts with "no stock" rule if assigned.
4. **Risk reversal (long call / short put):** near-zero-cost synthetic long. ⚠️ Short
   put = obligation to buy stock on assignment — same conflict; only consider if owner
   accepts assignment-as-entry.

**Avoid:** naked/short puts as a core expression (stock obligation), short-dated OTM
calls as core (theta burn), illiquid strikes.

**Execution rules for small/mid-cap options (thin markets):**
- Liquidity filter per strike: min open interest (e.g. ≥ 100–500), max bid/ask spread
  (e.g. ≤ 8–10% of mid). Limit orders at/near mid, staggered entries.
- Check IV rank vs. the stock's own history before paying premium.
- Timing: avoid buying premium right before a binary event unless the event *is* the
  thesis; cluster-buy entries often precede earnings — decide explicitly.
- Sizing: assume any single position can go to zero. Cap per-name risk (e.g. 1–3% of
  book). Cluster buys in the same industry are correlated — treat as one basket.

**Exits:**
- Profit: scale out at 2–3x premium, or trail; hard time-stop (~9–12 months or a
  thesis deadline date).
- Thesis-stop: new *open-market insider selling cluster* (non-10b5-1), dilutive raise,
  covenant trouble, catalyst fails to appear.
- The same Form 4 feed that generates entries generates exits — monitor continuously.

## 5. Data sources (verified 2026-12-24)

| Source | Provides | Status |
|---|---|---|
| **MASSIVE_API_KEY** (Massive, formerly Polygon.io) | ticker reference (mkt cap, shares out, SIC), daily bars (~2y depth), options **contract reference** (strikes/expiries), news, dividends | ✅ key works |
| Same key | snapshots (stock+options), options quotes/aggregates, fundamentals endpoints | ❌ not entitled on this tier |
| **yfinance** (installed in `.venv`) | options chains: bid/ask/IV/OI per strike | ✅ works; data can be stale/wide — verify before trading |
| **SEC EDGAR** (free, no key) | Form 4 insider transactions, XBRL companyfacts (fundamentals), full-text search (going concern, 8-Ks), filing indices | ✅ verified reachable |

Upgrade path: a paid Massive tier unlocks options market data + deeper history when the
strategy earns it.

## 6. Pipeline architecture

```
quant/
  .env                  # MASSIVE_API_KEY (gitignored)
  config.yaml           # universe filters, cluster rules, score weights, risk limits
  src/
    universe.py         # Massive tickers -> filtered small/mid-cap universe w/ options
    insiders.py         # EDGAR Form 4 -> open-market buys, cluster detection, ownership %
    fundamentals.py     # EDGAR XBRL -> value ratios, Z-score, F-score, leverage, runway
    catalysts.py        # news + 8-K/FTS -> catalyst tags
    score.py            # composite scoring + ranking -> shortlist
    options.py          # chains (yfinance), liquidity filter, structure recommendation
    report.py           # per-name deep-dive markdown report (the "indepth read")
    backtest.py         # later: historical cluster-buy edge validation on Form 4s
  reports/              # generated deep-dive reports
```

Flow: universe → cluster screen → value/survival/inflection screen → scored shortlist →
per-name deep-dive report → options structure + entry plan.

## 7. Open questions (owner input needed)

1. Market-cap band: $300M–$2B, $2B–$10B, or both?
2. Cluster definition: ≥2 or ≥3 distinct insiders? Window: 30/60/90 days? Minimum
   aggregate dollar amount?
3. Down-weight or exclude 10b5-1 scheduled buys? (recommendation: down-weight)
4. Exclude financials/REITs? Pre-revenue biotech in or out?
5. Capital per trade, max book risk, and preferred structure (LEAPS calls / spreads /
   PMCC)?
6. Max DTE and target holding period?
7. Automation level: weekly scan → shortlist → human picks, or fully automated
   (paper-trade) recommendations?
8. Backtest the edge first (10+ yrs of Form 4 history, free), or go straight to a live
   screen?
---

## 8. VALIDATED RESULTS — high-conviction stack (run 2026-12-25, local caches 2021-01→2025-12)

**Config:** >=3 distinct insiders, 62-trading-day cluster window (~90 calendar days),
cluster value >= $100k, engine Tier-1/2 filters (routine-buy exclusion, conviction >=1.5x
own norm, days-to-cover >=2), MAX_DOLLAR_VOLUME ceiling REMOVED (it was a mega-cap
exclusion proxy for the old micro-cap tilt). Derivative tickers (.WS/.U/.RT) excluded.
Universe: 4,267 cached Form-4 candidate tickers; 1,902 produced base signals.

**Cumulative conviction layers and their measured effect (60d holds, trade-level):**

| Stage | n trades | win | mean | >15% | >20% | PF |
|---|---|---|---|---|---|---|
| S0 base | 5,986 | 40.3% | -2.1% | 25% | 22.7% | 0.81 |
| + no-10b5-1 (S1) | 5,977 | 40.2% | -2.2% | — | 22.7% | 0.81 |
| + exec title (S2) | 2,893 | 42.3% | -1.3% | — | 21.0% | 0.86 |
| + $25k buyer floor (S3) | 2,258 | 42.5% | -1.2% | — | 20.9% | 0.88 |
| + close>SMA50 (S4) | **1,034** | **60.2%** | **+3.2%** | **23.5%*** | **18.9%** | **1.55** |

*Decomposition (60d): trend-only 54.9%/+1.6%/PF 1.19 (n=2,817); trend+exec 59.5%/+2.7%
(PF 1.41); trend+floor 55.4%/+2.0% (PF 1.23); trend w/o exec 53.6%/+2.0% (PF 1.26).
Every layer contributes incrementally; **the trend filter is the decisive one** —
cluster buys BELOW the 50-day SMA are the losers (falling knives), above it the winners.
10b5-1 exclusion is nearly a no-op on this feed (only 0.2% of buys carry the flag);
kept because it is free and directionally right.

**S4 return distribution (60d):** p10 -20%, p25 -4.4%, median +2.3%, p75 +13.9%,
p90 +29.8%, max +166%. Right tail preserved: ~1 in 4 trades still clears +15%,
~1 in 5 clears +20% — the raw material for beating mid-cap IV fees, while the mean
trade is no longer a loser. (Stock-level; option P&L additionally needs the per-name
IV breakeven check at feed time.)

**Feed:** `backtest/build_signal_feed.py` -> `results/feeds/feed_<date>.{csv,md}` —
latest qualifying cluster per ticker within the window (default 90 days of cached
data), enriched with buyer detail (titles, $, plan-free counts), price context
(SMA50 distance, 52w position), DTC, and observable forward returns. Runs fully
locally. Cache currently ends 2025-12-31; re-run when fresh Form 4 data lands.

**Deferred / next:**
- $300M-$2B market-cap band at signal date: `backtest/marketcap.py` (EDGAR shares
  outstanding, free, no quota impact) is written but PAUSED per owner instruction —
  no API pulls from this machine while another machine owns the quota.
- Feed currently includes large names (MSTR, OWL...) and preferred/share-class
  tickers; the mcap band + common-stock filter will trim these.
- Sweeps worth running once the band lands: trend variants (SMA20/200, slope),
  cluster window (62 vs 90 trading days), buyer floor ($25k vs $50k), min cluster $
  ($100k vs $250k), exec-role strictness.
- Per-name IV check: yfinance chain -> ATM call breakeven move at target DTE vs the
  historical post-cluster move distribution; require the breakeven to be beatable.

---

## 9. RESULTS LOG — sweep, options viability, audits (2026-12-25)

### 9a. Parameter sweep (270 variants: window 40/62/90td x buyer floor $10k/$25k/$50k
x cluster $ $100k/$250k/$500k x exec any/strict x trend none/SMA20/SMA50/SMA200/slope)

- **Trend filter is the load-bearing wall**: the bottom-5 variants are ALL trend=none
  (win ~40%, mean -1.8..-2.6%, PF ~0.75). Every positive variant needs a trend gate.
- **Best-scored variants**: 90-trading-day window (~126 cal days) + close>SMA200:
  mean +4.6%, PF ~2.0, >20% moves 22.5%, but n~550-700 (vs 1,034) and win ~56-57%.
- **Baseline (owner spec: 62td ~ 90 cal days, $25k floor, any-exec, close>SMA50)**:
  n=1,034, win 60.2%, median +2.3%, PF 1.55 — best win rate & median of the grid.
- Trade-off: baseline = higher win rate/median; w90+t200 = fatter tail/higher mean.
  For options (which need large moves) the w90+t200 profile is tempting but widens the
  window beyond the 90-day spec. Feed stays on the validated baseline until owner picks.
- Reproducibility check: sweep baseline row reproduces the main run exactly (n=1034,
  win 60.2%, mean +3.16%). Deterministic pipeline confirmed.

### 9b. Options viability (Black-Scholes sim on S4 trades, cached paths, no API)

ATM calls bought at entry (strike=entry price), IV = k x RV20 (k=1.0/1.25/1.5 sweep),
marked at the stock trade's exit with remaining time value, r=4%, constant IV.

| Hold | k | n | opt mean | opt win | >2x | <-80% | EV/$1 | avg prem % |
|---|---|---|---|---|---|---|---|---|
| 30td | 1.25 | 1,178 | +15.8% | 45.8% | 13.2% | 11.2% | +0.158 | 12.7% |
| 60td | 1.25 | 1,034 | +14.3% | 51.9% | 7.3% | 6.3% | +0.143 | 18.9% |
| 60td | 1.50 | 1,034 | +8.8% | 50.1% | 5.9% | 5.9% | +0.088 | 22.0% |
| 90td | 1.25 | 1,024 | +12.3% | 54.0% | 6.0% | 5.5% | +0.123 | 23.2% |

**VERDICT: VIABLE.** Even paying a 50% IV premium over realized vol, ATM calls on the
S4 stack have positive EV (+9..+16 cents per dollar). Profile is textbook convexity:
~half win small, ~6-13% double or better, losers capped at -100% of premium. Book view
($1k/trade, 60td): +$142/trade average, best +$11.8k, worst -$1k.
Context: these names are HIGH-vol (RV20 median 63%, p90 154%) — a 60d ATM call costs
~19% of spot. The edge comes from the move distribution (30% of trades move >10%,
23% >15%) + convexity, NOT from cheap premium.
Limitations: constant-IV marking (no crush model); NO option bid/ask spread costs
(small/mid-cap spreads are wide — real fills worse than mid; use limit orders at mid,
liquid strikes only); trade-level EV ignores concurrency/correlation.

### 9c. Audits (double-check findings)

1. **Routine-classification lookahead (inherited)**: full-history classification flags
   26.6% of buys routine vs 17.5% causal (9.06% disagreement). Causal re-run of the
   FULL universe: S4 = win 59.7%, mean +3.13%, PF 1.54 vs inherited 60.2%/+3.2%/1.55 —
   **edge unchanged; the lookahead was not carrying it.** (causal_check.py)
2. **Trade-log convention**: rows are attached to the ENTRY row; `date` = entry day,
   signal day = prior trading day. Entry = next open after signal (spot-checked vs
   price cache, returns reconcile to the cent). No same-day-fill lookahead.
3. **Options sim RV window**: initially included the entry day's close (unknown at
   entry open); fixed to end at the signal day. Verdict unchanged.
4. **Coverage**: days-to-cover present on 98.9% of signal days (NaN passes filter);
   dollar volume 100%.
5. **Dispersion**: S4 entries per year 176/260/294/134/170 (2021-2025) — no
   single-year dominance. Anomaly cap (500%) never bound (max trade +166%).
6. **Delist/halt exposure**: ~23% of sampled price caches end before 2025-06
   (delisted/halted/derivative names); backtester exits them at the last bar —
   realistic for delistings, mildly distorting for stale caches. The mcap band
   (pending) will trim the worst.
7. **10b5-1 flag sparsity**: only 0.2% of cached buys carry the flag — the exclusion
   layer is nearly inert; kept as free insurance, not a real filter on this feed.

---

## 10. FEED STACK SWITCH + MCAP BAND (owner decisions, 2026-12-25)

Owner picked: **(1)** pull the EDGAR mcap band, **(2)** switch the feed to w90+t200.

### 10a. Feed stack (now live in backtest/build_signal_feed.py)
w90+t200: >=3 distinct non-10b5-1 buyers in 90 TRADING days (~126 cal days —
wider than the original 90-calendar-day spec by owner choice) | plan-free cluster
>= $100k | top-exec title | >=3 buyers each >= $25k | close > 200-day SMA |
**mcap at signal date in $300M-$2B** (EDGAR dei:EntityCommonStockSharesOutstanding,
historical — no lookahead). Source: results/sweep/combined_w90.parquet.

### 10b. Band results (w90+t200 stack, 60d holds, 2021-2025)
| treatment | n | win | mean | >20% | PF |
|---|---|---|---|---|---|
| unband | 577 | 57.4% | +4.74% | 22.2% | 2.10 |
| **$300M-$2B band** | **165** | **53.3%** | **+3.92%** | **21.2%** | **1.84** |
| <$300M bucket | 100 | 58.0% | +8.29% | 32.0% | 2.83 |
| $300M-1B | 117 | 57.3% | +3.61% | 22.2% | 1.79 |
| $1B-2B | 56 | 51.8% | +2.84% | 14.3% | 1.69 |
| >$2B | 126 | 57.9% | +2.72% | 8.7% | 2.10 |
| unknown mcap | 199 | 60.3% | +4.28% | 23.6% | 1.89 |

- The band is RIGHT for options: >$2B names almost never move enough (>20% in only
  8.7% of trades) to beat IV fees.
- BUT the <$300M bucket is statistically the strongest (mean +8.3%, PF 2.83) — the
  band sacrifices the fattest tail. Micro-cap options liquidity (spreads, OI) is the
  counterargument; the viability sim priced at mid, so that edge is partly illusory.
  OPEN DECISION for owner: consider a sub-$300M "satellite" track with strict
  liquidity rules (strike OI >= 100, spread <= 8%).
- Unknown-mcap rows (20-F filers / no dei tag; ~29% of rows) are listed in the feed
  appendix, never silently dropped.

### 10c. Common-stock dedupe
Preferred / when-issued / warrant tickers share the issuer's EDGAR CIK with the
common stock and are longer: SIGIP->SIGI, MBINN->MBIN, STRC->MSTR, ONMDW->ONMD.
Rule: keep shortest ticker per CIK (backtest/marketcap.py:common_stock_filter),
applied to both the stats and the feed. Dropped names are logged in the feed header.

### 10d. Options viability RE-validated on the band stack
(backtest/options_sim_w90_band.py; same BS method, IV = k x RV20, constant-IV marking)

| hold | k | n | opt mean | win | >2x | <-80% | EV/$1 | prem % |
|---|---|---|---|---|---|---|---|---|
| 60td | 1.25 | 165 | +9.2% | 40.0% | 7.3% | 7.9% | +0.092 | 16.4% |
| 60td | 1.50 | 165 | +3.7% | 39.4% | 6.7% | 6.1% | +0.037 | 19.4% |
| 90td | 1.25 | 160 | +8.6% | 42.5% | 6.2% | 3.7% | +0.086 | 20.4% |
| 30td | 1.25 | 191 | +5.8% | 38.7% | 12.6% | 17.3% | +0.058 | 11.0% |

VERDICT on the feed stack: **viable but thin**. EV stays positive across k at 60/90d
holds (book view: +$92/trade at k=1.25, 60d), but weaker than the unband stack
(+14.3¢/$) because the band excludes the micro-cap tail. Profile is lottery-shaped:
~40% win, negative median, 7% double — size assuming any position goes to zero.
30d holds remain marginal (negative at rich IV). Same caveats: constant-IV marking,
mid-price fills, no spread costs.

### 10e. Feed as of 2025-12-31 (last cached data)
17 in-band names (+25 out-of-band, +3 unknown, 2 duplicates dropped).
Top by plan-free cluster value: KODK ($277M cluster — Executive Chairman/CEO $18M),
SI, SHEN, ABAT, BY, NUVB, SMRT, OBK, MBIN, ADTN, GLRE, MATV, EVLV, CIVB, NBBK, PRSU.
Re-run when fresh Form 4 data lands (caches end 2025-12-31).

### 10f. SATELLITE track (owner-approved 2026-12-25): sub-$300M + liquidity floor
Same w90+t200 core stack; **market cap < $300M at signal AND 20d avg dollar
volume >= $1M/day**. The $1M floor is data-set (sub-$300M stack rows: p50 DV
$0.79M/day) — it kills warrants (ONMDW $2k/day) and dead micro-caps (AYTU
$0.2M/day) while keeping 33/60 sub-$300M tickers. Feeds are SEPARATE files:
feed_<tag>_band.* and feed_<tag>_satellite.*.

Stock-level (60d holds, 2021-2025): **n=50, win 64.0%, mean +8.31%, med +3.37%,
>20% 28.0%, PF 3.67** — the DV floor IMPROVED the raw <300M bucket (PF 2.83).

Options sim (satellite trades, IV=k x RV20):

| hold | k | n | opt mean | win | >2x | <-80% | EV/$1 | prem % |
|---|---|---|---|---|---|---|---|---|
| 60td | 1.25 | 50 | +12.6% | 58.0% | 2.0% | 2.0% | +0.126 | 23.7% |
| 60td | 1.50 | 50 | +8.8% | 56.0% | 2.0% | 2.0% | +0.088 | — |
| 90td | 1.25 | 49 | +12.8% | 59.2% | 2.0% | 0.0% | +0.128 | 29.2% |
| 30td | 1.25 | 56 | +10.2% | 53.6% | 10.7% | 8.9% | +0.102 | 16.2% |

**Satellite dominates the band track on options EV** (+12.6c/$ vs +9.2c/$ at
k=1.25/60d), with a smoother profile (58% win vs 40%, positive median, only 2%
big losers vs 8%) — at the cost of: n=50 (~10/yr), premium cost 24-29% of spot
(RV median ~58%... these are high-vol names), and REAL-WORLD spread risk the
sim (mid-price fills) understates more here than anywhere. Satellite feed as of
2025-12-31: 3 names (RLMD, SPWH, FOSL). RLMD note: +324% above SMA200 — the
trend gate passed via a huge run; the "deep value entry" premise is compromised
on that one; manual review should weigh it.

### 10g. EDGAR coverage gaps (disclosed, not chased)
- ~100 stack tickers have NO CIK mapping (EDGAR's company_tickers.json is a
  CURRENT snapshot; delisted/renamed 2021-2025 names dropped out) or are
  non-common-stock (warrants/preferred/rights).
- 21 CIKs map but their dei concept 404s persistently (retried; FCNCA, GEF,
  PIII, TKO, GSAT, ZETA, HYPR, PGY, MSTR...). Some could be in-band mid-caps;
  they sit in the unknown-mcap bucket (n=199, win 60.3%, mean +4.28% — reported
  in §10b) and in the feed appendices. Fallback if ever needed: manual 10-K
  cover-page share counts for the handful that matter.

### 10h. SMA200 deviation cap (owner-approved 2026-12-25)
RLMD (+324% over SMA200) exposed the gap: the t200 gate passes on completed
runups, not just stabilization. Cap added to the shared stack mask:
**close <= 3x the 200-day SMA (deviation <= +200%)**. Both feeds inherit it.

Validation (60d holds, stack deviation distribution: p50 +11%, p90 +49%,
p99 +141%, max +388% — the cap only touches the extreme tail):

| cap | unband μ/PF | band μ/PF | satellite μ/PF |
|---|---|---|---|
| none | +4.74% / 2.10 | +3.92% / 1.84 | +8.31% / 3.67 |
| +300% | +4.71% / 2.08 | +3.82% / 1.80 | +7.79% / 3.40 |
| +250% | +4.74% / 2.09 | +3.87% / 1.82 | +7.95% / 3.40 |
| **+200%** | +4.54% / 2.04 | **+3.99% / 1.86** | +5.69% / 2.61 |
| +150% | +4.53% / 2.05 | +3.37% / 1.73 | +8.79% / 3.79 |
| +100% | +3.93% / 1.92 | +3.12% / 1.68 | +4.08% / 2.32 |

Chosen **+200%**: band (main track, n=164) improves, unband flat, principled
round number. Satellite non-monotonicity (+150% > +200%) is small-sample noise
(n≈44); accepted the satellite cost honestly: the 6 dropped satellite trades
averaged +27.5% stock — momentum continuation on runups, a different thesis
than deep-value turnaround. Satellite options EV fell +12.6 → +6.6c/$ (60d,
k=1.25); band rose +9.2 → +9.5c/$ (book +$95/trade).

Feeds after cap: band 17 names (unchanged — no band name exceeded +200%);
satellite 2 names (SPWH, FOSL; RLMD dropped). sma200_dist_pct column now lives
in results/sweep/combined_w90.parquet (backtest/add_sma_dev.py, idempotent).
