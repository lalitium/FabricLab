import unittest

from fabriclab.measure import flow_metrics, quantile, recovery_metrics
from fabriclab.report import chart, summarize
from fabriclab.scenarios import Scenario


class MeasureTests(unittest.TestCase):
    def test_fct_excludes_failed_flows(self):
        results = [
            {
                "size": 80,
                "start_ns": 0,
                "end_ns": t,
                "delivered": n,
                "kind": "mouse",
            }
            for t, n in [(1_000_000, 80), (2_000_000, 80), (5_000_000, 0)]
        ]
        summary = flow_metrics(results)
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["mouse"]["p50_ms"], 1.5)
        self.assertIsNone(summary["elephant"]["p99_ms"])

    def test_recovery_requires_five_successes(self):
        results = [
            {
                "sent_ns": i * 25_000_000,
                "received_ns": i * 25_000_000 + 800000
                if i not in (2, 4)
                else None,
            }
            for i in range(10)
        ]
        summary = recovery_metrics(results, 0.05)
        self.assertEqual(summary["recovery_ms"], 75)
        self.assertEqual(summary["loss_pct"], 25)

    def test_interpolation(self):
        self.assertEqual(quantile([1, 5], 0.75), 4)
        self.assertIsNone(quantile([], 0.5))


class ReportingTests(unittest.TestCase):
    def test_host_pressure_is_excluded_from_summary(self):
        rows = [
            {
                "policy": "ecmp",
                "metrics": {"mouse": {"p99_ms": val}},
                "host": {"host_pressure": busy},
            }
            for val, busy in [(10, False), (12, False), (200, True)]
        ]
        summary = summarize(rows, False)
        self.assertEqual(summary[0]["median"], 11)
        self.assertEqual(summary[0]["n"], 2)
        self.assertIn(
            "interquartile range", chart(summary, "mouse.p99_ms", "ms")
        )

    def test_scenario_definition(self):
        scenario = Scenario.load("experiments/scenarios/collision.yaml")
        self.assertEqual(scenario.pattern, "collision")
        self.assertGreater(scenario.elephant_bytes, scenario.mouse_bytes)
