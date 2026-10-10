import re
from dataclasses import asdict, dataclass
from time import monotonic

from .routing import fib
from .runtime import LabError, Runtime, parallel


@dataclass(frozen=True)
class Counter:
    timestamp: float
    identity: tuple
    bytes: int
    packets: int
    drops: int


@dataclass(frozen=True)
class Interface:
    node: str
    interface: str
    link: str
    up: bool
    bytes: int
    packets: int
    drops: int
    backlog_bytes: int | None
    backlog_packets: int | None
    utilization: float | None
    queue_pressure: float | None
    drop_fraction: float | None


def deltas(
    prior: Counter | None, current: Counter
) -> tuple[float, int, int, int] | None:
    if (
        prior is None
        or prior.identity != current.identity
        or current.timestamp <= prior.timestamp
    ):
        return None
    steps = (
        current.bytes - prior.bytes,
        current.packets - prior.packets,
        current.drops - prior.drops,
    )
    if min(steps) < 0:
        return None
    return (current.timestamp - prior.timestamp, *steps)


def sample(rt: Runtime, node: str, mode: str = "passive") -> dict:
    try:
        result = rt.json(
            node, "python3", "/usr/local/lib/fabriclab-agent.py", mode
        )
        result["epoch"] = (
            rt.containers[node]["Id"],
            rt.containers[node]["State"]["StartedAt"],
        )
        return result
    except LabError as exc:
        return {"errors": {"agent": str(exc)}}


def probe(
    rt: Runtime,
    node: str,
    target: str,
    *,
    interface: str = "",
    count: int = 3,
    payload: int | None = None,
) -> dict:
    args = ["ping", "-n", "-c", str(count), "-i", "0.15", "-W", "1"]
    if interface:
        args.extend(["-I", interface])
    if payload is not None:
        args.extend(["-M", "do", "-s", str(payload)])
    start = monotonic()
    result = rt.exec(node, *args, target, timeout=count + 3, check=False)
    received = re.search(
        r"(\d+) packets transmitted, (\d+) received", result.stdout
    )
    rtt = re.search(r"= [\d.]+/([\d.]+)/[\d.]+/[\d.]+ ms", result.stdout)
    return {
        "source": node,
        "target": target,
        "timestamp": start,
        "sent": int(received[1]) if received else 0,
        "received": int(received[2]) if received else 0,
        "rtt_ms": float(rtt[1]) if rtt else None,
        "ok": result.returncode == 0,
        "error": result.stderr.strip() or None,
    }


class Collector:
    def __init__(self, rt: Runtime):
        self.runtime = rt
        self.history: dict[tuple[str, str], Counter] = {}

    def collect(self, nodes, *, routing: bool = False) -> tuple[dict, dict]:
        mode = (
            ("bfd" if self.runtime.graph.config.routing.bfd else "routing")
            if routing
            else "passive"
        )
        raw = parallel(nodes, lambda node: sample(self.runtime, node, mode))
        metrics = {}
        for node, data in raw.items():
            if "links" in data and "timestamp" in data:
                metrics.update(self._metrics(node, data))
        return raw, metrics
