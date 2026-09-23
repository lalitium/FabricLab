import json
import shlex
from pathlib import Path
from zlib import crc32

import yaml

from .config import Shape
from .topology import Node, Topology


def frr_config(graph: Topology, node: Node) -> str:
    c = graph.config
    local = [f"{node.loopback}/32"]
    local.extend(host.prefix for host in graph.hosts if host.leaf == node.name)
    lines = [
        "frr defaults traditional",
        f"hostname {node.name}",
        "log syslog warnings",
        "no ipv6 forwarding",
    ]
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
    if c.routing.bfd:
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
    return "\n".join([*lines, "exit", "!"]) + "\n"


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
    if node.role != "host":
        commands.extend(
            [
                f"ip address replace {node.loopback}/32 dev lo",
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
            commands.append(
                f"ip route replace {graph.config.hosts} via {peer.ip} "
                f"dev {interface} src {port.ip}"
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
