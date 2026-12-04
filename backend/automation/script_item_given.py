"""Per-run socket that gives a script the saved items its approval lists as "given to the script".

Only for an item the script must hold, such as a key it signs with. It is a separate socket from the owner's
tool channel (``socket_dir/"v"``, mode 0600): a request is one line of JSON, ``{"name": <saved item>}``, and the
answer is length-prefixed JSON, ``{"value": ...}`` or ``{"error": <fixed text>}``. It answers only the items this
run's approval lists as given, and only after the fills' own check for the owner passes again; a saved login is
never given. Each value given records one row in the fills' history, with ``site`` "script". Never an
environment variable. Logs carry ids, fixed reasons and exception type names only. A connection from a
process the ``peer`` check doesn't pass (``host_access.socket_peer``: the run's process or one it started) is
closed before its request is read, with no answer and no row.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from automation.script_items import ItemsUnavailable, RunItems, check_use
from host_access.socket_peer import PeerCheck
from infra import credential_generations, saved_items
from infra.database import write_transaction
from infra.host_access_leases import LeaseError, get_lease
from infra.key_store_values import KeyStoreError, MissingStoredValue
from infra.saved_login_results import audit

logger = logging.getLogger(__name__)

SOCKET_ENV = "CORSIA_SCRIPT_GIVEN_SOCKET"
#: The fills' history requires a site; a value given to a script went to no site (follow-up #3428).
SITE = "script"
#: The site of a value given to a host-access command.
COMMAND_SITE = "command"
_NOT_GIVEN = "This script's approval doesn't give that saved item to the script."
_GONE = "Saved item is no longer available to this script."
_NOT_LISTED_COMMAND = ("This host-access approval doesn't list that saved item. Ask for host access that lists it "
                       "in saved_items.")
_GONE_COMMAND = ("That saved item is no longer available to this command: the host access ended, or the item can "
                 "no longer be used by this agent.")
_FAILED = "The saved item couldn't be read."


def _lease_live(run: RunItems) -> bool:
    """Whether the host access a command's run belongs to is still active, unchanged since its permit."""
    try:
        lease = get_lease(run.lease_id or "")
    except LeaseError:
        return False
    return lease["state"] == "active" and lease["revision"] == run.lease_revision


def _give(run: RunItems, name: object) -> dict[str, str]:
    command = run.lease_id is not None
    use = next((use for use in run.given() if use.name == name), None)
    if use is None or use.name is None:
        return {"error": _NOT_LISTED_COMMAND if command else _NOT_GIVEN}
    try:
        with write_transaction(None, scope="script_item_given_read") as db:
            check_use(run.owner, use, db=db)
            if command and not _lease_live(run):
                raise ItemsUnavailable
            before = credential_generations.read_snapshot(db, 'item', use.name, run.owner)
        try:
            value = saved_items.item_value_for_fill(use.name)
        finally:
            with write_transaction(None, scope="script_item_given_read") as db:
                check_use(run.owner, use, db=db)
                if ((command and not _lease_live(run)) or
                        credential_generations.read_snapshot(db, 'item', use.name, run.owner) != before):
                    raise ItemsUnavailable
    except MissingStoredValue:
        return {"error": saved_items.MISSING_VALUE_LINE.format(label=use.label)}
    except (ItemsUnavailable, KeyStoreError):
        return {"error": _GONE_COMMAND if command else _GONE}
    with write_transaction(None, scope="script_item_given") as conn:
        audit(conn, item=use.name, site=COMMAND_SITE if command else SITE, thread_id=run.owner, result="filled",
              script_id=run.script_id)
    return {"value": value}


async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, run: RunItems) -> None:
    try:
        request = json.loads(await reader.readuntil(b"\n"))
        name = request.get("name") if isinstance(request, dict) else None
        answer = await asyncio.to_thread(_give, run, name)
    except Exception as exc:  # noqa: BLE001 - fixed text; only the type is logged
        logger.warning("given-item socket failed for script %s lease %s: %s", run.script_id, run.lease_id,
                       type(exc).__name__)
        answer = {"error": _FAILED}
    try:
        data = json.dumps(answer).encode()
        writer.write(len(data).to_bytes(8, "big") + data)
        await writer.drain()
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


@asynccontextmanager
async def given_items(path: Path, run: RunItems, *, peer: PeerCheck):
    """Answer this run's given items until it exits, only to a process ``peer`` passes."""
    active: set[asyncio.Task] = set()

    def connected(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            allowed = peer(writer.get_extra_info("socket"))
        except Exception:  # noqa: BLE001 - an unreadable peer is refused like any other
            allowed = False
        if not allowed:
            logger.warning("given-item socket for script %s lease %s refused a process outside the run",
                           run.script_id, run.lease_id)
            writer.close()
            return
        task = asyncio.create_task(_serve(reader, writer, run=run))
        active.add(task)
        task.add_done_callback(active.discard)

    server = await asyncio.start_unix_server(connected, path=str(path))
    try:
        path.chmod(0o600)
        yield
    finally:
        server.close()
        await server.wait_closed()
        for task in active:
            task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)
        path.unlink(missing_ok=True)
