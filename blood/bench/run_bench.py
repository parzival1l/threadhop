#!/usr/bin/env python3
"""ThreadHop benchmark runner. STUB: finish it once the MCP server (SPEC build step 2) lands.

    python3 blood/bench/run_bench.py --synthetic 300000      # generate into a temp HOME, then benchmark
    python3 blood/bench/run_bench.py --home ~                # benchmark against real history (read-only)

It starts the server binary with HOME pointed at the history, speaks MCP JSON-RPC over
stdio (one JSON object per line), and times the calls the SPEC sets targets for.

TODO when the server exists:
  - confirm the binary path/build command and the tool argument names below
  - time the cold full index build separately from warm calls (needs a way to tell them apart)
  - time the freshness check with 2,000 unchanged sources
  - compare against the SPEC targets and exit non-zero on a miss
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_BIN = os.path.join(HERE, "..", "target", "threadhop")  # assumed `blood build ... -o target/threadhop`


class Server:
    def __init__(self, binary, home):
        env = dict(os.environ, HOME=home)
        self.p = subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, text=True, bufsize=1)
        self.n = 0

    def call(self, method, params=None):
        self.n += 1
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}) + "\n")
        self.p.stdin.flush()
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError("server closed stdout")
            msg = json.loads(line)
            if msg.get("id") == self.n:
                return msg

    def notify(self, method):
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method}) + "\n")
        self.p.stdin.flush()

    def close(self):
        self.p.stdin.close()
        self.p.wait(timeout=10)


def timed(server, name, args, runs):
    out = []
    for _ in range(runs):
        t = time.perf_counter()
        server.call("tools/call", {"name": name, "arguments": args})
        out.append((time.perf_counter() - t) * 1000)
    return statistics.median(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--home", help="HOME whose history to benchmark (e.g. ~ on your Mac)")
    g.add_argument("--synthetic", type=int, metavar="EVENTS", help="generate this many synthetic events first")
    ap.add_argument("--bin", default=os.environ.get("THREADHOP_BIN", DEFAULT_BIN))
    ap.add_argument("--rare", help="a term that occurs a handful of times (default: a golden term in synthetic mode)")
    ap.add_argument("--runs", type=int, default=20)
    args = ap.parse_args()
    if not os.access(args.bin, os.X_OK):
        sys.exit(f"server binary not found at {args.bin}: build it first (SPEC step 2), or pass --bin / THREADHOP_BIN")
    home, rare = args.home and os.path.expanduser(args.home), args.rare
    if args.synthetic is not None:
        home = tempfile.mkdtemp(prefix="threadhop-bench-")
        subprocess.run([sys.executable, os.path.join(HERE, "gen_history.py"), "--home", home, "--events", str(args.synthetic), "--golden"], check=True)
        rare = rare or json.load(open(os.path.join(home, "golden.json")))["terms"][0]["term"]
    s = Server(args.bin, home)
    s.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "threadhop-bench", "version": "0"}})
    s.notify("notifications/initialized")
    t = time.perf_counter()
    s.call("tools/call", {"name": "outline", "arguments": {}})  # first call builds the index
    print(f"first call (index build)   {(time.perf_counter() - t):8.2f} s")
    rows = [("find, three common terms", "find", {"query": "fix the test"}, 250),
            ("outline (sessions)", "outline", {}, 20)]
    if rare:
        rows.insert(0, ("find, one rare term", "find", {"query": rare}, 20))
    for label, name, a, target in rows:
        ms = timed(s, name, a, args.runs)
        print(f"{label:26} {ms:8.1f} ms  (target < {target} ms){'' if ms < target else '  MISS'}")
    s.close()


if __name__ == "__main__":
    main()
