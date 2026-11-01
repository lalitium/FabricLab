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

    def _apply(self, leaf: str, entries, deadline: float) -> str | None:
        try:
            self.steering[leaf].apply(entries, deadline)
        except LabError as exc:
            return str(exc)
        return None

    def cycle(self) -> dict:
        self.runtime.refresh()
        raw, metrics = self.collector.collect(
            node.name for node in self.graph.routers
        )
        now = monotonic()
        oldest = min(
            (record.get("started", now) for record in raw.values()),
            default=now,
        )
        deadline = oldest + self.settings.stale_ms / 1000
        prior = self.policy.selections.copy()
        tables, live = fresh_tables(
            raw, metrics, self.settings.stale_ms / 1000, now
        )
        destinations, decisions = self._destinations(
            tables, live, metrics, now
        )
        errors = {
            node: data["errors"]
            for node, data in raw.items()
            if data.get("errors")
        }
        updates = parallel(
            destinations,
            lambda leaf: self._apply(leaf, destinations[leaf], deadline),
        )
        errors.update(
            {leaf: error for leaf, error in updates.items() if error}
        )
        with self.log.open("a") as out:
            for decision in decisions:
                key = decision["key"]
                leaf = key[0]
                if updates[leaf]:
                    if key in prior:
                        self.policy.selections[key] = prior[key]
                    else:
                        self.policy.selections.pop(key, None)
                out.write(
                    json.dumps(
                        {
                            "event": "policy",
                            **decision,
                            "applied": not updates[leaf],
                        }
                    )
                    + "\n"
                )
            if errors:
                out.write(
                    json.dumps(
                        {"event": "error", "timestamp": now, "errors": errors}
                    )
                    + "\n"
                )
        state = {
            "timestamp": now,
            "policy": self.policy.mode,
            "fresh_ms": max(0, int((deadline - monotonic()) * 1000)),
            "errors": errors,
            "destinations": sum(
                bool(entry.selection)
                for entries in destinations.values()
                for entry in entries
            ),
            "changed": len(decisions),
        }
        atomic_json(self.state, state)
        return state

    def serve(self, stop: Event, *, cycles: int | None = None) -> None:
        if self.policy.mode == "ecmp":
            raise LabError("Native ECMP is active without a controller")
        with lock(
            self.runtime.directory / ".controller.lock", nonblocking=True
        ):
            self.runtime.refresh()
            if (
                not (self.runtime.directory / "ready").exists()
                or not self.runtime.containers
            ):
                raise LabError("Lab is not deployed")
            self.log.parent.mkdir(parents=True, exist_ok=True)
            try:
                parallel(
                    self.steering,
                    lambda leaf: self.steering[leaf].initialize(),
                )
                while not stop.is_set() and (cycles is None or cycles > 0):
                    start = monotonic()
                    if not (
                        self.runtime.directory / "controller.paused"
                    ).exists():
                        self.cycle()
                    if cycles is not None:
                        cycles -= 1
                    stop.wait(
                        max(
                            0,
                            self.settings.sample_interval_ms / 1000
                            - (monotonic() - start),
                        )
                    )
            finally:

                def clear(leaf):
                    try:
                        self.steering[leaf].clear()
                    except LabError:
                        pass

                parallel(self.steering, clear)
                self.state.unlink(missing_ok=True)
