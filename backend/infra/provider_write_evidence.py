"""Evidence at the exact provider-write boundary, independent of FIFO settlement."""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass


@dataclass(slots=True)
class ProviderWriteEvidence:
    """Evidence emitted at the adapter's exact provider-write boundary."""

    accepted: bool = False
    ambiguous: bool = False
    proved_no_write: bool = False
    turn_owned: bool = False
    requeued: bool = False  # the unwritten input is back in the queue, whatever the start raises next
    native_request_started: bool = False  # it may have gone out, though no answer has confirmed it

    def mark_accepted(self) -> None:
        if self.ambiguous or self.proved_no_write:
            raise RuntimeError("a settled provider write cannot become accepted")
        self.accepted = True

    def mark_ambiguous(self) -> None:
        if self.accepted or self.proved_no_write:
            raise RuntimeError("a settled provider write cannot become ambiguous")
        self.ambiguous = True

    def mark_proved_no_write(self) -> None:
        if self.accepted or self.ambiguous:
            raise RuntimeError("a settled provider write cannot prove no write")
        self.proved_no_write = True

    def transfer_to_turn(self) -> None:
        """Make the admitted Turn the sole owner of final write settlement."""
        if self.accepted or self.ambiguous or self.proved_no_write:
            raise RuntimeError("a settled provider write cannot change owner")
        self.turn_owned = True


# The native Turn being started here and its evidence; a Turn that follows it inherits this, so the id is checked.
native_start: ContextVar[tuple[str, ProviderWriteEvidence] | None] = ContextVar("native_start", default=None)


def mark_native_request(turn_id: str) -> None:
    """Record, as its provider request starts, that this native Turn's input may have been sent."""
    start = native_start.get()
    if start is not None and start[0] == turn_id:
        start[1].native_request_started = True
