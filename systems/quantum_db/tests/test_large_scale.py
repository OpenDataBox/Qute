from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from qdb.large_scale import BenchmarkConfig, run_large_scale_benchmark, write_report


class LargeScaleBenchmarkTests(unittest.TestCase):
    def test_streaming_benchmark_reports_exact_and_approximate_operators(self) -> None:
        report = run_large_scale_benchmark(BenchmarkConfig(sizes=(2_000,), reservoir_size=256, tn_train_samples=128, tn_draws=64))
        item = report["results"][0]
        self.assertEqual(item["traversal"]["rows"], 2_000)
        self.assertGreater(item["traversal"]["predicate_matches"], 0)
        self.assertEqual(item["cardinality"]["qute_c0_sample_count"], item["sampling"]["predicate_sample_hits"])
        self.assertEqual(item["sampling"]["tn_draw_count"], 64 * 4)
        self.assertGreater(item["cardinality"]["distinct_exact"], 0)
        with tempfile.TemporaryDirectory() as directory:
            json_path, markdown_path = write_report(report, Path(directory))
            self.assertTrue(json_path.exists())
            self.assertIn("Scan rows/s", markdown_path.read_text(encoding="utf-8"))
