"""Bounded diagnostics from a pool child, drained for its whole lifetime."""
import asyncio
import logging


async def worker_error_detail(worker) -> str:
    """Return a child error or confirmed exit, never an unrelated warning."""
    # 0.1s waits are provisional until child diagnostic and exit latency is measured.
    signal = asyncio.create_task(worker.error_reported.wait())
    try:
        await asyncio.wait((signal, worker.stderr), timeout=0.1,
                           return_when=asyncio.FIRST_COMPLETED)
    finally:
        signal.cancel()
        await asyncio.gather(signal, return_exceptions=True)
    if worker.error_detail:
        return worker.error_detail
    if worker.proc.returncode is None:
        try:
            await asyncio.wait_for(worker.proc.wait(), 0.1)
        except asyncio.TimeoutError:
            pass
    code = worker.proc.returncode
    if code is not None:
        return f"signal {-code}" if code < 0 else f"exit status {code}"
    return ""


async def capture_stderr(worker) -> None:
    # Keep one bounded line while continuing to drain, even if the child floods stderr.
    pending = bytearray()
    while chunk := await worker.proc.stderr.read(4096):
        parts = chunk.split(b"\n")
        for part in parts[:-1]:
            pending.extend(part)
            del pending[:-1024]
            line = pending.rstrip(b"\r").decode("utf-8", errors="replace")
            if line.startswith("Could not lower worker priority"):
                logging.getLogger("infra.agent_pool").warning("%s", line)
            if line.startswith("worker error: "):
                worker.error_detail = line
                worker.error_reported.set()
            pending.clear()
        pending.extend(parts[-1])
        del pending[:-1024]
