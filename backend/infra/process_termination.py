"""Shared grace for stopping a child process."""

import asyncio

# Existing CLI installer grace before escalating a cancelled child.
CANCEL_GRACE_SECONDS = 3


async def terminate_children(processes, grace):
    """Signal all children, then kill survivors after a shared grace."""
    for proc in processes:
        if proc.returncode is None:
            try:
                proc.terminate()
            except ProcessLookupError:
                pass

    async def kill_survivor(proc):
        try:
            await asyncio.wait_for(proc.wait(), grace)
        except asyncio.TimeoutError:
            try:
                proc.kill()
            except ProcessLookupError:
                pass

    await asyncio.gather(*(kill_survivor(proc) for proc in processes))
