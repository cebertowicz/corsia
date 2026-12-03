"""Sample hosted-runner memory and test progress during the comparison run."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time


def memory() -> tuple[int, int, int]:
    if sys.platform == "darwin":
        vm = subprocess.check_output(["vm_stat"], text=True)
        free = int(re.search(r"Pages free:\s+(\d+)", vm)[1]) * os.sysconf("SC_PAGE_SIZE") // 1024
        pageouts = int(re.search(r"Pageouts:\s+(\d+)", vm)[1])
        swap = subprocess.check_output(["sysctl", "-n", "vm.swapusage"], text=True)
        match = re.search(r"used\s*=\s*([\d.]+)([KMG])", swap)
        used = int(float(match[1]) * {"K": 1, "M": 1024, "G": 1024 * 1024}[match[2]])
        return free, used, pageouts
    meminfo = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
    values = {key: int(meminfo[key].split()[0]) for key in ("MemAvailable", "SwapTotal", "SwapFree")}
    vmstat = dict(line.split() for line in Path("/proc/vmstat").read_text().splitlines())
    return values["MemAvailable"], values["SwapTotal"] - values["SwapFree"], int(vmstat["pswpout"])


def sample(shards: dict[str, int], log_dir: Path, phase: str) -> None:
    processes: dict[int, tuple[int, int]] = {}
    rows = subprocess.check_output(["ps", "-axo", "pid=,ppid=,rss="], text=True)
    for row in rows.splitlines():
        pid, parent, rss = (int(value) for value in row.split())
        processes[pid] = (parent, rss)
    free_kib, swap_used_kib, pageouts = memory()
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
    row = {"phase": phase, "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "free_kib": free_kib,
           "swap_used_kib": swap_used_kib, "pageouts": pageouts, "load": os.getloadavg(),
           "shard_rss_mib": rss_mib, "last_tests": last_tests}
    path = log_dir / "backend-resource-samples.jsonl"
    with path.open("a") as output:
        output.write(json.dumps(row) + "\n")
    print("CI314-RESOURCE " + json.dumps(row), flush=True)
    if phase == "end":
        samples = [json.loads(line) for line in path.read_text().splitlines()]
        print("CI314-RESOURCE-SUMMARY " + json.dumps({
            "start": samples[0], "end": row,
            "peak_swap_used_kib": max(item["swap_used_kib"] for item in samples),
            "peak_pageouts": max(item["pageouts"] for item in samples),
        }), flush=True)


def main() -> None:
    log_dir = Path(sys.argv[1])
    args = sys.argv[2:]
    shards = {name: int(pid) for name, pid in (arg.split("=", 1) for arg in args if not arg.startswith("--"))}
    if "--once" in args or "--start" in args:
        sample(shards, log_dir, "end" if "--once" in args else "start")
        return
    while True:
        time.sleep(60)
        sample(shards, log_dir, "sample")


if __name__ == "__main__":
    main()
