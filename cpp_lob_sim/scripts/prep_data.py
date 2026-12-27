#!/usr/bin/env python3
"""Convert raw BTCUSDT L2 depth + public trade data into the flat binary
event file consumed by the C++ replay engine (src/replay.cpp).

Binary format (per event, little-endian, 26 bytes, Python struct "<qbbqq"):
    ts_ns      int64   exchange timestamp (nanoseconds)
    type       uint8   0 = BookDelta/Snapshot, 1 = PublicTrade
    side       uint8   0 = Bid/Buy, 1 = Ask/Sell
    price_tick int64   price in integer ticks   (price / --tick-size)
    qty_lot    int64   quantity in integer lots (qty / --lot-size)

Conventions:
  - BookDelta with qty_lot == 0 removes that price level.
  - PublicTrade side = AGGRESSOR side (0 = buyer taker, 1 = seller taker).
  - A BookDelta with price_tick == INT64_MIN clears the whole book; the
    script emits one before replaying each full REST snapshot.
  - Output is strictly sorted by ts_ns (stable: input order breaks ties).

Accepted inputs (each flag repeatable):
  --recorder-parquet
           Parquet tables from the lob_mm_sim recorder (data/parquet/):
           btcusdt_depth_*.parquet and/or btcusdt_trades_*.parquet.
           Needs pyarrow only.
  --jsonl  recorder JSONL from lob_mm_sim/recorder/record_btcusdt.py
           (streams: btcusdt@depth@100ms diffs, btcusdt@aggTrade,
            rest_snapshot rows).
  --trades public trades CSV (Binance spot/futures trades & aggTrades
           monthly files, plain or zipped) or Parquet.
  --book   L2 book delta CSV/Parquet with columns resembling
           timestamp, side (bid/ask|0/1|buy/sell), price, qty (0 = remove).

Generic Parquet (--trades/--book) requires pandas + pyarrow.

Examples:
  python3 scripts/prep_data.py \
      --jsonl ../lob_mm_sim/data/ws/btcusdt_*.jsonl \
      --out build/events.bin

  python3 scripts/prep_data.py \
      --trades BTCUSDT-aggTrades-2024-01.zip \
      --book btcusdt_book_deltas.csv \
      --tick-size 0.01 --lot-size 1e-6 --out build/events.bin
"""
import argparse
import csv
import io
import json
import struct
import sys
import zipfile
from pathlib import Path

EVENT = struct.Struct("<qbbqq")
assert EVENT.size == 26, "binary layout changed; update src/event.h too"

TYPE_BOOK = 0
TYPE_TRADE = 1
SIDE_BID = 0
SIDE_ASK = 1
CLEAR_BOOK = -(2**63)

TS_COLUMNS = ["time", "transact_time", "timestamp", "update_time", "event_time",
              "ts", "t", "T", "E"]
PRICE_COLUMNS = ["price", "p", "mp"]
QTY_COLUMNS = ["qty", "quantity", "q", "size", "amount", "vol", "volume"]
SIDE_COLUMNS = ["side", "action", "side_flag", "S"]
BUYER_MAKER_COLUMNS = ["is_buyer_maker", "m"]


def to_ns(v) -> int:
    """Normalize a timestamp to ns.

    Heuristic on current-era epoch magnitudes:
      ms  ~ 1.8e12  (< 1e14)
      us  ~ 1.8e15  (< 1e17)
      ns  ~ 1.8e18
    Integer inputs take an exact integer path (float64 cannot represent
    ns-scale epoch values exactly: ~64ns of drift).
    """
    if isinstance(v, int):
        if v < 10**14:
            return v * 10**6
        if v < 10**17:
            return v * 10**3
        return v
    v = float(v)
    if v < 1e14:
        return int(round(v)) * 10**6
    if v < 1e17:
        return int(round(v)) * 10**3
    return int(v)


def find_column(fieldnames, candidates):
    lower = {f.lower().strip(): f for f in fieldnames}
    for c in candidates:
        if c in lower:
            return lower[c]
    return None


class Collector:
    def __init__(self, tick_size: float, lot_size: float):
        self.events = []  # (ts_ns, type, side, price_tick, qty_lot)
        self.tick_size = tick_size
        self.lot_size = lot_size
        self.skipped_zero_qty = 0
        self.rounding_warns = 0

    def price_tick(self, price: float) -> int:
        t = price / self.tick_size
        r = round(t)
        if abs(t - r) > 0.25:
            self.rounding_warns += 1
        return int(r)

    def qty_lot(self, qty: float) -> int:
        return int(round(qty / self.lot_size))

    def add_book(self, ts_ns: int, side: int, price: float, qty: float):
        qlot = self.qty_lot(qty)
        if qlot < 0:
            qlot = 0
        # qty_lot == 0 is the level-removal convention; keep it.
        self.events.append((ts_ns, TYPE_BOOK, side, self.price_tick(price), qlot))

    def add_clear(self, ts_ns: int):
        self.events.append((ts_ns, TYPE_BOOK, SIDE_BID, CLEAR_BOOK, 0))

    def add_trade(self, ts_ns: int, aggressor_side: int, price: float, qty: float):
        qlot = self.qty_lot(qty)
        if qlot <= 0:
            self.skipped_zero_qty += 1
            return
        self.events.append((ts_ns, TYPE_TRADE, aggressor_side,
                            self.price_tick(price), qlot))

    def finish(self, out_path: Path):
        self.events.sort(key=lambda e: e[0])  # stable => deterministic ties
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "wb") as f:
            for ev in self.events:
                f.write(EVENT.pack(*ev))
        n_book = sum(1 for e in self.events if e[1] == TYPE_BOOK)
        n_trade = len(self.events) - n_book
        span = (self.events[-1][0] - self.events[0][0]) / 1e9 if self.events else 0.0
        print(f"wrote {len(self.events)} events ({n_book} book, {n_trade} trade) "
              f"to {out_path}")
        if self.events:
            print(f"time span: {span:.1f}s "
                  f"({self.events[0][0]} .. {self.events[-1][0]} ns)")
        if self.skipped_zero_qty:
            print(f"note: skipped {self.skipped_zero_qty} trades that round to 0 lots "
                  f"(consider a smaller --lot-size)")
        if self.rounding_warns:
            print(f"warning: {self.rounding_warns} prices rounded off-grid "
                  f"(check --tick-size)")


# ---------------------------------------------------------------------------
# Input readers
# ---------------------------------------------------------------------------

def side_from_token(tok: str):
    t = tok.strip().lower()
    if t in ("bid", "buy", "0", "b"):
        return SIDE_BID
    if t in ("ask", "sell", "1", "a", "s"):
        return SIDE_ASK
    return None


def rows_from_csv(path: Path):
    """Yield (fieldnames, row-dict-iterable). Handles .zip wrapping."""
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
            if not names:
                raise SystemExit(f"no CSV member in zip: {path}")
            with zf.open(names[0]) as fh:
                text = io.TextIOWrapper(fh, encoding="utf-8", errors="replace")
                reader = csv.DictReader(text)
                yield reader.fieldnames, reader
    else:
        with open(path, newline="", encoding="utf-8", errors="replace") as fh:
            reader = csv.DictReader(fh)
            yield reader.fieldnames, reader


def rows_from_parquet(path: Path):
    try:
        import pandas as pd
    except ImportError:
        raise SystemExit(
            f"parquet input needs pandas+pyarrow: pip install pandas pyarrow "
            f"(file: {path})")
    df = pd.read_parquet(path)
    yield list(df.columns), df.to_dict("records")


def get_rows(path: Path):
    if path.suffix == ".parquet":
        return rows_from_parquet(path)
    return rows_from_csv(path)


def read_trades(path: Path, col: Collector):
    n = 0
    for fieldnames, rows in get_rows(path):
        if fieldnames is None:
            continue
        ts_c = find_column(fieldnames, TS_COLUMNS)
        pr_c = find_column(fieldnames, PRICE_COLUMNS)
        qt_c = find_column(fieldnames, QTY_COLUMNS)
        bm_c = find_column(fieldnames, BUYER_MAKER_COLUMNS)
        side_c = find_column(fieldnames, SIDE_COLUMNS)
        if ts_c is None or pr_c is None or qt_c is None:
            raise SystemExit(f"cannot find ts/price/qty columns in {path}: {fieldnames}")
        for row in rows:
            ts = to_ns(row[ts_c])
            price = float(row[pr_c])
            qty = float(row[qt_c])
            if bm_c is not None:
                # is_buyer_maker True => buyer is maker => seller is aggressor.
                aggressor = SIDE_ASK if str(row[bm_c]).lower() in ("true", "1", "yes") \
                    else SIDE_BID
            elif side_c is not None:
                s = side_from_token(str(row[side_c]))
                if s is None:
                    continue
                aggressor = s
            else:
                raise SystemExit(f"no side info (is_buyer_maker/side) in {path}")
            col.add_trade(ts, aggressor, price, qty)
            n += 1
    print(f"  trades: {path.name}: {n} rows")


def read_book(path: Path, col: Collector):
    n = 0
    for fieldnames, rows in get_rows(path):
        if fieldnames is None:
            continue
        ts_c = find_column(fieldnames, TS_COLUMNS)
        pr_c = find_column(fieldnames, PRICE_COLUMNS)
        qt_c = find_column(fieldnames, QTY_COLUMNS)
        side_c = find_column(fieldnames, SIDE_COLUMNS)
        if ts_c is None or pr_c is None or qt_c is None or side_c is None:
            raise SystemExit(
                f"cannot find ts/side/price/qty columns in {path}: {fieldnames}")
        for row in rows:
            ts = to_ns(row[ts_c])
            s = side_from_token(str(row[side_c]))
            if s is None:
                continue
            col.add_book(ts, s, float(row[pr_c]), float(row[qt_c]))
            n += 1
    print(f"  book:   {path.name}: {n} rows")


def read_jsonl(path: Path, col: Collector):
    """Recorder format from lob_mm_sim/recorder/record_btcusdt.py."""
    n_depth = n_trade = n_snap = 0
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            stream = rec.get("stream", "")
            data = rec.get("data") or {}
            recv_ns = to_ns(rec.get("recv_ms", 0))
            if stream.endswith("@depth") or "@depth" in stream:
                ts = to_ns(data.get("E", recv_ns // 1_000_000))
                for price_s, qty_s in data.get("b", []):
                    col.add_book(ts, SIDE_BID, float(price_s), float(qty_s))
                    n_depth += 1
                for price_s, qty_s in data.get("a", []):
                    col.add_book(ts, SIDE_ASK, float(price_s), float(qty_s))
                    n_depth += 1
            elif "@aggTrade" in stream or "@trade" in stream:
                ts = to_ns(data.get("T", recv_ns // 1_000_000))
                aggressor = SIDE_ASK if data.get("m") else SIDE_BID
                col.add_trade(ts, aggressor, float(data["p"]), float(data["q"]))
                n_trade += 1
            elif stream == "rest_snapshot":
                ts = recv_ns
                col.add_clear(ts)
                for price_s, qty_s in data.get("bids", []):
                    col.add_book(ts, SIDE_BID, float(price_s), float(qty_s))
                for price_s, qty_s in data.get("asks", []):
                    col.add_book(ts, SIDE_ASK, float(price_s), float(qty_s))
                n_snap += 1
    print(f"  jsonl:  {path.name}: {n_depth} depth levels, {n_trade} trades, "
          f"{n_snap} snapshots")


def read_recorder_parquet(path: Path, col: Collector):
    """Recorder Parquet tables from lob_mm_sim recorder (data/parquet/).

    Depth files: ts_ns, recv_ms, source (diff|snapshot), side, price, qty.
    Trade files: ts_ns, recv_ms, price, qty, is_buyer_maker, aggressor_side.
    """
    try:
        import pyarrow.parquet as pq
    except ImportError:
        raise SystemExit(
            f"parquet input needs pyarrow: pip install pyarrow (file: {path})")
    d = pq.read_table(path).to_pydict()
    names = list(d.keys())
    n_rows = len(d["ts_ns"])
    if "source" in names:  # depth table
        n = 0
        last_snapshot_ts = None
        for i in range(n_rows):
            ts = d["ts_ns"][i]
            if d["source"][i] == "snapshot":
                if ts != last_snapshot_ts:
                    col.add_clear(ts)
                    last_snapshot_ts = ts
            col.add_book(ts, d["side"][i], d["price"][i], d["qty"][i])
            n += 1
        print(f"  parquet-depth: {path.name}: {n} rows")
    elif "aggressor_side" in names:  # trades table
        n = 0
        for i in range(n_rows):
            col.add_trade(d["ts_ns"][i], d["aggressor_side"][i],
                          d["price"][i], d["qty"][i])
            n += 1
        print(f"  parquet-trades: {path.name}: {n} rows")
    else:
        raise SystemExit(f"unrecognized recorder parquet schema: {names} ({path})")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jsonl", action="append", default=[],
                    help="recorder JSONL file(s)")
    ap.add_argument("--trades", action="append", default=[],
                    help="public trades CSV/zip/parquet file(s)")
    ap.add_argument("--book", action="append", default=[],
                    help="L2 book delta CSV/parquet file(s)")
    ap.add_argument("--recorder-parquet", action="append", default=[],
                    help="recorder parquet file(s) from lob_mm_sim "
                         "data/parquet/ (depth and/or trades tables)")
    ap.add_argument("--tick-size", type=float, default=0.01,
                    help="USD per price tick (default 0.01, BTCUSDT)")
    ap.add_argument("--lot-size", type=float, default=1e-6,
                    help="BTC per quantity lot (default 1e-6)")
    ap.add_argument("--out", default="build/events.bin",
                    help="output binary event file")
    args = ap.parse_args()

    if not (args.jsonl or args.trades or args.book or args.recorder_parquet):
        ap.error("need at least one of --jsonl / --trades / --book / "
                 "--recorder-parquet")

    col = Collector(args.tick_size, args.lot_size)

    def expand(paths):
        # Allow glob patterns (quote them on the CLI so Python expands).
        import glob as globmod
        import os as osmod
        out = []
        for p in paths:
            if globmod.has_magic(p):
                matches = sorted(globmod.glob(p))
                if not matches:
                    raise SystemExit(f"no files match: {p}")
                out.extend(matches)
            else:
                if not osmod.path.exists(p):
                    raise SystemExit(f"file not found: {p}")
                out.append(p)
        return out

    for p in expand(args.book):
        read_book(Path(p), col)
    for p in expand(args.trades):
        read_trades(Path(p), col)
    for p in expand(args.recorder_parquet):
        read_recorder_parquet(Path(p), col)
    for p in expand(args.jsonl):
        read_jsonl(Path(p), col)
    if not col.events:
        raise SystemExit("no events produced")
    col.finish(Path(args.out))


if __name__ == "__main__":
    main()
