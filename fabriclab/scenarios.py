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
