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


def host_counters() -> dict:
    cpu = [
        int(value)
        for value in Path("/proc/stat")
        .read_text()
        .splitlines()[0]
        .split()[1:9]
    ]
    softnet = [
        line.split()
        for line in Path("/proc/net/softnet_stat").read_text().splitlines()
    ]
    mem = {
        line.split(":")[0]: int(line.split()[1])
        for line in Path("/proc/meminfo").read_text().splitlines()
        if line.startswith(("MemTotal:", "MemAvailable:"))
    }
    return {
        "cpu_total": sum(cpu),
        "cpu_idle": sum(cpu[3:5]),
        "softnet_drops": sum(int(row[1], 16) for row in softnet),
        **mem,
    }


def host_summary(before: dict, after: dict) -> dict:
    total = max(1, after["cpu_total"] - before["cpu_total"])
    idle = after["cpu_idle"] - before["cpu_idle"]
    busy = round(1 - idle / total, 4)
    drops = after["softnet_drops"] - before["softnet_drops"]
    return {
        "cpu_busy": busy,
        "softnet_drops": drops,
        "memory_available_kib": after["MemAvailable"],
        "host_pressure": busy >= 0.9 or drops > 0,
    }


def imbalance(samples: list[dict]) -> float | None:
    deviations = []
    for sample in samples:
        by_leaf: dict[str, list] = {}
        for row in sample["interfaces"]:
            if (
                row["node"].startswith("leaf-")
                and row["interface"].startswith("s")
                and row["utilization"] is not None
            ):
                by_leaf.setdefault(row["node"], []).append(row["utilization"])
        deviations.extend(
            statistics.pstdev(values)
            for values in by_leaf.values()
            if len(values) > 1
        )
    return statistics.fmean(deviations) if deviations else None
