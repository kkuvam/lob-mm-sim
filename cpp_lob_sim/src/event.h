#pragma once
//
// Core POD event definition shared with scripts/prep_data.py.
//
// Binary layout (little-endian, packed, 26 bytes) == Python struct "<qbbqq":
//   offset  size  field
//   0       8     ts_ns      (int64)  exchange timestamp, nanoseconds
//   8       1     type       (uint8)  0 = BookDelta/Snapshot, 1 = PublicTrade
//   9       1     side       (uint8)  0 = Bid/Buy, 1 = Ask/Sell
//   10      8     price_tick (int64)  price in integer ticks
//   18      8     qty_lot    (int64)  quantity in integer lots
//
// Conventions:
// - For BookDelta events: side = book side; qty_lot == 0 removes the level.
// - For PublicTrade events: side = AGGRESSOR side (0 = buyer taker hitting
//   asks, 1 = seller taker hitting bids).
// - A BookDelta event with price_tick == kClearBook clears the whole book
//   (emitted by prep_data.py immediately before replaying a full snapshot).

#include <cstdint>
#include <limits>

namespace lobmm {

inline constexpr uint8_t kEventBook = 0;
inline constexpr uint8_t kEventTrade = 1;

inline constexpr uint8_t kSideBid = 0;
inline constexpr uint8_t kSideAsk = 1;

inline constexpr int64_t kClearBook = std::numeric_limits<int64_t>::min();
inline constexpr int64_t kNoPrice = std::numeric_limits<int64_t>::min();

#pragma pack(push, 1)
struct RawEvent {
  int64_t ts_ns;
  uint8_t type;
  uint8_t side;
  int64_t price_tick;
  int64_t qty_lot;
};
#pragma pack(pop)
static_assert(sizeof(RawEvent) == 26, "RawEvent must match the '<qbbqq' binary layout");

}  // namespace lobmm
