from collections import defaultdict
from dataclasses import dataclass

from .topology import Topology


@dataclass(frozen=True)
class NextHop:
    interface: str
    gateway: str


def fib(rows: list[dict]) -> dict[str, set[NextHop]]:
    output = defaultdict(set)
    for route in rows:
        if route.get("type", "unicast") != "unicast":
            continue
        prefix = route.get("dst", "")
        for item in route.get("nexthops", [route]):
            flags = set(item.get("flags") or ()) | set(
                route.get("flags") or ()
            )
            if (
                "gateway" in item
                and "dev" in item
                and not flags & {"dead", "linkdown", "unresolved"}
            ):
                output[prefix].add(NextHop(item["dev"], item["gateway"]))
    return dict(output)


def bgp_peers(document: dict) -> dict:
    return document.get("ipv4Unicast", document).get("peers", {})


def expected_neighbors(graph: Topology, node: str) -> dict[str, str]:
    return {
        link.ends(node)[1].ip: link.ends(node)[1].node
        for link in graph.adjacent[node]
        if link.kind == "fabric"
    }


def candidate_paths(
    graph: Topology,
    source: str,
    destination: str,
    prefix: str,
    tables: dict[str, dict[str, set[NextHop]]],
    live: set[tuple[str, str]],
) -> tuple[int, ...]:
    eligible = []
    for spine in graph.spines:
        first = graph.links[f"{source}:{spine.name}"]
        second = graph.links[f"{destination}:{spine.name}"]
        a, b = first.ends(source)
        c, d = second.ends(spine.name)
        if not all((p.node, p.interface) in live for p in (a, b, c, d)):
            continue
        if NextHop(a.interface, b.ip) in tables.get(source, {}).get(
            prefix, ()
        ) and NextHop(c.interface, d.ip) in tables.get(spine.name, {}).get(
            prefix, ()
        ):
            eligible.append(spine.index)
    return tuple(eligible)
