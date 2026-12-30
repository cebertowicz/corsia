"""The sender's own write, for a test that replaces the send or start path it runs in."""

from __future__ import annotations

from infra.database import write_transaction


def sent_within(within, thread_id: str, text: str, admit=lambda _text: None, *, db=None) -> str:
    """Do what the real path does with ``within`` and return the text sent; ``admit`` stands in for admission."""
    with write_transaction(db, scope="test_sent_within") as connection:
        if within is None:
            admit(text)
            return text

        def admitted(words, *, before_claim=None):
            admission = admit(words)
            if before_claim is not None:
                before_claim()
            return admission

        within(connection, thread_id, admitted)
        return within.text
