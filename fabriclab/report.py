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


def chart(rows: list[dict], metric: str, unit: str) -> str:
    visible = [
        row
        for row in rows
        if row["metric"] == metric and row["median"] is not None
    ]
    maximum = max((row["p75"] for row in visible), default=1) or 1
    width, x0, scale = 680, 105, 490 / maximum
    height = 95 + 46 * len(visible)
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
        f'height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img">',
        f"<title>{html.escape(metric)} by policy</title>",
        f'<rect width="{width}" height="{height}" fill="#fff"/>',
        '<g font-family="system-ui,sans-serif" fill="#172c39" font-size="14">',
        f'<text x="20" y="28" font-size="18">'
        f"{html.escape(metric)} ({unit})</text>",
    ]
    for i, row in enumerate(visible):
        y = 47 + i * 46
        lines.extend(
            [
                f'<text x="20" y="{y + 15}">'
                f"{html.escape(row['policy'])}</text>",
                f'<rect x="{x0}" y="{y}" width="{row["median"] * scale:.2f}" '
                'height="22" rx="2" fill="#288278"/>',
                f'<line x1="{x0 + row["p25"] * scale:.2f}" y1="{y + 11}" '
                f'x2="{x0 + row["p75"] * scale:.2f}" '
                f'y2="{y + 11}" stroke="#142d38" stroke-width="2"/>',
                f'<text x="604" y="{y + 15}">{row["median"]:.2f}</text>',
            ]
        )
    note = (
        "Bars show medians. Lines show the interquartile range."
        if visible
        else "No valid observations."
    )
    return (
        "\n".join(
            [
                *lines,
                f'<text x="20" y="{height - 15}" font-size="12">{note}</text>',
                "</g></svg>",
            ]
        )
        + "\n"
    )


def report(directory: Path) -> dict:
    try:
        rows = json.loads((directory / "index.json").read_text())
        metadata = json.loads((directory / "metadata.json").read_text())
    except (OSError, ValueError) as exc:
        raise LabError(
            f"Cannot read benchmark run {directory}: {exc}"
        ) from exc
    if not rows:
        raise LabError("Run has no completed trials")
    failure = metadata["scenario"]["pattern"] == "failure"
    summary = summarize(rows, failure)
    excluded = sum(row["host"]["host_pressure"] for row in rows)
    output = {
        "trials": len(rows),
        "excluded_host_pressure": excluded,
        "summary": summary,
    }
    atomic_json(directory / "summary.json", output)
    with (directory / "summary.csv").open("w", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(summary[0]))
        writer.writeheader()
        writer.writerows(summary)
    metric = "recovery_ms" if failure else "mouse.p99_ms"
    (directory / "summary.svg").write_text(chart(summary, metric, "ms"))
    return output
