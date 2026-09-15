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
                self.nodes[name] = Node(
                    name,
                    role,
                    index,
                    loop,
                    c.routing.spine_as + (index if offset else 0),
                )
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

    def remote_hosts(self, leaf: str) -> tuple[Node, ...]:
        return tuple(host for host in self.hosts if host.leaf != leaf)

    def container(self, node: str) -> str:
        if node not in self.nodes:
            raise ValueError(f"Unknown node: {node}")
        return f"clab-{self.config.name}-{node}"
