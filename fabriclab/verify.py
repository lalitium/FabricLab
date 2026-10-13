from itertools import permutations
from time import monotonic, sleep

from .routing import bgp_peers, candidate_paths, expected_neighbors
from .runtime import LabError, Runtime, parallel
from .telemetry import Collector, fresh_tables, probe, sample


def underlay(rt: Runtime) -> dict:
    graph = rt.graph
    raw, metrics = Collector(rt).collect(
        (node.name for node in graph.routers), routing=True
    )
    tables, live = fresh_tables(raw, metrics, 10, monotonic())
    errors = []
    sessions = []
    for router in graph.routers:
        record = raw[router.name]
        if record.get("errors"):
            errors.append({"node": router.name, "errors": record["errors"]})
        bgp = bgp_peers(record.get("bgp", {}))
        bfd = {item["peer"]: item["status"] for item in record.get("bfd", [])}
        for ip, peer in expected_neighbors(graph, router.name).items():
            state = bgp.get(ip, {}).get("state", "missing")
            sessions.append(
                {
                    "node": router.name,
                    "peer": peer,
                    "address": ip,
                    "state": state,
                    "bfd": (
                        bfd.get(ip, "missing")
                        if graph.config.routing.bfd
                        else None
                    ),
                }
            )
    paths = []
    expected = graph.config.spines if graph.config.routing.ecmp else 1
    for leaf in graph.leaves:
        for host in graph.remote_hosts(leaf.name):
            available = candidate_paths(
                graph, leaf.name, host.leaf, host.prefix, tables, live
            )
            paths.append(
                {
                    "node": leaf.name,
                    "destination": host.prefix,
                    "spines": list(available),
                    "expected": expected,
                }
            )
    ready = not errors and all(
        row["state"] == "Established" and row["bfd"] in (None, "up")
        for row in sessions
    )
    ready &= all(len(row["spines"]) == row["expected"] for row in paths)
    return {
        "ok": bool(ready),
        "sessions": sessions,
        "paths": paths,
        "errors": errors,
    }
