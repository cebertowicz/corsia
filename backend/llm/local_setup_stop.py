"""Delete what a stopped setup download left on disk.

oMLX's cancel removes only the partial files and answers before its writer has stopped. Setup tells the person
everything downloaded is deleted, so the stop itself moves the folder this download wrote to a hidden name beside it,
and only that copy is deleted. Whatever is in the folder's place afterwards is never touched. A folder that already
held a file is kept whole: nothing on the disk says who wrote which file, CORSIA's earlier tries included.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
from dataclasses import replace
from pathlib import Path

from infra.failure_reference import new_reference
from llm import local_setup_operation

log = logging.getLogger(__name__)


def _download_folder(model_dir: Path | None, repository: str) -> Path | None:
    """The one folder a download of ``repository`` writes, or None unless it is plainly that folder."""
    parts = repository.split("/")
    if model_dir is None or len(parts) != 2 or any(part in {"", ".", ".."} for part in parts):
        return None
    folder = model_dir / parts[0] / parts[1]
    return None if _linked(folder) else folder


def _linked(folder: Path) -> bool:
    return folder.is_symlink() or folder.parent.is_symlink()


def _aside(folder: Path) -> Path:
    """Where a stop moves ``folder``. oMLX skips names that begin with a dot."""
    return folder.with_name(f".{folder.name}.corsia-stopped")


def _holds_files(folder: Path) -> bool:
    """Whether anything is in ``folder`` but the small marker files Hugging Face keeps beside a download.

    oMLX's cancel can miss a file it was about to begin, which brings a stopped download's folder back, most often with
    only those. Part of a file counts as a file, and so does a small one that came back whole.
    """
    def unreadable(error: OSError) -> None:
        raise error

    if not folder.exists():
        return False
    for place, folders, names in os.walk(folder, onerror=unreadable):
        markers = Path(place).is_relative_to(folder / ".cache" / "huggingface")
        if any(not markers or name.endswith(".incomplete") for name in names):
            return True
        if any(os.path.islink(os.path.join(place, name)) for name in folders):
            return True
    return False


async def note_own_download(model_dir: Path | None, repository: str, *, asked_again: bool = False) -> None:
    """Before a download is requested, record the folder a stop may delete.

    Only a folder with no files in it yet. It can't be judged at the stop: by then this download's files are
    mixed with any that were there, and the person can have pointed oMLX at another model folder.
    A download that goes on after a restart keeps its note, unless oMLX forgot it and it is ``asked_again``.
    """
    operation = local_setup_operation.read()
    if operation is None or operation.repository != repository or (operation.task_id is not None and not asked_again):
        return
    folder = _download_folder(model_dir, repository)
    try:
        ours = folder is not None and not await asyncio.to_thread(_holds_files, folder)
    except OSError:
        log.warning("couldn't read %s, so a stop keeps what is in it", folder, exc_info=True)
        ours = False
    if folder is not None:  # left when CORSIA is closed between a stop's move and the end of its delete
        await asyncio.to_thread(shutil.rmtree, _aside(folder), ignore_errors=True)
    local_setup_operation.write(replace(operation, delete_from=str(folder) if ours else ""))


def take_stopped_download(operation: local_setup_operation.Operation) -> Path | None:
    """Move the folder a stopped download wrote out of the way; returns what to delete, if anything.

    The stop has already happened, so a failure is only logged.
    """
    if not operation.delete_from:
        log.info("kept %s after a stop: its folder held files before the download", operation.repository)
        return None
    folder = Path(operation.delete_from)
    try:
        if _linked(folder):
            raise OSError("the folder is now a link")
        return folder.rename(_aside(folder))
    except FileNotFoundError:
        return None  # it had written nothing yet
    except OSError:
        log.exception("couldn't delete stopped download %s reference=%s", folder, new_reference("local"))
        return None


def delete_taken(taken: Path) -> None:
    """Delete what ``take_stopped_download`` moved."""
    try:
        shutil.rmtree(taken)
        log.info("deleted stopped download %s", taken)
    except FileNotFoundError:
        pass  # a new download of the same model is deleting it too
    except OSError:
        log.exception("couldn't delete stopped download %s reference=%s", taken, new_reference("local"))
    with contextlib.suppress(OSError):  # the owner's folder holds another model
        taken.parent.rmdir()
