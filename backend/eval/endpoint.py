from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from functools import partial
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from infra.auth import authenticate_async
from infra.thread_input_types import FailedInputBatch
from eval.otel import (
    setup_tracing, get_recorder, current_trace_id_hex,
    get_tracer,
)
from eval.null_tool import NullProbeTool, NULL_TOOL_NAME
from eval.turn_result import EvalTurnResult, read_turn_result

router = APIRouter(prefix="/api", tags=["eval"])



class EvalTurnRequest(BaseModel):

    input: str = Field(..., description="User prompt.")
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Forwarded as eval-context. Reserved keys: model, "
                    "tools_in_scope, params (temperature/max_tokens overrides), "
                    "seed, scenario, mode, timeout_seconds.",
    )


class EvalTurnResponse(BaseModel):
    content: str | None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    iteration_count: int = 0
    usage: dict[str, Any] = Field(default_factory=dict)
    trace_id: str
    span_summary: dict[str, Any] = Field(default_factory=dict)
    model: str
    ms_total: float
    error: str | None = None


async def _build_eval_agent(
    *,
    model_override: str | None,
    tools_in_scope: list[str] | None,
):
    from core.agent import get_agent
    agent = await get_agent()

    added_tools: list[str] = []
    if tools_in_scope and NULL_TOOL_NAME in tools_in_scope:
        if not agent.tools.has(NULL_TOOL_NAME):
            agent.tools.register(NullProbeTool())
            added_tools.append(NULL_TOOL_NAME)

    return agent, added_tools


def _new_eval_thread_id() -> str:
    return f"eval-{uuid.uuid4().hex[:12]}"


async def open_eval_thread(
    user_id: str, model: str, *, thread_id: str | None = None, title: str = "Eval turn",
    project_id: str | None = None, parent_thread_id: str | None = None,
) -> tuple[str, dict]:
    """Create the eval turn's thread row and return it as the send path's row.

    ``parent_thread_id`` lets ordinary ancestor resolution deliver that thread's
    guidance to the fresh turn; the row still binds only ``model``.
    """
    from infra.db_async import run_in_db
    from infra.fresh_threads import create_fresh_thread

    thread_id = thread_id or _new_eval_thread_id()
    await run_in_db(partial(
        create_fresh_thread, user_id=user_id, thread_id=thread_id,
        title=title, model=model, project_id=project_id,
        parent_thread_id=parent_thread_id,
    ))
    return thread_id, await run_in_db(_read_thread_row, thread_id)


def _read_thread_row(thread_id: str) -> dict:
    """Read the freshly created eval thread as the canonical dispatch row."""
    from infra.database import get_db

    db = get_db()
    try:
        row = db.execute("SELECT * FROM threads WHERE id=?", (thread_id,)).fetchone()
    finally:
        db.close()
    if row is None:
        raise RuntimeError(f"Eval thread {thread_id} disappeared after creation")
    return dict(row)


def _required_model(metadata: dict[str, Any]) -> str:
    """Return the request's explicit model; an eval turn has no default."""
    explicit = metadata.get("model")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    raise HTTPException(
        status_code=422,
        detail="Eval turn requires `metadata.model`: an exact catalog model id.",
    )


# Eval admission is owned by infra.thread_driver.admit_input.

#: Where an eval Turn stopped short of a settled Turn: its input was not admitted or
#: claimed; it was held for a restart; the claimed batch never reached a Native
#: runtime; the running Turn failed; or it outran its timeout.
EVAL_FAILURES = ("admission", "interrupted", "handoff", "provider", "timeout")


@dataclass(frozen=True)
class EvalTurnFailure:
    """Why ``run_eval_turn`` has no Turn: one ``EVAL_FAILURES`` kind and its caller-facing detail.

    The kind comes from the step that stopped, never from the detail's text.
    """

    kind: str
    detail: str

    def __str__(self) -> str:
        return self.detail


async def run_eval_turn(
    *, thread_id: str, thread_row: dict, prompt: str, model: str, timeout_seconds: float,
    after_manifest_before_dispatch=None,
) -> tuple[str | None, EvalTurnFailure | None]:
    """Run one canonical Native Turn for the eval route and await its settlement.

    The route admits its input the way every programmatic ingress does
    (``subagents.cc_spawn``, ``plans.plan_wake``, ``events.delivery``): one FIFO
    input plus its idle-Turn claim, then the canonical claimed-batch execution,
    which renders the payload, records the Turn's context manifest and hands the
    batch to the Native runtime. Nothing here persists a second time, and no
    step of the Turn is observed from outside — the route reads the Turn's own
    durable rows afterwards.

    Unlike ``infra.thread_driver.admit_input`` it does not pull the thread's
    passive context digest into the batch. An eval turn measures the scenario
    input it was handed: the digest (a wall-clock line plus every context change
    the thread has not seen) would otherwise be part of the measured provider
    request, and the perf scenarios record their prefill and cache numbers from
    exactly this path.

    ``after_manifest_before_dispatch`` gets the Turn id once its manifest is
    recorded, before the provider call; raising there refuses the Turn with no write.
    """
    from core.turn_core import BOOT_EPOCH
    from infra.db_async import run_in_db
    from infra.send_types import InboxQueuedInput
    from infra.thread_driver import admit_input
    from infra.thread_execution import execute_claimed_batch
    from infra.turn_admission_driver import drive_turn_admission
    from infra.turn_claim import run_claiming
    from infra.time import utc_now_iso
    from llm.resolution import resolve_execution_target

    try:
        target = await run_in_db(resolve_execution_target, model)
        admission = await run_claiming(
            admit_input,
            thread_id,
            claim_of=lambda committed: committed.batch,
            role="user",
            content=prompt,
            intent="apply_now",
            message_id=str(uuid.uuid4()),
            turn_id=str(uuid.uuid4()),
            boot_epoch=BOOT_EPOCH,
            admitted_at=utc_now_iso(),
            metadata={"sender_kind": "eval"},
            delivery_options={"native_mode": "delegation", "attachments": []},
            materialize_passive_digest=False,
        )
    except Exception as exc:
        return None, EvalTurnFailure("admission", f"Eval turn errored: {_failure_detail(exc)}")
    if admission.held_for_restart:
        return None, EvalTurnFailure("interrupted", "Eval turn is held during restart")
    batch = admission.batch
    if isinstance(batch, FailedInputBatch):
        await drive_turn_admission(batch)
        return None, EvalTurnFailure("admission", f"Eval turn errored: {batch.error_text}")
    if batch is None:
        return None, EvalTurnFailure("admission", "Eval turn could not claim an idle Turn for its input")
    try:
        send_result = await execute_claimed_batch(
            batch,
            thread_row=thread_row,
            target=target,
            user={"id": str(thread_row.get("user_id") or "")},
            after_manifest_before_dispatch=after_manifest_before_dispatch,
        )
    except Exception as exc:
        return None, EvalTurnFailure("handoff", f"Eval turn errored: {_failure_detail(exc)}")
    if isinstance(send_result, InboxQueuedInput) or send_result.turn_task is None:
        return None, EvalTurnFailure("handoff", "Eval turn was not handed to a Native runtime")
    failure = await _await_turn(send_result.turn_task, timeout_seconds)
    if failure is not None:
        return None, failure
    if not send_result.turn_id:
        return None, EvalTurnFailure("handoff", "Eval turn completed without a Turn identity")
    return send_result.turn_id, None


async def _await_turn(turn_task, timeout_seconds: float) -> EvalTurnFailure | None:
    """Wait for the Turn; a failure when it errored or its own deadline cancelled it.

    The deadline cancels the Turn, which handles the cancel and ends normally, so no
    TimeoutError reaches here: ask the deadline itself whether it fired.
    """
    deadline = asyncio.timeout(timeout_seconds)
    try:
        async with deadline:
            await turn_task
    except Exception as exc:
        if not deadline.expired():
            return EvalTurnFailure("provider", f"Eval turn errored: {_failure_detail(exc)}")
    if deadline.expired():
        return EvalTurnFailure("timeout", f"Eval turn timed out after {timeout_seconds}s")
    return None


def _failure_detail(error: BaseException) -> str:
    """Prefer a rejection's caller-facing detail over its bare repr."""
    detail = getattr(error, "detail", None)
    if isinstance(detail, str) and detail:
        return detail
    return str(error)


@router.post("/eval/turn", response_model=EvalTurnResponse)
async def eval_turn(
    request: Request,
    body: EvalTurnRequest,
    response: Response,
    token: str = "",
):
    user = await authenticate_async(token)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired session")

    setup_tracing()

    metadata = body.metadata or {}
    tools_in_scope = metadata.get("tools_in_scope") or []
    timeout_seconds = float(metadata.get("timeout_seconds", 120.0))

    model = _required_model(metadata)

    agent, added_tools = await _build_eval_agent(
        model_override=model, tools_in_scope=tools_in_scope,
    )

    thread_id, thread_row = await open_eval_thread(user["id"], model)

    t0 = time.perf_counter()

    tracer = get_tracer("corsia.eval.endpoint")
    trace_id_hex: str | None = None
    err: EvalTurnFailure | None = None
    result: EvalTurnResult | None = None

    try:
        with tracer.start_as_current_span("corsia.eval.request") as eval_span:
            eval_span.set_attribute("eval.session_id", thread_id)
            eval_span.set_attribute("eval.model", model)
            eval_span.set_attribute("eval.scenario", str(metadata.get("scenario") or ""))
            eval_span.set_attribute("eval.mode", str(metadata.get("mode") or ""))
            trace_id_hex = current_trace_id_hex()

            turn_id, err = await run_eval_turn(
                thread_id=thread_id, thread_row=thread_row,
                prompt=body.input, model=model,
                timeout_seconds=timeout_seconds,
            )
            if turn_id is not None:
                result = await read_turn_result(thread_id, turn_id)
    finally:
        for tname in added_tools:
            try:
                agent.tools.unregister(tname)
            except Exception:
                pass

    ms_total = (time.perf_counter() - t0) * 1000.0

    recorder = get_recorder()
    spans: list[dict[str, Any]] = []
    if recorder is not None and trace_id_hex:
        try:
            trace_int = int(trace_id_hex, 16)
            spans = recorder.pop(trace_int)
        except Exception:
            spans = []

    payload = EvalTurnResponse(
        content=result.content if result else None,
        tool_calls=result.tool_calls if result else [],
        iteration_count=_count_llm_iterations(spans),
        usage=result.usage if result else {},
        trace_id=trace_id_hex or ("0" * 32),
        span_summary={"spans": spans, "trace_id": trace_id_hex or ""},
        model=model,
        ms_total=round(ms_total, 3),
        error=err.detail if err else (result.error if result else None),
    )

    if trace_id_hex:
        response.headers["x-trace-id"] = trace_id_hex

    return payload


def _count_llm_iterations(spans: list[dict[str, Any]]) -> int:
    return sum(1 for s in spans if s.get("name") == "corsia.llm_call")


__all__ = ["EVAL_FAILURES", "EvalTurnFailure", "open_eval_thread", "router", "run_eval_turn"]
