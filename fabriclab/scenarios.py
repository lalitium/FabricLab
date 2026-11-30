from collections import defaultdict
from dataclasses import dataclass
from itertools import permutations
from pathlib import Path
from random import Random

import yaml

from .config import Loader, integer, mapping
from .runtime import LabError
from .workload import TCP_PORT


@dataclass(frozen=True)
class Scenario:
    pattern: str
    flows: int = 24
    mouse_bytes: int = 16384
    elephant_bytes: int = 4194304
    elephants: int = 4
    duration_ms: int = 4500
    fault: str = "link-down"

    @classmethod
    def load(cls, name: str) -> "Scenario":
        path = Path(name)
        raw = {"pattern": name}
        if path.is_file():
            raw = yaml.load(path.read_text(), Loader=Loader)
        fields = mapping(raw, "scenario", *cls.__dataclass_fields__)
        pattern = fields.get("pattern")
        if pattern not in (
            "uniform",
            "collision",
            "mixed",
            "incast",
            "all-to-all",
            "changing",
            "failure",
        ):
            raise LabError(f"Unknown workload: {pattern}")
        fault = fields.get("fault", "link-down")
        if fault not in (
            "link-down",
            "silent-drop",
            "bgp-down",
            "spine-down",
            "bgpd-stop",
            "controller-pause",
            "agent-stop",
        ):
            raise LabError(f"Unsupported experiment fault: {fault}")
        return cls(
            pattern,
            integer(fields.get("flows", 24), 1, 2048, "flows"),
            integer(
                fields.get("mouse_bytes", 16384), 1, 1048576, "mouse_bytes"
            ),
            integer(
                fields.get("elephant_bytes", 4194304),
                1,
                128 * 1048576,
                "elephant_bytes",
            ),
            integer(fields.get("elephants", 4), 1, 64, "elephants"),
            integer(
                fields.get("duration_ms", 4500), 1000, 120000, "duration_ms"
            ),
            fault,
        )


def plan(rt, scenario: Scenario, seed: int, observe) -> tuple[dict, dict]:
    rng = Random(seed)
    hosts = rt.graph.hosts
    pairs = [(a, b) for a, b in permutations(hosts, 2) if a.leaf != b.leaf]
    if not pairs:
        raise LabError("Workloads require at least two leaves")
    flows = []
    metadata = {}
    used = set()

    def add(source, destination, size, offset, port=None, kind="mouse"):
        if port is None:
            port = rng.randrange(20000, 49000)
            while (source.name, port) in used:
                port = rng.randrange(20000, 49000)
        used.add((source.name, port))
        flows.append(
            {
                "source": source.name,
                "destination": destination.name,
                "address": destination.address,
                "source_port": port,
                "offset_ns": int(offset * 1e6),
                "size": size,
                "kind": kind,
                "port": TCP_PORT,
            }
        )

    if scenario.pattern in ("collision", "mixed", "changing"):
        a, b = pairs[0]
        if scenario.pattern == "collision":
            senders = [host for host in hosts if host.leaf == a.leaf]
            receivers = [host for host in hosts if host.leaf == b.leaf]
            per_sender = (scenario.elephants + len(senders) - 1) // len(
                senders
            )
            sample_size = max(48, min(256, per_sender * 6))
            verified = {}
            for i in range(scenario.elephants):
                source = senders[i % len(senders)]
                destination = receivers[i % len(receivers)]
                key = (source.name, destination.name)
                if key not in verified:
                    ports = rng.sample(range(20000, 49000), sample_size)
                    reserved = {
                        port for sender, port in used if sender == source.name
                    }
                    verified[key] = iter(
                        observe(source, destination, ports, reserved)
                    )
                port = next(verified[key], None)
                if port is None:
                    raise LabError("Too few verified ECMP collision tuples")
                add(
                    source,
                    destination,
                    scenario.elephant_bytes,
                    i * 25,
                    port,
                    "elephant",
                )
            metadata["ecmp_collision_interface"] = "s1"
        else:
            for i in range(scenario.elephants):
                source, destination = (
                    (a, b)
                    if scenario.pattern != "changing"
                    or i < scenario.elephants // 2
                    else pairs[-1]
                )
                shift = 800 if source != a else 0
                add(
                    source,
                    destination,
                    scenario.elephant_bytes,
                    i * 15 + shift,
                    kind="elephant",
                )
    receiver = hosts[-1]
    active_pairs = (
        [(a, receiver) for a in hosts if a.leaf != receiver.leaf]
        if scenario.pattern == "incast"
        else pairs
    )
    ordered = active_pairs.copy()
    rng.shuffle(ordered)
    for i in range(scenario.flows):
        if scenario.pattern in ("incast", "all-to-all"):
            a, b = ordered[i % len(ordered)]
        elif scenario.pattern == "collision":
            choices = [pair for pair in pairs if pair[0].leaf == hosts[0].leaf]
            a, b = choices[i % len(choices)]
        else:
            a, b = rng.choice(ordered)
        max_offset = 2500 if scenario.pattern == "collision" else 650
        offset = (
            rng.randrange(25)
            if scenario.pattern == "incast"
            else 200 + rng.randrange(max_offset)
        )
        add(a, b, scenario.mouse_bytes, offset)
    by_host = defaultdict(list)
    for flow in flows:
        by_host[flow["source"]].append(flow)
    return dict(by_host), metadata
