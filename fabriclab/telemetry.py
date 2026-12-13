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
        if mode == "bfd" and rt.graph.nodes[node].role == "external":
            mode = "routing"
        result = rt.json(
            node,
            "python3",
            "/usr/local/lib/fabriclab-agent.py",
            mode,
            *rt.graph.protocols(node),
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

    def _metrics(self, node: str, data: dict) -> dict:
        links = {item["ifname"]: item for item in data["links"]}
        queues = {
            item["dev"]: item
            for item in data.get("queues", [])
            if item.get("root")
        }
        result = {}
        for link in self.runtime.graph.adjacent[node]:
            port, _ = link.ends(node)
            item = links.get(port.interface)
            if item is None:
                self.history.pop((node, port.interface), None)
                continue
            metric = self._interface(
                node,
                port.interface,
                item,
                queues.get(port.interface),
                link,
                data,
            )
            result[node, port.interface] = metric
        return result

    def _interface(
        self, node, interface, item, queue, link, data
    ) -> Interface:
        stats = item.get("stats64", item.get("stats", {})).get("tx", {})
        flags = set(item.get("flags", ()))
        up = {"UP", "LOWER_UP"} <= flags
        key = (node, interface)
        current = Counter(
            data["timestamp"],
            (*data["epoch"], item["ifindex"], item.get("address"), up),
            stats.get("bytes", 0),
            stats.get("packets", 0),
            (queue or {}).get("drops", stats.get("dropped", 0)),
        )
        delta = deltas(self.history.get(key), current)
        self.history[key] = current
        utilization = pressure = loss = None
        if delta and up:
            elapsed, sent, packets, drops = delta
            capacity = (
                (queue or {}).get("options", {}).get("rate", {}).get("rate")
            )
            utilization = min(
                1.0,
                sent
                / (elapsed * (capacity or link.shape.rate_mbps * 125_000)),
            )
            loss = drops / (packets + drops) if packets + drops else 0.0
        backlog = queue.get("qlen") if queue else None
        if backlog is not None:
            pressure = min(
                1.0,
                backlog
                / queue.get("options", {}).get(
                    "limit", link.shape.queue_packets
                ),
            )
        return Interface(
            node,
            interface,
            link.name,
            up,
            current.bytes,
            current.packets,
            current.drops,
            queue.get("backlog") if queue else None,
            backlog,
            utilization,
            pressure,
            loss,
        )

    @staticmethod
    def export(raw: dict, metrics: dict) -> dict:
        return {
            "nodes": raw,
            "interfaces": [asdict(value) for value in metrics.values()],
        }


def fresh_tables(
    raw: dict, metrics: dict, max_age: float, now: float
) -> tuple[dict, set]:
    fresh = {
        node: record
        for node, record in raw.items()
        if 0 <= now - record.get("started", float("-inf")) <= max_age
        and "routes" in record
        and "links" in record
    }
    tables = {node: fib(record["routes"]) for node, record in fresh.items()}
    live = {
        key for key, metric in metrics.items() if metric.up and key[0] in fresh
    }
    return tables, live
