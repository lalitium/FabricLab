import argparse
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4


def fabric(*args):
    result = subprocess.run(
        [sys.executable, "-m", "fabriclab", *map(str, args)],
        check=True,
        stdout=subprocess.PIPE,
        text=True,
    )
    return json.loads(result.stdout)


def main():
    parser = argparse.ArgumentParser(description="Run a live FabricLab demo")
    parser.add_argument("--out", type=Path, default=Path("runs/demo"))
    args = parser.parse_args()
    output = args.out.resolve()
    output.mkdir(parents=True, exist_ok=False)
    with TemporaryDirectory() as temp:
        root = Path(temp)
        profile = root / "demo.yaml"
        profile.write_text(
            Path("profiles/dev.yaml")
            .read_text()
            .replace("fabric-dev", f"demo-{uuid4().hex[:8]}")
        )
        lab = ("--lab-dir", root / "lab")
        fabric(*lab, "create", "--config", profile)
        try:
            fabric(*lab, "deploy")
            verified = fabric(*lab, "verify", "--all")
            sessions = len(verified["routing"]["sessions"])
            print(f"Verified {sessions} BGP sessions", flush=True)
            for name in ("collision", "failure"):
                path = output / name
                fabric(
                    *lab,
                    "benchmark",
                    "--scenario",
                    f"experiments/scenarios/{name}.yaml",
                    "--repetitions",
                    1,
                    "--policies",
                    "ecmp",
                    "adaptive",
                    "--out",
                    path,
                )
                summary = fabric("report", "--run", path)
                print(json.dumps({"scenario": name, **summary}, indent=2))
        finally:
            fabric(*lab, "destroy")
    print(f"Artifacts written to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
