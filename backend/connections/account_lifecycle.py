"""Commit metadata lifecycle and durable holds before vendor control cleanup."""
from __future__ import annotations

from connections.account_holds import refresh_account_holds
from connections.account_receipts import ReceiptFence, account_receipt
from connections.vendor_accounts import get_account, set_account_state
from infra.database import write_transaction
from infra.write_effects import after_commit


def _publish_models_changed(connection) -> None:
    """Tell open pages their catalog is stale: the account's state decides every row's ``runs_on``.

    A hold that begins (sign-out, removal, expired login) leaves no released input to announce it.
    """
    from infra.state.ws import schedule_models_changed

    after_commit(connection, schedule_models_changed)


def change_state(account_id: str, state: str, *, expected_revision: int, db=None) -> dict:
    """Retain identity, binding, model and frozen spend on signout/removal."""
    with write_transaction(db, scope="vendor_account_hold_lifecycle") as connection:
        account = set_account_state(account_id, state, expected_revision=expected_revision, db=connection)
        refresh_account_holds(account_id, db=connection)
        if state != "signed_in":  # a sign-in announces itself once its own refresh and bind finish
            _publish_models_changed(connection)
        return account


def sign_out_expired(receipt: ReceiptFence, *, db=None) -> dict:
    """Sign out the account login ``receipt`` names once its end is definite.

    A Turn's exact expired-login error or the vendor's own "not signed in" is that
    definite answer, so a stale successful status read cannot leave the account
    selectable with no way to sign in.
    A newer login on the same account is not the one that expired and stays signed in.
    Once it commits, chats the ended login stopped go on where rollover allows.
    """
    from infra.ended_login_continue import continue_ended_login, login_last_answered

    with write_transaction(db, scope="vendor_account_hold_lifecycle") as connection:
        account = get_account(receipt.account_id, db=connection)
        if account["source_home"] is None or account_receipt(account) != receipt:
            return account
        answered_at = login_last_answered(account["provider"], receipt.account_id, db=connection)
        account = set_account_state(receipt.account_id, "signed_out", expected_revision=account["revision"],
                                    db=connection)
        refresh_account_holds(receipt.account_id, db=connection)
        _publish_models_changed(connection)
        after_commit(connection, lambda: continue_ended_login(receipt, answered_at))
        return account
