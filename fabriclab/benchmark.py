import json
import os
import platform
import shutil
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from random import Random
from threading import Event
from time import monotonic, monotonic_ns, sleep

from .config import POLICIES
from .controller import Controller
from .faults import Faults
from .measure import (
    flow_metrics,
    host_counters,
    host_summary,
    imbalance,
    recovery_metrics,
)
from .routing import candidate_paths
from .runtime import LabError, atomic_json, lock, parallel, run
from .scenarios import Scenario, plan
from .steering import Steering
from .telemetry import Collector, fresh_tables
from .verify import underlay
from .workload import TCP_PORT, UDP_PORT

WORKER = "/usr/local/lib/fabriclab-workload.py"


class Benchmark:
    def __init__(self, rt, directory: Path, scenario: Scenario, seed: int):
        self.rt = rt
        self.graph = rt.graph
        self.directory = directory
        self.scenario = scenario
        self.seed = seed
        self.faults = Faults(rt)

    def _start_server(self, name: str) -> None:
        node = self.graph.nodes[name]
        source = Path(__file__).with_name("workload.py").read_text()
        self._stop_server(name)
        self.rt.exec(name, "sh", "-ec", f"cat > {WORKER}", stdin=source)
        self.rt.exec(name, "sh", "-ec", "rm -f /run/fabric-workload.pid")
        run(
            [
                "docker",
                "exec",
                "-d",
                self.rt.containers[name]["Id"],
                "python3",
                WORKER,
                "serve",
                node.address,
                str(TCP_PORT),
                str(UDP_PORT),
            ]
        )
        deadline = monotonic() + 5
        while monotonic() < deadline:
            if (
                self.rt.exec(
                    name, "test", "-s", "/run/fabric-workload.pid", check=False
                ).returncode
                == 0
            ):
                return
            sleep(0.05)
        raise LabError(f"{name}: workload server did not start")

    def _stop_server(self, name: str) -> None:
        self.rt.exec(
            name,
            "sh",
            "-ec",
            "if test -s /run/fabric-workload.pid; then "
            "p=$(cat /run/fabric-workload.pid); "
            f'if grep -aq {WORKER} "/proc/$p/cmdline"; then kill "$p"; fi; '
            "rm -f /run/fabric-workload.pid; fi",
            check=False,
        )

    def _job(self, node: str, name: str, data: dict):
        try:
            result = self.rt.exec(
                node,
                "python3",
                WORKER,
                name,
                stdin=json.dumps(data),
                timeout=150,
            )
            return json.loads(result.stdout)
        except (LabError, ValueError) as exc:
            raise LabError(f"{node} workload failed: {exc}") from exc

    def _collision_ports(self, source, destination, ports, reserved):
        leaf = source.leaf
        link = self.graph.links[f"{leaf}:{source.name}"]
        iif = link.ends(leaf)[0].interface
        candidates = [port for port in ports if port not in reserved]
        scope = (
            f'iifname "{iif}" ip saddr {source.address} '
            f"ip daddr {destination.address} tcp dport {TCP_PORT}"
        )
        script = (
            "table ip fabriclab_calibrate {\n"
            "set selected { type inet_service; flags dynamic; size 512; }\n"
            "set other { type inet_service; flags dynamic; size 512; }\n"
            "chain observe {\n"
            "type filter hook forward priority filter; policy accept;\n"
            f'{scope} oifname "s1" add @selected {{ tcp sport }}\n'
            f'{scope} oifname != "s1" add @other {{ tcp sport }}\n'
            "}\n"
            "}\n"
        )
        self.rt.exec(
            leaf,
            "nft",
            "delete",
            "table",
            "ip",
            "fabriclab_calibrate",
            check=False,
        )
        self.rt.exec(leaf, "nft", "-f", "-", stdin=script)
        try:
            flows = [
                {
                    "address": destination.address,
                    "source_port": port,
                    "offset_ns": i * 5_000_000,
                    "size": 16_384,
                }
                for i, port in enumerate(candidates)
            ]
            results = self._job(
                source.name,
                "tcp",
                {
                    "address": source.address,
                    "start_ns": monotonic_ns() + 400_000_000,
                    "flows": flows,
                },
            )

            def seen(name):
                data = self.rt.json(
                    leaf,
                    "nft",
                    "-j",
                    "list",
                    "set",
                    "ip",
                    "fabriclab_calibrate",
                    name,
                )
                return {
                    (item["elem"]["val"] if isinstance(item, dict) else item)
                    for entry in data["nftables"]
                    if "set" in entry
                    for item in entry["set"].get("elem", [])
                }

            verified = seen("selected") - seen("other")
            return [
                row["source_port"]
                for row in results
                if row["error"] is None and row["source_port"] in verified
            ]
        finally:
            self.rt.exec(
                leaf, "nft", "delete", "table", "ip", "fabriclab_calibrate"
            )

    def _sample(self, output: list, stop: Event, failure=None) -> None:
        monitor = Collector(self.rt)
        names = [node.name for node in self.graph.routers]
        while not stop.is_set():
            raw, values = monitor.collect(names)
            record = {
                "timestamp": monotonic(),
                "interfaces": [asdict(row) for row in values.values()],
                "errors": {
                    node: data["errors"]
                    for node, data in raw.items()
                    if data.get("errors")
                },
            }
            if failure:
                source, target = failure
                tables, live = fresh_tables(raw, values, 4, monotonic())
                # Keep carrier and FIB convergence distinct.
                record["fib_paths"] = candidate_paths(
                    self.graph,
                    source.leaf,
                    target.leaf,
                    target.prefix,
                    tables,
                    live,
                )
                record["fib_source"] = sorted(
                    hop.interface
                    for hop in tables.get(source.leaf, {}).get(
                        target.prefix, ()
                    )
                )
            output.append(record)
            stop.wait(0.5)

    def _tcp(self, flows: dict, policy: str) -> dict:
        start = monotonic_ns() + 700_000_000
        result = parallel(
            flows,
            lambda host: self._job(
                host,
                "tcp",
                {
                    "address": self.graph.nodes[host].address,
                    "start_ns": start,
                    "flows": flows[host],
                },
            ),
            workers=len(flows),
        )
        rows = [row for group in result.values() for row in group]
        return {
            "policy": policy,
            "start_ns": start,
            "flows": rows,
            "metrics": flow_metrics(rows),
        }
