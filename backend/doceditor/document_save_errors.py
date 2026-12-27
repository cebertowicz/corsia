"""Domain refusals shared by document save adapters."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

MISSING_DOCUMENT_MESSAGE = "This document is deleted, so nothing changed."
MISSING_SAVE_MESSAGE = "Couldn’t save because this document was deleted. Your text stays here until you close it, so copy it to keep it."
#: The disk write itself failed. The new text is staged beside the file first, so the file is as it was.
WRITE_FAILED_MESSAGE = "Couldn’t save this document, so its last saved version is unchanged. Try again."
CREATE_FAILED_MESSAGE = "Couldn’t save this document, so no file was created. Try again."
#: An open document's file was removed or renamed by another program; shown on its blocking bar until the file is back.
OUTSIDE_GONE_MESSAGE = "This document was deleted or moved outside CORSIA. Your text stays here until you close it."

#: The editor PUT's own stale refusal. The writer's ``stale`` is worded for
#: suggestion batches and live writes and invites a retry, which is wrong for typed text
#: whose base is gone: the tab keeps the text and the person decides. ``PUT /api/files/content``
#: answers with this code and message; the tab keys its one-refusal-per-base rule and its
#: choose-which-text-to-keep Details on the code, and words its own bar for that Details.
EDITOR_STALE_CODE = "stale_base"
EDITOR_STALE_MESSAGE = "Couldn’t save because this document changed after you started editing."


class DocumentSaveError(ValueError):
    """A domain refusal mapped by each transport adapter."""

    def __init__(self, kind: str, message: str, detail: Any = None) -> None:
        self.kind = kind
        self.message = message
        self.detail = detail
        super().__init__(message)


@contextmanager
def missing_document_refused(path: Path) -> Iterator[None]:
    """A live write whose own file is gone is refused as ``no_such_file``; any other missing file keeps its error."""
    try:
        yield
    except FileNotFoundError as exc:
        if exc.filename != str(path):
            raise
        raise DocumentSaveError("no_such_file", MISSING_DOCUMENT_MESSAGE) from exc


class FileChangedOutside(DocumentSaveError):
    """The file no longer holds the bytes a live write was built on; nothing was replaced."""

    def __init__(self) -> None:
        super().__init__("stale", "Couldn’t save because this document changed during the save."
                                  " Try again.")
