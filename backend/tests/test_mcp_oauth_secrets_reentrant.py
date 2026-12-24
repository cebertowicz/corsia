"""redact() must not deadlock when garbage collection logs inside it (issue #3963).

In the wild the trigger is garbage collection: if GC finalizes something that logs
while ``redact()`` holds the module lock, the log record goes through
``_RedactingFilter``, which calls ``redact()`` again on the same thread. With a
plain ``threading.Lock`` that thread waits forever on a lock it already holds;
Python 3.12+ hangs where 3.11 finishes. An allocation-driven repro of that GC
interleave is timing-dependent and free-threaded builds defer collection long
enough that it rarely fires, so this test triggers the same path deterministically:
``redact()``'s copy of the registered-value list emits one log through the filter
while the lock is held. The call runs in a daemon thread with a hard bound so a
hang fails this test instead of stalling the shard.
"""

from __future__ import annotations

import io
import logging
import threading

import tools.mcp_oauth_secrets as mcp_oauth_secrets

_SECRET = "reentrant-test-secret-0123456789abcdef"
# Bound basis: a healthy run is milliseconds (the nested redact() re-enters and
# unwinds). A deadlock never ends, so any generous bound turns the hang into a
# failure; 5 s leaves room for a loaded shard.
_JOIN_TIMEOUT_SECONDS = 5

_LOGGER = logging.getLogger("test_mcp_oauth_secrets_reentrant")


def test_redact_does_not_deadlock_when_a_log_runs_inside_the_lock(monkeypatch) -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(mcp_oauth_secrets._filter)
    _LOGGER.addHandler(handler)
    _LOGGER.propagate = False
    _LOGGER.setLevel(logging.ERROR)

    class _LoggingValues(list):
        """The registered-value list, logging once when redact() iterates it."""

        fired = False

        def __iter__(self):
            # Once only: with the fix the nested redact() must unwind, not
            # recurse forever. On the pre-fix code the nested call blocks on
            # the lock this thread already holds, which is the deadlock.
            if not _LoggingValues.fired:
                _LoggingValues.fired = True
                _LOGGER.error("log inside the lock carrying %s", _SECRET)
            return super().__iter__()

    monkeypatch.setattr(mcp_oauth_secrets, "_values", _LoggingValues([_SECRET]))
    # Run the repro against a lock this test owns, of the module's own lock type.
    # On a regression the worker stays blocked holding whatever lock it took; if
    # that were the module's real lock, every later register(), hold(), release(),
    # forget(), registered() or redact() in this shard -- and any log record
    # reaching the filter -- would wait on it forever, and the shard would stall
    # until its outer timeout (#4257). The fresh lock keeps the module's own kind,
    # so a plain ``threading.Lock`` there still deadlocks here. It is made by its
    # factory because Python 3.11 can't create a plain lock from its type.
    plain = isinstance(mcp_oauth_secrets._lock, type(threading.Lock()))
    monkeypatch.setattr(mcp_oauth_secrets, "_lock", threading.Lock() if plain else threading.RLock())

    done = threading.Event()
    result: dict[str, str] = {}

    def _work() -> None:
        result["text"] = mcp_oauth_secrets.redact(f"leak: {_SECRET}")
        done.set()

    worker = threading.Thread(target=_work, name="redact-log-repro", daemon=True)
    worker.start()
    finished = done.wait(timeout=_JOIN_TIMEOUT_SECONDS)
    try:
        # On deadlocked (pre-fix) code the worker is frozen holding _lock; this
        # thread touches only the handler list, so the failure path cannot hang.
        assert finished, (
            "redact() deadlocked: a log emitted while the module lock was held "
            "waited on that lock (issue #3963)"
        )
    finally:
        if finished:
            worker.join(timeout=5)
        handler.removeFilter(mcp_oauth_secrets._filter)
        _LOGGER.removeHandler(handler)

    # The returned text is redacted, and the secret never reached the record.
    assert result["text"] == f"leak: {mcp_oauth_secrets.MARK}"
    assert stream.getvalue()
    assert _SECRET not in stream.getvalue()