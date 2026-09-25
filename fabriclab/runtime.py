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


def parallel(items, operation, *, workers: int = 12) -> dict:
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {item: pool.submit(operation, item) for item in items}
        return {item: future.result() for item, future in futures.items()}


@contextmanager
def lock(path: Path, *, nonblocking: bool = False):
    with path.open("a") as handle:
        try:
            fcntl.flock(
                handle, fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0)
            )
        except BlockingIOError as exc:
            raise LabError(f"Another process holds {path.name}") from exc
        yield


def atomic_json(path: Path, data) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)
