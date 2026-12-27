"""Delete what a stopped setup download left on disk.

oMLX's cancel removes only the partial files and answers before its writer has stopped.
Setup tells the person everything downloaded is deleted, so CORSIA removes the folder
this download wrote, and nothing else, once nothing is writing there.
"""

from __future__ import annotations

import asyncio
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
from llm import local_setup_operation

log = logging.getLogger(__name__)

WRITER_WAIT_SECONDS = 30.0
STAYS_GONE_SECONDS = 1.0
POLL_SECONDS = 0.25
_NUMBERED_PART = re.compile(r"-(\d+)-of-(\d+)\.safetensors$")


def _own_folder(model_dir: Path | None, repository: str) -> Path | None:
    """The one folder a download of ``repository`` writes, or None unless it is plainly that folder."""
    parts = repository.split("/")
    if model_dir is None or len(parts) != 2 or any(part in {"", ".", ".."} for part in parts):
        return None
    folder = model_dir / parts[0] / parts[1]
    if folder.is_symlink() or folder.parent.is_symlink():
        return None
    return folder


def _holds_whole_model(folder: Path) -> bool:
    """Whether a model someone could be using is already here; True when that can't be told.

    Read from the files, not their size: an older copy can be smaller than the download. The index
    alone can't say no: oMLX loads the weight files that are there, whatever the index names.
    """
    try:
        names = {path.name for path in folder.iterdir()}
        index = folder / "model.safetensors.index.json"
        if index.name in names:
            named = json.loads(index.read_text(encoding="utf-8"))["weight_map"].values()
            if all((folder / name).is_file() for name in named):
                return True
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        log.warning("couldn't tell whether %s holds a whole model", folder, exc_info=True)
        return True
    parts: dict[tuple[str, int], set[int]] = {}
    for name in names:
        if numbered := _NUMBERED_PART.search(name):
            parts.setdefault((name[:numbered.start()], int(numbered[2])), set()).add(int(numbered[1]))
        elif name.endswith((".safetensors", ".gguf")):
            return True
    return any(len(present) >= total for (_, total), present in parts.items())


async def note_own_download(model_dir: Path | None, repository: str) -> None:
    """Before a download is requested, record where its files may be deleted if the person stops.

    It can't be judged at the stop: a refresh of someone's finished copy can bring a new index
    before the files it names, and that copy then looks unfinished. The person can also point oMLX
    at another model folder meanwhile, one that already holds this model.
    """
    operation = local_setup_operation.read()
    if operation is None or operation.repository != repository or operation.delete_from is not None:
        return
    folder = _own_folder(model_dir, repository)
    own = folder is not None and not await asyncio.to_thread(_holds_whole_model, folder)
    local_setup_operation.write(replace(operation, delete_from=str(model_dir) if own else ""))


def _being_written(folder: Path) -> bool:
    """Whether a download still has a partial file or holds one of Hugging Face's file locks here."""
    staging = folder / ".cache" / "huggingface" / "download"
    if any(staging.rglob("*.incomplete")):
        return True
    for lock in staging.rglob("*.lock"):
        try:
            handle = os.open(lock, os.O_RDONLY)
        except FileNotFoundError:
            continue
        except OSError:
            return True
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        finally:
            os.close(handle)
    return False


def _remove_unless_written(folder: Path) -> None:
    if _being_written(folder):
        return
    try:
        shutil.rmtree(folder)
    except OSError as error:  # a file can come or go under a writer that is just ending: look again
        log.info("couldn't remove %s yet: %s", folder, error)


async def delete_stopped_download() -> None:
    """Remove the folder a stopped download wrote. The stop has already happened, so a failure is only logged."""
    operation = local_setup_operation.read()
    repository = operation.repository if operation else None
    if operation is None or repository is None:
        return  # it stopped before a model was picked
    if not operation.delete_from:
        log.info("kept %s after a stop: a model may have been there before the download", repository)
        return
    try:
        folder = _own_folder(Path(operation.delete_from), repository)
        if folder is None:
            log.warning("kept the files of stopped download %s: its folder isn't certain", repository)
            return
        deadline, gone_since = time.monotonic() + WRITER_WAIT_SECONDS, None
        while (now := time.monotonic()) < deadline:
            if folder.exists():
                gone_since = None
                await asyncio.to_thread(_remove_unless_written, folder)
            elif gone_since is None:
                gone_since = now
            elif now - gone_since >= STAYS_GONE_SECONDS:
                log.info("deleted stopped download %s", repository)
                _remove_if_empty(folder.parent)
                return
            await asyncio.sleep(POLL_SECONDS)
        log.error("couldn't delete stopped download %s within %.0f s reference=%s",
                  repository, WRITER_WAIT_SECONDS, new_reference("local"))
    except Exception:
        log.exception("couldn't delete stopped download %s reference=%s", repository, new_reference("local"))


def _remove_if_empty(owner: Path) -> None:
    try:
        owner.rmdir()
    except OSError:
        pass  # it holds another model, or was never made
