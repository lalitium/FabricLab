import argparse
import json
import sys
from pathlib import Path

from .config import ConfigError
from .lab import Lab
from .runtime import LabError


def main() -> int:
    parser = argparse.ArgumentParser(prog="fabric")
    parser.add_argument("--lab-dir", type=Path, default=Path(".fabric"))
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create")
    create.add_argument("--config", type=Path, required=True)
    commands.add_parser("deploy")
    commands.add_parser("status")
    commands.add_parser("destroy")
    topology = commands.add_parser("topology")
    topology.add_argument("--format", choices=("json", "dot"), default="json")
    args = parser.parse_args()
    try:
        if args.command == "create":
            lab = Lab.create(args.lab_dir, args.config)
            result = {
                "name": lab.graph.config.name,
                "nodes": len(lab.graph.nodes),
            }
        else:
            lab = Lab(args.lab_dir)
            if args.command in ("deploy", "status", "destroy"):
                result = getattr(lab, args.command)()
            elif args.format == "dot":
                result = lab.graph.dot()
            else:
                result = lab.graph.as_dict()
        print(
            result if isinstance(result, str) else json.dumps(result, indent=2)
        )
    except (ConfigError, LabError, OSError) as exc:
        print(f"fabric: {exc}", file=sys.stderr)
        return 2
    return 0
