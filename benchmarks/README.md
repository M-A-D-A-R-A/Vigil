# Vigil benchmark lab

This lab measures one local client/server path at a time. The workload comes from a Dockerized OpenTelemetry Demo storefront with synthetic customer actions. A browser visits a product page, adds an item to the cart, checks out, and asks a mock model for a summary. The review service deliberately requests an inaccurate answer for product `L9ECAV7KIM`.

## Reproduce

Use a trusted development machine with Python 3.11+, Go matching go.mod, Docker Compose v2, Git and Make. On Linux, install Chromium system libraries when Playwright requests them. Put the **server** binary from [TrajectDB 1.13.2](https://github.com/future-agi/trajectdb/releases/tag/v1.13.2) on PATH after checking the digest against its release asset. The lab runs without database authentication for TrajectDB on loopback only. Avoid shared hosts.

1. Use a disposable [OpenTelemetry Demo checkout](https://github.com/open-telemetry/opentelemetry-demo/tree/ff16d9f527c70ebb1bbcaa80e8e04e332b396c08). In that copy, set the `llmInaccurateResponse` flag's default variant to `on` in `src/flagd/demo.flagd.json`. Keep the demo's mock model. Do not supply API keys. Image tags in the demo float, so save the image IDs before comparing runs across hosts.
2. Run the commands below from the Vigil repository. The setup installs a project-local environment and a Playwright browser. The capture runs four visits with seed 42. It expects an unused output path.
3. Inspect the local manifest, especially service coverage and unlinked logs. Missing telemetry limits what the investigation can establish. Reuse that exact capture across trials. Run one benchmark at a time with minimal background load.

```sh
make lab-setup
make lab-test
make lab-capture DEMO=/path/to/opentelemetry-demo
make lab-smoke
make lab-incident
make lab-review
make lab-recovery
make lab-scale
benchmarks/.venv/bin/python benchmarks/lab.py paced benchmarks/work/capture benchmarks/work/paced.jsonl --duration 300 --rate 1000
make lab-report REPORT_FILES="benchmarks/work/review.jsonl benchmarks/work/scale.jsonl benchmarks/work/paced.jsonl"
make lab-preview
```

Open http://127.0.0.1:8099/benchmarks/ or open site/benchmarks/index.html directly. The report target replaces the checked-in measurement files. Change the accompanying environment and workload notes before sharing new results. To preview a different run without replacing the current site, copy the site directory and pass that copy to `benchmarks/.venv/bin/python benchmarks/report.py --out DIRECTORY RESULTS.jsonl`.

Use `CAPTURE=/path/to/private/directory` for an alternative capture. Each trial directory and server is ephemeral. Use fresh output names for further runs, for example `benchmarks/.venv/bin/python benchmarks/lab.py review benchmarks/work/capture benchmarks/work/second.jsonl`. Keep private outputs in the ignored work directory. The capture uses its own random Compose project and loopback port. It drops fixed container and network names, external model credentials, host telemetry mounts and the upstream load generator. It removes only that project. The frontend proxy mounts the checkout's Envoy template. The frontend waits for recommendation to start because the local image lacks nc for the upstream health check.

## Experiments

| Target | What it exercises |
|---|---|
| lab-smoke | Seven 3,000-event correctness checks |
| lab-review | Three repeats of 100,000 events per configuration, 32 clients, batches capped at 100. Vigil defaults and TrajectDB 8 and 32 server workers |
| lab-scale | One million storefront spans on each engine, 32 clients, batch cap 100, 8 TrajectDB workers |
| paced mode | Set a shared rate and duration for a matched storefront comparison. The review site uses 300 seconds at 1,000 spans/s per engine. Defaults are 1,800 seconds and 1,000 spans/s. |
| lab-full | Full matrix of 243 trials. Clients 1, 8, 32. TrajectDB workers 1, 8, 32. 100k events at caps 1 and 100 plus 1M at cap 100 |
| lab-soak | Three 100k calibration runs per configuration. Pace for 30 minutes at 70% of median visible events/s, then repeat paired workloads at the slower common target. Nine 30-minute runs plus calibration and indexing. Check achieved throughput for saturation |
| lab-recovery | Separate graceful shutdown and forced process termination after indexing. Reopen 3,000 events, verify count and all record identities. Does not simulate power loss or a crash mid-write |
| lab-incident | First read after process restart, 25 warm reads, native TrajectDB SHOW TREE, and a sorted JSON evidence export with cross-engine digest comparison. OS caches may be warm |

Full and sustained runs are opt-in, multi-hour, write-heavy experiments. Each sustained run may write tens of millions of records. The harness checks temporary disk headroom using 6,000 bytes per event plus 1 GiB before each trial. This estimate is workload dependent. A failed trial records the failure class and causes a nonzero exit. Only combine results for a single capture. Never publish the private records or the temporary Compose configuration.

## What is measured

- The isolated collector receives logs and spans and discards metrics. Raw collector files live only during capture. Exclude records without a valid trace ID, retain duplicates, bounded operation labels and SHA-256 fingerprints for review results and summaries. The manifest counts records before and after filtering. Use only synthetic demo inputs. This transform is insufficient for private production data.
- Replay each signal using OTLP/HTTP protobuf. Remap the upper 64 bits of each trace ID per dataset cycle and verify uniqueness of the lower half. Preserve span IDs, parent IDs, duration and within-trace ordering. Space starts 1 microsecond apart and use surrogate attributes. The fixture reproduces relationships, not the original payload volume or arrival pattern. A different browser run can produce different IDs and timing.
- Storefront uses all spans. Agent uses product-reviews and llm service spans plus their descendants. Mixed includes logs, splitting a batch at every signal change. Only Vigil has verified native log support here. The TrajectDB log probe returned HTTP 404. The comparison bypasses any downstream product's quota and import layer.
- Time includes Go serialization and HTTP requests. Acceptance requires HTTP success and a subsequent independently read full count. Time to visibility includes driver startup and count polling. Vigil's count endpoint returns one log with its total. TrajectDB uses a SQL count. Neither implies that every secondary index has caught up.
- While sending, sample server RSS and CPU and repeatedly query the first trace roughly every 100 ms. Early reads can be partial. Peak RSS is a sample maximum. CPU can exceed 100% on multicore hosts. Measure logical directory size before shutdown. It includes live logs and indexes, and is sensitive to compaction.
- Compare exact identities in up to 53 sampled traces from the initial replay window. Discard the first three timing samples. Verify an 80-record time slice with a service, product and error attribute predicate against expected IDs. Report nearest-rank percentiles on five timed filtered reads after warmup. Empty error scenarios have no error-filter result. Small-sample p99 can equal the maximum. An empty second Vigil project must see zero events. TrajectDB runs in a separate instance per workload, with no shared tenant test.
- Mixed incident investigation checks the recorded tool, review result, fault and response markers in order, including duplicates. The lab compares the corresponding fingerprints after storage. It cannot evaluate the factual content from those hashes alone. The offline JSON is a lab artifact.
- Server policies differ. Vigil authenticates and redacts before local append, then schedules SQLite indexing. TrajectDB uses a WAL sync interval of 1. Compare entire configurations. Neither query timings nor smaller disk usage prove stronger durability.

## Release checklist

The reviewed dataset is local development evidence. Repeat on a dedicated Linux machine, include CPU, RAM, storage type, versions, manifest digest and all failed trials, and confirm data integrity before publishing production guidance. The static preview needs no backend. The reviewed static files are published from the root of the gh-pages branch. GitHub Pages deploys that branch when its files change.

## Reporting failures

HTTP acceptance, raw persistence, and visibility through the read API are separate observations. If the full count stays unavailable for 300 seconds after the driver exits, a trial fails. On Vigil the runner then reads only its own temporary raw segments to count unique synthetic identifiers, records stale state and queue overflows, and discards the trial directory. Queue drops count index enqueue failures, not lost raw events. The site marks failures and excludes them from latency medians. Never delete a failed row to improve the chart.

## GitHub Pages

The public files are static HTML, CSS, PNG charts, CSV and JSON. GitHub Pages uses the root of the `gh-pages` branch. The homepage is at `/` and the article is at `/benchmarks/` under the site URL. For an update, copy the two pages, stylesheet, chart images, and final and historical downloads from `site/` to the same paths on the publishing branch. Keep `.nojekyll` at the branch root. Confirm the Pages deployment in the Actions tab after pushing the publishing branch.

## Rebuild the charts

The static images are generated from the reviewed final and historical JSON files. Use an environment with Matplotlib installed. The reviewed charts were rendered with Matplotlib 3.11.2.

```sh
python3 benchmarks/plot_results.py --site site
```
