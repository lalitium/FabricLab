import fcntl
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from .topology import Topology


class LabError(RuntimeError):
    pass


def run(
    args: list[str],
    *,
    stdin: str | None = None,
    cwd: Path | None = None,
    timeout: float = 15,
    check: bool = True,
) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(
            args,
            input=stdin,
            capture_output=True,
            text=True,
            cwd=cwd,
            timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise LabError(f"{args[0]}: {exc}") from exc
    if check and result.returncode:
        detail = (
            result.stderr.strip()
            or result.stdout.strip()
            or f"exit {result.returncode}"
        )
        raise LabError(f"{' '.join(args[:5])}: {detail}")
    return result
