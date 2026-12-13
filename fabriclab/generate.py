import json
import shlex
from pathlib import Path
from zlib import crc32

import yaml

from .config import Shape
from .topology import End, Node, Topology


def frr_config(graph: Topology, node: Node) -> str:
    lines = [
        "frr defaults traditional",
        f"hostname {node.name}",
        "log syslog warnings",
        "no ipv6 forwarding",
    ]
    routing = graph.config.routing
    if routing.bfd and node.role != "external":
        lines.extend(
            [
                "bfd",
                " profile fabric",
                "  transmit-interval 200",
                "  receive-interval 200",
                "  detect-multiplier 3",
                " exit",
                "exit",
            ]
        )
    if routing.protocol == "ebgp":
        lines.extend(fabric_bgp_config(graph, node))
    elif node.role != "external":
        lines.extend(ospf_config(graph, node))
    edge = graph.external_link
    if edge and node.name in (edge.a.node, edge.b.node):
        lines.extend(edge_bgp_config(graph, node, edge.ends(node.name)[1]))
    return "\n".join([*lines, "!"]) + "\n"


def fabric_bgp_config(graph: Topology, node: Node) -> list[str]:
    c = graph.config
    local = [f"{node.loopback}/32"]
    local.extend(host.prefix for host in graph.hosts if host.leaf == node.name)
    lines = []
    for name, net, prefix in (
        ("HOSTS", c.hosts, 30),
        ("LOOPS", c.loopbacks, 32),
    ):
        match = (
            str(net)
            if net.prefixlen == prefix
            else f"{net} ge {prefix} le {prefix}"
        )
        lines.append(
            f"ip prefix-list FABRIC seq {10 if name == 'HOSTS' else 20} "
            f"permit {match}"
        )
    for i, prefix in enumerate(local, 1):
        lines.append(f"ip prefix-list LOCAL seq {i * 10} permit {prefix}")
    lines.extend(
        [
            "route-map FABRIC permit 10",
            " match ip address prefix-list FABRIC",
            "route-map LOCAL permit 10",
            " match ip address prefix-list LOCAL",
        ]
    )
    if c.tenants:
        for tenant in c.tenants:
            lines.append(
                f"bgp extcommunity-list standard TENANTS permit rt "
                f"{c.routing.spine_as}:{tenant.vni}"
            )
        lines.extend(
            ["route-map EVPN permit 10", " match extcommunity TENANTS"]
        )
    lines.extend(
        [
            f"router bgp {node.asn}",
            f" bgp router-id {node.loopback}",
            " no bgp default ipv4-unicast",
            " no bgp default show-hostname",
            f" timers bgp {c.routing.keepalive} {c.routing.hold}",
        ]
    )
    peers = [
        link.ends(node.name)[1]
        for link in graph.adjacent[node.name]
        if link.kind == "fabric"
    ]
    for peer in peers:
        lines.extend(
            [
                f" neighbor {peer.ip} remote-as {graph.nodes[peer.node].asn}",
                f" neighbor {peer.ip} description {peer.node}",
            ]
        )
        if c.routing.bfd:
            lines.append(f" neighbor {peer.ip} bfd profile fabric")
    lines.append(" address-family ipv4 unicast")
    lines.extend(f"  network {network}" for network in local)
    if c.routing.ecmp:
        lines.append(f"  maximum-paths {c.spines}")
    export = "LOCAL" if node.role == "leaf" else "FABRIC"
    for peer in peers:
        lines.extend(
            [
                f"  neighbor {peer.ip} activate",
                f"  neighbor {peer.ip} route-map FABRIC in",
                f"  neighbor {peer.ip} route-map {export} out",
            ]
        )
    lines.append(" exit-address-family")
    if c.tenants:
        lines.extend(evpn_config(graph, node, peers))
    return [*lines, "exit"]


def ospf_config(graph: Topology, node: Node) -> list[str]:
    routing = graph.config.routing
    maximum_paths = graph.config.spines if routing.ecmp else 1
    lines = [
        "router ospf",
        f" ospf router-id {node.loopback}",
        f" maximum-paths {maximum_paths}",
    ]
    if graph.external_link and node.name == graph.external_link.a.node:
        lines.append(" redistribute bgp route-map EXTERNAL")
    lines.extend(
        ["exit", "interface lo", " ip ospf area 0", " ip ospf passive", "exit"]
    )
    for link in graph.adjacent[node.name]:
        if link.kind not in ("access", "fabric"):
            continue
        port, _ = link.ends(node.name)
        lines.extend([f"interface {port.interface}", " ip ospf area 0"])
        if link.kind == "access":
            lines.append(" ip ospf passive")
        else:
            lines.extend(
                [
                    " ip ospf network point-to-point",
                    " ip ospf cost 10",
                    f" ip ospf hello-interval {routing.hello}",
                    f" ip ospf dead-interval {routing.dead}",
                ]
            )
            if routing.bfd:
                lines.extend([" ip ospf bfd", " ip ospf bfd profile fabric"])
        lines.append("exit")
    return lines


def edge_bgp_config(graph: Topology, node: Node, peer: End) -> list[str]:
    config = graph.config
    external = config.routing.external
    imported, exported = (
        ("INTERNAL", "EXTERNAL")
        if node.role == "external"
        else ("EXTERNAL", "INTERNAL")
    )
    internal = str(config.hosts)
    if config.hosts.prefixlen != 30:
        internal += " ge 30 le 30"
    lines = [
        f"ip prefix-list EXTERNAL seq 10 permit {external.prefix}",
        f"ip prefix-list INTERNAL seq 10 permit {internal}",
        "route-map EXTERNAL permit 10",
        " match ip address prefix-list EXTERNAL",
        "exit",
        "route-map INTERNAL permit 10",
        " match ip address prefix-list INTERNAL",
        "exit",
        f"router bgp {node.asn}",
        f" bgp router-id {node.loopback}",
        " no bgp default ipv4-unicast",
        f" timers bgp {config.routing.keepalive} {config.routing.hold}",
        f" neighbor {peer.ip} remote-as {graph.nodes[peer.node].asn}",
        " address-family ipv4 unicast",
        f"  neighbor {peer.ip} activate",
        f"  neighbor {peer.ip} route-map {imported} in",
        f"  neighbor {peer.ip} route-map {exported} out",
    ]
    if node.role == "external":
        lines.append(f"  network {external.prefix}")
    else:
        lines.append("  redistribute ospf route-map INTERNAL")
    return [*lines, " exit-address-family", "exit"]


def evpn_config(graph: Topology, node: Node, peers: list) -> list[str]:
    lines = [" address-family l2vpn evpn"]
    for peer in peers:
        lines.extend(
            [
                f"  neighbor {peer.ip} activate",
                f"  neighbor {peer.ip} route-map EVPN in",
                f"  neighbor {peer.ip} route-map EVPN out",
            ]
        )
        if node.role == "spine":
            lines.append(f"  neighbor {peer.ip} attribute-unchanged next-hop")
    if node.role == "leaf":
        lines.append("  advertise-all-vni")
        vnis = {
            vni
            for name, (vni, _) in graph.members.items()
            if graph.nodes[name].leaf == node.name
        }
        for vni in sorted(vnis):
            lines.extend(
                [
                    f"  vni {vni}",
                    f"   route-target import {node.asn - node.index}:{vni}",
                    f"   route-target export {node.asn - node.index}:{vni}",
                    "  exit-vni",
                ]
            )
    return [*lines, " exit-address-family"]


def shape_command(interface: str, shape: Shape, seed: int) -> list[str]:
    return [
        "tc",
        "qdisc",
        "replace",
        "dev",
        interface,
        "root",
        "handle",
        "10:",
        "netem",
        "limit",
        str(shape.queue_packets),
        "delay",
        f"{round(shape.delay_ms * 1000)}us",
        "loss",
        f"{shape.loss_pct:g}%",
        "rate",
        f"{shape.rate_mbps}mbit",
        "seed",
        str(seed),
    ]


def link_seed(graph: Topology, node: str, interface: str) -> int:
    return crc32(f"{graph.config.seed}:{node}:{interface}".encode()) or 1


def overlay_commands(graph: Topology, node: Node) -> list[str]:
    if node.role != "leaf":
        return []
    by_vni: dict[int, list[str]] = {}
    for link in graph.adjacent[node.name]:
        if link.kind == "overlay":
            port, peer = link.ends(node.name)
            vni, _ = graph.members[peer.node]
            by_vni.setdefault(vni, []).append(port.interface)
    commands = []
    for vni, ports in sorted(by_vni.items()):
        bridge, vxlan = f"br{vni}", f"vx{vni}"
        commands.extend(
            [
                f"ip link add {bridge} type bridge vlan_filtering 1",
                f"ip link add {vxlan} mtu 1500 type vxlan id {vni} "
                f"local {node.loopback} dstport 4789 nolearning",
                f"ip link set {vxlan} master {bridge}",
                f"bridge link set dev {vxlan} learning off neigh_suppress on",
                f"ip link set {bridge} up",
                f"ip link set {vxlan} up",
            ]
        )
        commands.extend(
            f"ip link set {port} master {bridge}" for port in ports
        )
    return commands


def node_setup(graph: Topology, node: Node) -> str:
    commands = ["ip link set lo up"]
    if node.role == "external":
        external = graph.config.routing.external
        commands.extend(
            [
                "ip link add wan0 type dummy",
                "ip link set wan0 up",
                f"ip address replace {external.address}/"
                f"{external.prefix.prefixlen} dev wan0",
            ]
        )
    elif node.role != "host":
        commands.append(f"ip address replace {node.loopback}/32 dev lo")
    if node.role != "host":
        commands.extend(
            [
                "sysctl -qw net.ipv4.ip_forward=1",
                "sysctl -qw net.ipv4.fib_multipath_hash_policy=1",
                "sysctl -qw net.ipv4.fib_multipath_hash_seed="
                f"{graph.config.seed or 1}",
                "sysctl -qw net.ipv4.conf.all.rp_filter=0 "
                "net.ipv4.conf.default.rp_filter=0",
            ]
        )
    for link in graph.adjacent[node.name]:
        port, peer = link.ends(node.name)
        interface = port.interface
        mtu = 1550 if link.kind == "fabric" and graph.config.tenants else 1500
        commands.extend(
            [
                f"ip link set dev {interface} mtu {mtu} up",
                f"sysctl -qw net.ipv4.conf.{interface}.rp_filter=0",
                "sysctl -qw net.ipv4.conf."
                f"{interface}.ignore_routes_with_linkdown=1",
                f"ethtool -K {interface} gro off gso off tso off",
                shlex.join(
                    shape_command(
                        interface,
                        link.shape,
                        link_seed(graph, node.name, interface),
                    )
                ),
            ]
        )
        if port.address:
            commands.append(
                f"ip address replace {port.address} dev {interface}"
            )
        if node.role == "host" and link.kind == "access":
            prefixes = [graph.config.hosts]
            if external := graph.config.routing.external:
                prefixes.append(external.prefix)
            commands.extend(
                f"ip route replace {prefix} via {peer.ip} "
                f"dev {interface} src {port.ip}"
                for prefix in prefixes
            )
    commands.extend(overlay_commands(graph, node))
    return "set -eu\n" + "\n".join(commands) + "\n"


def write_artifacts(directory: Path, graph: Topology) -> None:
    (directory / "frr").mkdir(exist_ok=True)
    (directory / "setup").mkdir(exist_ok=True)
    (directory / "topology.clab.yml").write_text(
        yaml.safe_dump(graph.containerlab(), sort_keys=False)
    )
    (directory / "topology.json").write_text(
        json.dumps(graph.as_dict(), indent=2) + "\n"
    )
    for node in graph.nodes.values():
        (directory / "setup" / f"{node.name}.sh").write_text(
            node_setup(graph, node)
        )
        if node.role != "host":
            (directory / "frr" / f"{node.name}.conf").write_text(
                frr_config(graph, node)
            )
