#!/usr/bin/env python3
"""Record Binance BTCUSDT market data to JSONL for LOB-sim calibration.

Streams captured (single combined websocket):
  - btcusdt@depth@100ms : L2 diff stream (level updates, ~10/s)
  - btcusdt@aggTrade    : aggregated trades

Plus a REST depth1000 snapshot every SNAPSHOT_EVERY seconds so the diff
stream can be stitched back into full books later.

Output: data/ws/btcusdt_YYYYMMDD_HH.jsonl (rotated hourly), one JSON object
per line: {"recv_ms": <local ms>, "stream": <name>, "data": <payload>}

Run:  nohup .venv/bin/python lob_mm_sim/recorder/record_btcusdt.py \
        >> lob_mm_sim/recorder/recorder.log 2>&1 &
Auto-reconnects with 5s backoff on any failure.
"""
import asyncio
import json
import os
import time
import urllib.request
from datetime import datetime, timezone

import websockets

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "..", "data", "ws")
URL = "wss://stream.binance.com:9443/stream?streams=btcusdt@depth@100ms/btcusdt@aggTrade"
SNAPSHOT_EVERY = 300  # seconds between REST depth1000 snapshots
SNAPSHOT_URL = "https://api.binance.com/api/v3/depth?symbol=BTCUSDT&limit=1000"


def fetch_snapshot() -> dict:
    req = urllib.request.Request(SNAPSHOT_URL, headers={"User-Agent": "lobmm-recorder/0.1"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.load(r)


def hour_file() -> str:
    hour = datetime.now(timezone.utc).strftime("%Y%m%d_%H")
    return os.path.join(OUT_DIR, f"btcusdt_{hour}.jsonl")


async def run() -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    backoff = 5
    while True:
        try:
            async with websockets.connect(URL, ping_interval=20, ping_timeout=20) as ws:
                print(f"[{datetime.now(timezone.utc):%H:%M:%S}] connected", flush=True)
                backoff = 5
                last_snap = 0.0
                fh = None
                cur_file = None
                while True:
                    raw = await ws.recv()
                    msg = json.loads(raw)
                    path = hour_file()
                    if fh is None or path != cur_file:
                        if fh is not None:
                            fh.close()
                        fh = open(path, "a", buffering=1)
                        cur_file = path
                    fh.write(json.dumps({
                        "recv_ms": int(time.time() * 1000),
                        "stream": msg.get("stream"),
                        "data": msg.get("data"),
                    }) + "\n")

                    now = time.time()
                    if now - last_snap >= SNAPSHOT_EVERY:
                        last_snap = now
                        try:
                            snap = fetch_snapshot()
                            fh.write(json.dumps({
                                "recv_ms": int(time.time() * 1000),
                                "stream": "rest_snapshot",
                                "data": snap,
                            }) + "\n")
                        except Exception as e:  # snapshot failure must not kill the stream
                            print(f"[snapshot error] {e}", flush=True)
        except Exception as e:
            print(f"[{datetime.now(timezone.utc):%H:%M:%S}] disconnected: {e!r}; "
                  f"reconnecting in {backoff}s", flush=True)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)


if __name__ == "__main__":
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass
