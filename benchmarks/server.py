"""Local, isolated database processes for the Vigil benchmark suite."""

import http.client
import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import urlencode

from opentelemetry.proto.logs.v1.logs_pb2 import LogsData

ROOT = Path(__file__).resolve().parents[1]


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, home, workers):
        self.home = home
        self.workers = workers
        self.vigil = not workers
        self.dir = home / "data"
        self.key = ""
        self.project = ""
        self.port = port()
        self.health = port()
        self.client = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)

    def request(self, path, payload=None, raw=False):
        b = payload if raw or payload is None else json.dumps(payload).encode()
        self.client.request(
            "GET" if b is None else "POST",
            path,
            b,
            {"Content-Type": "application/x-protobuf" if raw else "application/json"},
        )
        r = self.client.getresponse()
        data = r.read()
        if r.status // 100 != 2:
            raise ValueError(f"HTTP {r.status} {data[:150]!r}")
        return data if raw else json.loads(data)

    def probe_logs(self):
        log = LogsData()
        rec = log.resource_logs.add().scope_logs.add().log_records.add()
        rec.body.string_value = "lab-log-probe"
        rec.time_unix_nano = time.time_ns()
        try:
            self.request("/v1/logs", log.SerializeToString(), True)
            return "endpoint accepted, native log readback unverified"
        except ValueError as e:
            return str(e)[:8]

    def start(self):
        addr = f"127.0.0.1:{self.port}"
        env = dict(
            HOME=str(self.home),
            PATH=os.environ["PATH"],
            VIGIL_ADDR=addr,
            VIGIL_DATA_DIR=str(self.dir),
        )
        if self.vigil:
            cmd = [ROOT / "bin/vigil", "serve"]
        else:
            cmd = [
                (ROOT / "bin/trajectdb") if (ROOT / "bin/trajectdb").is_file() else (shutil.which("trajectdb") or ROOT / "trajectdb"),
                "serve",
                "--bind",
                addr,
                "--health-bind",
                f"127.0.0.1:{self.health}",
                "--data",
                self.dir,
                "--workers",
                str(self.workers),
                "--wal-fsync-every",
                "1",
            ]
        with (self.home / "server.log").open("ab") as f:
            self.proc = subprocess.Popen(cmd, env=env, stdout=f, stderr=f)
        for _ in range(600):
            if self.proc.poll() is not None:
                raise RuntimeError((self.home / "server.log").read_text()[-400:])
            try:
                with socket.create_connection(("127.0.0.1", self.port), 0.2):
                    break
            except OSError:
                time.sleep(0.05)
        else:
            raise TimeoutError("database startup")
        if self.vigil and not self.project:
            info = self.request("/api/projects", dict(name="benchmark"))
            self.project = info["project"]["id"]
            self.key = info["ingest_key"]

    def stop(self, crash=False):
        self.client.close()
        if self.proc.poll() is None:
            self.proc.kill() if crash else self.proc.terminate()
            try:
                self.proc.wait(45)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
                raise

    def sql(self, q):
        return self.request("/api/v1/query", {"sql": q})["rows"]

    def count(self):
        if self.vigil:
            return self.request(
                "/api/logs?" + urlencode(dict(project_id=self.project, limit=1))
            )["total"]
        return self.sql("SELECT count(*) AS n FROM spans")[0]["n"]

    def query(self, params, where):
        if not self.vigil:
            return self.sql("SELECT * FROM spans WHERE " + where + " LIMIT 1000")
        rows = []
        for page in range(1, 11):
            result = self.request(
                "/api/logs?"
                + urlencode(
                    dict(project_id=self.project, limit=100, page=page, **params)
                )
            )
            rows.extend(result["events"] or [])
            if len(rows) >= result["total"]:
                break
        return rows
