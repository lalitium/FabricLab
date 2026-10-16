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


def host_checks(rt: Runtime, check_all: bool) -> dict:
    graph = rt.graph
    health = parallel(
        (node.name for node in graph.hosts),
        lambda node: sample(rt, node, "health"),
    )
    isolated = {}
    for name, raw in health.items():
        expected = {"lo", "eth1"} | (
            {"eth2"} if name in graph.members else set()
        )
        isolated[name] = (
            not raw.get("errors")
            and not raw["defaults"]
            and {item["ifname"] for item in raw["interfaces"]} == expected
        )
    hosts = graph.hosts
    if check_all:
        pairs = list(permutations(hosts, 2))
    else:
        first = hosts[0]
        pairs = [
            (first, host)
            for host in hosts
            if host != first and host.index == 1
        ][:8]
    probes = list(
        parallel(
            pairs,
            lambda pair: probe(
                rt,
                pair[0].name,
                pair[1].address,
                interface=pair[0].address,
                count=1,
            ),
        ).values()
    )
    return {
        "ok": all(isolated.values()) and all(row["ok"] for row in probes),
        "isolated": isolated,
        "probes": probes,
    }


def overlay_checks(rt: Runtime) -> dict:
    graph = rt.graph
    if not graph.members:
        return {"ok": True, "probes": []}
    rows = []
    for a, b in permutations(graph.members, 2):
        vni_a, ip_a = graph.members[a]
        vni_b, ip_b = graph.members[b]
        result = probe(
            rt,
            a,
            ip_b.partition("/")[0],
            interface=ip_a.partition("/")[0],
            count=1,
            payload=1472,
        )
        rows.append({**result, "expected_reachable": vni_a == vni_b})
    return {
        "ok": all(row["ok"] == row["expected_reachable"] for row in rows),
        "probes": rows,
    }


def verify(rt: Runtime, *, check_all: bool = False, wait: float = 30) -> dict:
    deadline = monotonic() + wait
    while True:
        rt.refresh()
        if not rt.containers:
            raise LabError("Lab is not deployed")
        routing = underlay(rt)
        if routing["ok"] or monotonic() >= deadline:
            break
        sleep(0.25)
    hosts = host_checks(rt, check_all)
    overlay = overlay_checks(rt)
    return {
        "ok": routing["ok"] and hosts["ok"] and overlay["ok"],
        "routing": routing,
        "hosts": hosts,
        "overlay": overlay,
    }
