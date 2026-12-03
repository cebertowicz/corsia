"""Print per-minute memory, load and recent test progress for macOS CI shards."""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys
import time


def sample(shards: dict[str, int], log_dir: Path) -> None:
    processes: dict[int, tuple[int, int]] = {}
    rows = subprocess.check_output(["ps", "-axo", "pid=,ppid=,rss="], text=True)
    for row in rows.splitlines():
        pid, parent, rss = (int(value) for value in row.split())
        processes[pid] = (parent, rss)
    vm = subprocess.check_output(["vm_stat"], text=True)
    free_pages = int(re.search(r"Pages free:\s+(\d+)", vm)[1])
    free_mib = free_pages * os.sysconf("SC_PAGE_SIZE") // (1024 * 1024)
    rss_mib = {}
    last_tests = {}
    for name, root in shards.items():
        descendants = {root}
        while True:
            expanded = descendants | {pid for pid, (parent, _) in processes.items() if parent in descendants}
            if expanded == descendants:
                break
            descendants = expanded
        rss_mib[name] = sum(processes.get(pid, (0, 0))[1] for pid in descendants) // 1024
        try:
            with (log_dir / f"backend-{name}.log").open("rb") as log:
                log.seek(0, os.SEEK_END)
                log.seek(max(0, log.tell() - 65536))
                lines = log.read().decode(errors="replace").splitlines()
            last_tests[name] = next((line[:500] for line in reversed(lines) if line.startswith(("tests/", "backend/tests/"))), None)
        except OSError:
            last_tests[name] = None
    print(f"CI314-MAC time={time.strftime('%Y-%m-%dT%H:%M:%S%z')} free_mib={free_mib} "
          f"load={os.getloadavg()} shard_rss_mib={rss_mib} last_tests={last_tests}", flush=True)


def main() -> None:
    log_dir = Path(sys.argv[1])
    shards = {name: int(pid) for name, pid in (arg.split("=", 1) for arg in sys.argv[2:])}
    while True:
        sample(shards, log_dir)
        time.sleep(60)


if __name__ == "__main__":
    main()
