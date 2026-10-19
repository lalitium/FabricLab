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


@dataclass(frozen=True)
class Selection:
    spines: tuple[int, ...]
    updated: float


class Policy:
    def __init__(self, mode: str, settings: Engineering, seed: int):
        self.mode = mode
        self.settings = settings
        self.seed = seed
        self.history: dict[tuple, dict[int, float]] = {}
        self.selections: dict[tuple, Selection] = {}

    def _tie(self, key: tuple, spine: int) -> bytes:
        return blake2s(
            f"{self.seed}:{key}:{spine}".encode(), digest_size=8
        ).digest()

    def choose(
        self,
        key: tuple,
        candidates: dict[int, Load | None],
        now: float,
        budget: int,
    ) -> tuple[tuple[int, ...], dict | None, int]:
        previous = self.selections.get(key)
        old = previous.spines if previous else ()
        scores = {}
        retired = old and not set(old) <= candidates.keys()
        if self.mode == "static":
            chosen = tuple(sorted(candidates))
            reason = "eligible-paths" if chosen else "no-eligible-paths"
        else:
            scores = self._scores(key, candidates)
            stale = bool(candidates) and len(scores) != len(candidates)
            chosen = ()
            reason = "telemetry-unavailable" if stale else "no-eligible-paths"
            if scores and not stale:
                best = min(
                    scores,
                    key=lambda spine: (scores[spine], self._tie(key, spine)),
                )
                chosen, reason = (best,), "lowest-score"
                if (
                    self.mode == "adaptive"
                    and old
                    and not retired
                    and chosen != old
                ):
                    age = (now - previous.updated) * 1000
                    gain = scores[old[0]] - scores[best]
                    if (
                        budget == 0
                        or age < self.settings.min_dwell_ms
                        or gain < self.settings.hysteresis
                    ):
                        return old, None, budget
                    budget -= 1
        if chosen == old:
            return old, None, budget
        if chosen:
            self.selections[key] = Selection(chosen, now)
        else:
            self.selections.pop(key, None)
        if retired:
            reason = "path-withdrawn"
        return (
            chosen,
            {
                "key": key,
                "previous": old,
                "selected": chosen,
                "reason": reason,
                "scores": scores,
            },
            budget,
        )

    def _scores(
        self, key: tuple, candidates: dict[int, Load | None]
    ) -> dict[int, float]:
        prior = self.history.get(key, {})
        scores = {}
        for spine, load in candidates.items():
            if load is None:
                continue
            value = load.utilization if self.mode == "least" else load.score
            if self.mode == "adaptive":
                last = prior.get(spine, value)
                value = last + self.settings.alpha * (value - last)
            scores[spine] = value
        if self.mode == "adaptive":
            if scores:
                self.history[key] = scores
            else:
                self.history.pop(key, None)
        return scores
