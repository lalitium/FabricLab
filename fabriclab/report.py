import csv
import html
import json
from pathlib import Path
from statistics import median

from .measure import quantile
from .runtime import LabError, atomic_json


def _entries(rows: list, path: tuple[str, ...]) -> list[float]:
    values = []
    for row in rows:
        value = row["metrics"]
        for key in path:
            value = value.get(key) if isinstance(value, dict) else None
        if value is not None:
            values.append(value)
    return values


def summarize(rows: list, failure: bool) -> list[dict]:
    fields = (
        (("recovery_ms",), ("loss_pct",), ("fib_withdrawal_ms",))
        if failure
        else (
            ("mouse", "p99_ms"),
            ("elephant", "p95_ms"),
            ("goodput_mbps",),
            ("imbalance",),
            ("failed",),
        )
    )
    results = []
    for policy in dict.fromkeys(row["policy"] for row in rows):
        group = [
            row
            for row in rows
            if row["policy"] == policy and not row["host"]["host_pressure"]
        ]
        for field in fields:
            values = _entries(group, field)
            results.append(
                {
                    "policy": policy,
                    "metric": ".".join(field),
                    "n": len(values),
                    "median": median(values) if values else None,
                    "p25": quantile(values, 0.25),
                    "p75": quantile(values, 0.75),
                }
            )
    return results
