"""Run local trials. Only validated scalar measurements belong in the public site."""

import argparse
import hashlib
import json
import math
import os
import platform
import random
import shutil
import statistics
import subprocess
import tempfile
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode

import psutil
from server import ROOT, Server


def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)


def workload(rows, kind):
    groups = defaultdict(list)
    for x in rows:
        groups[x["trace"]].append(x)
    result = []
    for group in groups.values():
        chosen = {
            x["span"]
            for x in group
            if not x["log"] and x["service"] in ("product-reviews", "llm")
        }
        while True:
            prev = len(chosen)
            chosen.update(
                x["span"]
                for x in group
                if not x["log"] and x["parent"] and x["parent"] in chosen
            )
            if len(chosen) == prev:
                break
        for x in group:
            if x["log"] and kind != "mixed":
                continue
            if kind == "agent" and x["span"] not in chosen:
                continue
            result.append(x)
    require(len(result) > 0, "empty " + kind + " workload")
    require(
        len({x["trace"][-16:] for x in result}) == len({x["trace"] for x in result}),
        "trace ID suffix collision",
    )
    return result


def trace(row, i, size):
    return f"{i // size + 1:016x}" + row["trace"][-16:]


def stats(ms):
    a = sorted(ms)
    return {f"p{p}": round(a[math.ceil(p * len(a) / 100) - 1], 4) for p in [50, 95, 99]}


def norm(data):
    return data.get("attrs", data.get("attributes", {}))


def verify(got, rows, indices):
    ids = [int(norm(v)["bench_id"]) for v in got]
    require(
        sorted(ids) == sorted(indices),
        f"wrong ID set expected {indices[:4]} got {ids[:4]} counts {len(indices)} {len(ids)}",
    )
    for i, v in zip(ids, got):
        x = rows[i % len(rows)]
        require(
            v["trace_id"] == trace(x, i, len(rows))
            and v.get("span_id", "") == x["span"],
            "wrong trace or span",
        )
        require((v.get("parent_span_id") or "") == x["parent"], "wrong parent")
        require(
            norm(v)["bench_service"] == x["service"] and v["name"] == x["name"],
            "service or operation changed",
        )
        require(
            norm(v).get("bench_digest", "") == x["evidence"],
            "evidence fingerprint changed",
        )


def trace_query(db, tid):
    return db.query(dict(trace_id=tid), f"trace_id = '{tid}'")


def iso(ns):
    return (
        datetime.fromtimestamp(ns // 10**9, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        + f".{ns % 10**9:09d}Z"
    )


def queries(db, rows, n, epoch, exhaustive=False):
    # First observation after ingest is distinct from a cold boot.
    groups = defaultdict(list)
    for i in range(min(n, max(5000, len(rows) * 2)) if not exhaustive else n):
        groups[trace(rows[i % len(rows)], i, len(rows))].append(i)
    lat = []
    rng = random.Random(42)
    keys = list(groups)
    if not exhaustive and n > max(5000, len(rows) * 2):
        keys = [k for k in keys if groups[k][-1] < max(5000, len(rows) * 2) - len(rows)]
    rng.shuffle(keys)
    for k in keys if exhaustive else keys[:53]:
        t = time.perf_counter()
        got = trace_query(db, k)
        lat.append((time.perf_counter() - t) * 1000)
        verify(got, rows, groups[k])
    out = {
        "first_ms": lat[0],
        "lookup": stats(lat[3:] or lat),
        "traces_verified": len(lat),
    }
    # Bounded time slice keeps filter answer sets within both engines' page limits.
    for label, field in [
        ("attribute", "product"),
        ("error", "error"),
        ("service", "service"),
    ]:
        index = next((i for i, x in enumerate(rows[:n]) if x[field]), None)
        if index is None:
            out[label] = None
            continue
        target = rows[index][field]
        end = min(index + 80, n)
        ids = [i for i in range(index, end) if rows[i % len(rows)][field] == target]
        a = epoch + index * 1000 - 100
        b = epoch + end * 1000 - 100
        val = str(target).lower() if isinstance(target, bool) else target
        require(all(c.isalnum() or c in "._-" for c in val), "invalid filter")
        params = {
            "query": f'attrs.bench_{field} = "{val}"',
            "from": iso(a),
            "to": iso(b),
        }
        sql = f"start_ns >= {a} AND start_ns < {b} AND attributes['bench_{field}'] = '{val}'"
        samples = []
        for _ in range(6):
            t = time.perf_counter()
            got = db.query(params, sql)
            samples.append((time.perf_counter() - t) * 1000)
            verify(got, rows, ids)
        out[label] = stats(samples[1:])
    return out


@contextmanager
def instance(workers):
    with tempfile.TemporaryDirectory(prefix="vigil-lab-") as tmp:
        server = Server(Path(tmp), workers)
        try:
            server.start()
            yield server
        finally:
            if hasattr(server, "proc"):
                server.stop()


class IndexTimeout(RuntimeError):
    def __init__(self, measurements):
        self.measurements = measurements
        super().__init__(
            f"Expected {measurements['accepted']} events, found {measurements['indexed']} after 300 seconds"
        )


def raw_identity_count(directory, n):
    """Inspect only this lab's ephemeral Vigil instance, outside all timed sections."""
    seen = bytearray(n)
    for path in (directory / "logs").rglob("*.ndjson"):
        with path.open("rb") as f:
            for line in f:
                i = int(json.loads(line)["attrs"]["bench_id"])
                require(0 <= i < n, "unexpected record ID")
                seen[i] = min(2, seen[i] + 1)
    return seen.count(1)


def wait_index(db, n, result, timeout=300):
    deadline = time.monotonic() + timeout
    while True:
        count = db.count()
        if count == n:
            return
        if time.monotonic() >= deadline:
            result["indexed"] = count
            if db.vigil:
                health = db.request("/api/health")
                result["enqueue_drops"] = health["index"]["enqueue_drops"]
                result["stale"] = int(health["sync"]["stale"])
                result["raw_unique"] = raw_identity_count(db.dir, n)
            raise IndexTimeout(result)
        time.sleep(0.02)


def replay(db, rows, n, clients, batch, rate=0):
    path = db.home / "input.json"
    path.write_text(json.dumps(rows))
    epoch = (int(time.time()) - 3600) * 10**9 + 111
    server = psutil.Process(db.proc.pid)
    server.cpu_percent()
    rss = server.memory_info().rss
    cpu = []
    reads = []
    start = time.monotonic()
    cmd = [
        ROOT / "bin/replay",
        path,
        *map(str, [db.port, n, clients, batch, epoch, rate]),
    ]
    with subprocess.Popen(
        cmd, stdout=subprocess.PIPE, env={"LAB_KEY": db.key}
    ) as child:
        while child.poll() is None:
            try:
                child.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                pass
            if child.poll() is not None:
                break
            cpu.append(server.cpu_percent())
            rss = max(rss, server.memory_info().rss)
            then = time.monotonic()
            trace_query(db, trace(rows[0], 0, len(rows)))
            reads.append((time.monotonic() - then) * 1000)
        require(child.returncode == 0, "load generator failed")
        result = json.load(child.stdout)
    wait_index(db, n, result)
    result.update(
        ready_s=round(time.monotonic() - start, 4),
        cpu_pct=round(statistics.mean(cpu), 2) if cpu else None,
        sampled_peak_mib=round(rss / 2**20, 2),
        live_read=stats(reads) if reads else None,
        disk_mib=round(
            sum(f.stat().st_size for f in db.dir.rglob("*") if f.is_file()) / 2**20, 2
        ),
    )
    return result, epoch


def trial(rows, n, clients, batch, workers, mode="burst", rate=0):
    require(
        shutil.disk_usage(tempfile.gettempdir()).free > n * 6000 + 1024**3,
        "insufficient disk for isolated trial",
    )
    with instance(workers) as db:
        require(db.count() == 0, "database not empty")
        result, epoch = replay(db, rows, n, clients, batch, rate)
        result.update(queries(db, rows, n, epoch))
        result["visible_eps"] = round(n / result["ready_s"], 2)
        if db.vigil:
            empty = db.request("/api/projects", dict(name="empty"))["project"]["id"]
            require(
                db.request("/api/logs?" + urlencode(dict(project_id=empty)))["total"]
                == 0,
                "project leak",
            )
        if mode in ("restart", "crash"):
            db.stop(mode == "crash")
            db.start()
            require(db.count() == n, "restart count mismatch")
            result["recovery"] = queries(db, rows, n, epoch, True)
        return result


def matrix(mode):
    if mode == "paced":
        for w in [0, 8]:
            yield "storefront", w, 100000, 32, 100
    elif mode in ("smoke", "review"):
        for kind in ["mixed", "storefront", "agent"]:
            for w in [0] if kind == "mixed" else [0, 8, 32]:
                yield kind, w, 3000 if mode == "smoke" else 100000, 32, 100
    elif mode == "scale":
        for w in [0, 8]:
            yield "storefront", w, 1000000, 32, 100
    elif mode == "full":
        for kind in ["storefront", "agent", "mixed"]:
            for w in [0] if kind == "mixed" else [0, 1, 8, 32]:
                for clients in (1, 8, 32):
                    for n, batch in ((100000, 1), (100000, 100), (1000000, 100)):
                        yield kind, w, n, clients, batch
    else:
        for kind, w in [
            ("mixed", 0),
            ("storefront", 0),
            ("storefront", 8),
            ("agent", 0),
            ("agent", 8),
        ]:
            yield kind, w, 3000, 32, 100


def run(args):
    data = (args.capture / "records.json").read_bytes()
    original = json.loads(data)
    digest = hashlib.sha256(data).hexdigest()
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with instance(8) as probe:
        print("TrajectDB native logs", probe.probe_logs(), flush=True)
    trials = list(matrix(args.mode))
    if args.mode == "soak":
        rates = {}
        for kind, w, *_ in trials:
            vals = [
                trial(workload(original, kind), 100000, 32, 100, w)["visible_eps"]
                for _ in range(3)
            ]
            rates[kind, w] = int(0.7 * statistics.median(vals))
    failures = 0
    for rep in range(3 if args.mode in ["full", "review"] else 1):
        for kind, w, n, clients, batch in trials:
            rows = workload(original, kind)
            cases = [("burst", 0)]
            if args.mode == "paced":
                cases = [("paced", args.rate)]
            if args.mode == "recovery":
                cases = [("restart", 0), ("crash", 0)]
            if args.mode == "soak":
                cases = [("own70", rates[kind, w])]
                if kind != "mixed":
                    cases.append(("common70", min(rates[kind, 0], rates[kind, 8])))
            for mode, rate in cases:
                if rate:
                    n = rate * args.duration
                row = dict(
                    engine="TrajectDB" if w else "Vigil",
                    workload=kind,
                    workers=w,
                    n=n,
                    clients=clients,
                    batch=batch,
                    rep=rep + 1,
                    mode=mode,
                    target_rate=rate,
                    capture_sha=digest,
                    platform=platform.system() + " " + platform.machine(),
                    cpus=os.cpu_count(),
                )
                print(kind, w, n, clients, batch, mode, rep + 1, flush=True)
                try:
                    row.update(trial(rows, n, clients, batch, w, mode, rate))
                    print(
                        round(row["eps"]),
                        row["ready_s"],
                        row["lookup"]["p95"],
                        flush=True,
                    )
                except Exception as exc:
                    import traceback

                    traceback.print_exc()
                    if isinstance(exc, IndexTimeout):
                        row.update(exc.measurements)
                    row["failed"] = type(exc).__name__
                    failures += 1
                with args.output.open("a") as f:
                    f.write(json.dumps(row) + "\n")
    require(failures == 0, f"{failures} trial(s) failed")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "mode", choices=["scale", "review", "smoke", "full", "recovery", "soak", "paced"]
    )
    ap.add_argument("capture", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--duration", type=int, default=1800, help="seconds for each paced trial")
    ap.add_argument("--rate", type=int, default=1000, help="target spans/sec for the paired paced run")
    options = ap.parse_args()
    if options.duration < 1 or options.rate < 1:
        ap.error("duration and rate must be positive")
    require(not options.output.exists(), "choose a fresh output file")
    run(options)
