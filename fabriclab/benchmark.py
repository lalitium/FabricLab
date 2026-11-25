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
