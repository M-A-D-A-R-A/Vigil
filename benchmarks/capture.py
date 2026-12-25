"""Capture only the synthetic OTel Astronomy Shop. Never connect to a live collector."""

import argparse
import collections
import hashlib
import json
import os
import random
import re
import secrets
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

PRODUCT = "L9ECAV7KIM"
AGENT = {"product-reviews", "llm"}
CONFIG = """
receivers:
  otlp:
    protocols:
      grpc:
        endpoint: 0.0.0.0:4317
      http:
        endpoint: 0.0.0.0:4318
        cors:
          allowed_origins: ["http://localhost:*","http://127.0.0.1:*"]
exporters:
  file/traces:
    path: /traces.json
    flush_interval: 1s
  file/logs:
    path: /logs.json
    flush_interval: 1s
  nop: {}
service:
  pipelines:
    traces:
      receivers: [otlp]
      exporters: [file/traces]
    logs:
      receivers: [otlp]
      exporters: [file/logs]
    metrics:
      receivers: [otlp]
      exporters: [nop]
"""


def compose(demo, name, port):
    # Strip all host integrations, fixed names, published ports and build directives.
    env = {
        k: v
        for k, v in os.environ.items()
        if k in ("HOME", "PATH", "DOCKER_CONTEXT", "DOCKER_HOST")
    }
    raw = subprocess.check_output(
        ["docker", "compose", "-f", "compose.yaml", "config", "--format", "json"],
        cwd=demo,
        env=env,
    )
    services = json.loads(raw)["services"]
    for k in ("load-generator", "telemetry-docs", "flagd-ui"):
        services.pop(k, None)
    for key, s in services.items():
        for field in (
            "container_name",
            "build",
            "ports",
            "networks",
            "restart",
            "develop",
        ):
            s.pop(field, None)
        s["depends_on"] = {
            k: v for k, v in s.get("depends_on", {}).items() if k in services
        }
        for volume in s.get("volumes", []):
            volume["read_only"] = True
        if key == "otel-collector":
            s.pop("volumes", None)
            s["command"] = ["--config=env:LAB_CONFIG"]
            s["environment"] = {"LAB_CONFIG": CONFIG}
        if key == "frontend":
            s["depends_on"]["recommendation"]["condition"] = "service_started"
        if key == "frontend-proxy":
            s["volumes"] = [
                str((demo / "src/frontend-proxy/envoy.tmpl.yaml").resolve())
                + ":/home/envoy/envoy.tmpl.yaml:ro"
            ]
            s["ports"] = [f"127.0.0.1:{port}:8080"]
        if key == "product-reviews":
            s["environment"].update(
                OPENAI_API_KEY="mock",
                LLM_BASE_URL="http://llm:" + s["environment"]["LLM_PORT"] + "/v1",
            )
    return {"name": name, "services": services}


def drive(port, visits, demo):
    rng = random.Random(42)
    origin = f"http://127.0.0.1:{port}"
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page()
        page.route(
            "**/*",
            lambda r: (
                r.continue_() if r.request.url.startswith(origin + "/") else r.abort()
            ),
        )
        for _ in range(60):
            try:
                if page.goto(origin, wait_until="domcontentloaded", timeout=5000).ok:
                    break
            except Exception as exc:
                if _ % 10 == 0:
                    print(str(exc)[:100], flush=True)
            time.sleep(1)
        else:
            raise RuntimeError("storefront unavailable")
        buyer = json.loads((demo / "src/load-generator/people.json").read_text())[0]
        for i in range(visits):
            uid = f"lab-{rng.randrange(10**9)}"
            page.goto(origin + "/product/" + PRODUCT, wait_until="domcontentloaded")
            for path, body in [
                ("products/" + PRODUCT, None),
                (
                    "cart",
                    dict(
                        userId=uid,
                        item=dict(productId=PRODUCT, quantity=rng.randint(1, 3)),
                    ),
                ),
                ("checkout", dict(buyer, userId=uid)),
                (
                    "product-ask-ai-assistant/" + PRODUCT,
                    dict(question="Can you summarize the product reviews?"),
                ),
            ]:
                status = page.evaluate(
                    """async ([path,body]) => (await fetch('/api/'+path,
                    body ? {method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(body)} : {})).status""",
                    [path, body],
                )
                if not 200 <= status < 300:
                    raise RuntimeError(f"{path} failed with {status}")
        page.goto(origin)
        page.wait_for_timeout(8000)
        browser.close()


def attrs(items):
    return {x["key"]: x.get("value", {}).get("stringValue", "") for x in items}


def clean(folder):
    counts = collections.Counter()
    rows = []
    for signal, resources, scopes, records in [
        ("traces", "resourceSpans", "scopeSpans", "spans"),
        ("logs", "resourceLogs", "scopeLogs", "logRecords"),
    ]:
        for line in (folder / (signal + ".json")).read_text().splitlines():
            for group in json.loads(line)[resources]:
                service = attrs(group.get("resource", {}).get("attributes", [])).get(
                    "service.name", "unknown"
                )
                for scope in group.get(scopes, []):
                    for item in scope.get(records, []):
                        counts[signal] += 1
                        tid = item.get("traceId", "")
                        if (
                            not re.fullmatch("[a-fA-F0-9]{32}", tid)
                            or int(tid, 16) == 0
                        ):
                            counts["unlinked_" + signal] += 1
                            continue
                        a = attrs(item.get("attributes", []))
                        msg = item.get("body", {}).get("stringValue", "")
                        # Store only bounded labels and synthetic evidence from the known demo.
                        label = "log"
                        if service == "product-reviews":
                            for prefix, key in [
                                ("Processing tool call", "tool"),
                                (
                                    "Function response for fetch_product_reviews",
                                    "reviews",
                                ),
                                ("Returning an inaccurate response", "fault"),
                                ("Returning an AI assistant response", "summary"),
                            ]:
                                if prefix in msg:
                                    label = key
                                    break
                        name = re.sub(
                            r"[^a-zA-Z0-9._ /:-]", "_", item.get("name", label)
                        )[:120]
                        rows.append(
                            dict(
                                service=service,
                                trace=tid.lower(),
                                span=item.get("spanId", "").lower(),
                                parent=item.get("parentSpanId", "").lower(),
                                ts=int(
                                    item.get("startTimeUnixNano")
                                    or item.get("timeUnixNano")
                                    or item.get("observedTimeUnixNano", 0)
                                ),
                                duration=max(
                                    0,
                                    int(item.get("endTimeUnixNano", 0))
                                    - int(item.get("startTimeUnixNano", 0)),
                                ),
                                name=name,
                                log=signal == "logs",
                                error=item.get("status", {}).get("code") == 2
                                or item.get("severityNumber", 0) >= 17,
                                product=PRODUCT in str(a)
                                or PRODUCT in msg
                                or PRODUCT in name,
                                evidence=hashlib.sha256(msg.encode()).hexdigest()
                                if label in ("reviews", "summary")
                                else "",
                            )
                        )
    return sorted(rows, key=lambda x: x["ts"]), dict(counts)


def capture(args):
    out = args.out.resolve()
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        name = "vigilbench" + secrets.token_hex(5)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        doc = compose(args.demo, name, port)
        config = tmp / "compose.json"
        config.write_text(json.dumps(doc).replace("$", "$$"))

        def run(*argv, **kw):
            return subprocess.run(
                ["docker", "compose", "-p", name, "-f", str(config), *argv],
                check=True,
                **kw,
            )

        try:
            run("up", "-d", "--no-build", "--pull", "missing")
            drive(port, args.visits, args.demo)
            time.sleep(7)
            run("stop", "otel-collector")
            for signal in ("traces", "logs"):
                run("cp", f"otel-collector:/{signal}.json", str(tmp))
            rows, counts = clean(tmp)
            imgs = run(
                "images", "--format", "json", capture_output=True, text=True
            ).stdout
        except Exception:
            run("ps", "-a")
            run("logs", "--tail", "4", "frontend-proxy", "otel-collector")
            raise
        finally:
            run("down", "--volumes", "--timeout", "4")
        (out / "records.json").write_text(json.dumps(rows))
        from investigate import incident

        incident(rows)
        manifest = dict(
            seed=42,
            visits=args.visits,
            product=PRODUCT,
            counts=counts,
            kept=len(rows),
            services=dict(collections.Counter(x["service"] for x in rows)),
            images=imgs,
            revision=subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=args.demo, text=True
            ).strip(),
            flags=hashlib.sha256(
                (args.demo / "src/flagd/demo.flagd.json").read_bytes()
            ).hexdigest(),
        )
        print(
            manifest["counts"],
            manifest["services"],
            collections.Counter(x["name"] for x in rows if x["log"]),
        )
        (out / "manifest.json").write_text(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("demo", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--visits", type=int, default=4)
    args = ap.parse_args()
    capture(args)
