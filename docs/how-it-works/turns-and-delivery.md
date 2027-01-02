# Turns and delivery

A turn is one run of a thread's agent: from an input to its reply, with every tool call in between. This page covers how an input from a person, another agent or an external event becomes a turn, how inputs that arrive during a turn are handled, what Stop does, how a turn waits for a checkpoint, what survives a restart, and what can go wrong.

## What it is

- **Input:** one message addressed to a thread. Its source can be a person, another agent, a finished child, or a routed event.
- **Turn:** one execution of the thread's harness, from an admitted input until it finishes.
- **Input queue:** a first-in, first-out queue per thread. At most one turn runs per thread; later inputs wait in the queue.
- **Delivery intent:** `apply_now` or `queue_after_turn`, set by the sender (`backend/infra/input_admission.py`).

## Why it exists

Many things talk to one thread at once: a person typing, a worker finishing, a webhook arriving. If each started its own run, two turns could write to one conversation, a crash could lose or repeat an instruction, and a person's correction could sit unread behind a long run. A single admission path with a durable queue makes the order explicit and recoverable.

## How it works

```mermaid
flowchart TB
    S[Sender] --> A[Admit input]
    A --> Q{Turn<br/>running?}
    Q -->|no| T[Start turn<br/>when eligible]
    Q -->|yes| I{Intent}
    I -->|apply_now| B[Deliver at a<br/>safe boundary]
    I -->|queue_after_turn| W[Wait in<br/>queue]
    B -->|does not fit| W
    W -->|turn finishes| T
```

A held input waits in the queue until its hold clears. A later `apply_now` input can bring earlier queued input along to a safe boundary (below).

### One way in

The `send_thread_input` entry point admits ordinary sends through a single database write transaction: the input is stored, ordered in the thread's queue, and, if eligible and idle, a turn is claimed for it (`backend/infra/send_service.py`, `backend/infra/thread_driver.py`). Some system inputs and child completions use the lower-level admission path inside their own transactions. The input is durable before any provider sees it.

### When a turn is already running

- **`apply_now`:** the system attempts to deliver the input to the running turn at a safe boundary. The native loop can claim queued input after a tool batch (`backend/core/turn_iteration.py`, `backend/core/turn_safe_boundary.py`). Codex accepts input into a running turn through its `turn/steer` request; Claude Code runs with a streaming input format. A live input that does not fit is released back to the queue (`backend/infra/input_render.py`). See [Models and harnesses](models-and-harnesses.md).
- **`queue_after_turn`:** the input normally waits until this turn settles, then can start a later turn when admission permits. A later `apply_now` input can bring an earlier queued input along in the FIFO prefix claimed at a safe boundary (`backend/infra/thread_inputs.py`).

In both cases the input keeps its place in the queue.

### Finishing

A turn ends through `finish_turn`, which settles the turn and attempts to claim eligible successor work in the same transaction. A hold can leave input queued, and failed admission can fail it visibly (`backend/infra/thread_driver.py`). An unstructured worker's final reply can be admitted to its parent in the transaction that settles the worker's completed turn; structured delegation returns through the plan (see [Agents and threads](agents-and-threads.md)).

When a turn errors after it had written input to the provider, inputs it claimed but never wrote go back to the queue at their original place, and the next turn takes them. A turn that errors before writing anything fails its own inputs, so a failure that repeats does not start turn after turn.

Some failures get one more try:

- **Too large for the model:** when the provider refuses a native turn's input for size, the loop goes back to the checkpoint boundary and tries once more (`backend/core/turn_iteration.py`). A Claude Code or Codex turn refused for size runs once more (`backend/infra/plan_limit_continue.py`).
- **Claude Code login briefly reported as failed:** the turn runs once more.

If the second try fails too, the turn ends with the error. There is no third try.

When a turn is stopped by a plan limit or vendor usage limit, the system can queue a continue input so work can resume when the limit allows it. It does not add one when other queued input will restart the thread, and repeated vendor refusals can stop the continuation chain (`backend/infra/plan_limit_continue.py`). A turn that failed because its account's login ended gets one too, at its end or once the sign-out is found, but only when rollover is on and another account can take the work (`backend/infra/ended_login_continue.py`).

### Stop

Stop names one exact turn. If that turn has already ended, or a newer one is running, Stop changes nothing and says so (`backend/ws/stop_control.py`).

- A stopped turn ends as cancelled and is not resumed. If it was waiting for a checkpoint, it stops without waiting for the checkpoint to finish (`backend/core/checkpoint_wait.py`).
- Inputs the stopped turn had claimed but never written end as cancelled. An agent whose message was one of them is told it was not delivered, and its own turn goes on (`backend/infra/send_service.py`). Other inputs still waiting in the queue stay there, and the next one can start a new turn (`backend/infra/thread_driver.py`).
- A person's Stop also ends the thread's plan liveness wake, armed or queued (see [Plans](plans.md)), and the plan watchdog skips a thread whose last turn was stopped, so neither restarts a thread the person just stopped. This holds whichever side saves the end of the turn first, the Stop or the runtime: the turn is stored as `cancelled` with the reason `stopped` (`backend/core/stop_causes.py`, `backend/infra/plan_limit_continue.py`). When the thread runs again, the watchdog measures from that turn.
- A stop caused by a plan limit is different: the turn's unwritten inputs go back to the queue, and queued liveness wakes are kept. If a person had already asked to stop that turn, their Stop wins, and the turn ends as in the bullets above.

### Checkpoints during a turn

When history nears the model's window, a turn can need a checkpoint before its next model call. At that boundary it waits for the checkpoint, or adopts one that another request already installed, then continues (`backend/core/fork_fit.py`). What starts a checkpoint and what it keeps is in [Context and memory](context-and-memory.md).

- **Warm checkpoint:** reuses the provider's current, cached conversation, so the summary call can reuse the provider's prompt cache.
- **Cold checkpoint:** rebuilds a bounded copy of the history for a fresh call. It is used when there is no usable warm source. If the provider refuses a warm checkpoint's input as too large, the system tries a cold one instead (`backend/core/checkpoint_cold_fallback.py`).

### Surviving a restart

Recovery is a single pass at boot, not a periodic repair loop (`backend/infra/thread_recovery.py`).

- A turn recorded as running by an earlier boot is ended with the error "backend restarted while Turn was running". It is not resumed mid-turn.
- A queued input whose provider write started but whose outcome was never recorded for the interrupted turn is marked **ambiguous**. It is not replayed, because replaying could repeat a side effect.
- An input the interrupted turn claimed but never started writing goes back to the queue at its original place.
- Recovery attempts to start a new turn for threads with unclaimed queued inputs; normal admission and hold rules still apply.
- The thread also gets one input telling the agent to continue the interrupted work, unless the turn's own provider write was ambiguous or the turn was itself such a continuation (`backend/automation/restart_wakes.py`).
- An orderly stop does not wait for an open Claude Code tool call. On the stop signal, CORSIA holds new turns (except a usage-limit probe already under way), so queued inputs wait for the next boot, and ends each open call together with the Claude Code process that made it (`backend/app_stop_signals.py`, `backend/subagents/cc_shutdown.py`).
- An orderly stop ends an interrupted turn as cancelled, with two exceptions it leaves for the next boot to recover as after a crash: a turn holding an input that was never written, and a turn whose open tool call the stop signal ended, unless one of its inputs is ambiguous (`backend/infra/shutdown_claims.py`). If the turn's end was already saved when its start proves that nothing was written, the turn stays cancelled and the input goes back in the queue for the next boot (`backend/infra/write_fence_undo.py`). A turn a person stopped still ends as cancelled.

### Liveness

Actionable plan work can receive a liveness wake with backoff; a wake delivered to a running turn uses a longer interval. Delivery can fail and leave the wake stalled; see [Plans](plans.md). The backend's background loops are started at startup (see [Architecture](architecture.md)).

## What can go wrong

- **A crash or a stop of CORSIA mid-turn loses the turn's in-progress work.** What was already written to the conversation and to files stays. The turn itself is not continued. The thread's next turn starts from its stored history.
- **Ambiguous writes are not retried.** CORSIA prefers not repeating a provider write over risking a duplicate. A write marked ambiguous will not be sent again, and may not have arrived once.
- **`apply_now` is not immediate or guaranteed within the running turn.** A long tool call delays a safe boundary; input that cannot fit can remain queued for later.
- **One turn per thread.** A burst of inputs to one thread is serialized. Use a worker thread for parallel work.
- **Limits stop work.** A plan or usage limit can end a turn. A queued continuation needs an account that can run it; repeated vendor refusals can leave the thread stopped.

## Where it lives

| Part | Path |
|---|---|
| Send entry point | `backend/infra/send_service.py` |
| Admission, queue and turn state | `backend/infra/input_admission.py`, `backend/infra/thread_driver.py`, `backend/infra/thread_inputs.py` |
| Native safe-boundary claim | `backend/core/turn_safe_boundary.py` |
| Restart recovery | `backend/infra/thread_recovery.py` |
| Limit continue | `backend/infra/plan_limit_continue.py` |
| Ended-login continue | `backend/infra/ended_login_continue.py` |
| Stop | `backend/ws/stop_control.py`, `backend/core/checkpoint_wait.py` |
| Checkpoint at a turn boundary | `backend/core/fork_fit.py`, `backend/core/checkpoint_cold_fallback.py` |
| WebSocket ingress for the UI | `backend/ws/ingress.py`, `backend/ws/message_dispatch.py` |

Checked against the code at `7a8c55d84`.
