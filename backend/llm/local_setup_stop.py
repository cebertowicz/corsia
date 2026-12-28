"""Delete what a stopped setup download left on disk.

oMLX's cancel removes only the partial files and answers before its writer has stopped.
Setup tells the person everything downloaded is deleted, so CORSIA removes the folder
this download wrote, once nothing is writing there. A folder that already held a file is
kept whole: nothing on the disk says who wrote which file, CORSIA's earlier tries included.
So is one that others put files in once it had been deleted.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import fcntl
import logging
import os
import shutil
import time
from dataclasses import replace
from pathlib import Path

from infra.failure_reference import new_reference
from llm import local_setup_download, local_setup_operation

log = logging.getLogger(__name__)

# oMLX's cancel can miss a file whose details are still being asked for: it holds no lock, and beginning it brings
# the folder back. That request takes up to 30 s (oMLX's etag_timeout), then the first of its retries 60 s
# (huggingface_hub's _ETAG_RETRY_TIMEOUT). With all its retries a file can begin minutes later, and that is left:
# oMLX keeps aborting a cancelled download until it ends, so such a file leaves small marker files, never a model.
LATE_FILE_SECONDS = 90
_deletes: dict[Path, asyncio.Task] = {}


def _download_folder(model_dir: Path | None, repository: str) -> Path | None:
    """The one folder a download of ``repository`` writes, or None unless it is plainly that folder."""
    parts = repository.split("/")
    if model_dir is None or len(parts) != 2 or any(part in {"", ".", ".."} for part in parts):
        return None
    folder = model_dir / parts[0] / parts[1]
    return None if _linked(folder) else folder


def _linked(folder: Path) -> bool:
    return folder.is_symlink() or folder.parent.is_symlink()


def _is_empty(folder: Path) -> bool:
    return not folder.exists() or not any(folder.iterdir())


async def note_own_download(model_dir: Path | None, repository: str, *, asked_again: bool = False) -> None:
    """Before a download is requested, record the folder a stop may delete.

    Only a folder with nothing in it yet. It can't be judged at the stop: by then this download's files are
    mixed with any that were there, and the person can have pointed oMLX at another model folder.
    A download that goes on after a restart keeps its note, unless oMLX forgot it and it is ``asked_again``.
    """
    operation = local_setup_operation.read()
    if operation is None or operation.repository != repository or (operation.task_id is not None and not asked_again):
        return
    folder = _download_folder(model_dir, repository)
    if folder is not None and (deleting := _deletes.pop(folder, None)) is not None:
        await asyncio.wait({deleting})  # an earlier stop's delete lets go of the folder at its next look
    try:
        ours = folder is not None and await asyncio.to_thread(_is_empty, folder)
    except OSError:
        log.warning("couldn't read %s, so a stop keeps what is in it", folder, exc_info=True)
        ours = False
    local_setup_operation.write(replace(operation, delete_from=str(folder) if ours else ""))


def _being_written(folder: Path) -> bool:
    """Whether a download is writing here: Hugging Face holds a file's lock for as long as it writes that file."""
    for lock in (folder / ".cache" / "huggingface" / "download").rglob("*.lock"):
        try:
            handle = os.open(lock, os.O_RDONLY)
        except FileNotFoundError:
            continue
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(handle)
    return False


def _holds_files(folder: Path) -> bool:
    """Whether any file is outside ``.cache``, the one place a late file of a cancelled download leaves its marks."""
    return any(path.is_symlink() or not path.is_dir()
               for path in folder.rglob("*") if path.relative_to(folder).parts[0] != ".cache")


def _remove(folder: Path) -> bool:
    """Remove ``folder`` unless a download is writing in it. Returns whether all of it went."""
    if _linked(folder):
        raise OSError("the folder is now a link")
    if _being_written(folder):
        return False
    try:
        shutil.rmtree(folder)
    except FileNotFoundError:
        return False  # a file went while a writer was ending
    except OSError as error:
        if error.errno != errno.ENOTEMPTY:  # a writer added a file meanwhile
            raise
        return False
    with contextlib.suppress(OSError):  # the owner's folder holds another model
        folder.parent.rmdir()
    return True


async def _until_next_look(folder: Path, silent: bool) -> None:
    """Wait for the next look: a long wait while oMLX is silent, but over soon once a new download wants the folder."""
    until = time.monotonic() + (local_setup_download.DOWNLOAD_BACKGROUND_POLL_SECONDS if silent else 0)
    await asyncio.sleep(local_setup_download.DOWNLOAD_POLL_SECONDS)
    while folder in _deletes and time.monotonic() < until:
        await asyncio.sleep(local_setup_download.DOWNLOAD_POLL_SECONDS)


async def _delete(folder: Path, server_id: str, repository: str) -> None:
    """Remove the folder at once, then again if a file that was about to begin at the stop brings it back.

    Only at a look where oMLX says nobody else is downloading the model. oMLX knows only its own downloads, so once
    the folder has been gone, any whole file in it may be someone else's: then everything there stays.
    A look oMLX doesn't answer says nothing, so the time a late file has starts again after it.
    """
    gone = False  # whether it has been gone at any time since the stop
    silent = False
    last_there = time.monotonic()
    try:
        while time.monotonic() - last_there < LATE_FILE_SECONDS:
            try:
                wanted = await local_setup_download.being_downloaded(server_id, repository)
            except Exception:  # noqa: BLE001 - whatever went wrong, the answer is not known
                if not silent:
                    log.warning("oMLX doesn't say what it is downloading, so deleting %s waits until it does reference=%s",
                                folder, new_reference("local"), exc_info=True)
                wanted, silent, last_there = False, True, time.monotonic()
            else:
                silent = False
            if wanted or folder not in _deletes:
                log.info("left %s to a newer download", folder)
                return
            if not silent:
                if not await asyncio.to_thread(os.path.lexists, folder):
                    gone = True
                elif gone and await asyncio.to_thread(_holds_files, folder):
                    log.info("kept %s: files were put there after it was deleted", folder)
                    return
                else:
                    gone = await asyncio.to_thread(_remove, folder) or gone
                    last_there = time.monotonic()
            await _until_next_look(folder, silent)
        log.info("deleted stopped download %s", folder)
    except OSError:
        log.exception("couldn't delete stopped download %s reference=%s", folder, new_reference("local"))
    finally:
        if _deletes.get(folder) is asyncio.current_task():
            del _deletes[folder]


def delete_stopped_download(operation: local_setup_operation.Operation, server_id: str) -> None:
    """Start removing the folder a stopped download wrote. The stop has already happened, so a failure is only logged."""
    if not operation.delete_from:
        log.info("kept %s after a stop: its folder held files before the download", operation.repository)
        return
    folder = Path(operation.delete_from)
    if folder not in _deletes:
        _deletes[folder] = asyncio.create_task(_delete(folder, server_id, operation.repository))


def delete_tasks() -> list[asyncio.Task]:
    """The deletes under way, for lifespan shutdown to cancel and join."""
    return list(_deletes.values())
