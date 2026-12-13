import json
from collections import defaultdict
from dataclasses import asdict, dataclass
from ipaddress import IPv4Interface

from .config import Config, Shape


@dataclass(frozen=True)
class Node:
    name: str
    role: str
    index: int
    loopback: str = ""
    asn: int = 0
    leaf: str = ""
    address: str = ""
    prefix: str = ""


@dataclass(frozen=True)
class End:
    node: str
    interface: str
    address: str = ""

    @property
    def ip(self) -> str:
        return self.address.partition("/")[0]


@dataclass(frozen=True)
class Link:
    name: str
    kind: str
    a: End
    b: End
    shape: Shape

    def ends(self, node: str) -> tuple[End, End]:
        if node == self.a.node:
            return self.a, self.b
        if node == self.b.node:
            return self.b, self.a
        raise ValueError(f"{node} is not attached to {self.name}")


class Topology:
    def __init__(self, config: Config):
        self.config = config
        self.nodes: dict[str, Node] = {}
        self.links: dict[str, Link] = {}
        self.adjacent: dict[str, list[Link]] = defaultdict(list)
        self.members: dict[str, tuple[int, str]] = {}
        self.external_link: Link | None = None
        self._build()

    def _add(self, link: Link) -> None:
        if link.name in self.links:
            raise ValueError(f"Duplicate link {link.name}")
        for end in (link.a, link.b):
            if any(
                prior.ends(end.node)[0].interface == end.interface
                for prior in self.adjacent[end.node]
            ):
                raise ValueError(
                    f"Duplicate interface {end.node}:{end.interface}"
                )
            self.adjacent[end.node].append(link)
        self.links[link.name] = link

    def _build(self) -> None:
        c = self.config
        for role, count, offset in (
            ("spine", c.spines, 0),
            ("leaf", c.leaves, c.spines),
        ):
            for index in range(1, count + 1):
                name = f"{role}-{index}"
                loop = str(c.loopbacks.network_address + offset + index)
                asn = 0
                if c.routing.protocol == "ebgp":
                    asn = c.routing.spine_as + (index if offset else 0)
                elif (
                    c.routing.external
                    and role == "spine"
                    and index == c.routing.external.border_spine
                ):
                    asn = c.routing.external.local_as
                self.nodes[name] = Node(name, role, index, loop, asn)
        for leaf in self.leaves:
            for spine in self.spines:
                i = (leaf.index - 1) * c.spines + spine.index - 1
                base = c.transport.network_address + 2 * i
                self._add(
                    Link(
                        f"{leaf.name}:{spine.name}",
                        "fabric",
                        End(leaf.name, f"s{spine.index}", f"{base}/31"),
                        End(spine.name, f"l{leaf.index}", f"{base + 1}/31"),
                        c.fabric,
                    )
                )
            for port in range(1, c.hosts_per_leaf + 1):
                i = (leaf.index - 1) * c.hosts_per_leaf + port - 1
                base = c.hosts.network_address + 4 * i
                host = f"host-{leaf.index}-{port}"
                prefix = f"{base}/30"
                self.nodes[host] = Node(
                    host,
                    "host",
                    port,
                    leaf=leaf.name,
                    address=str(base + 2),
                    prefix=prefix,
                )
                self._add(
                    Link(
                        f"{leaf.name}:{host}",
                        "access",
                        End(leaf.name, f"h{port}", f"{base + 1}/30"),
                        End(host, "eth1", f"{base + 2}/30"),
                        c.access,
                    )
                )
        if external := c.routing.external:
            address = external.address
            border = f"spine-{external.border_spine}"
            peer = "external-1"
            self.nodes[peer] = Node(
                peer, "external", 1, address, external.peer_as
            )
            base = c.transport.network_address + 2 * c.spines * c.leaves
            self.external_link = Link(
                f"{border}:{peer}",
                "external",
                End(border, "edge1", f"{base}/31"),
                End(peer, "edge1", f"{base + 1}/31"),
                c.fabric,
            )
            self._add(self.external_link)
        for tenant in c.tenants:
            for index, name in enumerate(tenant.hosts, 1):
                host = self.nodes[name]
                address = IPv4Interface(
                    (
                        int(tenant.network.network_address) + index,
                        tenant.network.prefixlen,
                    )
                )
                self.members[name] = (tenant.vni, str(address))
                self._add(
                    Link(
                        f"{host.leaf}:{name}:overlay",
                        "overlay",
                        End(host.leaf, f"v{host.index}"),
                        End(name, "eth2", str(address)),
                        c.access,
                    )
                )

    @property
    def routers(self) -> tuple[Node, ...]:
        return tuple(
            node for node in self.nodes.values() if node.role != "host"
        )

    @property
    def spines(self) -> tuple[Node, ...]:
        return tuple(
            node for node in self.nodes.values() if node.role == "spine"
        )

    @property
    def leaves(self) -> tuple[Node, ...]:
        return tuple(
            node for node in self.nodes.values() if node.role == "leaf"
        )

    @property
    def hosts(self) -> tuple[Node, ...]:
        return tuple(
            node for node in self.nodes.values() if node.role == "host"
        )

    def protocols(self, node: str) -> tuple[str, ...]:
        role = self.nodes[node].role
        if role == "host":
            return ()
        if role == "external":
            return ("ebgp",)
        if self.external_link and node == self.external_link.a.node:
            return ("ospf", "ebgp")
        return (self.config.routing.protocol,)

    def link_protocol(self, link: Link) -> str | None:
        if link.kind == "external":
            return "ebgp"
        if link.kind == "fabric":
            return self.config.routing.protocol
        return None

    def remote_hosts(self, leaf: str) -> tuple[Node, ...]:
        return tuple(host for host in self.hosts if host.leaf != leaf)

    def container(self, node: str) -> str:
        if node not in self.nodes:
            raise ValueError(f"Unknown node: {node}")
        return f"clab-{self.config.name}-{node}"

    def containerlab(self) -> dict:
        return {
            "name": self.config.name,
            "prefix": "clab",
            "mgmt": {
                "network": f"fl-{self.config.name}",
                "external-access": False,
                "skip-when-unused": True,
                "ipv4-subnet": "auto",
                "ipv6-subnet": "auto",
            },
            "topology": {
                "defaults": {
                    "kind": "linux",
                    "image": self.config.image,
                    "network-mode": "none",
                    "image-pull-policy": "Never",
                },
                "nodes": {node: {} for node in self.nodes},
                "links": [
                    {
                        "endpoints": [
                            f"{link.a.node}:{link.a.interface}",
                            f"{link.b.node}:{link.b.interface}",
                        ]
                    }
                    for link in self.links.values()
                ],
            },
        }

    def as_dict(self) -> dict:
        return {
            "name": self.config.name,
            "routing_protocol": self.config.routing.protocol,
            "nodes": [
                {**asdict(node), "container": self.container(node.name)}
                for node in self.nodes.values()
            ],
            "links": [asdict(link) for link in self.links.values()],
            "tenants": self.members,
        }

    def dot(self) -> str:
        lines = [f"graph {json.dumps(self.config.name)} {{"]
        roles = (
            ("external", "spine", "leaf", "host")
            if self.external_link
            else ("spine", "leaf", "host")
        )
        for role in roles:
            members = " ".join(
                f'"{node.name}";'
                for node in self.nodes.values()
                if node.role == role
            )
            lines.append(f"  {{ rank=same; {members} }}")
        for link in self.links.values():
            detail = " [style=dashed]" if link.kind == "overlay" else ""
            lines.append(f'  "{link.a.node}" -- "{link.b.node}"{detail};')
        return "\n".join([*lines, "}"])
