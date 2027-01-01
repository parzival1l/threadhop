#!/usr/bin/env python3
"""ThreadHop benchmark: times the server against the SPEC performance targets.

    python3 blood/bench/run_bench.py --home ~                 # your real history (read-only)
    python3 blood/bench/run_bench.py --synthetic 300000       # generate into a temp HOME first
    python3 blood/bench/run_bench.py --home /tmp/th-home      # a HOME written by gen_history.py

It starts the server binary (blood/target/threadhop, or --bin / THREADHOP_BIN) with HOME
pointed at the history and XDG_CACHE_HOME at a fresh temporary directory, so the index is
built from scratch and a real ~/.cache/threadhop is never touched. The server writes only
that cache; this script only reads it (to count sources and sample search terms) and
deletes it at the end unless --keep or --cache is given. Stdlib only.

Measured, over MCP stdio as a client sees it:
  - full index build: the first tool call, which ingests every source (MB/s of sources)
  - find with one rare term, and with three common terms: p50/p95 over --queries queries
    drawn from the index's own vocabulary (rare: in 1-3 events; common: the most frequent)
  - outline (session list, one session, one turn) and read (one turn, one event): p50/p95
  - freshness check with no changes: a call after the 1 s throttle has passed (so the
    server stats every source) minus the same call made right after (no check)

Exits 1 when a p50 (or the build throughput) misses its target.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_BIN = os.path.join(HERE, "..", "target", "threadhop")

# SPEC "Performance targets".
TARGET_BUILD_MBPS = 20.0
TARGET_FIND_RARE_MS = 20.0
TARGET_FIND_COMMON_MS = 250.0
TARGET_OUTLINE_READ_MS = 20.0
TARGET_FRESHNESS_MS = 30.0
THROTTLE_S = 1.0  # threadhop.server.THROTTLE_NS


class Server:
    def __init__(self, binary, env):
        self.p = subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, text=True, bufsize=1)
        self.n = 0
        self.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "threadhop-bench", "version": "0"}})
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        self.p.stdin.flush()

    def rpc(self, method, params):
        self.n += 1
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params}) + "\n")
        self.p.stdin.flush()
        while True:
            line = self.p.stdout.readline()
            if not line:
                raise RuntimeError("server closed stdout")
            msg = json.loads(line)
            if msg.get("id") == self.n:
                return msg

    def call(self, name, args):
        """(milliseconds, result text) of one tools/call."""
        t = time.perf_counter()
        msg = self.rpc("tools/call", {"name": name, "arguments": args})
        ms = (time.perf_counter() - t) * 1000
        if "error" in msg:
            raise RuntimeError(f"{name} {args}: {msg['error']}")
        res = msg["result"]
        text = "".join(c.get("text", "") for c in res.get("content", []))
        if res.get("isError"):
            raise RuntimeError(f"{name} {args}: {text}")
        return ms, text

    def close(self):
        self.p.stdin.close()
        self.p.wait(timeout=60)


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))]


def series(srv, calls):
    """Times each (tool, args); returns the list of milliseconds."""
    return [srv.call(name, args)[0] for name, args in calls]


def vocabulary(db_path, n, rng):
    """(rare terms, common terms) from the index's FTS5 vocabulary, read-only."""
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        c.execute("CREATE VIRTUAL TABLE temp.v USING fts5vocab(main, events_fts, row)")
        docs = c.execute("SELECT term, doc FROM temp.v").fetchall()
    except sqlite3.OperationalError:
        # This Python's SQLite lacks FTS5: count document frequencies from the events.
        df = {}
        for (t,) in c.execute("SELECT text FROM events"):
            for w in set(re.findall(r"[a-z0-9]+", t.lower())):
                df[w] = df.get(w, 0) + 1
        docs = list(df.items())
    finally:
        c.close()
    word = re.compile(r"^[a-z]{5,}$")
    rare = sorted(t for t, d in docs if 1 <= d <= 3 and word.match(t))
    common = [t for t, _ in sorted(docs, key=lambda x: -x[1]) if re.match(r"^[a-z]{2,}$", t)][:60]
    rng.shuffle(rare)
    return rare[:n], common


def cache_stats(db_path):
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        sources, size = c.execute("SELECT count(*), coalesce(sum(size), 0) FROM sources").fetchone()
        sessions = c.execute("SELECT count(*) FROM sessions").fetchone()[0]
        events = c.execute("SELECT count(*) FROM events").fetchone()[0]
        turns = c.execute("SELECT id, turn_count FROM sessions WHERE turn_count > 0").fetchall()
        ev = c.execute("SELECT session_id, turn, n FROM events ORDER BY random() LIMIT 200").fetchall()
    finally:
        c.close()
    return {"sources": sources, "bytes": size, "sessions": sessions, "events": events, "turns": turns, "sample_events": ev}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("\n\n", 1)[1])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--home", help="HOME whose history to benchmark (~ for yours)")
    g.add_argument("--synthetic", type=int, metavar="EVENTS", help="generate this many synthetic events into a temp HOME first")
    ap.add_argument("--bin", default=os.environ.get("THREADHOP_BIN", DEFAULT_BIN), help="server binary (default blood/target/threadhop)")
    ap.add_argument("--cache", help="cache directory to use as XDG_CACHE_HOME (default: a fresh temp dir, deleted afterwards)")
    ap.add_argument("--queries", type=int, default=50, help="queries per measurement (default 50)")
    ap.add_argument("--keep", action="store_true", help="keep the temp cache (and synthetic HOME)")
    args = ap.parse_args()
    binary = os.path.abspath(args.bin)
    if not os.access(binary, os.X_OK):
        sys.exit(f"server binary not found at {binary}. Build it from blood/ with:\n"
                 f"  blood build threadhop.server.main --release -o target/threadhop\nor pass --bin / THREADHOP_BIN")

    temps = []
    if args.synthetic is not None:
        home = tempfile.mkdtemp(prefix="threadhop-bench-home-")
        temps.append(home)
        subprocess.run([sys.executable, os.path.join(HERE, "gen_history.py"), "--home", home, "--events", str(args.synthetic), "--golden"], check=True)
    else:
        home = os.path.abspath(os.path.expanduser(args.home))
    if args.cache:
        cache_root = os.path.abspath(os.path.expanduser(args.cache))
        os.makedirs(cache_root, exist_ok=True)
    else:
        cache_root = tempfile.mkdtemp(prefix="threadhop-bench-cache-")
        temps.append(cache_root)
    db_path = os.path.join(cache_root, "threadhop", "index.db")
    if os.path.exists(db_path):
        sys.exit(f"{db_path} exists; pass an empty --cache directory so the build is timed from scratch")

    env = dict(os.environ, HOME=home, XDG_CACHE_HOME=cache_root)
    if os.path.realpath(home) != os.path.realpath(os.path.expanduser("~")):
        # A synthetic HOME: keep OpenCode inside it too, never the real XDG_DATA_HOME.
        env["XDG_DATA_HOME"] = os.path.join(home, ".local", "share")

    rng = random.Random(1)
    rows = []
    srv = Server(binary, env)
    try:
        print(f"building the index for HOME={home} (cache {cache_root}) ...", file=sys.stderr)
        build_ms, _ = srv.call("outline", {"limit": 1})
        st = cache_stats(db_path)
        mb = st["bytes"] / 1e6
        mbps = mb / (build_ms / 1000) if build_ms > 0 else 0.0
        rows.append(("full index build", f"{mbps:.1f} MB/s", f"> {TARGET_BUILD_MBPS:g} MB/s", mbps >= TARGET_BUILD_MBPS, f"{mb:.0f} MB in {build_ms / 1000:.1f} s"))

        rare, common = vocabulary(db_path, args.queries, rng)
        sessions = [s for s, _ in st["turns"]]
        q = args.queries

        def timed(label, calls, target):
            if not calls:
                rows.append((label, "n/a", f"< {target:g} ms", True, "nothing to query"))
                return
            srv.call(*calls[0])  # warm-up, and absorbs a pending freshness check
            ms = series(srv, calls)
            p50, p95 = statistics.median(ms), pct(ms, 95)
            note = f"p95 {p95:.1f} ms, n={len(ms)}" + ("  (p95 over target)" if p95 >= target else "")
            rows.append((label, f"{p50:.1f} ms", f"< {target:g} ms", p50 < target, note))

        timed("find, one rare term", [("find", {"query": t}) for t in rare], TARGET_FIND_RARE_MS)
        triples = [" ".join(rng.sample(common, 3)) for _ in range(q)] if len(common) >= 3 else []
        timed("find, three common terms", [("find", {"query": t}) for t in triples], TARGET_FIND_COMMON_MS)
        timed("outline, session list", [("outline", {})] * q, TARGET_OUTLINE_READ_MS)
        picks = [rng.choice(st["turns"]) for _ in range(q)] if st["turns"] else []
        timed("outline, one session", [("outline", {"address": s}) for s, _ in picks], TARGET_OUTLINE_READ_MS)
        turn_addrs = [f"{s}/t{rng.randint(1, n)}" for s, n in picks]
        timed("outline, one turn", [("outline", {"address": a}) for a in turn_addrs], TARGET_OUTLINE_READ_MS)
        timed("read, one turn", [("read", {"address": a}) for a in turn_addrs], TARGET_OUTLINE_READ_MS)
        evs = st["sample_events"][:q]
        timed("read, one event", [("read", {"address": f"{s}/t{t}.e{n}"}) for s, t, n in evs], TARGET_OUTLINE_READ_MS)

        # Freshness: the same cheap call with and without a preceding check.
        if sessions:
            probe = ("outline", {"address": sessions[0], "limit": 1})
            checked, plain = [], []
            for _ in range(10):
                time.sleep(THROTTLE_S + 0.1)
                checked.append(srv.call(*probe)[0])
                plain.append(srv.call(*probe)[0])
            fresh = max(0.0, statistics.median(checked) - statistics.median(plain))
            rows.append(("freshness, no changes", f"{fresh:.1f} ms", f"< {TARGET_FRESHNESS_MS:g} ms", fresh < TARGET_FRESHNESS_MS,
                         f"{st['sources']} sources (target is for 2,000)"))
    finally:
        srv.close()
        if args.keep:
            print(f"kept: {' '.join(temps) if temps else cache_root}", file=sys.stderr)
        else:
            for d in temps:
                shutil.rmtree(d, ignore_errors=True)

    print(f"ThreadHop benchmark: {st['sources']} sources, {st['sessions']} sessions, {st['events']} events, {st['bytes'] / 1e6:.0f} MB")
    print(f"{'measurement':26}  {'result':>11}  {'target':>11}  {'':4}  notes")
    for label, res, target, ok, note in rows:
        print(f"{label:26}  {res:>11}  {target:>11}  {'ok' if ok else 'MISS':4}  {note}")
    sys.exit(0 if all(r[3] for r in rows) else 1)


if __name__ == "__main__":
    main()
