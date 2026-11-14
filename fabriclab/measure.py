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
