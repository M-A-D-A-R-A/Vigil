import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from lab import IndexTimeout, matrix, trace, verify, wait_index, workload
from report import public


class LabTests(unittest.TestCase):
    def test_agent_descendants(self):
        rows = [
            dict(
                service=svc, trace="a" * 32, span=str(i), parent=str(i - 1), log=i == 3
            )
            for i, svc in enumerate(["frontend", "product-reviews", "sql", "logger"])
        ]
        self.assertEqual(workload(rows, "agent"), rows[1:3])
        self.assertEqual(workload(rows, "storefront"), rows[:3])
        self.assertEqual(workload(rows, "mixed"), rows)

    def test_duplicate_and_wrong_trace(self):
        row = dict(
            trace="a" * 32, span="a", parent="", service="api", name="read", evidence=""
        )
        got = dict(
            trace_id=trace(row, 0, 1),
            span_id="a",
            attrs=dict(bench_id="0", bench_service="api"),
            name="read",
        )
        verify([got], [row], [0])
        with self.assertRaises(RuntimeError):
            verify([got, got], [row], [0, 1])
        with self.assertRaises(RuntimeError):
            verify([dict(got, trace_id="wrong")], [row], [0])

    def test_workload_matrix(self):
        full = list(matrix("full"))
        self.assertEqual(len(full), 81)
        self.assertFalse(any(k == "mixed" and w for k, w, *_ in full))

    def test_report_excludes_non_metrics(self):
        case = dict(
            engine="Vigil",
            workload="mixed",
            mode="burst",
            accepted=20,
            n=20,
            eps=100,
            lookup={"p95": 3},
            capture_sha="0" * 64,
            key="private",
        )
        self.assertNotIn("key", public(case))
        with self.assertRaises(ValueError):
            public(dict(case, cpu_pct="private"))
        with self.assertRaises(ValueError):
            public(dict(case, accepted=19))

    def test_stale_index_keeps_raw_diagnostics(self):
        with tempfile.TemporaryDirectory() as folder:
            d = Path(folder)
            (d / "logs").mkdir()
            (d / "logs/a.ndjson").write_text(
                '{"attrs":{"bench_id":"0"}}\n{"attrs":{"bench_id":"1"}}\n'
            )
            db = Mock(dir=d, vigil=True)
            db.count.return_value = 1
            db.request.return_value = {
                "index": {"enqueue_drops": 2},
                "sync": {"stale": True},
            }
            with self.assertRaises(IndexTimeout) as caught:
                wait_index(db, 2, dict(accepted=2), 0)
            result = caught.exception.measurements
            self.assertEqual(
                (2, 1, 2),
                (result["raw_unique"], result["indexed"], result["enqueue_drops"]),
            )
