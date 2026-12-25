"""Run the real cleanup launcher and worker with a bounded stand-in for file work."""

import asyncio
import fcntl
from pathlib import Path
from runpy import run_module
import sys
from time import monotonic, sleep

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def parent(gate: Path) -> None:
    from jobs import file_cleanup_job

    spawn = asyncio.create_subprocess_exec

    async def start_child(*args, **kwargs):
        module = args.index("-m")
        assert args[module + 1] == "jobs.file_cleanup_job"
        return await spawn(*args[:module], __file__, "child", str(gate), *args[module + 2:], **kwargs)

    asyncio.create_subprocess_exec = start_child
    asyncio.run(file_cleanup_job._launch(False))


def child(gate: Path) -> None:
    from jobs import file_cleanup_run

    def wait_during_cleanup(*args, **kwargs):
        with gate.open("w") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            gate.with_suffix(".ready").touch()
            deadline = monotonic() + 20
            while not gate.with_suffix(".release").exists() and monotonic() < deadline:
                sleep(0.01)

    file_cleanup_run.run_once = wait_during_cleanup
    run_module("jobs.file_cleanup_job", run_name="__main__")


if __name__ == "__main__":
    mode, gate, *options = sys.argv[1:]
    sys.argv = [sys.argv[0], *options]
    {"parent": parent, "child": child}[mode](Path(gate))
