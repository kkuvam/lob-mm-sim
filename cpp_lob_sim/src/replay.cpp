#include "replay.h"

#include <chrono>
#include <filesystem>
#include <fstream>
#include <cstring>
#include <memory>

#include "avellaneda_stoikov.h"
#include "symmetric_quoter.h"
#include "toxicity_aware_as.h"

namespace lobmm {
namespace fs = std::filesystem;

namespace {

// Read one RawEvent from a 26-byte buffer chunk (fields are memcpy'd to
// avoid unaligned-access UB on the packed layout).
bool read_event(const char* buf, RawEvent& ev) {
  std::memcpy(&ev.ts_ns, buf, 8);
  ev.type = static_cast<uint8_t>(buf[8]);
  ev.side = static_cast<uint8_t>(buf[9]);
  std::memcpy(&ev.price_tick, buf + 10, 8);
  std::memcpy(&ev.qty_lot, buf + 18, 8);
  return true;
}

}  // namespace

ReplayResult run_replay(const ReplayConfig& cfg, std::ostream& log) {
  std::ifstream in(cfg.events_path, std::ios::binary);
  if (!in) {
    log << "error: cannot open events file: " << cfg.events_path << "\n";
    return {};
  }

  OrderBook book;
  MetricsLogger metrics(cfg.tick_size, cfg.lot_size);

  std::unique_ptr<Strategy> strategy_impl;
  if (cfg.strategy_kind == StrategyKind::AvellanedaStoikov) {
    strategy_impl = std::make_unique<AvellanedaStoikov>(cfg.as_config);
  } else if (cfg.strategy_kind == StrategyKind::ToxicityAwareAS) {
    strategy_impl =
        std::make_unique<ToxicityAwareAS>(cfg.as_config, cfg.tox_config);
  } else {
    strategy_impl = std::make_unique<SymmetricQuoter>(cfg.quoter);
  }
  Strategy* strategy = strategy_impl.get();

  ExchangeSim exchange(cfg.order_latency_ns, cfg.queue_mode,
                       [strategy, &metrics](const FillReport& f) {
                         strategy->on_fill(f);
                         metrics.record_fill(
                             FillRecord{f.ts_ns, f.side, f.price_tick, f.qty_lot,
                                        strategy->inventory_lots()});
                       });
  exchange.attach(&book);

  ReplayResult result;
  uint64_t total_events = 0;
  const auto wall_start = std::chrono::steady_clock::now();

  // Rolling read buffer: events (26B) may straddle chunk boundaries, so keep
  // the remainder and carry it into the next read.
  const size_t CAP = 1 << 20;
  std::vector<char> buf(CAP);
  size_t have = 0;
  while (true) {
    if (have == buf.size()) {
      buf.resize(buf.size() * 2);  // remainder is < 26B; growth guarantees room
    }
    in.read(buf.data() + have, static_cast<std::streamsize>(buf.size() - have));
    const std::streamsize got = in.gcount();
    have += static_cast<size_t>(got);
    if (got == 0 && !in.eof() && !in.bad()) break;  // no progress: stop

    size_t off = 0;
    for (; off + sizeof(RawEvent) <= have; off += sizeof(RawEvent)) {
      const auto ev_start = std::chrono::steady_clock::now();
      RawEvent ev;
      read_event(buf.data() + off, ev);
      const int64_t now = ev.ts_ns;

      // 1. Activate orders/cancels whose arrival time has come.
      exchange.activate(now);

      // 2. Apply the market event.
      if (ev.type == kEventBook) {
        if (ev.price_tick == kClearBook) {
          book.clear();
          exchange.on_book_cleared();
        } else {
          const int64_t old_qty = book.apply_delta(ev.side, ev.price_tick, ev.qty_lot);
          exchange.on_book_delta(ev.side, ev.price_tick, old_qty, ev.qty_lot);
        }
        strategy->on_book(book, now);
      } else {  // kEventTrade
        // A buyer taker (side=kSideBid) consumes the ASK side, and vice versa.
        const uint8_t hit_side =
            (ev.side == kSideBid) ? kSideAsk : kSideBid;
        book.apply_trade(hit_side, ev.price_tick, ev.qty_lot);
        exchange.on_trade(now, ev.side, ev.price_tick, ev.qty_lot);
        strategy->on_trade(now, ev.side, ev.price_tick, ev.qty_lot);
        strategy->on_book(book, now);  // trades move the mid: re-quote
      }

      // 3. Enqueue strategy actions (they land at now + latency inside the
      //    exchange; the replay clock never sees them before then).
      for (const OrderAction& a : strategy->take_actions()) {
        if (a.kind == OrderAction::Place) {
          exchange.place(now, a.side, a.price_tick, a.qty_lot, a.order_id);
        } else {
          exchange.cancel(now, a.order_id);
        }
      }

      // 4. Metrics.
      metrics.record_mid(now, book.mid_tick());
      metrics.record_inventory(strategy->inventory_lots());
      const auto ev_end = std::chrono::steady_clock::now();
      metrics.record_latency_ns(
          std::chrono::duration_cast<std::chrono::nanoseconds>(ev_end - ev_start).count());

      ++total_events;
    }

    if (off > 0) {
      // Carry the sub-event remainder into the next read.
      std::memmove(buf.data(), buf.data() + off, have - off);
      have -= off;
    }
    if (in.eof() || in.bad()) break;
  }

  const auto wall_end = std::chrono::steady_clock::now();
  const double wall_s =
      std::chrono::duration<double>(wall_end - wall_start).count();

  result.fills = metrics.fills().size();
  result.final_inventory_lots = strategy->inventory_lots();
  result.final_mid_tick = book.mid_tick();

  BenchSummary& s = result.bench;
  s.total_events = total_events;
  s.wall_time_s = wall_s;
  s.throughput_msgs_per_s = wall_s > 0 ? total_events / wall_s : 0.0;
  s.total_fills = result.fills;
  s.order_latency_ns = static_cast<double>(cfg.order_latency_ns);
  s.queue_mode = (cfg.queue_mode == QueueMode::Conservative) ? "conservative"
                                                             : "optimistic";
  s.strategy = (cfg.strategy_kind == StrategyKind::AvellanedaStoikov)
                   ? "AvellanedaStoikov"
                   : (cfg.strategy_kind == StrategyKind::ToxicityAwareAS)
                         ? "ToxicityAwareAS"
                         : "SymmetricQuoter";
  s.final_inventory_lots = result.final_inventory_lots;
  s.final_mid_tick = result.final_mid_tick;

  const double usd_per_unit = cfg.tick_size * cfg.lot_size;
  s.realized_pnl_usd =
      static_cast<double>(strategy->realized_units()) * usd_per_unit;
  const double mtm_inventory_usd =
      static_cast<double>(result.final_inventory_lots) *
      static_cast<double>(result.final_mid_tick == kNoPrice ? 0 : result.final_mid_tick) *
      usd_per_unit;
  s.mtm_pnl_net_fees_usd = s.realized_pnl_usd + mtm_inventory_usd;
  s.inventory_variance = metrics.inventory_variance();

  // Percentiles from a sorted copy.
  std::vector<int64_t> sorted = metrics.latencies_sorted();
  if (!sorted.empty()) {
    s.latency_median_ns = static_cast<double>(sorted[sorted.size() / 2]);
    s.latency_p99_ns =
        static_cast<double>(sorted[static_cast<size_t>(sorted.size() * 0.99)]);
  }

  if (cfg.write_outputs) {
    fs::create_directories(cfg.out_dir);
    metrics.write_trades_csv(fs::path(cfg.out_dir) / "trades.csv");
    metrics.write_bench_json(fs::path(cfg.out_dir) / "bench.json", s);
  }

  return result;
}

}  // namespace lobmm
