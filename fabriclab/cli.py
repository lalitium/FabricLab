import argparse
import json
import signal
import sys
from dataclasses import asdict
from pathlib import Path
from threading import Event
from time import monotonic, sleep

from .agent import ADJACENCY_COMMANDS
from .benchmark import Benchmark
from .config import POLICIES, ConfigError
from .controller import Controller
from .diagnosis import diagnose
from .faults import FAULT_TYPES, Faults
from .lab import Lab
from .report import report
from .runtime import LabError, lock
from .scenarios import Scenario
from .telemetry import Collector, probe
from .verify import verify


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="fabric",
        description="Virtual leaf-spine lab and traffic experiments",
    )
    root.add_argument(
        "--lab-dir",
        default=Path(".fabric"),
        type=Path,
        help="generated lab directory",
    )
    commands = root.add_subparsers(dest="command", required=True)
    create = commands.add_parser(
        "create", help="generate a lab from a profile"
    )
    create.add_argument("--config", required=True, type=Path)
    commands.add_parser("deploy", help="deploy the generated topology")
    commands.add_parser("status", help="show container status")
    commands.add_parser("destroy", help="remove lab containers and links")
    check = commands.add_parser(
        "verify", help="verify routing adjacencies, FIB and reachability"
    )
    check.add_argument(
        "--all", action="store_true", help="probe every ordered pair"
    )
    check.add_argument("--wait", type=float, default=30)
    topo = commands.add_parser(
        "topology", help="export the node and link mapping"
    )
    topo.add_argument("--format", choices=("json", "dot"), default="json")
    routes = commands.add_parser(
        "routes", help="read IPv4 kernel routes and FRR state"
    )
    routes.add_argument("--node", required=True)
    tel = commands.add_parser(
        "telemetry", help="sample counters and optional active probes"
    )
    tel.add_argument("--node", required=True)
    tel.add_argument("--probe", metavar="HOST")
    tel.add_argument("--interval", default=0.5, type=float)
    ctl = commands.add_parser(
        "controller",
        help="start the controller in the foreground or inspect its health",
    )
    ctl_commands = ctl.add_subparsers(dest="action", required=True)
    start = ctl_commands.add_parser("start")
    start.add_argument("--policy", choices=POLICIES)
    start.add_argument("--log", type=Path)
    ctl_commands.add_parser("status")
    bench = commands.add_parser("benchmark", help="run paired workload trials")
    bench.add_argument("--scenario", required=True)
    bench.add_argument("--seed", type=int)
    bench.add_argument(
        "--policies", nargs="+", choices=POLICIES, default=POLICIES
    )
    bench.add_argument("--repetitions", type=int, default=10)
    bench.add_argument("--out", type=Path)
    faults = commands.add_parser("fault", help="inject or restore lab faults")
    fault_commands = faults.add_subparsers(dest="action", required=True)
    inject = fault_commands.add_parser("inject")
    target = inject.add_mutually_exclusive_group()
    target.add_argument("--link")
    target.add_argument("--node")
    inject.add_argument("--type", choices=FAULT_TYPES, required=True)
    inject.add_argument("--value", type=float)
    restore = fault_commands.add_parser("restore")
    target = restore.add_mutually_exclusive_group(required=True)
    target.add_argument("--all", action="store_true")
    target.add_argument("--id")
    fault_commands.add_parser("list")
    commands.add_parser(
        "diagnose", help="correlate current routing, links and probes"
    )
    summary = commands.add_parser(
        "report", help="summarize a completed benchmark"
    )
    summary.add_argument("--run", type=Path, required=True)
    return root


def _controller(lab: Lab, args: argparse.Namespace):
    state = lab.directory / "controller.json"
    config = lab.graph.config.engineering
    if args.action == "status":
        if not state.exists():
            return {"fresh": False}
        data = json.loads(state.read_text())
        age_ms = (monotonic() - data["timestamp"]) * 1000
        return {**data, "fresh": 0 <= age_ms <= data["fresh_ms"]}
    stop = Event()
    for name in (signal.SIGINT, signal.SIGTERM):
        signal.signal(name, lambda *_: stop.set())
    policy = args.policy or config.mode
    if policy == "ecmp":
        return {"policy": "ecmp", "controller": "inactive"}
    controller = Controller(
        lab.runtime, policy, args.log or lab.directory / "decisions.jsonl"
    )
    with lock(lab.directory / ".benchmark.lock", nonblocking=True):
        controller.serve(stop)
    return {"policy": policy, "state": "stopped"}


def dispatch(args: argparse.Namespace):
    name = args.command
    if name == "report":
        return report(args.run), 0
    if name == "create":
        lab = Lab.create(args.lab_dir, args.config)
        return {
            "lab": lab.graph.config.name,
            "directory": str(lab.directory),
            "nodes": len(lab.graph.nodes),
            "links": len(lab.graph.links),
        }, 0
    lab = Lab(args.lab_dir)
    rt = lab.runtime
    if name == "deploy":
        return lab.deploy(), 0
    if name == "destroy":
        return lab.destroy(), 0
    if name == "status":
        return lab.status(), 0
    if name == "topology":
        return (
            lab.graph.dot() if args.format == "dot" else lab.graph.as_dict()
        ), 0
    if name == "controller":
        return _controller(lab, args), 0
    if name == "verify":
        if not 0 <= args.wait <= 600:
            raise LabError("--wait must be between 0 and 600 seconds")
        data = verify(rt, check_all=args.all, wait=args.wait)
        return data, 0 if data["ok"] else 1
    if name == "benchmark":
        scenario = Scenario.load(args.scenario)
        seed = lab.graph.config.seed if args.seed is None else args.seed
        if not 0 <= seed < 2**32 or not 1 <= args.repetitions <= 200:
            raise LabError(
                "Seed must fit uint32 and repetitions must be in [1, 200]"
            )
        path = (
            args.out or Path("runs") / f"{scenario.pattern}-{monotonic():.6f}"
        )
        return Benchmark(rt, path, scenario, seed).run(
            args.policies, args.repetitions
        ), 0
    if name == "diagnose":
        return diagnose(rt), 0
    if name == "fault":
        faults = Faults(rt)
        if args.action == "list":
            return [asdict(fault) for fault in faults.list()], 0
        if args.action == "restore":
            return faults.restore(args.id), 0
        return faults.inject(
            args.type, args.link or args.node or "", args.value
        ), 0
    rt.refresh()
    if args.node not in lab.graph.nodes:
        raise LabError(f"Unknown node: {args.node}")
    node = lab.graph.nodes[args.node]
    if name == "routes":
        result = {
            "node": node.name,
            "kernel": rt.json(node.name, "ip", "-4", "-j", "route", "show"),
        }
        if node.role != "host":
            for protocol in lab.graph.protocols(node.name):
                key, query = ADJACENCY_COMMANDS[protocol]
                result[key] = rt.json(node.name, "vtysh", "-c", query)
            if lab.graph.config.routing.bfd and node.role != "external":
                result["bfd"] = rt.json(
                    node.name, "vtysh", "-c", "show bfd peers json"
                )
            if lab.graph.config.tenants:
                result["evpn"] = rt.json(
                    node.name, "vtysh", "-c", "show bgp l2vpn evpn route json"
                )
        return result, 0
    if not 0.1 <= args.interval <= 30:
        raise LabError("--interval must be between 0.1 and 30 seconds")
    collector = Collector(rt)
    collector.collect([node.name])
    sleep(args.interval)
    raw, interfaces = collector.collect(
        [node.name], routing=node.role != "host"
    )
    result = collector.export(raw, interfaces)
    if args.probe:
        peer = lab.graph.nodes.get(args.probe)
        if not peer or peer.role != "host":
            raise LabError("--probe must name a lab host")
        result["probe"] = probe(
            rt, node.name, peer.address, interface=node.address
        )
    return result, 1 if raw[node.name].get("errors") else 0


def main() -> int:
    try:
        data, code = dispatch(parser().parse_args())
        print(
            data
            if isinstance(data, str)
            else json.dumps(data, indent=2, allow_nan=False)
        )
        return code
    except (LabError, ConfigError, OSError, ValueError) as exc:
        print(f"fabric: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
