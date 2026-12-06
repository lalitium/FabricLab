import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from fabriclab.config import Config, ConfigError
from fabriclab.generate import frr_config, node_setup, write_artifacts
from fabriclab.topology import Topology


def profile(**overrides):
    return {
        "name": "test",
        "topology": {"spines": 2, "leaves": 2, "hosts_per_leaf": 1},
        **overrides,
    }


class ProfileTests(unittest.TestCase):
    def test_profile_sizes(self):
        profiles = {
            "smoke": (6, 6),
            "dev": (14, 16),
            "integration": (44, 64),
            "benchmark": (84, 128),
            "stress": (168, 384),
            "extended": (328, 768),
        }
        for name, counts in profiles.items():
            with self.subTest(profile=name):
                graph = Topology(Config.load(Path(f"profiles/{name}.yaml")))
                self.assertEqual((len(graph.nodes), len(graph.links)), counts)

    def test_rejects_invalid_settings(self):
        for settings in (
            {"name": "Bad name"},
            {"seed": True},
            {"topology": {"spines": 0, "leaves": 2, "hosts_per_leaf": 1}},
            {"addressing": {"loopbacks": "10.0.0.0/24"}},
            {"addressing": {"hosts": "192.0.2.0/24"}},
            {"addressing": {"transport": "192.168.0.0/30"}},
            {"routing": {"keepalive": 2, "hold": 5}},
            {"traffic_engineering": {"stale_ms": 999}},
            {"links": {"fabric": {"rate_mbps": 0}}},
        ):
            with (
                self.subTest(settings=settings),
                self.assertRaises(ConfigError),
            ):
                Config.parse(profile(**settings))

    def test_duplicate_yaml_key(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.yaml"
            path.write_text("name: alpha\nname: beta\n")
            with self.assertRaisesRegex(ConfigError, "duplicate"):
                Config.load(path)

    def test_tenant_validation(self):
        tenant = {
            "vni": 99,
            "network": "10.64.0.0/29",
            "hosts": ["host-1-1", "host-2-1"],
        }
        graph = Topology(Config.parse(profile(tenants=[tenant])))
        self.assertEqual(graph.members["host-1-1"], (99, "10.64.0.1/29"))
        self.assertIn("vx99", node_setup(graph, graph.nodes["leaf-1"]))
        with self.assertRaises(ConfigError):
            Config.parse(profile(tenants=[tenant, {**tenant, "vni": 100}]))


class GenerationTests(unittest.TestCase):
    def setUp(self):
        self.graph = Topology(Config.parse(profile()))

    def test_numbered_links(self):
        first = self.graph.links["leaf-1:spine-1"]
        second = self.graph.links["leaf-2:spine-2"]
        self.assertEqual(
            (first.a.address, first.b.address), ("10.0.0.0/31", "10.0.0.1/31")
        )
        self.assertEqual(
            (second.a.address, second.b.address),
            ("10.0.0.6/31", "10.0.0.7/31"),
        )
        self.assertEqual(self.graph.nodes["host-2-1"].address, "10.32.0.6")

    def test_frr_export_is_local_at_leaf(self):
        conf = frr_config(self.graph, self.graph.nodes["leaf-1"])
        self.assertIn("network 10.32.0.0/30", conf)
        self.assertNotIn("network 10.32.0.4/30", conf)
        self.assertIn("route-map LOCAL out", conf)
        self.assertIn("maximum-paths 2", conf)

    def test_generation_is_repeatable(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a", Path(tmp) / "b"
            for root in (a, b):
                root.mkdir()
                write_artifacts(root, self.graph)
            self.assertEqual(
                {
                    p.relative_to(a): p.read_bytes()
                    for p in a.rglob("*")
                    if p.is_file()
                },
                {
                    p.relative_to(b): p.read_bytes()
                    for p in b.rglob("*")
                    if p.is_file()
                },
            )
        self.assertIn('"leaf-1" -- "spine-2"', self.graph.dot())
        self.assertEqual(
            self.graph.containerlab()["topology"]["defaults"]["network-mode"],
            "none",
        )

    def test_cli_generation_and_conflict(self):
        with tempfile.TemporaryDirectory() as directory:
            command = [
                sys.executable,
                "-m",
                "fabriclab",
                "--lab-dir",
                directory,
            ]
            for _ in range(2):
                subprocess.run(
                    [*command, "create", "--config", "profiles/smoke.yaml"],
                    check=True,
                    capture_output=True,
                    text=True,
                )
            with self.assertRaises(subprocess.CalledProcessError):
                subprocess.run(
                    [*command, "create", "--config", "profiles/dev.yaml"],
                    check=True,
                    capture_output=True,
                    text=True,
                )
