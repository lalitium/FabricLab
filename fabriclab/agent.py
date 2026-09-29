import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import monotonic


def command(*args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=3)
    if result.returncode:
        raise RuntimeError(
            result.stderr.strip() or result.stdout.strip() or args[0]
        )
    return json.loads(result.stdout)
