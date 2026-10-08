import re
from dataclasses import asdict, dataclass
from time import monotonic

from .routing import fib
from .runtime import LabError, Runtime, parallel


@dataclass(frozen=True)
class Counter:
    timestamp: float
    identity: tuple
    bytes: int
    packets: int
    drops: int


@dataclass(frozen=True)
class Interface:
    node: str
    interface: str
    link: str
    up: bool
    bytes: int
    packets: int
    drops: int
    backlog_bytes: int | None
    backlog_packets: int | None
    utilization: float | None
    queue_pressure: float | None
    drop_fraction: float | None


def deltas(
    prior: Counter | None, current: Counter
) -> tuple[float, int, int, int] | None:
    if (
        prior is None
        or prior.identity != current.identity
        or current.timestamp <= prior.timestamp
    ):
        return None
    steps = (
        current.bytes - prior.bytes,
        current.packets - prior.packets,
        current.drops - prior.drops,
    )
    if min(steps) < 0:
        return None
    return (current.timestamp - prior.timestamp, *steps)
