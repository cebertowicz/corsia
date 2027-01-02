"""Bounded diagnostics from a pool child, drained for its whole lifetime."""
from infra.transport_limits import DEFAULT_BODY_LIMIT


async def worker_error_detail(worker) -> str:
    """Return any diagnostic already observed, without delaying cleanup."""
    if worker.error_detail:
        return worker.error_detail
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
            del pending[:-DEFAULT_BODY_LIMIT]
            line = pending.rstrip(b"\r").decode("utf-8", errors="replace")
            if line.startswith("worker error: "):
                worker.error_detail = line
                worker.error_reported.set()
            pending.clear()
        pending.extend(parts[-1])
        del pending[:-DEFAULT_BODY_LIMIT]
