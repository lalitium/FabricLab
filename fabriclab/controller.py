import json
from pathlib import Path
from threading import Event
from time import monotonic

from .policy import Load, Policy
from .routing import candidate_paths
from .runtime import LabError, Runtime, atomic_json, lock, parallel
from .steering import Destination, Steering
from .telemetry import Collector, fresh_tables


class Controller:
    def __init__(self, runtime: Runtime, policy: str, log: Path):
        self.runtime = runtime
        self.graph = runtime.graph
        self.settings = self.graph.config.engineering
        self.collector = Collector(runtime)
        self.policy = Policy(policy, self.settings, self.graph.config.seed)
        self.steering = {
            leaf.name: Steering(runtime, leaf.name)
            for leaf in self.graph.leaves
        }
        self.log = log
        self.state = runtime.directory / "controller.json"

    def _destinations(
        self, tables: dict, live: set, metrics: dict, now: float
    ) -> tuple[dict, list]:
        graph = self.graph
        budget = self.settings.max_changes
        output = {}
        decisions = []
        loads = {}
        for leaf in graph.leaves:
            entries = []
            for host in graph.remote_hosts(leaf.name):
                eligible = candidate_paths(
                    graph, leaf.name, host.leaf, host.prefix, tables, live
                )
                candidates = {}
                for spine in eligible:
                    key = (leaf.name, host.leaf, spine)
                    if key not in loads:
                        loads[key] = Load.path(
                            metrics[leaf.name, f"s{spine}"],
                            metrics[
                                f"spine-{spine}",
                                f"l{graph.nodes[host.leaf].index}",
                            ],
                        )
                    candidates[spine] = loads[key]
                chosen, decision, budget = self.policy.choose(
                    (leaf.name, host.prefix), candidates, now, budget
                )
                if decision:
                    decisions.append(
                        {
                            "timestamp": now,
                            **decision,
                            "inputs": {
                                i: vars(value) if value else None
                                for i, value in candidates.items()
                            },
                        }
                    )
                entries.append(
                    Destination(host.address, host.prefix, eligible, chosen)
                )
            output[leaf.name] = entries
        return output, decisions
