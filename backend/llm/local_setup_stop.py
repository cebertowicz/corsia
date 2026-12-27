"""Delete what a stopped setup download left on disk.

oMLX's cancel removes only the partial files and answers before its writer has stopped.
Setup tells the person everything downloaded is deleted, so CORSIA removes the folder
its own downloads wrote, and nothing else, once nothing is writing there.
"""

from __future__ import annotations

import asyncio
import errno
import fcntl
import json
import logging
import os
import re
import shutil
import time
from dataclasses import replace
from pathlib import Path

from infra.failure_reference import new_reference
from llm import local_setup_download, local_setup_operation

log = logging.getLogger(__name__)

_NUMBERED_PART = re.compile(r"-(\d+)-of-(\d+)\.safetensors$")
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


def _holds_whole_model(folder: Path) -> bool:
    """Whether a model someone could be using is here, read from the files that oMLX would load.

    Not from their size, which can be smaller in an older copy. The index alone can't say no:
    oMLX loads the weight files that are there, whatever the index names.
    """
    names = {path.name for path in folder.iterdir()}
    index = folder / "model.safetensors.index.json"
    if index.name in names:
        named = json.loads(index.read_text(encoding="utf-8"))["weight_map"].values()
        if all((folder / name).is_file() for name in named):
            return True
    parts: dict[tuple[str, int], set[int]] = {}
    for name in names:
        if numbered := _NUMBERED_PART.search(name):
            parts.setdefault((name[:numbered.start()], int(numbered[2])), set()).add(int(numbered[1]))
        elif name.endswith((".safetensors", ".gguf")):
            return True
    return any(len(present) >= total for (_, total), present in parts.items())


def _only_ours(folder: Path, earlier: str | None) -> bool:
    """Whether all that is in ``folder`` is from CORSIA's downloads: nothing yet, or an unfinished one of its own."""
    try:
        if not folder.exists() or not any(folder.iterdir()):
            return True
        return earlier == str(folder) and not _holds_whole_model(folder)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        log.warning("couldn't tell whose files are in %s, so a stop keeps them", folder, exc_info=True)
        return False


async def note_own_download(model_dir: Path | None, repository: str) -> None:
    """Before a download is requested, record the folder a stop may delete.

    It can't be judged at the stop: by then this download's files are mixed with any that were there, and
    the person can have pointed oMLX at another model folder.
    """
    operation = local_setup_operation.read()
    if operation is None or operation.repository != repository or operation.task_id is not None:
        return
    folder = _download_folder(model_dir, repository)
    if folder is not None and (deleting := _deletes.pop(folder, None)) is not None:
        await asyncio.wait({deleting})  # an earlier stop's delete lets go of the folder at its next look
    ours = folder is not None and await asyncio.to_thread(_only_ours, folder, operation.delete_from)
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


def _still_there(folder: Path) -> bool:
    """Whether ``folder`` was there to delete. It is removed unless a download is writing in it."""
    if _linked(folder):
        raise OSError("the folder is now a link")
    if not folder.exists():
        return False
    if _being_written(folder):
        return True
    try:
        shutil.rmtree(folder)
        folder.parent.rmdir()
    except FileNotFoundError:
        pass  # a file went while a writer was ending
    except OSError as error:
        if error.errno != errno.ENOTEMPTY:  # a writer added a file meanwhile, or the owner's folder holds another model
            raise
    return True


async def _delete(folder: Path, server_id: str, repository: str) -> None:
    """Remove the folder at once, then again if a file that was about to begin at the stop brings it back."""
    last_there = time.monotonic()
    try:
        while time.monotonic() - last_there < LATE_FILE_SECONDS:
            if folder not in _deletes or await local_setup_download.being_downloaded(server_id, repository):
                log.info("left %s to a newer download", folder)
                return
            if await asyncio.to_thread(_still_there, folder):
                last_there = time.monotonic()
            await asyncio.sleep(local_setup_download.DOWNLOAD_POLL_SECONDS)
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
