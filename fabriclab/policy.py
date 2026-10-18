from dataclasses import dataclass
from hashlib import blake2s

from .config import Engineering
from .telemetry import Interface


@dataclass(frozen=True)
class Load:
    utilization: float
    queue: float
    loss: float

    @classmethod
    def path(cls, first: Interface, second: Interface) -> "Load | None":
        if any(
            value is None
            for metric in (first, second)
            for value in (
                metric.utilization,
                metric.queue_pressure,
                metric.drop_fraction,
            )
        ):
            return None
        return cls(
            max(first.utilization, second.utilization),
            max(first.queue_pressure, second.queue_pressure),
            max(first.drop_fraction, second.drop_fraction),
        )

    @property
    def score(self) -> float:
        return 0.65 * self.utilization + 0.25 * self.queue + 0.10 * self.loss
