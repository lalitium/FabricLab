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
        prefix = route.get("dst", "").removesuffix("/32")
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


def adjacencies(graph: Topology, node: str, record: dict) -> list[dict]:
    bgp = bgp_peers(record.get("bgp", {}))
    ospf = record.get("ospf", {}).get("neighbors", {})
    bfd = {peer["peer"]: peer["status"] for peer in record.get("bfd", [])}
    sessions = []
    for link in graph.adjacent[node]:
        protocol = graph.link_protocol(link)
        if protocol is None:
            continue
        local, peer = link.ends(node)
        if protocol == "ospf":
            router_id = graph.nodes[peer.node].loopback
            state = next(
                (
                    neighbor["nbrState"].split("/", 1)[0]
                    for neighbor in ospf.get(router_id, [])
                    if neighbor.get("ifaceAddress") == peer.ip
                    and neighbor.get("ifaceName", "").split(":")[0]
                    == local.interface
                ),
                "missing",
            )
        else:
            state = bgp.get(peer.ip, {}).get("state", "missing")
        monitored = link.kind == "fabric" and graph.config.routing.bfd
        sessions.append(
            {
                "node": node,
                "peer": peer.node,
                "address": peer.ip,
                "protocol": protocol,
                "state": state,
                "bfd": bfd.get(peer.ip, "missing") if monitored else None,
            }
        )
    return sessions


def adjacency_up(session: dict) -> bool:
    expected = "Full" if session["protocol"] == "ospf" else "Established"
    return session["state"] == expected and session["bfd"] in (None, "up")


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
