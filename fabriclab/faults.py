from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from time import monotonic

from .config import Shape
from .generate import link_seed, shape_command
from .runtime import LabError, Runtime, atomic_json, lock

LINK_FAULTS = (
    "link-down",
    "silent-drop",
    "rate",
    "latency",
    "loss",
    "bgp-down",
)
NODE_FAULTS = ("spine-down", "bgpd-stop", "agent-stop")
FAULT_TYPES = (*LINK_FAULTS, *NODE_FAULTS, "controller-pause")


@dataclass(frozen=True)
class Fault:
    id: str
    kind: str
    target: str
    resource: str
    timestamp: float
    shape: dict | None = None
    state: str = "pending"


class Faults:
    def __init__(self, rt: Runtime):
        self.runtime = rt
        self.graph = rt.graph
        self.journal = rt.directory / "faults.json"
        self.events = rt.directory / "fault-events.jsonl"
        self.guard = rt.directory / ".faults.lock"

    def list(self) -> list[Fault]:
        if not self.journal.exists():
            return []
        return [
            Fault(**event) for event in json.loads(self.journal.read_text())
        ]

    def _save(self, events: list[Fault]) -> None:
        atomic_json(self.journal, [asdict(event) for event in events])

    def _event(self, action: str, fault: Fault) -> None:
        with self.events.open("a") as out:
            out.write(
                json.dumps(
                    {
                        **asdict(fault),
                        "action": action,
                        "timestamp": monotonic(),
                    }
                )
                + "\n"
            )
