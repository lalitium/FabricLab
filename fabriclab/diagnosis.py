from dataclasses import asdict, dataclass
from time import sleep

from .routing import adjacencies, adjacency_up
from .telemetry import Collector, probe
from .verify import underlay


@dataclass(frozen=True)
class Finding:
    kind: str
    subject: str
    confidence: str
    evidence: dict
    verify: str


def correlate(
    graph, raw: dict, metrics: dict, paths: list, probes: list
) -> list[Finding]:
    findings = []
    affected = set()
    for link in graph.links.values():
        down = [
            f"{p.node}:{p.interface}"
            for p in (link.a, link.b)
            if (p.node, p.interface) in metrics
            and not metrics[p.node, p.interface].up
        ]
        if down:
            affected.update((link.a.node, link.b.node))
            findings.append(
                Finding(
                    "link-down",
                    link.name,
                    "high",
                    {"down": down},
                    f"fabric telemetry --node {link.a.node}",
                )
            )
    for node, state in raw.items():
        if errors := state.get("errors"):
            findings.append(
                Finding(
                    "telemetry-unavailable",
                    node,
                    "high",
                    errors,
                    f"fabric telemetry --node {node}",
                )
            )
        groups = {}
        for session in adjacencies(graph, node, state):
            protocol = session["protocol"].removeprefix("e")
            if protocol in state and not adjacency_up(session):
                status = session["state"]
                if session["bfd"] not in (None, "up"):
                    status = f"{status} (BFD {session['bfd']})"
                groups.setdefault(protocol, {})[session["peer"]] = status
        for protocol, failed in groups.items():
            findings.append(
                Finding(
                    f"{protocol}-adjacency-down",
                    node,
                    "high",
                    failed,
                    f"fabric routes --node {node}",
                )
            )
    for row in paths:
        if not row["spines"]:
            node = row["node"]
            findings.append(
                Finding(
                    "missing-route",
                    node,
                    "high",
                    row,
                    f"fabric routes --node {node}",
                )
            )
    congested = False
    for metric in metrics.values():
        if (
            metric.up
            and (metric.utilization or 0) >= 0.85
            and (
                (metric.queue_pressure or 0) >= 0.25
                or (metric.drop_fraction or 0) >= 0.01
            )
        ):
            congested = True
            findings.append(
                Finding(
                    "congestion",
                    f"{metric.node}:{metric.interface}",
                    "medium",
                    asdict(metric),
                    f"fabric telemetry --node {metric.node}",
                )
            )
    for row in probes:
        if row["received"] == row["sent"] and row["sent"]:
            continue
        source = graph.nodes[row["source"]]
        target = next(
            (host for host in graph.hosts if host.address == row["target"]),
            None,
        )
        route = next(
            (
                path
                for path in paths
                if target
                and path["node"] == source.leaf
                and path["destination"] == target.prefix
            ),
            {},
        )
        if route.get("spines"):
            evidence = {**row, "candidate_spines": route["spines"]}
            confidence = "ambiguous" if congested or affected else "medium"
            findings.append(
                Finding(
                    "probable-blackhole",
                    f"{source.name}:{target.name}",
                    confidence,
                    evidence,
                    f"fabric telemetry --node {source.name} "
                    f"--probe {target.name}",
                )
            )
    return findings


def diagnose(rt) -> dict:
    rt.refresh()
    collector = Collector(rt)
    routers = [node.name for node in rt.graph.routers]
    collector.collect(routers)
    sleep(0.25)
    raw, metrics = collector.collect(routers, routing=True)
    paths = underlay(rt)["paths"]
    hosts = rt.graph.hosts
    probes = [
        probe(rt, hosts[0].name, host.address, interface=hosts[0].address)
        for host in [peer for peer in hosts if peer.leaf != hosts[0].leaf][:4]
    ]
    findings = correlate(rt.graph, raw, metrics, paths, probes)
    return {
        "findings": [asdict(finding) for finding in findings],
        "probes": probes,
    }
