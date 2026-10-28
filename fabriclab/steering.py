from dataclasses import dataclass
from time import monotonic

from .runtime import LabError, Runtime

TABLE_BASE = 17000
PRIORITY_BASE = 17000
NFT_TABLE = "fabriclab"


@dataclass(frozen=True)
class Destination:
    address: str
    prefix: str
    eligible: tuple[int, ...]
    selection: tuple[int, ...]


def declaration(ports: tuple[str, ...], idle: int) -> str:
    interfaces = ", ".join(f'"{port}"' for port in ports)
    scope = (
        f"iifname {{ {interfaces} }} ip daddr @fresh meta l4proto "
        "{ tcp, udp } ct state { new, established } jump classify"
    )
    pinned = (
        "ct mark != 0 ct mark . ip daddr @eligible "
        "meta mark set ct mark counter name pinned return"
    )
    return f"""table ip {NFT_TABLE} {{
    set fresh {{ type ipv4_addr; flags timeout; }}
    set eligible {{ type mark . ipv4_addr; flags timeout; }}
    map choices {{ type ipv4_addr : verdict; flags timeout; }}
    ct timeout tcp_idle {{
        protocol tcp; l3proto ip; policy = {{ established: {idle} }};
    }}
    ct timeout udp_idle {{
        protocol udp; l3proto ip;
        policy = {{ unreplied: {idle}, replied: {idle} }};
    }}
    counter pinned {{ }}
    counter new_flows {{ }}
    counter invalidated {{ }}
    chain preroute {{
        type filter hook prerouting priority mangle; policy accept;
        {scope}
    }}
    chain classify {{
        {pinned}
        ct mark 65535 return
        ct mark != 0 ct mark set 65535 counter name invalidated return
        meta l4proto tcp tcp flags & (syn | fin | rst) != syn return
        ip daddr vmap @choices
    }}
}}
"""


def selection_chain(
    name: str, choices: tuple[int, ...], seed: int
) -> list[str]:
    lines = [f"add chain ip {NFT_TABLE} {name}"]
    rule = f"add rule ip {NFT_TABLE} {name}"
    if len(choices) == 1:
        lines.append(f"{rule} meta mark set {choices[0]}")
    else:
        entries = ", ".join(
            f"{i} : {spine}" for i, spine in enumerate(choices)
        )
        for proto, salt in (("tcp", seed), ("udp", seed ^ 0xA5A5A5A5)):
            lines.append(
                f"{rule} meta l4proto {proto} meta mark set "
                f"jhash ip saddr . ip daddr . {proto} sport . {proto} dport "
                f"mod {len(choices)} seed {salt} map {{ {entries} }}"
            )
    lines.extend(
        [
            f"{rule} meta l4proto tcp ct timeout set tcp_idle",
            f"{rule} meta l4proto udp ct timeout set udp_idle",
            f"{rule} meta mark != 0 ct mark set meta mark "
            "counter name new_flows",
        ]
    )
    return lines


def transaction(
    destinations: list[Destination], active: dict, ttl: int, seed: int
) -> tuple[str, dict]:
    groups = {
        choice: "path_" + "_".join(map(str, choice))
        for choice in sorted(
            {entry.selection for entry in destinations if entry.selection}
        )
    }
    lines = [
        f"flush {kind} ip {NFT_TABLE} {name}"
        for kind, name in (
            ("set", "fresh"),
            ("set", "eligible"),
            ("map", "choices"),
        )
    ]
    lines.extend(
        f"delete chain ip {NFT_TABLE} {active[choice]}"
        for choice in active.keys() - groups.keys()
    )
    for choice, chain in groups.items():
        if choice not in active:
            lines.extend(selection_chain(chain, choice, seed))
    fresh = []
    paths = []
    choices = []
    for destination in destinations:
        if not destination.selection:
            continue
        prefix = f"{destination.address} timeout {ttl}ms"
        fresh.append(prefix)
        paths.extend(f"{spine} . {prefix}" for spine in destination.eligible)
        choices.append(f"{prefix} : jump {groups[destination.selection]}")
    for name, contents in (
        ("fresh", fresh),
        ("eligible", paths),
        ("choices", choices),
    ):
        if contents:
            lines.append(
                f"add element ip {NFT_TABLE} {name} "
                f"{{ {', '.join(contents)} }}"
            )
    return "\n".join(lines) + "\n", groups


class Steering:
    def __init__(self, rt: Runtime, leaf: str):
        self.runtime = rt
        self.leaf = leaf
        self.chains: dict[tuple[int, ...], str] = {}
        self.routes: set[tuple[int, str]] = set()

    def initialize(self) -> None:
        self.clear()
        graph = self.runtime.graph
        ports = tuple(
            link.ends(self.leaf)[0].interface
            for link in graph.adjacent[self.leaf]
            if link.kind == "access"
        )
        self.runtime.exec(
            self.leaf,
            "nft",
            "-f",
            "-",
            stdin=declaration(
                ports, graph.config.engineering.flow_idle_seconds
            ),
        )
        abort = []
        rules = []
        for spine in graph.spines:
            mark = spine.index
            rules.append(
                f"rule add priority {PRIORITY_BASE + mark} "
                f"fwmark {mark} lookup {TABLE_BASE + mark}"
            )
            abort.append(
                f"rule del priority {PRIORITY_BASE + mark} "
                f"fwmark {mark} lookup {TABLE_BASE + mark}"
            )
        try:
            self._ip(rules)
        except LabError:
            self._ip(abort, check=False)
            raise

    def _ip(self, commands, *, check: bool = True) -> None:
        lines = list(commands)
        if lines:
            flags = [] if check else ["-force"]
            self.runtime.exec(
                self.leaf,
                "ip",
                "-4",
                *flags,
                "-batch",
                "-",
                stdin="\n".join(lines) + "\n",
                check=check,
            )

    def _route(self, spine: int, prefix: str) -> str:
        port, peer = self.runtime.graph.links[
            f"{self.leaf}:spine-{spine}"
        ].ends(self.leaf)
        return (
            f"route replace table {TABLE_BASE + spine} {prefix} "
            f"via {peer.ip} dev {port.interface}"
        )

    def apply(self, destinations: list[Destination], deadline: float) -> None:
        desired = {
            (spine, dest.prefix)
            for dest in destinations
            if dest.selection
            for spine in dest.eligible
        }
        new = sorted(desired - self.routes)
        self._ip(self._route(spine, prefix) for spine, prefix in new)
        self.routes.update(new)
        ttl = int((deadline - monotonic()) * 1000)
        if ttl < 1:
            destinations = []
            desired.clear()
        old = sorted(self.routes - desired)
        script, chains = transaction(
            destinations, self.chains, ttl, self.runtime.graph.config.seed
        )
        self.runtime.exec(self.leaf, "nft", "-f", "-", stdin=script)
        self.chains = chains
        self._ip(
            (
                f"route del table {TABLE_BASE + spine} {prefix}"
                for spine, prefix in old
            ),
            check=False,
        )
        self.routes.difference_update(old)

    def clear(self) -> None:
        self.runtime.exec(
            self.leaf, "nft", "delete", "table", "ip", NFT_TABLE, check=False
        )
        commands = []
        for spine in self.runtime.graph.spines:
            mark = spine.index
            commands.extend(
                [
                    f"rule del priority {PRIORITY_BASE + mark} "
                    f"fwmark {mark} lookup {TABLE_BASE + mark}",
                    f"route flush table {TABLE_BASE + mark}",
                ]
            )
        self._ip(commands, check=False)
        self.chains.clear()
        self.routes.clear()
