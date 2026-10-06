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
