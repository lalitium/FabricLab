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
