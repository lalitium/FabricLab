import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic

ADJACENCY_COMMANDS = {
    "ebgp": ("bgp", "show bgp ipv4 unicast summary json"),
    "ospf": ("ospf", "show ip ospf neighbor json"),
}


def command(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=3)
    if result.returncode:
        raise RuntimeError(
            result.stderr.strip() or result.stdout.strip() or args[0]
        )
    return json.loads(result.stdout)


def collect(mode, protocols=("ebgp",)):
    started = monotonic()
    if Path("/run/fabric-agent.paused").exists():
        return {"errors": {"agent": "Sampling paused by fault injection"}}
    if mode == "health":
        return {
            "interfaces": command("ip", "-j", "-4", "address", "show"),
            "defaults": command("ip", "-j", "-4", "route", "show", "default"),
        }
    kernel_protocol = "ospf" if "ospf" in protocols else "bgp"
    route = ("ip", "-j", "-4", "route", "show", "proto")
    checks = {
        "links": ("ip", "-j", "-s", "link", "show"),
        "queues": ("tc", "-j", "-s", "qdisc", "show"),
        "routes": (*route, kernel_protocol),
    }
    if mode in ("routing", "bfd"):
        for protocol in protocols:
            key, query = ADJACENCY_COMMANDS[protocol]
            checks[key] = ("vtysh", "-c", query)
        if len(protocols) > 1:
            checks["edge_routes"] = (*route, "bgp")
    if mode == "bfd":
        checks["bfd"] = ("vtysh", "-c", "show bfd peers json")
    result = {"started": started}
    with ThreadPoolExecutor(max_workers=len(checks)) as pool:
        jobs = {
            key: pool.submit(command, *args) for key, args in checks.items()
        }
        for key, job in jobs.items():
            try:
                result[key] = job.result()
            except (
                RuntimeError,
                OSError,
                ValueError,
                subprocess.TimeoutExpired,
            ) as exc:
                result.setdefault("errors", {})[key] = str(exc)
    result["timestamp"] = monotonic()
    if mode != "passive":
        result["versions"] = Path("/etc/debian_version").read_text().strip()
    return result


if __name__ == "__main__":
    print(json.dumps(collect(sys.argv[1], sys.argv[2:])))
