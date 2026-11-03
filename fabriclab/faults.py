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
