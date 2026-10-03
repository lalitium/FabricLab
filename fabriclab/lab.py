import shutil
from pathlib import Path

from .config import Config
from .generate import write_artifacts
from .runtime import LabError, Runtime, lock, parallel, run
from .topology import Topology


class Lab:
    def __init__(self, directory: Path):
        self.directory = directory.resolve()
        profile = self.directory / "profile.yaml"
        if not profile.is_file():
            raise LabError(f"No lab in {self.directory}; run fabric create")
        self.graph = Topology(Config.load(profile))
        self.runtime = Runtime(self.graph, self.directory)

    @classmethod
    def create(cls, directory: Path, source: Path) -> "Lab":
        graph = Topology(Config.load(source))
        directory = directory.resolve()
        directory.mkdir(parents=True, exist_ok=True)
        with lock(directory / ".lifecycle.lock"):
            target = directory / "profile.yaml"
            if target.exists() and Config.load(target) != graph.config:
                raise LabError(
                    f"{directory} has a different lab; change --lab-dir"
                )
            write_artifacts(directory, graph)
            if not target.exists():
                temp = directory / ".profile.tmp"
                shutil.copyfile(source, temp)
                temp.replace(target)
        return cls(directory)

    def status(self) -> dict:
        self.runtime.refresh()
        nodes = {
            name: self.runtime.containers.get(name, {})
            .get("State", {})
            .get("Status", "missing")
            for name in self.graph.nodes
        }
        deployed = (self.directory / "ready").exists()
        return {
            "lab": self.graph.config.name,
            "deployed": deployed and set(nodes.values()) == {"running"},
            "nodes": nodes,
        }
