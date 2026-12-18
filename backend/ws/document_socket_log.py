"""Records when a live document's socket opens and closes, for incident reports.

An incident report needs to know whether the person's document was disconnected; nothing recorded that. A reader works
out how long it was down from the two lines' timestamps, so nothing is kept in memory. The lines carry the artifact id
only, never a path or any of the document's text.
"""
import logging

log = logging.getLogger(__name__)


def note_close(artifact_id: str) -> None:
    """Log that this document's socket went away."""
    log.info("Live document socket closed for %s", artifact_id)


def note_open(artifact_id: str) -> None:
    """Log that a socket opened this document."""
    log.info("Live document socket opened for %s", artifact_id)
