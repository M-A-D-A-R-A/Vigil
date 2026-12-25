"""Allow-list public measurements. Never publish source captures, keys or raw logs."""

import argparse
import csv
import json
import math
import re
from pathlib import Path

SCALARS = "indexed raw_unique enqueue_drops stale workers n clients batch rep target_rate cpus accepted eps payload_bytes requests seconds write_p50 write_p95 write_p99 ready_s visible_eps cpu_pct sampled_peak_mib disk_mib first_ms traces_verified".split()
METRICS = ["live_read", "lookup", "attribute", "service", "error"]
ENUMS = dict(
    engine={"Vigil", "TrajectDB"},
    workload={"storefront", "mixed", "agent"},
    mode={"burst", "crash", "restart", "own70", "common70", "paced"},
)


def public(row):
    out = {}
    for k, options in ENUMS.items():
        if row[k] not in options:
            raise ValueError(k)
        out[k] = row[k]
    for k in SCALARS:
        out[k] = row.get(k)
    for group in METRICS:
        for p in (50, 95, 99):
            out[f"{group}_p{p}"] = (row.get(group) or {}).get(f"p{p}")
    for k in set(out) - set(ENUMS):
        if out[k] is not None and (
            type(out[k]) not in (int, float) or not math.isfinite(out[k])
        ):
            raise ValueError(k)
    out["status"] = "failed" if "failed" in row else "passed"
    if out["status"] == "passed" and (
        not out["eps"] or out["accepted"] != out["n"] or not out["lookup_p95"]
    ):
        raise ValueError("incomplete trial")
    if not re.fullmatch("[0-9a-f]{64}", row["capture_sha"]):
        raise ValueError("digest")
    out["capture_sha"] = row["capture_sha"]
    return out


def build(files, folder):
    rows = [
        public(json.loads(line))
        for f in files
        for line in f.read_text().splitlines()
        if line
    ]
    if not rows or len({x["capture_sha"] for x in rows}) != 1:
        raise ValueError("use one capture per report")
    folder.mkdir(exist_ok=True, parents=True)
    data = json.dumps(rows, indent=2)
    (folder / "results.json").write_text(data + "\n")
    (folder / "results.js").write_text("window.measurements = " + data + ";\n")
    with (folder / "results.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("files", nargs="+", type=Path)
    p.add_argument("--out", type=Path, default=Path("site"))
    args = p.parse_args()
    build(args.files, args.out)
