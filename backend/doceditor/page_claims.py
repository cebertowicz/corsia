"""The one claim on a page task: which run of its agent has the page (rule 3).

A row in ``doc_page_claims`` is keyed by the page task's node id. ``holder`` is ``main`` (the
agent's main run, ``turn_id`` once its turn takes the page), ``fork`` (a side run, ``fork_id``)
or ``blocked`` (a side run failed at a limit: no run holds and none may start until the thread's
next break, O16).
"""

from __future__ import annotations

# Only a run holds the page; a blocked row is a wait, not a run.
_HELD = "SELECT node_id FROM doc_page_claims WHERE holder IN ('main','fork')"


def held(db, node_ids) -> set[str]:
    """The page tasks among ``node_ids`` whose page a run holds now (O30: the row reads as working).

    One query whatever the number of nodes: the table holds one row per page being worked, so it is
    read whole and matched here, never one query per node or an id list past SQLite's variable limit.
    """
    wanted = {str(node_id) for node_id in node_ids}
    if not wanted:
        return set()
    return {str(row[0]) for row in db.execute(_HELD)} & wanted
