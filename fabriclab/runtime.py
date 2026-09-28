import fcntl
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from .topology import Topology


class LabError(RuntimeError):
    pass


def run(
    args: list[str],
    *,
    stdin: str | None = None,
    cwd: Path | None = None,
    timeout: float = 15,
    check: bool = True,
) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(
            args,
            input=stdin,
            capture_output=True,
            text=True,
            cwd=cwd,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LabError(f"{args[0]}: {exc}") from exc
    if check and result.returncode:
        detail = (
            result.stderr.strip()
            or result.stdout.strip()
            or f"exit {result.returncode}"
        )
        raise LabError(f"{' '.join(args[:5])}: {detail}")
    return result


def parallel(items, operation, *, workers: int = 12) -> dict:
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {item: pool.submit(operation, item) for item in items}
        return {item: future.result() for item, future in futures.items()}


@contextmanager
def lock(path: Path, *, nonblocking: bool = False):
    with path.open("a") as handle:
        try:
            fcntl.flock(
                handle, fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0)
            )
        except BlockingIOError as exc:
            raise LabError(f"Another process holds {path.name}") from exc
        yield


def atomic_json(path: Path, data) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


class Runtime:
    def __init__(self, graph: Topology, directory: Path):
        self.graph = graph
        self.directory = directory
        self.containers: dict[str, dict] = {}

    def refresh(self) -> dict[str, dict]:
        names = {self.graph.container(node): node for node in self.graph.nodes}
        listing = run(
            [
                "docker",
                "ps",
                "-a",
                "--filter",
                f"name=^/clab-{self.graph.config.name}-",
                "--format",
                "{{.ID}} {{.Names}}",
            ]
        ).stdout
        ids = [
            line.split()[0]
            for line in listing.splitlines()
            if line.split()[1] in names
        ]
        containers = (
            json.loads(run(["docker", "inspect", *ids]).stdout) if ids else []
        )
        owned = {}
        for container in containers:
            name = names[container["Name"].lstrip("/")]
            labels = container["Config"].get("Labels") or {}
            topology = labels.get("clab-topo-file", "")
            expected = self.directory / "topology.clab.yml"
            if (
                labels.get("containerlab") != self.graph.config.name
                or labels.get("clab-node-name") != name
                or not topology
                or Path(topology).resolve() != expected
            ):
                raise LabError(
                    f"Container {container['Name']} belongs to a different lab"
                )
            owned[name] = container
        self.containers = owned
        return owned

    def exec(
        self,
        node: str,
        *args: str,
        stdin: str | None = None,
        timeout: float = 15,
        check: bool = True,
    ) -> subprocess.CompletedProcess:
        if node not in self.containers:
            raise LabError(f"{node} is not deployed")
        command = ["docker", "exec"]
        if stdin is not None:
            command.append("-i")
        return run(
            [*command, self.containers[node]["Id"], *args],
            stdin=stdin,
            timeout=timeout,
            check=check,
        )

    def json(self, node: str, *args: str):
        try:
            return json.loads(self.exec(node, *args).stdout)
        except json.JSONDecodeError as exc:
            raise LabError(f"{node}: invalid JSON from {args[0]}") from exc

    def clab(
        self, *args: str, check: bool = True
    ) -> subprocess.CompletedProcess:
        return run(
            [
                "containerlab",
                *args,
                "-t",
                str(self.directory / "topology.clab.yml"),
            ],
            cwd=self.directory,
            timeout=300,
            check=check,
        )
