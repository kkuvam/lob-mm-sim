#!/usr/bin/env python3
"""Record Binance BTCUSDT market data for LOB-sim calibration.

Storage model (two layers):
  1. Raw JSONL append-log per hour (crash-safe write-ahead), in
     data/ws/btcusdt_YYYYMMDD_HH.jsonl.
  2. Parquet tables in data/parquet/, rebuilt from the JSONL:
       btcusdt_depth_YYYYMMDD_HH.parquet
         ts_ns int64 | recv_ms int64 | source string ("diff"|"snapshot")
         | side int8 (0 bid, 1 ask) | price float64 | qty float64
       btcusdt_trades_YYYYMMDD_HH.parquet
         ts_ns int64 | recv_ms int64 | price float64 | qty float64
         | is_buyer_maker bool | aggressor_side int8 (0 buy taker, 1 sell)
     The in-progress hour is checkpointed every --checkpoint-seconds
     (idempotent full rewrite); a completed hour is finalized on rotation
     and its JSONL is then deleted (keep with --keep-jsonl).

Streams captured (single combined websocket):
  - btcusdt@depth@100ms : L2 diff stream (level updates, ~10/s)
  - btcusdt@aggTrade    : aggregated trades
Plus a REST depth1000 snapshot every SNAPSHOT_EVERY seconds so the diff
stream can be stitched back into full books.

Modes:
  (default)     run the recorder
  --convert-only  convert existing JSONL files to Parquet and exit
                 (never deletes)

Run:  nohup .venv/bin/python lob_mm_sim/recorder/record_btcusdt.py \
        >> lob_mm_sim/recorder/recorder.log 2>&1 &
Auto-reconnects with backoff on any failure.
"""
import argparse
import asyncio
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

HERE = Path(__file__).resolve().parent
JSONL_DIR = HERE / ".." / "data" / "ws"
PARQUET_DIR = HERE / ".." / "data" / "parquet"
URL = "wss://stream.binance.com:9443/stream?streams=btcusdt@depth@100ms/btcusdt@aggTrade"
SNAPSHOT_EVERY = 300  # seconds between REST depth1000 snapshots
SNAPSHOT_URL = "https://api.binance.com/api/v3/depth?symbol=BTCUSDT&limit=1000"

DEPTH_SCHEMA = pa.schema([
    ("ts_ns", pa.int64()),
    ("recv_ms", pa.int64()),
    ("source", pa.string()),  # "diff" | "snapshot"
    ("side", pa.int8()),      # 0 = bid, 1 = ask
    ("price", pa.float64()),
    ("qty", pa.float64()),
])
TRADE_SCHEMA = pa.schema([
    ("ts_ns", pa.int64()),
    ("recv_ms", pa.int64()),
    ("price", pa.float64()),
    ("qty", pa.float64()),
    ("is_buyer_maker", pa.bool_()),
    ("aggressor_side", pa.int8()),  # 0 = buy taker, 1 = sell taker
])

SIDE_BID, SIDE_ASK = 0, 1


def hour_key(dt: datetime) -> str:
    return dt.strftime("%Y%m%d_%H")


def jsonl_path_for(jsonl_dir: Path, key: str) -> Path:
    return jsonl_dir / f"btcusdt_{key}.jsonl"


def parse_jsonl(path: Path):
    """Yield (recv_ms, stream, data) per line; skip a truncated tail line."""
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                break  # truncated last line (file is being appended to)
            yield rec.get("recv_ms", 0), rec.get("stream", ""), rec.get("data") or {}


def convert_jsonl_to_parquet(jsonl_path: Path, parquet_dir: Path):
    """Build depth/trade Parquet tables from one recorder JSONL file.

    Idempotent: rewrites the hour's files from scratch. Returns
    (n_depth_rows, n_trade_rows).
    """
    key = jsonl_path.stem.replace("btcusdt_", "")
    depth = {"ts_ns": [], "recv_ms": [], "source": [], "side": [],
             "price": [], "qty": []}
    trade = {"ts_ns": [], "recv_ms": [], "price": [], "qty": [],
             "is_buyer_maker": [], "aggressor_side": []}

    for recv_ms, stream, data in parse_jsonl(jsonl_path):
        recv_ns = int(recv_ms) * 1_000_000
        if "@depth" in stream:
            ts_ns = int(data.get("E", recv_ms)) * 1_000_000
            source = "diff"
            for price_s, qty_s in data.get("b", []):
                depth["ts_ns"].append(ts_ns)
                depth["recv_ms"].append(recv_ms)
                depth["source"].append(source)
                depth["side"].append(SIDE_BID)
                depth["price"].append(float(price_s))
                depth["qty"].append(float(qty_s))
            for price_s, qty_s in data.get("a", []):
                depth["ts_ns"].append(ts_ns)
                depth["recv_ms"].append(recv_ms)
                depth["source"].append(source)
                depth["side"].append(SIDE_ASK)
                depth["price"].append(float(price_s))
                depth["qty"].append(float(qty_s))
        elif stream == "rest_snapshot":
            ts_ns = recv_ns
            for price_s, qty_s in data.get("bids", []):
                depth["ts_ns"].append(ts_ns)
                depth["recv_ms"].append(recv_ms)
                depth["source"].append("snapshot")
                depth["side"].append(SIDE_BID)
                depth["price"].append(float(price_s))
                depth["qty"].append(float(qty_s))
            for price_s, qty_s in data.get("asks", []):
                depth["ts_ns"].append(ts_ns)
                depth["recv_ms"].append(recv_ms)
                depth["source"].append("snapshot")
                depth["side"].append(SIDE_ASK)
                depth["price"].append(float(price_s))
                depth["qty"].append(float(qty_s))
        elif "@aggTrade" in stream or "@trade" in stream:
            ts_ns = int(data.get("T", recv_ms)) * 1_000_000
            is_buyer_maker = bool(data.get("m"))
            trade["ts_ns"].append(ts_ns)
            trade["recv_ms"].append(recv_ms)
            trade["price"].append(float(data["p"]))
            trade["qty"].append(float(data["q"]))
            trade["is_buyer_maker"].append(is_buyer_maker)
            # is_buyer_maker True => buyer is maker => seller is aggressor.
            trade["aggressor_side"].append(SIDE_ASK if is_buyer_maker
                                           else SIDE_BID)

    parquet_dir.mkdir(parents=True, exist_ok=True)
    n_depth = len(depth["ts_ns"])
    n_trade = len(trade["ts_ns"])
    if n_depth:
        table = pa.table(
            {name: pa.array(col, type=DEPTH_SCHEMA.field(name).type)
             for name, col in depth.items()},
            schema=DEPTH_SCHEMA,
        )
        pq.write_table(table, parquet_dir / f"btcusdt_depth_{key}.parquet",
                       compression="zstd")
    if n_trade:
        table = pa.table(
            {name: pa.array(col, type=TRADE_SCHEMA.field(name).type)
             for name, col in trade.items()},
            schema=TRADE_SCHEMA,
        )
        pq.write_table(table, parquet_dir / f"btcusdt_trades_{key}.parquet",
                       compression="zstd")
    return n_depth, n_trade


def current_hour_key() -> str:
    return hour_key(datetime.now(timezone.utc))


async def run(args) -> None:
    jsonl_dir = Path(args.jsonl_dir)
    parquet_dir = Path(args.parquet_dir)
    jsonl_dir.mkdir(parents=True, exist_ok=True)
    keep_jsonl = args.keep_jsonl
    checkpoint_s = args.checkpoint_seconds

    # --- startup sweep: recover anything left by a previous run ---------
    now_key = current_hour_key()
    for p in sorted(jsonl_dir.glob("btcusdt_*.jsonl")):
        key = p.stem.replace("btcusdt_", "")
        n_d, n_t = convert_jsonl_to_parquet(p, parquet_dir)
        print(f"[sweep] {p.name}: {n_d} depth rows, {n_t} trade rows -> parquet",
              flush=True)
        if key != now_key and not keep_jsonl and not args.convert_only:
            p.unlink()
            print(f"[sweep] removed {p.name} (finalized)", flush=True)

    if args.convert_only:
        return

    backoff = 5
    while True:
        try:
            import websockets
            async with websockets.connect(URL, ping_interval=20,
                                          ping_timeout=20) as ws:
                print(f"[{datetime.now(timezone.utc):%H:%M:%S}] connected",
                      flush=True)
                backoff = 5
                last_snap = 0.0
                last_checkpoint = time.time()
                fh = None
                cur_file = None
                cur_key = None
                while True:
                    raw = await ws.recv()
                    msg = json.loads(raw)
                    key = hour_key(datetime.now(timezone.utc))
                    path = jsonl_path_for(jsonl_dir, key)
                    if fh is None or path != cur_file:
                        if fh is not None:
                            fh.close()
                            # Previous hour is complete: finalize + cleanup.
                            n_d, n_t = convert_jsonl_to_parquet(
                                cur_file, parquet_dir)
                            print(f"[rotate] {cur_file.name}: {n_d} depth, "
                                  f"{n_t} trade rows -> parquet", flush=True)
                            if not keep_jsonl:
                                cur_file.unlink()
                                print(f"[rotate] removed {cur_file.name}",
                                      flush=True)
                        fh = open(path, "a", buffering=1)
                        cur_file = path
                        cur_key = key
                    fh.write(json.dumps({
                        "recv_ms": int(time.time() * 1000),
                        "stream": msg.get("stream"),
                        "data": msg.get("data"),
                    }) + "\n")

                    now = time.time()
                    if now - last_snap >= SNAPSHOT_EVERY:
                        last_snap = now
                        try:
                            req = urllib.request.Request(
                                SNAPSHOT_URL,
                                headers={"User-Agent": "lobmm-recorder/0.2"})
                            with urllib.request.urlopen(req, timeout=10) as r:
                                snap = json.load(r)
                            fh.write(json.dumps({
                                "recv_ms": int(time.time() * 1000),
                                "stream": "rest_snapshot",
                                "data": snap,
                            }) + "\n")
                        except Exception as e:  # must not kill the stream
                            print(f"[snapshot error] {e}", flush=True)

                    if now - last_checkpoint >= checkpoint_s:
                        last_checkpoint = now
                        try:
                            n_d, _ = convert_jsonl_to_parquet(cur_file,
                                                              parquet_dir)
                            print(f"[checkpoint] {cur_file.name}: "
                                  f"{n_d} depth rows (partial)", flush=True)
                        except Exception as e:
                            print(f"[checkpoint error] {e}", flush=True)
        except Exception as e:
            print(f"[{datetime.now(timezone.utc):%H:%M:%S}] disconnected: "
                  f"{e!r}; reconnecting in {backoff}s", flush=True)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--jsonl-dir", default=str(JSONL_DIR))
    ap.add_argument("--parquet-dir", default=str(PARQUET_DIR))
    ap.add_argument("--checkpoint-seconds", type=int, default=60,
                    help="rewrite the in-progress hour's parquet this often")
    ap.add_argument("--keep-jsonl", action="store_true",
                    help="keep raw JSONL logs after parquet finalization")
    ap.add_argument("--convert-only", action="store_true",
                    help="convert existing JSONL files to parquet and exit")
    args = ap.parse_args()
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
