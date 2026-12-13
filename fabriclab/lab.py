import json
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
        manifest = self.directory / "topology.json"
        default = "ospf"
        if manifest.is_file():
            default = json.loads(manifest.read_text()).get(
                "routing_protocol", "ebgp"
            )
        self.graph = Topology(Config.load(profile, default_protocol=default))
        self.runtime = Runtime(self.graph, self.directory)

    @classmethod
    def create(cls, directory: Path, source: Path) -> "Lab":
        graph = Topology(Config.load(source))
        directory = directory.resolve()
        directory.mkdir(parents=True, exist_ok=True)
        with lock(directory / ".lifecycle.lock"):
            target = directory / "profile.yaml"
            if target.exists() and cls(directory).graph.config != graph.config:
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

    def deploy(self) -> dict:
        with (
            lock(self.directory / ".benchmark.lock", nonblocking=True),
            lock(self.directory / ".controller.lock", nonblocking=True),
            lock(self.directory / ".lifecycle.lock"),
            lock(self.directory / ".faults.lock"),
        ):
            status = self.status()
            if status["deployed"]:
                return status
            if self.runtime.containers:
                self._destroy()
            if run(
                ["docker", "image", "inspect", self.graph.config.image],
                check=False,
            ).returncode:
                raise LabError(
                    f"Missing image {self.graph.config.image}; run make image"
                )
            try:
                self.runtime.clab("deploy", "--skip-post-deploy")
                self.runtime.refresh()
                parallel(self.graph.nodes, self._prepare)
                parallel(
                    (node.name for node in self.graph.routers), self._start_frr
                )
            except (LabError, KeyboardInterrupt) as exc:
                try:
                    self._destroy()
                except LabError as cleanup:
                    raise LabError(
                        f"{exc}; teardown failed: {cleanup}"
                    ) from exc
                raise
            (self.directory / "ready").touch()
            return self.status()

    def _prepare(self, node: str) -> None:
        script = (self.directory / "setup" / f"{node}.sh").read_text()
        self.runtime.exec(node, "sh", "-s", stdin=script)
        agent = Path(__file__).with_name("agent.py").read_text()
        self.runtime.exec(
            node,
            "sh",
            "-ec",
            "cat > /usr/local/lib/fabriclab-agent.py",
            stdin=agent,
        )

    def _start_frr(self, node: str) -> None:
        frr = (self.directory / "frr" / f"{node}.conf").read_text()
        routing = self.graph.config.routing
        protocols = self.graph.protocols(node)
        enabled = {
            "bgpd": "ebgp" in protocols,
            "ospfd": "ospf" in protocols,
            "bfdd": routing.bfd and self.graph.nodes[node].role != "external",
        }
        daemons = ";".join(
            f"s/^{name}=.*/{name}={'yes' if active else 'no'}/"
            for name, active in enabled.items()
        )
        script = (
            "cat > /etc/frr/frr.conf; chown frr:frr /etc/frr/frr.conf; "
            f"sed -i '{daemons}' "
            "/etc/frr/daemons; "
            "vtysh -C -f /etc/frr/frr.conf; "
            "exec /usr/lib/frr/frrinit.sh start"
        )
        self.runtime.exec(node, "sh", "-ec", script, stdin=frr, timeout=45)

    def _destroy(self) -> None:
        self.runtime.refresh()
        self.runtime.clab("destroy", "--cleanup")
        for name in (
            "ready",
            "controller.json",
            "controller.paused",
            "faults.json",
        ):
            (self.directory / name).unlink(missing_ok=True)

    def destroy(self) -> dict:
        with (
            lock(self.directory / ".benchmark.lock", nonblocking=True),
            lock(self.directory / ".controller.lock", nonblocking=True),
            lock(self.directory / ".lifecycle.lock"),
            lock(self.directory / ".faults.lock"),
        ):
            self._destroy()
            return {"lab": self.graph.config.name, "destroyed": True}
