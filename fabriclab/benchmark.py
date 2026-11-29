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

    def _failure_target(self, source, target) -> tuple[str, str, int]:
        # Choose a tuple that currently uses spine 1 in native ECMP.
        link = next(
            link
            for link in self.graph.adjacent[source.name]
            if link.kind == "access"
        )
        iif = link.ends(source.leaf)[0].interface
        commands = (
            "\n".join(
                f"route get {target.address} from {source.address} "
                f"iif {iif} ipproto udp sport {port} dport {UDP_PORT}"
                for port in range(49121, 49185)
            )
            + "\n"
        )
        result = self.rt.exec(
            source.leaf, "ip", "-j", "-4", "-batch", "-", stdin=commands
        )
        routes = [
            json.loads(line)[0]["dev"] for line in result.stdout.splitlines()
        ]
        port = next(
            (index + 49121 for index, dev in enumerate(routes) if dev == "s1"),
            49121,
        )
        kind = self.scenario.fault
        target_id = f"{source.leaf}:spine-1"
        if kind in ("bgpd-stop", "spine-down"):
            target_id = "spine-1"
        elif kind == "agent-stop":
            target_id = source.leaf
        elif kind == "controller-pause":
            target_id = ""
        return kind, target_id, port

    def _failure(self, source, target, policy: str, samples: list) -> dict:
        start = monotonic_ns() + 650_000_000
        kind, resource, port = self._failure_target(source, target)
        with ThreadPoolExecutor(max_workers=1) as jobs:
            future = jobs.submit(
                self._job,
                source.name,
                "udp",
                {
                    "address": source.address,
                    "destination": target.address,
                    "start_ns": start,
                    "count": self.scenario.duration_ms // 25,
                    "interval_ns": 25_000_000,
                    "source_port": port,
                },
            )
            sleep(max(0, (start + 750_000_000 - monotonic_ns()) / 1e9))
            fault = self.faults.inject(kind, resource)
            try:
                probes = future.result()
            finally:
                self.faults.restore(fault["id"])
        metrics = recovery_metrics(probes, fault["timestamp"])
        baseline = next(
            (
                sample.get("fib_source")
                for sample in reversed(samples)
                if sample["timestamp"] < fault["timestamp"]
                and sample.get("fib_source")
            ),
            [],
        )
        changed = next(
            (
                sample
                for sample in samples
                if sample["timestamp"] >= fault["timestamp"]
                and len(sample.get("fib_source", [])) < len(baseline)
            ),
            None,
        )
        metrics["fib_withdrawal_ms"] = (
            (changed["timestamp"] - fault["timestamp"]) * 1000
            if changed
            else None
        )
        return {
            "policy": policy,
            "fault": fault,
            "probes": probes,
            "metrics": metrics,
        }

    def _trial(
        self, destination: Path, policy: str, flows: dict, details: dict
    ) -> dict:
        destination.mkdir()
        stop, sample_stop = Event(), Event()
        samples = []
        failure = None
        if self.scenario.pattern == "failure":
            first = self.graph.hosts[0]
            failure = (
                first,
                next(
                    host
                    for host in self.graph.hosts
                    if host.leaf != first.leaf
                ),
            )
        controller = None
        if policy != "ecmp":
            controller_rt = type(self.rt)(self.graph, self.rt.directory)
            controller = Controller(
                controller_rt, policy, destination / "decisions.jsonl"
            )

        def reset(leaf):
            for proto, port in (("tcp", TCP_PORT), ("udp", UDP_PORT)):
                self.rt.exec(
                    leaf,
                    "conntrack",
                    "-D",
                    "-p",
                    proto,
                    "--dport",
                    str(port),
                    check=False,
                )

        parallel((node.name for node in self.graph.leaves), reset)
        with ThreadPoolExecutor(max_workers=2) as threads:
            task = (
                threads.submit(controller.serve, stop) if controller else None
            )
            sampler = threads.submit(
                self._sample, samples, sample_stop, failure
            )
            try:
                if controller:
                    deadline = monotonic() + 20
                    while monotonic() < deadline:
                        if task.done():
                            task.result()
                        if controller.state.exists():
                            state = json.loads(controller.state.read_text())
                            if state["destinations"] and not state["errors"]:
                                break
                        sleep(0.1)
                    else:
                        raise LabError(
                            "Controller failed to establish fresh paths"
                        )
                else:
                    sleep(0.6)
                before = host_counters()
                usage = os.times()
                if failure:
                    result = self._failure(*failure, policy, samples)
                else:
                    result = self._tcp(flows, policy)
                result["host"] = host_summary(before, host_counters())
                current = os.times()
                result["orchestration_cpu_s"] = (
                    current.user + current.system - usage.user - usage.system
                )
            finally:
                stop.set()
                sample_stop.set()
                if task:
                    task.result()
                sampler.result()
        result["details"] = details
        result["metrics"]["imbalance"] = imbalance(samples)
        atomic_json(destination / "result.json", result)
        atomic_json(destination / "telemetry.json", samples)
        return result

    def run(self, policies: tuple[str, ...], repetitions: int) -> dict:
        if (
            not policies
            or len(policies) != len(set(policies))
            or any(policy not in POLICIES for policy in policies)
        ):
            raise LabError(
                "Choose unique policies from ecmp, static, least and adaptive"
            )
        if len(self.graph.leaves) < 2:
            raise LabError("Benchmarks require two leaves")
        with lock(self.rt.directory / ".benchmark.lock", nonblocking=True):
            self.rt.refresh()
            if self.faults.list() or not underlay(self.rt)["ok"]:
                raise LabError("Restore faults and verify the underlay first")
            with lock(
                self.rt.directory / ".controller.lock", nonblocking=True
            ):
                stale = self.rt.directory / "controller.json"
                stale.unlink(missing_ok=True)
                parallel(
                    (leaf.name for leaf in self.graph.leaves),
                    lambda leaf: Steering(self.rt, leaf).clear(),
                )
            self.directory.mkdir(parents=True, exist_ok=False)
            for name in ("profile.yaml", "topology.clab.yml", "topology.json"):
                shutil.copyfile(
                    self.rt.directory / name, self.directory / name
                )
            package = self.rt.exec(
                self.graph.spines[0].name,
                "dpkg-query",
                "-W",
                "frr",
                "iproute2",
                "nftables",
            )
            metadata = {
                "seed": self.seed,
                "scenario": asdict(self.scenario),
                "policies": policies,
                "repetitions": repetitions,
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "kernel": platform.release(),
                "cpus": os.cpu_count(),
                "packages": package.stdout.splitlines(),
                "image": next(iter(self.rt.containers.values()))["Image"],
                "docker": run(
                    ["docker", "version", "--format", "{{.Server.Version}}"]
                ).stdout.strip(),
                "containerlab": run(["containerlab", "version"])
                .stdout.split("version:")[-1]
                .splitlines()[0]
                .strip(),
            }
            atomic_json(self.directory / "metadata.json", metadata)
            hosts = [node.name for node in self.graph.hosts]
            order = Random(self.seed)
            rows = []
            try:
                parallel(hosts, self._start_server)
                for repeat in range(repetitions):
                    seed = (self.seed + repeat) % 2**32
                    flows, details = (
                        ({}, {})
                        if self.scenario.pattern == "failure"
                        else plan(
                            self.rt, self.scenario, seed, self._collision_ports
                        )
                    )
                    randomized = list(policies)
                    order.shuffle(randomized)
                    for policy in randomized:
                        location = (
                            self.directory / f"{repeat + 1:03d}-{policy}"
                        )
                        if self.scenario.pattern == "failure":
                            deadline = monotonic() + 12
                            while not underlay(self.rt)["ok"]:
                                if monotonic() >= deadline:
                                    raise LabError(
                                        "Underlay failed to recover"
                                    )
                                sleep(0.3)
                        result = self._trial(
                            location, policy, flows, {"seed": seed, **details}
                        )
                        rows.append(
                            {
                                "trial": location.name,
                                "policy": policy,
                                "metrics": result["metrics"],
                                "host": result["host"],
                            }
                        )
                        atomic_json(self.directory / "index.json", rows)
            finally:
                parallel(hosts, self._stop_server)
        return {
            "run": str(self.directory),
            "trials": len(rows),
            "results": rows,
        }
