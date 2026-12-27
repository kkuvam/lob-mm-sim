#pragma once
//
// Latency-aware exchange simulator with a conservative FIFO queue model.
//
// Two clocks: the replay clock (exchange timestamps of incoming events) and
// the strategy clock (orders/cancels emitted by the strategy). Everything the
// strategy emits is delayed by `order_latency_ns`: a Place or Cancel issued
// at ts_ns enters a pending queue and only becomes active at
// arrival_ts = ts_ns + order_latency_ns. Until then it does NOT rest in the
// book, and a pending Cancel does NOT protect a resting order.
//
// Conservative FIFO fill rule for L2 data (we never see the full queue of
// other participants, only level quantities):
//   - On activation of a resting order at price p:
//         queue_ahead = book.qty_at(side, p)   (quantity ahead of us)
//   - On a PublicTrade hitting price p on our side with size q:
//         fill = max(0, q - queue_ahead)
//         queue_ahead = max(0, queue_ahead - q)
//   - Book size decreases NOT caused by trades (i.e. cancels by others):
//       Conservative: queue_ahead unchanged (we assume we keep our position)
//       Optimistic:   queue_ahead *= new_qty / old_qty (proportional)

#include <cstdint>
#include <functional>
#include <queue>
#include <unordered_map>
#include <vector>

#include "event.h"
#include "order_book.h"

namespace lobmm {

enum class QueueMode { Conservative, Optimistic };

struct FillReport {
  int64_t ts_ns;
  uint8_t side;       // side of OUR resting order that was hit
  int64_t price_tick;
  int64_t qty_lot;    // quantity filled by this event
  int64_t qty_remaining_lot;  // what is left resting on the order (0 = done)
  int64_t order_id;
};

using FillCallback = std::function<void(const FillReport&)>;

class ExchangeSim {
 public:
  ExchangeSim(int64_t order_latency_ns, QueueMode mode, FillCallback on_fill);

  // The book the exchange reads for queue_ahead at activation time.
  // Must outlive the ExchangeSim.
  void attach(const OrderBook* book) { book_ = book; }

  // Enqueue a new order from the strategy; becomes active at
  // ts_ns + order_latency_ns. Order ids are assigned by the caller
  // (strategies must be unique across strategies sharing this exchange).
  void place(int64_t ts_ns, uint8_t side, int64_t price_tick, int64_t qty_lot,
             int64_t order_id);

  // Enqueue a cancel; effective at ts_ns + order_latency_ns.
  void cancel(int64_t ts_ns, int64_t order_id);

  // Activate everything whose arrival time has come. Call with the current
  // replay clock BEFORE processing each event.
  void activate(int64_t now_ns);

  // Level change from a BookDelta event (old_qty -> new_qty at price).
  // Only used in Optimistic mode for non-trade size decreases.
  void on_book_delta(uint8_t side, int64_t price_tick, int64_t old_qty,
                     int64_t new_qty);

  // Whole-book reset (snapshot replay).
  void on_book_cleared();

  // Public trade. aggressor_side: kSideBid = buyer taker (hits asks),
  // kSideAsk = seller taker (hits bids).
  void on_trade(int64_t ts_ns, uint8_t aggressor_side, int64_t price_tick,
                int64_t qty_lot);

  size_t resting_count() const { return resting_.size(); }
  size_t pending_count() const { return pending_.size(); }
  int64_t queue_ahead_of(int64_t order_id) const;

 private:
  struct RestingOrder {
    int64_t order_id;
    uint8_t side;
    int64_t price_tick;
    int64_t qty_remaining;
    int64_t queue_ahead;
  };

  struct PendingItem {
    int64_t arrival_ns;
    uint64_t seq;  // deterministic tie-break
    uint8_t kind;  // 0 = place, 1 = cancel
    int64_t order_id;
    uint8_t side;
    int64_t price_tick;
    int64_t qty_lot;
  };

  struct PendingCmp {
    // min-heap on (arrival_ns, seq)
    bool operator()(const PendingItem& a, const PendingItem& b) const {
      if (a.arrival_ns != b.arrival_ns) return a.arrival_ns > b.arrival_ns;
      return a.seq > b.seq;
    }
  };

  void remove_resting(uint8_t side, int64_t price_tick, int64_t order_id);

  int64_t order_latency_ns_;
  QueueMode mode_;
  FillCallback on_fill_;
  const OrderBook* book_ = nullptr;
  uint64_t seq_ = 0;

  std::priority_queue<PendingItem, std::vector<PendingItem>, PendingCmp> pending_;
  // pending places by order id (so a cancel can strike a not-yet-active order)
  std::unordered_map<int64_t, PendingItem> pending_places_;
  std::unordered_map<int64_t, RestingOrder> resting_;
  // price -> our order ids at that price, per side
  std::unordered_map<int64_t, std::vector<int64_t>> bid_index_;
  std::unordered_map<int64_t, std::vector<int64_t>> ask_index_;
};

}  // namespace lobmm
