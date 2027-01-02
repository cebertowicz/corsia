"""Read a disposable Claude pipe while guarding its existing loopback tool replies."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from functools import partial
from typing import Any

from loguru import logger

from core.fork_cc_context import CCForkContext
from core.fork_tools import over_room_reply
from core.fork_types import (
    ProviderForkRejected,
    WarmForkUnusable,
)
from infra.db_async import run_in_db
from infra.provider_usage import from_anthropic, unmeasured_ledger_row

_PROCESS_EXIT_TIMEOUT = 5.0


@dataclass(frozen=True, slots=True)
class CCForkOutput:
    stdout: bytes
    stderr: bytes
    truncated: bool
    failure: str | None = None
    input_note: str = "input not sent"


async def _stop_process(process) -> None:
    if process.returncode is not None:
        return
    try:
        process.terminate()
    except ProcessLookupError:
        pass
    try:
        await asyncio.wait_for(process.wait(), _PROCESS_EXIT_TIMEOUT)
    except TimeoutError:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await asyncio.wait_for(process.wait(), _PROCESS_EXIT_TIMEOUT)


class _ToolBoundary:
    """One fork's in-flight tool owner; no queue, retry, or foreground Turn."""

    def __init__(
        self, process, context, cancel_event, *, on_usage=None, shorten=lambda *_: None,
    ) -> None:
        self.process, self.context, self.cancel_event = process, context, cancel_event
        self.changed = asyncio.Event()
        self.lock = asyncio.Lock()
        self.checking = asyncio.Lock()  # held while the account check before the input runs
        self.closed = self.truncated = False
        self.failure: str | None = None
        self.input_note = "input not sent"
        self.on_usage, self.shorten = on_usage, shorten
        self.calls: dict[str, tuple[str | None, dict]] = {}
        self.claimed_tool_calls: set[str] = set()

    async def observe(self, record: dict[str, Any]) -> None:
        # Publish readiness before accounting can await this tool's settlement.
        self.context.observe(record)
        if record.get("type") == "result":
            self.closed = True
        self.changed.set()
        kind, event = record.get("type"), record.get("event") or {}
        message = record.get("message") or {}
        key, raw = None, None
        if kind == "assistant" and message.get("stop_reason") is not None:
            key, raw = message.get("id"), message.get("usage")
        elif kind == "stream_event" and event.get("type") == "message_stop":
            key, raw = self.context.message_id, self.context.usage
        elif kind == "result" and not self.calls:
            key, raw = "aggregate", record.get("usage")
        if key and self.on_usage is not None:
            measured = from_anthropic(raw)
            row = measured.ledger_row() if measured is not None else unmeasured_ledger_row()
            # The model any record of this call reported; a changed one is a new
            # observation, so the receipt store sees the disagreement.
            observed = (self.context.model if key == self.context.message_id else None, row)
            if self.calls.get(key) != observed:
                await self.on_usage(str(key), *observed)
                self.calls[key] = observed

    async def _ready(self, call_id: str) -> None:
        while not self.context.ready(call_id):
            if self.context.finished and call_id in self.context.tool_ids:
                self.failure = "Claude fork did not report its complete tool-call context"
                self.closed = True
                self.changed.set()
                await _stop_process(self.process)
                raise ProviderForkRejected(self.failure)
            if self.closed or self.process.returncode is not None:
                await _stop_process(self.process)
                raise ProviderForkRejected("fork process has ended")
            self.changed.clear()
            if not self.context.ready(call_id):
                await self.changed.wait()

    async def _cutoff(self) -> None:
        self.truncated = self.closed = True
        self.changed.set()
        await _stop_process(self.process)
        raise ProviderForkRejected("fork reached its context limit")

    async def execute(
        self, operation, call_id: str, name: str, arguments: dict[str, Any],
    ) -> str:
        """Release only the model-declared call once after its response is known."""
        from core._tool_result_delivery_support import ToolResultBindingError
        from tools.catalog import normalize_tool_name

        async with self.lock:
            if self.cancel_event.is_set():
                await _stop_process(self.process)
                raise asyncio.CancelledError
            await self._ready(call_id)
            declared = self.context.tool_calls.get(call_id)
            if (
                declared is None
                or normalize_tool_name(declared[0]) != normalize_tool_name(name)
                or declared[1] != arguments
                or call_id in self.claimed_tool_calls
            ):
                raise ToolResultBindingError("fork provider tool call is undeclared or replayed")
            self.claimed_tool_calls.add(call_id)
            if self.closed or self.process.returncode is not None:
                await _stop_process(self.process)
                raise ProviderForkRejected("fork process has ended")
            if not self.context.fits:
                await self._cutoff()
            try:
                content, fits = self.context.release_tool_result(await operation(), self.shorten)
            except Exception as error:
                self.failure = f"Claude fork tool failed: {error}"
                self.closed = True
                self.changed.set()
                await _stop_process(self.process)
                raise
            if not fits:
                await self._cutoff()
            return content

    async def close(self) -> None:
        self.closed = True
        self.changed.set()
        if not self.cancel_event.is_set():
            # A completed tool effect must settle before the fork returns.
            async with self.lock:
                pass


async def _read_stdout(process, boundary, captured: bytearray) -> None:
    try:
        while line := await process.stdout.readline():
            captured.extend(line)
            try:
                record = json.loads(line)
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue  # The result parser retains its established malformed-line policy.
            if isinstance(record, dict):
                await boundary.observe(record)
    finally:
        boundary.closed = True
        boundary.changed.set()


async def _read_stderr(process, errors: bytearray) -> None:
    while chunk := await process.stderr.read(8192):
        errors.extend(chunk)


async def _log_refusal(process, request, refusal, input_note, stderr: asyncio.Task, errors: bytearray) -> None:
    """Log an ended process's exit code and stderr, which the refusal a person reads leaves out."""
    # The limit any output has after the exit: a child of the process can hold its stderr open.
    await asyncio.wait({stderr}, timeout=_PROCESS_EXIT_TIMEOUT)
    logger.warning(
        "fork.refused thread={} fork={} source={} exit_code={} input={!r} reason={!r} stderr={!r}",
        request.thread_id, request.fork_id, "cold" if request.warm_source is None else "warm",
        process.returncode, input_note, str(refusal), errors.decode("utf-8", "replace").strip(),
    )


async def _exchange(
    process, request, cancel_event, on_cold_input, boundary, captured, spawned_at,
):
    if request.warm_source is None:
        from core.fork_cc_cold import prepare_cold_payload

        payload = await prepare_cold_payload(
            process, request, cancel_event, on_cold_input, spawned_at,
        )
    else:
        from core.fork_cc_cold import prepare_warm_payload

        payload = await prepare_warm_payload(
            process, request, cancel_event, spawned_at,
        )
        if payload is None:
            raise WarmForkUnusable("Claude fork initial input exceeds selected context window")
    from core.fork_account import require_fork_write

    async with boundary.checking:
        await run_in_db(require_fork_write, request)
    if cancel_event.is_set():
        raise asyncio.CancelledError
    try:
        process.stdin.write(payload)
        await process.stdin.drain()
    except (BrokenPipeError, ConnectionResetError) as error:
        # The process ended first; its exit and stdout still name the outcome.
        boundary.input_note = f"input write failed: {type(error).__name__}"
    else:
        boundary.input_note = f"input sent ({len(payload)} bytes)"
    process.stdin.close()

    await _read_stdout(process, boundary, captured)
    await process.wait()


async def communicate_fork(
    process, request, cancel_event, on_cold_input=None, *, kind, on_tool_executor=None,
    spawned_at: float,
) -> CCForkOutput:
    """Capture buffered narrative on cutoff; explicit Stop still cancels the call."""
    context = CCForkContext(request.target, 0)
    boundary = _ToolBoundary(
        process, context, cancel_event, on_usage=request.on_usage,
        shorten=partial(over_room_reply, kind, request),
    )
    if on_tool_executor is not None:
        try:
            await on_tool_executor(boundary.execute)
        except BaseException:
            await _stop_process(process)
            raise
    captured, errors = bytearray(), bytearray()
    # Read from the launch on: a full pipe would hold the process before it answers.
    stderr = asyncio.create_task(_read_stderr(process, errors))

    async def exchange():
        await _exchange(
            process, request, cancel_event, on_cold_input, boundary, captured, spawned_at,
        )
        await stderr

    refusal: ProviderForkRejected | None = None
    operation = asyncio.create_task(exchange())
    stopped = asyncio.create_task(cancel_event.wait())
    exited = asyncio.create_task(process.wait())
    try:
        await asyncio.wait({operation, stopped, exited}, return_when=asyncio.FIRST_COMPLETED)
        if exited.done():
            # An account check already running at the exit ends before the exit limit below starts.
            async with boundary.checking:
                pass
        if cancel_event.is_set():
            await _stop_process(process)
            raise asyncio.CancelledError
        if exited.done() and not operation.done():
            try:
                await asyncio.wait_for(asyncio.shield(operation), _PROCESS_EXIT_TIMEOUT)
            except TimeoutError:
                # A check the limit ran out on still ends first, so its refusal is the outcome.
                async with boundary.checking:
                    pass
                if operation.done():
                    await operation
                else:
                    boundary.failure = "Claude fork output drain timed out after process exit"
        elif operation.done():
            await operation
    except ProviderForkRejected as error:
        # An input that doesn't fit is an ordinary answer from a healthy process.
        refusal = None if isinstance(error, WarmForkUnusable) else error
        raise
    finally:
        try:
            if process.returncode is None:
                await _stop_process(process)
            if refusal is not None:
                await _log_refusal(process, request, refusal, boundary.input_note, stderr, errors)
        finally:
            for task in (operation, stderr, stopped, exited):
                if not task.done():
                    task.cancel()
            await asyncio.gather(operation, stderr, stopped, exited, return_exceptions=True)
            await boundary.close()
    return CCForkOutput(
        bytes(captured), bytes(errors), boundary.truncated, boundary.failure, boundary.input_note,
    )
