import math
import statistics
from pathlib import Path


def quantile(values, probability):
    ordered = sorted(values)
    if not ordered:
        return None
    index = (len(ordered) - 1) * probability
    low, high = math.floor(index), math.ceil(index)
    return ordered[low] + (ordered[high] - ordered[low]) * (index - low)


def flow_metrics(flows: list[dict]) -> dict:
    good = [flow for flow in flows if flow["delivered"] == flow["size"]]
    elapsed = (
        max((f["end_ns"] for f in flows), default=0)
        - min((f["start_ns"] for f in flows), default=0)
    ) / 1e9
    summary = {
        "flows": len(flows),
        "failed": len(flows) - len(good),
        "goodput_mbps": sum(flow["delivered"] for flow in good)
        * 8
        / max(elapsed, 1e-9)
        / 1e6,
    }
    for name in ("mouse", "elephant"):
        values = [
            (f["end_ns"] - f["start_ns"]) / 1e6
            for f in good
            if f["kind"] == name
        ]
        summary[name] = {
            "count": len(values),
            **{f"p{p}_ms": quantile(values, p / 100) for p in (50, 95, 99)},
        }
    return summary


def recovery_metrics(
    probes: list[dict], injected: float, consecutive: int = 5
) -> dict:
    threshold = round(injected * 1e9)
    after = [row for row in probes if row["sent_ns"] >= threshold]
    before = [row for row in probes if row["sent_ns"] < threshold]
    streak = 0
    recovered = None
    for index, row in enumerate(after):
        streak = streak + 1 if row["received_ns"] is not None else 0
        if streak == consecutive:
            recovered = (
                after[index - consecutive + 1]["sent_ns"] - threshold
            ) / 1e6
            break
    return {
        "loss_pct": (
            100 * sum(row["received_ns"] is None for row in after) / len(after)
        )
        if after
        else None,
        "recovery_ms": recovered,
        "samples": len(after),
        "pre_fault_ok": any(row["received_ns"] is not None for row in before),
        "rtt_p95_ms": quantile(
            [
                (row["received_ns"] - row["sent_ns"]) / 1e6
                for row in after
                if row["received_ns"] is not None
            ],
            0.95,
        ),
    }
