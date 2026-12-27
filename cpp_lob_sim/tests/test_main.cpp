//
// Sanity-check unit tests (no external framework; CTest runs this binary).
//
// Covers the four required checks:
//   1. No crossed book after every update.
//   2. Latency enforcement: a Cancel sent at t does NOT block a PublicTrade
//      arriving at t + latency/2.
//   3. Queue priority: a trade smaller than queue_ahead produces zero fill
//      and decrements queue_ahead properly.
//   4. Accounting conservation: on a flat-inventory run,
//      realized_cash - fees == sum(trade_pnl).
// Plus basic book behavior and obi checks.

#include <cmath>
#include <cstdio>
#include <map>
#include <string>
#include <vector>

#include "accounting.h"
#include "avellaneda_stoikov.h"
#include "exchange_sim.h"
#include "order_book.h"
#include "symmetric_quoter.h"
#include "toxicity_aware_as.h"

using namespace lobmm;

static int g_failures = 0;
static const char* g_test = "";

#define CHECK(cond)                                                          \
  do {                                                                       \
    if (!(cond)) {                                                           \
      std::printf("FAIL [%s] %s:%d: %s\n", g_test, __FILE__, __LINE__, #cond); \
      ++g_failures;                                                          \
    }                                                                        \
  } while (0)

#define CHECK_EQ(a, b)                                                        \
  do {                                                                       \
    const auto va_ = (a);                                                    \
    const auto vb_ = (b);                                                    \
    if (!(va_ == vb_)) {                                                     \
      std::printf("FAIL [%s] %s:%d: %s != %s (%lld vs %lld)\n", g_test,      \
                  __FILE__, __LINE__, #a, #b,                                \
                  static_cast<long long>(va_), static_cast<long long>(vb_)); \
      ++g_failures;                                                          \
    }                                                                        \
  } while (0)

// ---------------------------------------------------------------------------
// Test 1: no crossed book after every update (randomized, deterministic LCG).
// ---------------------------------------------------------------------------
static void test_no_crossed_book() {
  g_test = "no_crossed_book";
  OrderBook book;
  // Brute-force reference book.
  std::map<int64_t, int64_t> ref_bids, ref_asks;

  uint64_t state = 12345;
  auto next = [&state]() {
    state = state * 6364136223846793005ULL + 1442695040888963407ULL;
    return (state >> 33);
  };

  for (int i = 0; i < 50000; ++i) {
    const uint8_t side = (next() & 1);
    // Bids strictly below asks: bid prices in [9000, 9900], ask in [10100, 11000].
    const int64_t price =
        (side == kSideBid) ? 9000 + static_cast<int64_t>(next() % 901)
                           : 10100 + static_cast<int64_t>(next() % 901);
    const int64_t qty = static_cast<int64_t>(next() % 101);  // 0 => remove

    book.apply_delta(side, price, qty);
    auto& ref = (side == kSideBid) ? ref_bids : ref_asks;
    if (qty == 0) {
      ref.erase(price);
    } else {
      ref[price] = qty;
    }

    // Invariant: never crossed.
    const int64_t bb = book.best_bid();
    const int64_t ba = book.best_ask();
    if (bb != kNoPrice && ba != kNoPrice) {
      CHECK(bb < ba);
    }
    // Agreement with reference on best prices and quantities.
    if (ref_bids.empty()) {
      CHECK_EQ(bb, kNoPrice);
    } else {
      CHECK_EQ(bb, ref_bids.rbegin()->first);
      CHECK_EQ(book.qty_at(kSideBid, bb), ref_bids.rbegin()->second);
    }
    if (ref_asks.empty()) {
      CHECK_EQ(ba, kNoPrice);
    } else {
      CHECK_EQ(ba, ref_asks.begin()->first);
      CHECK_EQ(book.qty_at(kSideAsk, ba), ref_asks.begin()->second);
    }
  }
  std::printf("ok   [%s]\n", g_test);
}

// ---------------------------------------------------------------------------
// Test 2: latency enforcement.
// ---------------------------------------------------------------------------
static void test_latency_enforcement() {
  g_test = "latency_enforcement";
  const int64_t latency = 1000;  // ns
  OrderBook book;
  // Empty ask level at 100 => our order gets queue_ahead = 0.
  std::vector<FillReport> fills;
  ExchangeSim ex(latency, QueueMode::Conservative,
                 [&fills](const FillReport& f) { fills.push_back(f); });
  ex.attach(&book);

  ex.place(0, kSideAsk, 100, 10, /*order_id=*/1);  // arrives at t=1000
  ex.activate(1000);                               // now resting
  CHECK_EQ(ex.resting_count(), 1u);

  // Cancel sent at t=1000; it would arrive at t=2000.
  ex.cancel(1000, 1);

  // A trade at t=1500 (= t + latency/2) arrives BEFORE the cancel:
  // the resting order must NOT be protected.
  ex.activate(1500);
  ex.on_trade(1500, kSideBid, 100, 5);  // buyer taker hits our ask
  CHECK_EQ(fills.size(), 1u);
  if (!fills.empty()) {
    CHECK_EQ(fills[0].qty_lot, 5);
    CHECK_EQ(fills[0].order_id, 1);
  }

  // Remaining 5 lots still resting (partial fill). Cancel activates at 2000.
  ex.activate(2000);
  CHECK_EQ(ex.resting_count(), 0u);
  ex.on_trade(2500, kSideBid, 100, 5);
  CHECK_EQ(fills.size(), 1u);  // no further fills: order was cancelled

  // Also: a cancel issued BEFORE the order activates strikes it entirely.
  ex.place(0, kSideAsk, 101, 10, /*order_id=*/2);  // arrives at 1000
  ex.cancel(0, 2);                                 // arrives at 1000 too
  ex.activate(1000);
  CHECK_EQ(ex.resting_count(), 0u);
  std::printf("ok   [%s]\n", g_test);
}

// ---------------------------------------------------------------------------
// Test 3: queue priority / conservative FIFO fill rule.
// ---------------------------------------------------------------------------
static void test_queue_priority() {
  g_test = "queue_priority";
  OrderBook book;
  book.apply_delta(kSideAsk, 100, 10);  // 10 lots ahead of us at 100

  std::vector<FillReport> fills;
  ExchangeSim ex(0, QueueMode::Conservative,
                 [&fills](const FillReport& f) { fills.push_back(f); });
  ex.attach(&book);

  ex.place(0, kSideAsk, 100, 20, 1);  // latency 0 => active immediately
  ex.activate(0);
  CHECK_EQ(ex.queue_ahead_of(1), 10);

  // Trade smaller than queue_ahead: zero fill, queue_ahead decrements.
  ex.on_trade(1, kSideBid, 100, 4);
  CHECK_EQ(fills.size(), 0u);
  CHECK_EQ(ex.queue_ahead_of(1), 6);

  // Trade exactly equal to remaining queue_ahead: still zero fill.
  ex.on_trade(2, kSideBid, 100, 6);
  CHECK_EQ(fills.size(), 0u);
  CHECK_EQ(ex.queue_ahead_of(1), 0);

  // Now queue_ahead == 0: a trade of 5 fills 5.
  ex.on_trade(3, kSideBid, 100, 5);
  CHECK_EQ(fills.size(), 1u);
  if (!fills.empty()) CHECK_EQ(fills[0].qty_lot, 5);
  CHECK_EQ(ex.queue_ahead_of(1), 0);

  // Order had 20 lots, 5 filled => 15 remain resting.
  CHECK_EQ(ex.resting_count(), 1u);

  // A trade bigger than the order's remaining size must not over-fill it.
  // Order 1 has 15 lots left, queue_ahead 0; a 100-lot trade fills at most 15.
  fills.clear();
  ex.on_trade(4, kSideBid, 100, 100);
  CHECK_EQ(fills.size(), 1u);
  if (!fills.empty()) CHECK_EQ(fills[0].qty_lot, 15);
  CHECK_EQ(ex.resting_count(), 0u);  // fully consumed
  std::printf("ok   [%s]\n", g_test);
}

// ---------------------------------------------------------------------------
// Test 4: accounting conservation on a flat-inventory run.
// ---------------------------------------------------------------------------
static void test_accounting_conservation() {
  g_test = "accounting_conservation";
  for (const int64_t fee_bps : {0, 5, -2, 10}) {
    Ledger led;
    led.fee_bps = fee_bps;
    // Flat-inventory fill sequence: equal buy and sell quantities.
    led.record_fill(kSideBid, 100, 3);   // buy 3 @ 100
    led.record_fill(kSideAsk, 101, 3);   // sell 3 @ 101
    led.record_fill(kSideBid, 99, 2);    // buy 2 @ 99
    led.record_fill(kSideAsk, 100, 2);   // sell 2 @ 100
    CHECK_EQ(led.inventory_lots, 0);

    int64_t sum_pnl = 0;
    for (int64_t p : led.fill_pnl_units) sum_pnl += p;
    CHECK_EQ(led.gross_cash_units - led.fee_units, sum_pnl);

    // Gross cash: -3*100 + 3*101 - 2*99 + 2*100 = -300 + 303 - 198 + 200 = 5
    CHECK_EQ(led.gross_cash_units, 5);
    // Fees: units*bps/10000 per fill, truncated toward zero.
    int64_t expect_fees = 0;
    for (int64_t units : {300, 303, 198, 200}) {
      expect_fees += units * fee_bps / 10000;
    }
    CHECK_EQ(led.fee_units, expect_fees);
    CHECK_EQ(led.realized_units(), 5 - expect_fees);
  }
  std::printf("ok   [%s]\n", g_test);
}

// ---------------------------------------------------------------------------
// Extra: basic book behavior + obi.
// ---------------------------------------------------------------------------
static void test_book_basics() {
  g_test = "book_basics";
  OrderBook book;
  book.apply_delta(kSideBid, 100, 10);
  book.apply_delta(kSideBid, 101, 5);
  book.apply_delta(kSideAsk, 102, 20);
  book.apply_delta(kSideAsk, 103, 7);

  CHECK_EQ(book.best_bid(), 101);
  CHECK_EQ(book.best_ask(), 102);
  CHECK_EQ(book.mid_tick(), 101);  // 101 + (102-101)/2
  CHECK_EQ(book.spread_tick(), 1);
  CHECK_EQ(book.qty_at(kSideBid, 100), 10);

  // Level update and removal.
  book.apply_delta(kSideBid, 101, 8);
  CHECK_EQ(book.qty_at(kSideBid, 101), 8);
  book.apply_delta(kSideBid, 101, 0);
  CHECK_EQ(book.best_bid(), 100);
  CHECK_EQ(book.qty_at(kSideBid, 101), 0);

  // Trade reduces a level; level removed when exhausted.
  book.apply_trade(kSideAsk, 102, 25);
  CHECK_EQ(book.best_ask(), 103);

  // OBI: bids top = [100:10], asks top = [103:7] => (10-7)/17.
  const double obi = book.obi(20);
  CHECK(obi > 0.17 && obi < 0.18);

  // Clear.
  book.clear();
  CHECK_EQ(book.best_bid(), kNoPrice);
  CHECK_EQ(book.best_ask(), kNoPrice);
  CHECK_EQ(book.mid_tick(), kNoPrice);
  std::printf("ok   [%s]\n", g_test);
}

// ---------------------------------------------------------------------------
// Extra: optimistic queue mode reduces queue_ahead on non-trade decreases.
// ---------------------------------------------------------------------------
static void test_optimistic_queue_mode() {
  g_test = "optimistic_queue_mode";
  OrderBook book;
  book.apply_delta(kSideAsk, 100, 10);

  std::vector<FillReport> fills;
  ExchangeSim ex(0, QueueMode::Optimistic,
                 [&fills](const FillReport& f) { fills.push_back(f); });
  ex.attach(&book);

  ex.place(0, kSideAsk, 100, 10, 1);
  ex.activate(0);
  CHECK_EQ(ex.queue_ahead_of(1), 10);

  // Someone else cancels 5 lots at our price (book delta, not a trade).
  const int64_t old_qty = book.apply_delta(kSideAsk, 100, 5);
  ex.on_book_delta(kSideAsk, 100, old_qty, 5);
  CHECK_EQ(ex.queue_ahead_of(1), 5);  // 10 * 5 / 10

  // Full level removal => queue_ahead 0 => next trade fills fully.
  const int64_t old2 = book.apply_delta(kSideAsk, 100, 0);
  ex.on_book_delta(kSideAsk, 100, old2, 0);
  CHECK_EQ(ex.queue_ahead_of(1), 0);
  ex.on_trade(1, kSideBid, 100, 3);
  CHECK_EQ(fills.size(), 1u);
  if (!fills.empty()) CHECK_EQ(fills[0].qty_lot, 3);
  std::printf("ok   [%s]\n", g_test);
}

// ---------------------------------------------------------------------------
// Avellaneda-Stoikov: reservation-price skew + sigma estimation.
// ---------------------------------------------------------------------------
static void test_avellaneda_stoikov() {
  g_test = "avellaneda_stoikov";

  // Part 1: gamma = 0 => quotes symmetric around mid at base half-spread.
  {
    AvellanedaStoikovConfig cfg;
    cfg.base_half_spread_ticks = 2;
    cfg.gamma = 0.0;
    AvellanedaStoikov strat(cfg);
    OrderBook book;
    book.apply_delta(kSideBid, 9999, 100);
    book.apply_delta(kSideAsk, 10001, 100);  // mid = 10_000 ticks = $100
    strat.on_book(book, 0);
    const auto actions = strat.take_actions();
    CHECK_EQ(actions.size(), 2u);
    int64_t bid_price = kNoPrice, ask_price = kNoPrice;
    for (const auto& a : actions) {
      CHECK_EQ(a.kind, OrderAction::Place);
      if (a.side == kSideBid) bid_price = a.price_tick;
      if (a.side == kSideAsk) ask_price = a.price_tick;
    }
    CHECK_EQ(bid_price, 9998);
    CHECK_EQ(ask_price, 10002);
  }

  // Part 2: inventory skews the reservation price (and quotes) down.
  // Compare flat vs long-inventory instances at the SAME timestamp so the
  // time_left spread effect cancels out.
  {
    AvellanedaStoikovConfig cfg;
    cfg.base_half_spread_ticks = 2;
    cfg.gamma = 0.01;
    cfg.sigma_fallback = 5.0;
    OrderBook book;
    book.apply_delta(kSideBid, 9999, 100);
    book.apply_delta(kSideAsk, 10001, 100);

    AvellanedaStoikov flat(cfg);
    flat.on_book(book, 0);
    auto a0 = flat.take_actions();
    int64_t flat_bid = kNoPrice;
    for (const auto& a : a0) {
      if (a.side == kSideBid) flat_bid = a.price_tick;
    }

    AvellanedaStoikov long_inv(cfg);
    long_inv.on_book(book, 0);
    long_inv.take_actions();
    // The bid order placed first has id 1; fill it => +20000 lots (0.02 BTC).
    long_inv.on_fill(FillReport{0, kSideBid, 10000, 20000, 0, 1});
    CHECK_EQ(long_inv.inventory_lots(), 20000);
    long_inv.on_book(book, 0);  // fill cleared the bid id => re-quote
    auto a1 = long_inv.take_actions();
    int64_t skew_bid = kNoPrice;
    for (const auto& a : a1) {
      if (a.side == kSideBid) skew_bid = a.price_tick;
    }
    CHECK(skew_bid != kNoPrice);
    // Skew = 0.02 BTC * 0.01 * 25 USD^2/s * 60 s = 0.30 USD = 30 ticks down;
    // spread is identical (same ts) => skewed bid must be lower.
    CHECK(skew_bid < flat_bid);
    CHECK(long_inv.reservation_usd() < 100.0);
  }

  // Part 3: sigma estimation. Alternating +/-1 USD mid moves sampled every
  // 1s over a 50-window should converge to sigma2 ~ 1 USD^2/s.
  {
    AvellanedaStoikovConfig cfg2;
    cfg2.tick_size = 0.01;
    cfg2.sigma_interval_ms = 1000;
    cfg2.sigma_window = 50;
    cfg2.gamma = 0.0;
    AvellanedaStoikov strat2(cfg2);
    OrderBook book2;
    int64_t mid_ticks = 10000;  // $100
    for (int i = 0; i < 60; ++i) {
      mid_ticks += (i % 2 == 0) ? 100 : -100;  // alternate +$1 / -$1
      book2.clear();  // fresh book each step: old levels would pin the mid
      book2.apply_delta(kSideBid, mid_ticks - 1, 10);
      book2.apply_delta(kSideAsk, mid_ticks + 1, 10);
      strat2.on_book(book2, static_cast<int64_t>(i + 1) * 1000'000'000LL);
      strat2.take_actions();
    }
    CHECK(strat2.sigma2_per_s() > 0.5 && strat2.sigma2_per_s() < 2.0);
    std::printf("ok   [%s] (sigma2=%.3f USD^2/s)\n", g_test,
                strat2.sigma2_per_s());
  }
}

// ---------------------------------------------------------------------------
// ToxicityAwareAS: OBI fair-value skew + TFI-based one-sided pull.
// ---------------------------------------------------------------------------
static void test_toxicity_aware_as() {
  g_test = "toxicity_aware_as";

  // Part 1: positive OBI (bid-heavy book) shifts BOTH quotes up vs baseline
  // AS with identical settings. gamma=0 isolates the OBI effect.
  {
    AvellanedaStoikovConfig base_cfg;
    base_cfg.tick_size = 0.01;
    base_cfg.base_half_spread_ticks = 2;
    base_cfg.gamma = 0.0;

    ToxicityAwareConfig tox_cfg;
    tox_cfg.obi_alpha = 0.5;
    tox_cfg.obi_levels = 5;
    tox_cfg.tfi_pull_threshold = 0.5;  // TFI = 0 here: no pull

    AvellanedaStoikov base(base_cfg);
    ToxicityAwareAS tox(base_cfg, tox_cfg);

    OrderBook book;
    // Spread 20 ticks ($0.20); bid-heavy => obi = (1000-100)/1100 ~ 0.818.
    book.apply_delta(kSideBid, 9990, 1000);
    book.apply_delta(kSideAsk, 10010, 100);
    // mid = 10000 ticks ($100); fair shift = 0.5 * 0.818 * $0.20 ~ $0.082
    // ~ +8 ticks.

    base.on_book(book, 0);
    tox.on_book(book, 0);

    auto quoted_prices = [](const std::vector<OrderAction>& actions) {
      int64_t bid = kNoPrice, ask = kNoPrice;
      for (const auto& a : actions) {
        if (a.kind != OrderAction::Place) continue;
        if (a.side == kSideBid) bid = a.price_tick;
        if (a.side == kSideAsk) ask = a.price_tick;
      }
      return std::pair<int64_t, int64_t>{bid, ask};
    };
    auto base_q = quoted_prices(base.take_actions());
    auto tox_q = quoted_prices(tox.take_actions());

    CHECK_EQ(base_q.first, 9998);   // mid - 2 ticks
    CHECK_EQ(base_q.second, 10002); // mid + 2 ticks
    CHECK(tox_q.first > base_q.first);
    CHECK(tox_q.second > base_q.second);
    // Spread preserved: both quotes shift by the same amount.
    CHECK_EQ(tox_q.second - tox_q.first, base_q.second - base_q.first);
    // Expected shift ~ +8 ticks (0.5 * 900/1100 * 20).
    const int64_t shift = tox_q.first - base_q.first;
    CHECK(shift >= 7 && shift <= 9);
  }

  // Part 2: extreme positive TFI pulls ONLY the ask; bid stays active.
  // spread_scale=0 isolates the pull from spread widening.
  {
    AvellanedaStoikovConfig cfg;
    cfg.tick_size = 0.01;
    cfg.base_half_spread_ticks = 2;
    cfg.gamma = 0.0;
    ToxicityAwareConfig tox_cfg;
    tox_cfg.obi_alpha = 0.0;  // no OBI skew in this part
    tox_cfg.spread_scale = 0.0;
    tox_cfg.tfi_pull_threshold = 0.5;
    ToxicityAwareAS strat(cfg, tox_cfg);

    OrderBook book;
    book.apply_delta(kSideBid, 9999, 100);
    book.apply_delta(kSideAsk, 10001, 100);

    strat.on_book(book, 0);
    strat.take_actions();
    const int64_t bid_id = strat.bid_order_id();
    const int64_t ask_id = strat.ask_order_id();
    CHECK(bid_id > 0);
    CHECK(ask_id > 0);

    // Heavy aggressive buying within the window => TFI = +1 > 0.5.
    strat.on_trade(1000, kSideBid, 10000, 500);
    strat.on_trade(2000, kSideBid, 10000, 500);
    CHECK(strat.tfi() > 0.99);

    strat.on_book(book, 3000);
    const auto actions = strat.take_actions();
    CHECK_EQ(strat.ask_order_id(), -1);       // ask pulled
    CHECK_EQ(strat.bid_order_id(), bid_id);   // bid untouched, still active
    bool cancelled_ask = false;
    bool placed_ask = false;
    for (const auto& a : actions) {
      if (a.kind == OrderAction::Cancel && a.order_id == ask_id) {
        cancelled_ask = true;
      }
      if (a.kind == OrderAction::Place && a.side == kSideAsk) {
        placed_ask = true;
      }
    }
    CHECK(cancelled_ask);
    CHECK(!placed_ask);

    // Negative extreme: heavy selling pulls the bid, ask stays.
    ToxicityAwareAS strat2(cfg, tox_cfg);
    strat2.on_book(book, 0);
    strat2.take_actions();
    const int64_t ask_id2 = strat2.ask_order_id();
    strat2.on_trade(1000, kSideAsk, 10000, 500);
    strat2.on_trade(2000, kSideAsk, 10000, 500);
    CHECK(strat2.tfi() < -0.99);
    strat2.on_book(book, 3000);
    strat2.take_actions();
    CHECK_EQ(strat2.bid_order_id(), -1);      // bid pulled
    CHECK_EQ(strat2.ask_order_id(), ask_id2); // ask untouched
  }

  // Part 3: TFI normalization + window expiry.
  {
    AvellanedaStoikovConfig cfg;
    cfg.tick_size = 0.01;
    ToxicityAwareConfig tox_cfg;
    tox_cfg.tfi_window_ms = 1000;
    ToxicityAwareAS strat(cfg, tox_cfg);

    // 300 buy vs 100 sell => TFI = 200/400 = 0.5.
    strat.on_trade(0, kSideBid, 10000, 300);
    strat.on_trade(10'000'000, kSideAsk, 10000, 100);  // 10 ms
    CHECK(std::fabs(strat.tfi() - 0.5) < 1e-9);

    // At t=1500ms the t=0 and t=10ms trades are outside the 1000ms window;
    // only the new sell remains => TFI = -1.
    strat.on_trade(1'500'000'000, kSideAsk, 10000, 100);
    CHECK(strat.tfi() < -0.99);

    // Empty window => TFI 0.
    ToxicityAwareAS strat_fresh(cfg, tox_cfg);
    CHECK_EQ(strat_fresh.tfi(), 0.0);
  }
  std::printf("ok   [%s]\n", g_test);
}

int main() {
  test_no_crossed_book();
  test_latency_enforcement();
  test_queue_priority();
  test_accounting_conservation();
  test_book_basics();
  test_optimistic_queue_mode();
  test_avellaneda_stoikov();
  test_toxicity_aware_as();

  if (g_failures == 0) {
    std::printf("\nAll tests passed.\n");
    return 0;
  }
  std::printf("\n%d check(s) failed.\n", g_failures);
  return 1;
}
