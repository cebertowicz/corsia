"""Schema 214 -> 215: a host-access application can list saved items its commands may use.

An agent asking for host access names the saved items (Settings > Keys) a command
may use as ``"$(corsia item NAME)"``. The lease stores them, with their labels, in
the new ``saved_items`` column, as sorted JSON; NULL lists none, as on every earlier
lease. Like the rest of the application, the list never changes once written: a
second trigger refuses any update of it, so the existing application trigger is
left as it is.

Purely additive: one nullable column, added rather than rebuilding the table so an
upgrade never rewrites it, and one trigger, which writes no row. Same definitions
as the fresh-install DDL. Running it twice changes nothing. Runs inside the
migration runner's transaction; it never commits.
"""

import sqlite3

SAVED_ITEMS_COLUMN_DDL = "ALTER TABLE host_access_leases ADD COLUMN saved_items TEXT"
SAVED_ITEMS_TRIGGER_DDL = """
    CREATE TRIGGER IF NOT EXISTS trg_host_access_lease_saved_items_immutable
    BEFORE UPDATE OF saved_items ON host_access_leases
    WHEN NOT (NEW.saved_items IS OLD.saved_items)
    BEGIN
        SELECT RAISE(ABORT, 'host-access lease application is immutable');
    END
    """


def migrate_214_to_215(conn: sqlite3.Connection) -> None:
    """Add the lease's saved-items column and the trigger that keeps it unchanged."""
    columns = [row[1] for row in conn.execute("PRAGMA table_info(host_access_leases)")]
    if columns and "saved_items" not in columns:
        conn.execute(SAVED_ITEMS_COLUMN_DDL)
    if columns:
        conn.execute(SAVED_ITEMS_TRIGGER_DDL)
