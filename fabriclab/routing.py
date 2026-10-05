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
