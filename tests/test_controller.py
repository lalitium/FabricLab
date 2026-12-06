import unittest

from test_topology import profile

from fabriclab.config import Config, Engineering
from fabriclab.policy import Load, Policy
from fabriclab.routing import NextHop, candidate_paths, fib
from fabriclab.steering import Destination, declaration, transaction
from fabriclab.telemetry import Counter, deltas, fresh_tables
from fabriclab.topology import Topology


class RoutingTests(unittest.TestCase):
    def test_kernel_fib_ignores_dead_next_hops(self):
        rows = [
            {
                "dst": "10.32.0.4/30",
                "nexthops": [
                    {
                        "gateway": "10.0.0.1",
                        "dev": "s1",
                        "flags": ["linkdown"],
                    },
                    {"gateway": "10.0.0.3", "dev": "s2"},
                ],
            }
        ]
        self.assertEqual(
            fib(rows), {"10.32.0.4/30": {NextHop("s2", "10.0.0.3")}}
        )

    def test_both_hops_and_all_carriers_are_required(self):
        graph = Topology(Config.parse(profile()))
        prefix = "10.32.0.4/30"
        live = {
            (end.node, end.interface)
            for link in graph.links.values()
            for end in (link.a, link.b)
        }
        tables = {
            "leaf-1": {prefix: {NextHop("s1", "10.0.0.1")}},
            "spine-1": {prefix: {NextHop("l2", "10.0.0.4")}},
        }

        def eligible():
            return candidate_paths(
                graph, "leaf-1", "leaf-2", prefix, tables, live
            )

        self.assertEqual(eligible(), (1,))
        live.remove(("leaf-2", "s1"))
        self.assertEqual(eligible(), ())
        live.add(("leaf-2", "s1"))
        tables["spine-1"].clear()
        self.assertEqual(eligible(), ())


class TelemetryTests(unittest.TestCase):
    def test_counter_resets_and_recreation(self):
        a = Counter(1, (1,), 50, 3, 1)
        b = Counter(2, (1,), 100, 7, 2)
        self.assertEqual(deltas(a, b), (1, 50, 4, 1))
        self.assertIsNone(deltas(b, a))
        self.assertIsNone(deltas(a, Counter(2, (2,), 100, 7, 2)))
        self.assertIsNone(deltas(b, Counter(3, (1,), 1, 8, 2)))

    def test_stale_samples_are_excluded(self):
        rows = {
            "old": {"started": 5, "links": [], "routes": []},
            "good": {"started": 9, "links": [], "routes": []},
            "future": {"started": 11, "links": [], "routes": []},
        }
        self.assertEqual(fresh_tables(rows, {}, 3, 10), ({"good": {}}, set()))


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.key = ("leaf-1", "10.32.0.4/30")
        self.low = Load(0.1, 0, 0)
        self.high = Load(0.8, 1, 0.1)

    def test_adaptive_dwell_and_failure_bypass(self):
        policy = Policy(
            "adaptive", Engineering(alpha=1, min_dwell_ms=1000), 42
        )
        self.assertEqual(
            policy.choose(self.key, {1: self.low, 2: self.high}, 0, 0)[0], (1,)
        )
        self.assertEqual(
            policy.choose(self.key, {1: self.high, 2: self.low}, 0.4, 1)[0],
            (1,),
        )
        self.assertEqual(
            policy.choose(self.key, {1: self.high, 2: self.low}, 1.1, 0)[0],
            (1,),
        )
        choice, decision, budget = policy.choose(
            self.key, {2: self.low}, 1.2, 0
        )
        self.assertEqual(
            (choice, decision["reason"], budget), ((2,), "path-withdrawn", 0)
        )

    def test_queue_work_changes_adaptive_selection(self):
        policy = Policy("adaptive", Engineering(alpha=1), 42)
        raw = {1: Load(0.1, 1, 0), 2: Load(0.2, 0, 0)}
        self.assertEqual(
            Policy("least", Engineering(), 42).choose(self.key, raw, 0, 3)[0],
            (1,),
        )
        self.assertEqual(policy.choose(self.key, raw, 0, 3)[0], (2,))
        self.assertEqual(
            policy.choose(self.key, {1: self.low, 2: None}, 1, 3)[0], ()
        )

    def test_static_hash_uses_all_eligible_options(self):
        option = Policy("static", Engineering(), 42)
        self.assertEqual(
            option.choose(self.key, {2: None, 1: None}, 0, 1)[0], (1, 2)
        )


class SteeringTests(unittest.TestCase):
    def test_rules_scope_and_timeout(self):
        script = declaration(("h1", "h2"), 75)
        self.assertIn('iifname { "h1", "h2" } ip daddr @fresh', script)
        self.assertIn("established: 75", script)
        self.assertIn("ct mark . ip daddr @eligible", script)
        self.assertIn("ct mark set 65535", script)

    def test_atomic_update_retires_old_choices(self):
        rows = [Destination("10.32.0.6", "10.32.0.4/30", (1, 2), (2,))]
        script, groups = transaction(rows, {(1, 2): "path_1_2"}, 3350, 42)
        self.assertIn("flush map ip fabriclab choices", script)
        self.assertIn("delete chain ip fabriclab path_1_2", script)
        self.assertIn("2 . 10.32.0.6 timeout 3350ms", script)
        self.assertEqual(groups, {(2,): "path_2"})
