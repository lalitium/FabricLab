import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from uuid import uuid4

from fabriclab.benchmark import Benchmark
from fabriclab.diagnosis import diagnose
from fabriclab.faults import Faults
from fabriclab.lab import Lab
from fabriclab.runtime import run
from fabriclab.scenarios import Scenario
from fabriclab.steering import NFT_TABLE, Steering
from fabriclab.telemetry import probe
from fabriclab.verify import underlay, verify


@unittest.skipUnless(
    os.environ.get("FABRIC_INTEGRATION") == "1", "set FABRIC_INTEGRATION=1"
)
class LiveFabricTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("containerlab") or not shutil.which("docker"):
            raise RuntimeError("Docker and Containerlab are required")
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        root = Path(temporary.name)
        profile = root / "profile.yaml"
        token = uuid4().hex[:8]
        profile.write_text(
            Path("profiles/smoke.yaml")
            .read_text()
            .replace("fabric-smoke", f"test-{token}")
        )
        cls.root = root / "lab"
        cls.host_routes = run(["ip", "-j", "route", "show", "default"]).stdout
        cls.lab = Lab.create(cls.root, profile)
        cls.addClassCleanup(cls.cleanup_lab)
        cls.lab.deploy()
        if not verify(cls.lab.runtime, check_all=True)["ok"]:
            raise RuntimeError("Smoke lab did not converge")

    @classmethod
    def cleanup_lab(cls):
        cls.lab.destroy()
        assert (
            cls.host_routes
            == run(["ip", "-j", "route", "show", "default"]).stdout
        )

    def test_underlay_and_idempotent_deploy(self):
        before = self.lab.runtime.refresh()
        self.assertTrue(self.lab.deploy()["deployed"])
        after = self.lab.runtime.refresh()
        self.assertEqual(
            {node: row["Id"] for node, row in before.items()},
            {node: row["Id"] for node, row in after.items()},
        )
        self.assertTrue(verify(self.lab.runtime, check_all=True)["ok"])

    def test_failure_and_diagnosis(self):
        faults = Faults(self.lab.runtime)
        injected = faults.inject("link-down", "leaf-1:spine-1")
        try:
            routes = underlay(self.lab.runtime)["paths"]
            self.assertTrue(all(row["spines"] == [2] for row in routes))
            self.assertTrue(
                probe(self.lab.runtime, "host-1-1", "10.32.0.6", count=2)["ok"]
            )
            findings = diagnose(self.lab.runtime)["findings"]
            self.assertTrue(
                any(
                    row["kind"] == "link-down"
                    and row["subject"] == "leaf-1:spine-1"
                    for row in findings
                )
            )
        finally:
            faults.restore(injected["id"])
        self.assertTrue(verify(self.lab.runtime, check_all=True)["ok"])

    def _nft_counter(self, name):
        report = self.lab.runtime.json(
            "leaf-1", "nft", "-j", "list", "counter", "ip", NFT_TABLE, name
        )
        return next(
            item["counter"]["packets"]
            for item in report["nftables"]
            if "counter" in item
        )

    def _udp(self, bench, port):
        return bench._job(
            "host-1-1",
            "udp",
            {
                "address": "10.32.0.2",
                "destination": "10.32.0.6",
                "start_ns": time.monotonic_ns() + 350_000_000,
                "interval_ns": 25_000_000,
                "count": 12,
                "source_port": port,
            },
        )

    def test_flow_pin_and_expired_controller_lease(self):
        bench = Benchmark(
            self.lab.runtime, self.root / "workload", Scenario("uniform"), 42
        )
        bench._start_server("host-1-1")
        bench._start_server("host-2-1")
        try:
            self._exercise_pins(bench)
        finally:
            bench._stop_server("host-1-1")
            bench._stop_server("host-2-1")
            # SIGKILL intentionally skips the controller's normal cleanup.
            for leaf in self.lab.graph.leaves:
                Steering(self.lab.runtime, leaf.name).clear()
            (self.root / "controller.json").unlink(missing_ok=True)

    def _exercise_pins(self, bench):
        ctl = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "fabriclab",
                "--lab-dir",
                str(self.root),
                "controller",
                "start",
                "--policy",
                "adaptive",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            state = self.root / "controller.json"
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if ctl.poll() is not None:
                    self.fail(ctl.stderr.read())
                if (
                    state.exists()
                    and json.loads(state.read_text())["destinations"] == 2
                ):
                    break
                time.sleep(0.1)
            else:
                self.fail("Controller did not publish eligible paths")
            initial = self._udp(bench, 40081)
            self.assertTrue(
                all(row["received_ns"] is not None for row in initial)
            )
            self.assertEqual(self._nft_counter("new_flows"), 1)
            self.assertGreaterEqual(
                self._nft_counter("pinned"), len(initial) - 1
            )
            pinned = self._nft_counter("pinned")
            again = self._udp(bench, 40081)
            self.assertTrue(
                all(row["received_ns"] is not None for row in again)
            )
            self.assertEqual(self._nft_counter("new_flows"), 1)
            self.assertGreater(self._nft_counter("pinned"), pinned)
            flow = self.lab.runtime.exec(
                "leaf-1", "conntrack", "-L", "-p", "udp", "--sport", "40081"
            ).stdout
            mark = re.search(r"\bmark=([12])\b", flow)
            self.assertIsNotNone(mark)
            faults = Faults(self.lab.runtime)
            fault = faults.inject("link-down", f"leaf-1:spine-{mark[1]}")
            try:
                time.sleep(1.3)
                rerouted = self._udp(bench, 40081)
                self.assertTrue(
                    all(row["received_ns"] is not None for row in rerouted)
                )
                self.assertEqual(self._nft_counter("invalidated"), 1)
            finally:
                faults.restore(fault["id"])
            self.assertTrue(verify(self.lab.runtime)["ok"])
            ctl.kill()
            ctl.wait(timeout=5)
            time.sleep(
                self.lab.graph.config.engineering.stale_ms / 1000 + 0.25
            )
            prior = self._nft_counter("new_flows")
            fallback = self._udp(bench, 40082)
            self.assertTrue(
                all(row["received_ns"] is not None for row in fallback)
            )
            self.assertEqual(self._nft_counter("new_flows"), prior)
            self.assertTrue(underlay(self.lab.runtime)["ok"])
        finally:
            if ctl.poll() is None:
                ctl.terminate()
                ctl.wait(timeout=10)
            ctl.stderr.close()


@unittest.skipUnless(
    os.environ.get("FABRIC_INTEGRATION") == "1", "set FABRIC_INTEGRATION=1"
)
class LiveOverlayTests(unittest.TestCase):
    def test_evpn_mtu_and_forced_onlink_tenant_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "profile.yaml"
            name = f"overlay-{uuid4().hex[:8]}"
            profile.write_text(
                Path("profiles/overlay.yaml")
                .read_text()
                .replace("fabric-overlay", name)
            )
            lab = Lab.create(root / "lab", profile)
            try:
                lab.deploy()
                checks = verify(lab.runtime, check_all=True)
                self.assertTrue(checks["ok"], checks)
                lab.runtime.exec(
                    "host-1-1",
                    "ip",
                    "route",
                    "add",
                    "10.64.2.2/32",
                    "dev",
                    "eth2",
                    "scope",
                    "link",
                )
                blocked = probe(
                    lab.runtime,
                    "host-1-1",
                    "10.64.2.2",
                    interface="eth2",
                    count=2,
                )
                self.assertFalse(blocked["ok"])
                self.assertEqual(blocked["received"], 0)
            finally:
                lab.destroy()


@unittest.skipUnless(
    os.environ.get("FABRIC_INTEGRATION") == "1", "set FABRIC_INTEGRATION=1"
)
class LiveHybridTests(unittest.TestCase):
    def test_external_bgp_withdrawal_preserves_ospf_ecmp(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            profile = root / "profile.yaml"
            name = f"hybrid-{uuid4().hex[:8]}"
            profile.write_text(
                Path("profiles/hybrid.yaml")
                .read_text()
                .replace("fabric-hybrid", name)
                .replace("routing:\n", "routing:\n  bfd: true\n")
            )
            lab = Lab.create(root / "lab", profile)
            try:
                lab.deploy()
                checked = verify(lab.runtime, check_all=True)
                self.assertTrue(checked["ok"], checked)
                sessions = checked["routing"]["sessions"]
                self.assertEqual(
                    sum(row["protocol"] == "ospf" for row in sessions), 8
                )
                self.assertEqual(
                    sum(row["protocol"] == "ebgp" for row in sessions), 2
                )
                self.assertTrue(
                    all(
                        row["bfd"] == "up"
                        for row in sessions
                        if row["protocol"] == "ospf"
                    )
                )
                self.assertTrue(
                    all(
                        row["spines"] == [1, 2]
                        for row in checked["routing"]["paths"]
                    )
                )
                faults = Faults(lab.runtime)
                changed = faults.inject("bgp-down", "spine-1:external-1")
                try:
                    deadline = time.monotonic() + 12
                    while time.monotonic() < deadline:
                        current = underlay(lab.runtime)
                        if not current["external"]["ospf_learned"]:
                            break
                        time.sleep(0.2)
                    else:
                        self.fail("OSPF kept the withdrawn external route")
                    self.assertTrue(
                        all(
                            row["spines"] == [1, 2] for row in current["paths"]
                        )
                    )
                    self.assertTrue(
                        probe(
                            lab.runtime,
                            "host-1-1",
                            lab.graph.nodes["host-2-1"].address,
                            count=1,
                        )["ok"]
                    )
                    self.assertFalse(
                        probe(lab.runtime, "host-1-1", "172.30.0.1", count=1)[
                            "ok"
                        ]
                    )
                finally:
                    faults.restore(changed["id"])
                self.assertTrue(verify(lab.runtime, check_all=True)["ok"])
            finally:
                lab.destroy()
