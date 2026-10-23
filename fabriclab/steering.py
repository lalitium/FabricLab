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
