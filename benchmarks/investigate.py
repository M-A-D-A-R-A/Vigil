"""Check one real demo trace after replay, outside the timed comparison."""

import hashlib
import json
import time
from pathlib import Path

from lab import (
    instance,
    norm,
    replay,
    require,
    stats,
    trace,
    trace_query,
    verify,
    workload,
)


def incident(rows):
    for i, x in enumerate(rows):
        if x["name"] != "fault":
            continue
        indexes = [j for j, y in enumerate(rows) if y["trace"] == x["trace"]]
        chain = [rows[j] for j in indexes]
        services = {y["service"] for y in chain}
        require(
            {"frontend", "frontend-proxy", "product-reviews"} <= services,
            "broken service chain",
        )
        keys = ["tool", "reviews", "fault", "summary"]
        events = [y for y in chain if y["log"] and y["name"] in keys]
        require(
            list(dict.fromkeys(y["name"] for y in events)) == keys,
            "wrong tool / fault sequence",
        )
        require(
            all(y["evidence"] for y in events if y["name"] in ("summary", "reviews")),
            "missing evidence hash",
        )
        return x["trace"]
    raise RuntimeError("No intentionally incorrect assistant response was captured")


def measure(data, kind, workers):
    original = incident(data)
    rows = workload(data, kind)
    expected = [i for i, r in enumerate(rows) if r["trace"] == original]
    require(any(rows[i]["name"] == "SELECT" for i in expected), "review lookup absent")
    tid = trace(rows[expected[0]], 0, len(rows))
    with instance(workers) as db:
        replay(db, rows, len(rows), 8, 100)
        db.stop()
        db.start()

        def read():
            ts = time.perf_counter()
            result = trace_query(db, tid)
            elapsed = 1000 * (time.perf_counter() - ts)
            verify(result, rows, expected)
            return elapsed, result

        cold, result = read()
        warm = [read()[0] for _ in range(25)]
        # Local evidence bundle for a deterministic round trip, without raw log messages.
        ts = time.perf_counter()
        canonical = []
        for item in result:
            attrs = norm(item)
            canonical.append(
                dict(
                    index=int(attrs["bench_id"]),
                    trace=item["trace_id"],
                    span=item["span_id"],
                    parent=item.get("parent_span_id") or "",
                    name=item["name"],
                    service=attrs["bench_service"],
                    digest=attrs.get("bench_digest", ""),
                )
            )
        canonical.sort(key=lambda row: row["index"])
        require([r["index"] for r in canonical] == expected, "bad export order")
        path = db.home / "incident.json"
        path.write_text(json.dumps(canonical, sort_keys=True))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        require(json.loads(path.read_text()) == canonical, "round trip failed")
        export_ms = 1000 * (time.perf_counter() - ts)
        native = None
        if workers:
            ts = time.perf_counter()
            tree = db.sql(f"SHOW TREE '{tid}'")
            native = 1000 * (time.perf_counter() - ts)
            require(tree and tid in json.dumps(tree), "unexpected native tree")
        return dict(
            workload=kind,
            workers=workers,
            records=len(expected),
            first_after_restart_ms=cold,
            warm=stats(warm),
            local_export_ms=export_ms,
            export_sha=digest,
            tree_ms=native,
        )


if __name__ == "__main__":
    import sys

    data = json.loads((Path(sys.argv[1]) / "records.json").read_text())
    fingerprints = {}
    for kind in ("mixed", "agent", "storefront"):
        for workers in [0] if kind == "mixed" else [0, 8]:
            report = measure(data, kind, workers)
            require(
                fingerprints.setdefault(kind, report["export_sha"])
                == report["export_sha"],
                "different trace evidence",
            )
            print(json.dumps(report), flush=True)
