import re
from dataclasses import dataclass
from ipaddress import IPv4Network, ip_network
from pathlib import Path
from typing import Any

import yaml


class ConfigError(ValueError):
    pass


class Loader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        keys = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in keys:
                raise ConfigError(f"Invalid or duplicate YAML key: {key!r}")
            keys.add(key)
        return super().construct_mapping(node, deep=deep)


PRIVATE = tuple(
    map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
)
POLICIES = ("ecmp", "static", "least", "adaptive")


def mapping(value: Any, label: str, *keys: str) -> dict:
    if not isinstance(value, dict):
        raise ConfigError(f"{label} must be a mapping")
    if unknown := value.keys() - set(keys):
        raise ConfigError(
            f"Unknown {label} fields: {', '.join(sorted(unknown))}"
        )
    return value


def integer(value: Any, low: int, high: int, label: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ConfigError(f"{label} must be an integer in [{low}, {high}]")
    return value


def number(value: Any, low: float, high: float, label: str) -> float:
    if type(value) not in (int, float) or not low <= value <= high:
        raise ConfigError(f"{label} must be a number in [{low}, {high}]")
    return float(value)


def flag(value: Any, label: str) -> bool:
    if type(value) is not bool:
        raise ConfigError(f"{label} must be true or false")
    return value


def pool(value: Any, label: str) -> IPv4Network:
    try:
        net = ip_network(value) if isinstance(value, str) else None
    except ValueError as exc:
        raise ConfigError(f"Invalid {label}: {value}") from exc
    if not isinstance(net, IPv4Network) or not any(
        net.subnet_of(n) for n in PRIVATE
    ):
        raise ConfigError(f"{label} must be an RFC 1918 IPv4 network")
    return net


@dataclass(frozen=True)
class Shape:
    rate_mbps: int = 100
    delay_ms: float = 1
    queue_packets: int = 256
    loss_pct: float = 0

    @classmethod
    def parse(cls, value: dict, defaults: "Shape") -> "Shape":
        fields = mapping(
            value, "link", "rate_mbps", "delay_ms", "queue_packets", "loss_pct"
        )
        return cls(
            integer(
                fields.get("rate_mbps", defaults.rate_mbps),
                1,
                100_000,
                "rate_mbps",
            ),
            number(
                fields.get("delay_ms", defaults.delay_ms),
                0,
                10_000,
                "delay_ms",
            ),
            integer(
                fields.get("queue_packets", defaults.queue_packets),
                1,
                100_000,
                "queue_packets",
            ),
            number(
                fields.get("loss_pct", defaults.loss_pct), 0, 100, "loss_pct"
            ),
        )


@dataclass(frozen=True)
class External:
    prefix: IPv4Network
    border_spine: int
    local_as: int
    peer_as: int

    @property
    def address(self) -> str:
        return str(next(iter(self.prefix.hosts())))

    @classmethod
    def parse(cls, value: dict, spines: int) -> "External":
        fields = mapping(
            value, "external", "prefix", "border_spine", "local_as", "peer_as"
        )
        prefix = pool(fields.get("prefix"), "external prefix")
        local_as = integer(
            fields.get("local_as", 65000), 64512, 65534, "local_as"
        )
        peer_as = integer(
            fields.get("peer_as", 65100), 64512, 65534, "peer_as"
        )
        if local_as == peer_as:
            raise ConfigError("External eBGP requires different ASNs")
        return cls(
            prefix,
            integer(fields.get("border_spine", 1), 1, spines, "border_spine"),
            local_as,
            peer_as,
        )


@dataclass(frozen=True)
class Routing:
    protocol: str = "ospf"
    ecmp: bool = True
    bfd: bool = False
    keepalive: int = 1
    hold: int = 3
    spine_as: int = 65000
    hello: int = 1
    dead: int = 4
    external: External | None = None

    @classmethod
    def parse(
        cls, value: dict, leaves: int, spines: int, default_protocol: str
    ) -> "Routing":
        fields = mapping(
            value,
            "routing",
            "protocol",
            "ecmp",
            "bfd",
            "keepalive",
            "hold",
            "spine_as",
            "hello",
            "dead",
            "external",
        )
        protocol = fields.get("protocol", default_protocol)
        if protocol not in ("ospf", "ebgp"):
            raise ConfigError("Routing protocol must be ospf or ebgp")
        external = None
        if "external" in fields:
            if protocol != "ospf":
                raise ConfigError("External eBGP peers require an OSPF fabric")
            external = External.parse(fields["external"], spines)
        keepalive = integer(fields.get("keepalive", 1), 1, 600, "keepalive")
        hello = integer(fields.get("hello", 1), 1, 600, "hello")
        return cls(
            protocol=protocol,
            ecmp=flag(fields.get("ecmp", True), "ecmp"),
            bfd=flag(fields.get("bfd", False), "bfd"),
            keepalive=keepalive,
            hold=integer(fields.get("hold", 3), 3 * keepalive, 3600, "hold"),
            spine_as=integer(
                fields.get("spine_as", 65000),
                64512,
                65534 - leaves,
                "spine_as",
            ),
            hello=hello,
            dead=integer(fields.get("dead", 4), hello + 1, 65535, "dead"),
            external=external,
        )


@dataclass(frozen=True)
class Engineering:
    mode: str = "ecmp"
    sample_interval_ms: int = 500
    stale_ms: int = 3500
    min_dwell_ms: int = 2000
    flow_idle_seconds: int = 120
    hysteresis: float = 0.08
    alpha: float = 0.35
    max_changes: int = 64

    @classmethod
    def parse(cls, value: dict) -> "Engineering":
        fields = mapping(
            value, "traffic_engineering", *cls.__dataclass_fields__
        )
        mode = fields.get("mode", "ecmp")
        if mode not in POLICIES:
            raise ConfigError(f"mode must be one of {', '.join(POLICIES)}")
        interval = integer(
            fields.get("sample_interval_ms", 500),
            100,
            30_000,
            "sample_interval_ms",
        )
        return cls(
            mode,
            interval,
            integer(
                fields.get("stale_ms", max(3500, 3 * interval)),
                2 * interval,
                300_000,
                "stale_ms",
            ),
            integer(
                fields.get("min_dwell_ms", 2000), 0, 60_000, "min_dwell_ms"
            ),
            integer(
                fields.get("flow_idle_seconds", 120),
                5,
                3600,
                "flow_idle_seconds",
            ),
            number(fields.get("hysteresis", 0.08), 0, 1, "hysteresis"),
            number(fields.get("alpha", 0.35), 0.01, 1, "alpha"),
            integer(fields.get("max_changes", 64), 1, 4096, "max_changes"),
        )


@dataclass(frozen=True)
class Tenant:
    vni: int
    network: IPv4Network
    hosts: tuple[str, ...]


def tenants(
    value: list, names: set[str], reserved: tuple[IPv4Network, ...]
) -> tuple[Tenant, ...]:
    if not isinstance(value, list):
        raise ConfigError("tenants must be a list")
    assigned: set[str] = set()
    result = []
    for item in value:
        entry = mapping(item, "tenant", "vni", "network", "hosts")
        vni = integer(entry.get("vni"), 1, 16777215, "vni")
        network = pool(entry.get("network"), "tenant network")
        hosts = entry.get("hosts")
        if not isinstance(hosts, list) or not all(
            isinstance(host, str) for host in hosts
        ):
            raise ConfigError("A tenant needs a list of host names")
        members = set(hosts)
        if (
            not members
            or len(members) != len(hosts)
            or members - names
            or members & assigned
        ):
            raise ConfigError(
                f"Invalid or duplicate host assignments for tenant {vni}"
            )
        if len(members) > network.num_addresses - 2:
            raise ConfigError(f"Tenant {vni} network is too small")
        if any(
            vni == other.vni or network.overlaps(other.network)
            for other in result
        ):
            raise ConfigError(f"Tenant {vni} conflicts with another tenant")
        if any(network.overlaps(other) for other in reserved):
            raise ConfigError(f"Tenant {vni} overlaps the underlay")
        assigned.update(members)
        result.append(Tenant(vni, network, tuple(sorted(members))))
    return tuple(sorted(result, key=lambda tenant: tenant.vni))


@dataclass(frozen=True)
class Config:
    name: str
    seed: int
    spines: int
    leaves: int
    hosts_per_leaf: int
    transport: IPv4Network
    loopbacks: IPv4Network
    hosts: IPv4Network
    routing: Routing
    fabric: Shape
    access: Shape
    engineering: Engineering
    tenants: tuple[Tenant, ...]
    image: str

    @classmethod
    def load(cls, path: Path, *, default_protocol: str = "ospf") -> "Config":
        try:
            return cls.parse(
                yaml.load(path.read_text(), Loader=Loader),
                default_protocol=default_protocol,
            )
        except (OSError, yaml.YAMLError) as exc:
            raise ConfigError(f"{path}: {exc}") from exc

    @classmethod
    def parse(cls, value: dict, *, default_protocol: str = "ospf") -> "Config":
        fields = mapping(
            value,
            "profile",
            "name",
            "seed",
            "topology",
            "routing",
            "addressing",
            "links",
            "traffic_engineering",
            "tenants",
            "image",
        )
        name = fields.get("name")
        if not isinstance(name, str) or not re.fullmatch(
            r"[a-z][a-z0-9-]{0,23}", name
        ):
            raise ConfigError(
                "name must start with a letter and contain up to 24 "
                "lowercase letters, digits or hyphens"
            )
        counts = mapping(
            fields.get("topology"),
            "topology",
            "spines",
            "leaves",
            "hosts_per_leaf",
        )
        spines = integer(counts.get("spines"), 1, 32, "spines")
        leaves = integer(counts.get("leaves"), 1, 64, "leaves")
        per_leaf = integer(
            counts.get("hosts_per_leaf"), 1, 32, "hosts_per_leaf"
        )
        addresses = mapping(
            fields.get("addressing", {}),
            "addressing",
            "transport",
            "loopbacks",
            "hosts",
        )
        transport = pool(
            addresses.get("transport", "10.0.0.0/12"), "transport"
        )
        loopbacks = pool(
            addresses.get("loopbacks", "10.16.0.0/16"), "loopbacks"
        )
        hosts = pool(addresses.get("hosts", "10.32.0.0/12"), "hosts")
        routing = Routing.parse(
            fields.get("routing", {}), leaves, spines, default_protocol
        )
        fabric_links = spines * leaves + bool(routing.external)
        pools = (transport, loopbacks, hosts)
        if routing.external:
            pools = (*pools, routing.external.prefix)
        tenant_profiles = fields.get("tenants", [])
        if tenant_profiles and routing.protocol != "ebgp":
            raise ConfigError("EVPN tenant profiles require an eBGP underlay")
        if any(
            a.overlaps(b) for i, a in enumerate(pools) for b in pools[i + 1 :]
        ):
            raise ConfigError("Address pools overlap")
        if (
            2 * fabric_links > transport.num_addresses
            or spines + leaves >= loopbacks.num_addresses
            or 4 * leaves * per_leaf > hosts.num_addresses
        ):
            raise ConfigError(
                "An address pool is too small for the requested topology"
            )
        link = mapping(fields.get("links", {}), "links", "fabric", "access")
        image = fields.get("image", "fabriclab/node:0.1.0")
        if not isinstance(image, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,200}", image
        ):
            raise ConfigError("Invalid container image reference")
        names = {
            f"host-{leaf}-{port}"
            for leaf in range(1, leaves + 1)
            for port in range(1, per_leaf + 1)
        }
        return cls(
            name,
            integer(fields.get("seed", 42), 0, 2**32 - 1, "seed"),
            spines,
            leaves,
            per_leaf,
            transport,
            loopbacks,
            hosts,
            routing,
            Shape.parse(link.get("fabric", {}), Shape()),
            Shape.parse(link.get("access", {}), Shape(delay_ms=0.2)),
            Engineering.parse(fields.get("traffic_engineering", {})),
            tenants(tenant_profiles, names, pools),
            image,
        )
