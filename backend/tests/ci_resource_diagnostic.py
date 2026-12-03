"""TEMPORARY CI resource sampler; remove before merge."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time


def read_text(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def meminfo():
    text = read_text('/proc/meminfo')
    if text is None:
        return None
    values = {}
    for line in text.splitlines():
        match = re.match(r'^(MemAvailable|SwapTotal|SwapFree):\s+(\d+)', line)
        if match:
            values[match.group(1)] = int(match.group(2))
    if 'SwapTotal' in values and 'SwapFree' in values:
        values['SwapUsed'] = values['SwapTotal'] - values['SwapFree']
    return values


def processes():
    result = {}
    for entry in Path('/proc').iterdir():
        if not entry.name.isdigit():
            continue
        stat = read_text(entry / 'stat')
        status = read_text(entry / 'status')
        if stat is None or status is None:
            continue
        try:
            comm = stat[stat.index('(') + 1:stat.rindex(')')]
            ppid = int(stat[stat.rindex(')') + 1:].split()[1])
            match = re.search(r'^VmRSS:\s+(\d+)', status, re.MULTILINE)
            high_water = re.search(r'^VmHWM:\s+(\d+)', status, re.MULTILINE)
            result[int(entry.name)] = (ppid, comm, int(match.group(1)) if match else 0,
                                       int(high_water.group(1)) if high_water else 0)
        except (ValueError, IndexError):
            continue
    return result


def shard_totals(table, roots):
    totals = {name: 0 for name in roots}
    largest = {name: 0 for name in roots}
    for pid, (_, _, rss, high_water) in table.items():
        current, seen = pid, set()
        while current in table and current not in seen:
            seen.add(current)
            for name, root in roots.items():
                if current == root:
                    totals[name] += rss
                    largest[name] = max(largest[name], high_water)
                    break
            else:
                current = table[current][0]
                continue
            break
    return totals, largest


def kernel_oom():
    try:
        result = subprocess.run(['dmesg'], capture_output=True, text=True, timeout=3, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    # Retain only the kernel's PID and comm; never print command arguments.
    return [f'Killed process {match.group(1)} ({match.group(2)})'
            for match in re.finditer(r'Out of memory: Killed process (\d+) \(([^)\n]{1,64})\)', result.stdout)]


def main():
    roots = dict(zip(sys.argv[1::2], map(int, sys.argv[2::2])))
    peaks = {name: 0 for name in roots}
    process_peaks = {name: 0 for name in roots}
    cgroup = Path('/sys/fs/cgroup')
    baseline_oom = kernel_oom()
    while True:
        table = processes()
        totals, largest = shard_totals(table, roots)
        for name, rss in totals.items():
            peaks[name] = max(peaks[name], rss)
            process_peaks[name] = max(process_peaks[name], largest[name])
        top = sorted(table.values(), key=lambda entry: entry[2], reverse=True)[:10]
        info = meminfo()
        oom_count = kernel_oom()
        event_text = read_text(cgroup / 'memory.events')
        record = {
            'time': time.time(), 'memory_kib': info,
            'load': read_text('/proc/loadavg'),
            'cgroup_memory_current': read_text(cgroup / 'memory.current'),
            'cgroup_memory_max': read_text(cgroup / 'memory.max'),
            'cgroup_swap_current': read_text(cgroup / 'memory.swap.current'),
            'cgroup_events': event_text,
            'kernel_oom_lines': None if oom_count is None else oom_count[-5:],
            'new_kernel_oom': None if oom_count is None or baseline_oom is None else len(oom_count) - len(baseline_oom),
            'shard_rss_kib': totals, 'shard_peak_rss_kib': peaks,
            'shard_peak_process_rss_kib': process_peaks,
            'top_processes': [{'comm': comm, 'rss_kib': rss} for _, comm, rss, _ in top],
        }
        print('CI314-RESOURCE ' + json.dumps(record, ensure_ascii=True), flush=True)
        if not any(root in table for root in roots.values()):
            break
        time.sleep(30)


if __name__ == '__main__':
    main()
