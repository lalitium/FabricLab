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
