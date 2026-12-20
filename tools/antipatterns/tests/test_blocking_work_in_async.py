"""Tests for the `blocking-work-in-async` rule.

Each shape here is one this repository has already fixed by hand: an `async def`
reaching a synchronous database, filesystem, subprocess or process-scan call.
The first four are the smallest form of the code #4014, #4064, #3984 and #3698
changed.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

_RULE = "blocking-work-in-async"
#: The repository this test file ships in, for the tests that read a real product
#: file: the baseline is only honest if it is checked against the code it names.
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _run(run_engine, source, path="backend/example.py"):
    return run_engine(path, source, rule_id=_RULE)


def _lines(findings):
    return [finding.line for finding in findings]


# --- Direct calls on the loop ------------------------------------------------


def test_get_db_in_async_code_fires(run_engine):
    """The connection itself is the first blocking call."""
    source = (
        "import asyncio\n"
        "from infra.database import get_db\n"
        "\n"
        "async def handler():\n"
        "    db = get_db()\n"
        "    return db\n"
    )
    assert _lines(_run(run_engine, source)) == [5]


def test_connection_statement_in_async_code_fires(run_engine):
    """A statement on the connection `get_db()` bound is blocking too."""
    source = (
        "from infra.database import get_db\n"
        "\n"
        "async def handler():\n"
        "    db = get_db()\n"
        "    row = db.execute('SELECT 1').fetchone()\n"
        "    return row\n"
    )
    assert _lines(_run(run_engine, source)) == [4, 5]


def test_statement_on_an_untracked_receiver_does_not_fire(run_engine):
    """Without the `get_db()` binding the receiver is not known to be a connection."""
    source = (
        "async def handler(connection):\n"
        "    return connection.execute('SELECT 1').fetchone()\n"
    )
    assert _run(run_engine, source) == []


def test_write_transaction_in_async_code_fires(run_engine):
    source = (
        "from infra.database import write_transaction\n"
        "\n"
        "async def settle():\n"
        "    with write_transaction(db):\n"
        "        pass\n"
    )
    assert _lines(_run(run_engine, source)) == [4]


def test_filesystem_and_process_calls_fire(run_engine):
    """The four families: os traversal, shutil, subprocess and psutil."""
    source = (
        "import os, shutil, subprocess, psutil\n"
        "\n"
        "async def sweep():\n"
        "    for path in os.walk('/tmp'):\n"
        "        pass\n"
        "    shutil.rmtree('/tmp/x')\n"
        "    subprocess.run(['ls'])\n"
        "    return psutil.process_iter(['pid'])\n"
    )
    assert _lines(_run(run_engine, source)) == [4, 6, 7, 8]


def test_open_in_async_code_fires(run_engine):
    source = (
        "async def read_log(path):\n"
        "    with open(path) as handle:\n"
        "        return handle.read()\n"
    )
    assert _lines(_run(run_engine, source)) == [2]


def test_subprocess_result_types_do_not_fire(run_engine):
    """Building a result or an error is not running a process."""
    source = (
        "import subprocess\n"
        "\n"
        "async def report():\n"
        "    raise subprocess.TimeoutExpired(cmd='rg', timeout=1)\n"
    )
    assert _run(run_engine, source) == []


def test_popen_in_async_code_fires(run_engine):
    source = (
        "import subprocess\n"
        "\n"
        "async def spawn():\n"
        "    return subprocess.Popen(['rg'])\n"
    )
    assert _lines(_run(run_engine, source)) == [4]


# --- One level deep: a plain def the loop calls ------------------------------


def test_async_call_to_a_plain_db_reader_fires(run_engine):
    """#4014 and #4064: the loop called helpers that took the database."""
    source = (
        "from infra.database import get_db, write_transaction\n"
        "\n"
        "def _claim_today(run_date):\n"
        "    db = get_db()\n"
        "    with write_transaction(db):\n"
        "        pass\n"
        "    return True\n"
        "\n"
        "async def _run_job_safely():\n"
        "    if not _claim_today('2026-12-18'):\n"
        "        return\n"
    )
    assert _lines(_run(run_engine, source)) == [10]


def test_kpi_window_shape_fires(run_engine):
    """The nightly KPI step: one plain reader called straight from the loop."""
    source = (
        "from infra.database import get_db\n"
        "\n"
        "def _kpi_window(run_date):\n"
        "    db = get_db()\n"
        "    row = db.execute('SELECT MAX(ran_at) FROM runs').fetchone()\n"
        "    db.close()\n"
        "    return row\n"
        "\n"
        "async def _run_kpi_thresholds_safely(run_date):\n"
        "    since, until = _kpi_window(run_date)\n"
        "    return since, until\n"
    )
    assert _lines(_run(run_engine, source)) == [10]


def test_method_reached_through_self_fires(run_engine):
    """#3698's shape: a same-module method the async cleanup path calls."""
    source = (
        "import psutil\n"
        "\n"
        "class Owner:\n"
        "    def _marker_processes(self):\n"
        "        return list(psutil.process_iter(['pid']))\n"
        "\n"
        "    async def _terminate(self):\n"
        "        return self._marker_processes()\n"
    )
    assert _lines(_run(run_engine, source)) == [8]


def test_a_name_defined_both_ways_does_not_fire(run_engine):
    """The call site cannot be told which definition runs, so it is not guessed."""
    source = (
        "from infra.database import get_db\n"
        "\n"
        "def read():\n"
        "    return get_db()\n"
        "\n"
        "async def read():  # noqa: F811 — the async one is what runs here\n"
        "    return None\n"
        "\n"
        "async def handler():\n"
        "    return await read()\n"
    )
    assert _run(run_engine, source) == []


def test_a_chain_of_plain_defs_is_followed(run_engine):
    """#3698's real shape: the loop calls the outer name, the inner one blocks.

    Followed to a fixed point, so a chain of any length is resolved.
    """
    source = (
        "import psutil\n"
        "\n"
        "def _owned_marker_processes():\n"
        "    return list(psutil.process_iter(['pid']))\n"
        "\n"
        "def _runtime_marker_processes():\n"
        "    return _owned_marker_processes()\n"
        "\n"
        "async def _terminate_owned_marker_processes():\n"
        "    return _runtime_marker_processes()\n"
    )
    assert _lines(_run(run_engine, source)) == [10]


def test_a_decorator_is_not_read_as_body_work(run_engine):
    """A decorator runs when the module is imported, not when the loop runs."""
    source = (
        "def pinned(name):\n"
        "    with open(name) as handle:\n"
        "        return handle.read()\n"
        "\n"
        "class Router:\n"
        "    def delete(self, path):\n"
        "        return lambda handler: handler\n"
        "\n"
        "router = Router()\n"
        "\n"
        "@pinned('versions.txt')\n"
        "@router.delete('/servers/{app_id}')\n"
        "async def delete_server(app_id: str) -> None:\n"
        "    return None\n"
    )
    assert _run(run_engine, source) == []


def test_a_self_call_resolves_to_the_enclosing_class(run_engine):
    """`self.x()` is that class's own method, never a module `def` of the same name.

    Otherwise a method name shared with a module-level helper flags the wrong body.
    """
    source = (
        "import subprocess\n"
        "\n"
        "def _signal_owned_group():\n"
        "    return subprocess.run(['kill', '-1'], check=False)\n"
        "\n"
        "class Owner:\n"
        "    def _signal_owned_group(self):\n"
        "        return None\n"
        "\n"
        "    async def terminate(self):\n"
        "        return self._signal_owned_group()\n"
    )
    assert _run(run_engine, source) == []


def test_a_cls_call_resolves_to_the_enclosing_class(run_engine):
    """Same for `cls.x()`, which is how a classmethod reaches a sibling."""
    source = (
        "from infra.database import get_db\n"
        "\n"
        "def _load():\n"
        "    return get_db()\n"
        "\n"
        "class Registry:\n"
        "    @classmethod\n"
        "    def _load(cls):\n"
        "        return None\n"
        "\n"
        "    @classmethod\n"
        "    async def open(cls):\n"
        "        return cls._load()\n"
    )
    assert _run(run_engine, source) == []


def test_an_argument_default_is_not_read_as_body_work(run_engine):
    """A default is evaluated when the module is imported, like a decorator.

    `psutil.virtual_memory()` behind a default here is a start-up cost, not a
    cost on the loop that serves requests.
    """
    source = (
        "import psutil\n"
        "\n"
        "def _room_bytes():\n"
        "    return psutil.virtual_memory().available\n"
        "\n"
        "async def can_load(room=_room_bytes(), want=1):\n"
        "    return room >= want\n"
    )
    assert _run(run_engine, source) == []


def test_another_objects_method_is_not_a_module_def(run_engine):
    """`db.commit` is the connection's method, not the `commit` defined here."""
    source = (
        "import subprocess\n"
        "\n"
        "def commit(workspace):\n"
        "    return subprocess.run(['git', 'commit'], cwd=workspace)\n"
        "\n"
        "async def seed(db):\n"
        "    db.commit()\n"
    )
    assert _run(run_engine, source) == []


# --- What is not on the loop -------------------------------------------------


def test_work_handed_to_a_worker_does_not_fire(run_engine):
    """Every off-ramp this repository uses takes the work off the loop."""
    source = (
        "import asyncio\n"
        "from infra.database import get_db\n"
        "from infra.db_async import run_bulk, run_in_db, run_off_db\n"
        "\n"
        "def heavy():\n"
        "    return get_db()\n"
        "\n"
        "async def handler():\n"
        "    await asyncio.to_thread(heavy)\n"
        "    await run_in_db(heavy)\n"
        "    await run_bulk(heavy)\n"
        "    await run_off_db(heavy)\n"
        "    await asyncio.get_running_loop().run_in_executor(None, heavy)\n"
        "    return await asyncio.to_thread(_read, heavy)\n"
        "\n"
        "def _read(db):\n"
        "    return db\n"
    )
    assert _run(run_engine, source) == []


def test_an_offloaders_arguments_run_on_the_loop(run_engine):
    """The work handed over runs off the loop; what builds it does not.

    `asyncio.to_thread(f)` only references `f`, but `asyncio.to_thread(f())` and
    `asyncio.to_thread(len, open(path))` evaluate on the loop before any worker
    starts, so all three stop it.
    """
    source = (
        "import asyncio\n"
        "from infra.database import get_db\n"
        "\n"
        "def heavy():\n"
        "    return get_db()\n"
        "\n"
        "async def handler():\n"
        "    await asyncio.to_thread(heavy())\n"
        "    await asyncio.to_thread(len, open('/tmp/never-exists'))\n"
        "    return await asyncio.to_thread(_read, get_db())\n"
        "\n"
        "def _read(db):\n"
        "    return db\n"
    )
    assert _lines(_run(run_engine, source)) == [8, 9, 10]


def test_an_offloaders_keyword_argument_runs_on_the_loop(run_engine):
    """Same for a keyword argument, which is evaluated here too."""
    source = (
        "import asyncio\n"
        "import subprocess\n"
        "\n"
        "async def handler():\n"
        "    return await asyncio.to_thread(sorted, subprocess.run(['true']).stdout)\n"
    )
    assert _lines(_run(run_engine, source)) == [5]


def test_a_nested_definition_is_not_read(run_engine):
    """A nested `def` body runs when it is called, not when it is defined."""
    source = (
        "from infra.database import get_db\n"
        "\n"
        "async def handler():\n"
        "    def claim():\n"
        "        return get_db()\n"
        "    return await run_in_db(claim)\n"
    )
    assert _run(run_engine, source) == []


def test_synchronous_code_is_not_scanned(run_engine):
    source = (
        "from infra.database import get_db\n"
        "\n"
        "def job():\n"
        "    return get_db()\n"
    )
    assert _run(run_engine, source) == []


@pytest.mark.parametrize(
    "path",
    [
        "backend/tests/test_example.py",  # inside a tests directory
        "backend/tools/test_thing.py",   # a test file outside one
        "backend/conftest.py",            # a conftest outside one
        "frontend/e2e/support/support.py",  # an e2e support file
    ],
)
def test_test_code_is_not_scanned(run_engine, path):
    """`ctx.is_test_path`, so the globs decide rather than a list of path parts."""
    source = (
        "from infra.database import get_db\n"
        "\n"
        "async def test_handler():\n"
        "    return get_db()\n"
    )
    assert _run(run_engine, source, path=path) == []


@pytest.mark.parametrize(
    "path",
    [
        "backend/jobs/latest_run.py",
        # Product code on the provider-check request path, despite its name.
        "backend/api/provider_test.py",
    ],
)
def test_a_non_test_file_with_a_test_like_name_is_scanned(run_engine, path):
    """The counterpart: a product file that merely sits near the word test."""
    source = (
        "from infra.database import get_db\n"
        "\n"
        "async def handler():\n"
        "    return get_db()\n"
    )
    assert _lines(_run(run_engine, source, path=path)) == [4]


def test_an_allowlisted_file_is_skipped(run_engine):
    """Harness only: product code is baselined per call, never per file."""
    source = (
        "from infra.database import get_db\n"
        "\n"
        "async def handler():\n"
        "    return get_db()\n"
    )
    findings = run_engine(
        "backend/example.py", source, rule_id=_RULE,
        config_overlay={"rules": {_RULE: {"allow_files": ["backend/example.py"]}}},
    )
    assert findings == []


# --- The per-call baseline ----------------------------------------------------

#: The product file with the most baselined calls, so a test on it exercises the
#: mechanism where the gate is most likely to be widened back to a whole file.
_BASELINED = "backend/automation/restart_webhooks.py"
_NEEDLE = "    replayed: list[str] = []\n"


def _real(rel_path: str) -> str:
    """A tracked product file, as the gate reads it."""
    return (_REPO_ROOT / rel_path).read_text(encoding="utf-8")


def _baseline_calls() -> dict[str, list[tuple[str, str]]]:
    """The shipped `allow_calls` entries, grouped by the file they name."""
    config = tomllib.loads(_real("tools/antipatterns/default-config.toml"))
    grouped: dict[str, list[tuple[str, str]]] = {}
    for file_path, scope, callee in config["rules"][_RULE]["allow_calls"]:
        grouped.setdefault(file_path, []).append((scope, callee))
    return grouped


def _flagged(run_engine, file_path: str, source: str, allow_calls: list) -> list[int]:
    return _lines(run_engine(
        file_path, source, rule_id=_RULE,
        config_overlay={"rules": {_RULE: {"allow_calls": allow_calls}}},
    ))


def test_every_baseline_entry_still_matches_a_call(run_engine):
    """An entry the rule no longer flags is debt that has already been paid.

    Each entry must still suppress a call this head flags. When a call moves to a
    worker its entry stops suppressing anything and this test fails; whoever moved
    the call deletes the entry then, because the list may only shrink.
    """
    for file_path, entries in _baseline_calls().items():
        source = _real(file_path)
        flagged = set(_flagged(run_engine, file_path, source, []))
        assert flagged, f"{file_path}: the baseline names calls this rule no longer flags"
        for scope, callee in entries:
            remaining = set(_flagged(run_engine, file_path, source,
                                     [[file_path, scope, callee]]))
            assert remaining < flagged, (
                f"{file_path}.{scope}.{callee} suppresses nothing: the call moved to a "
                f"worker or was removed. Delete this entry from default-config.toml."
            )


def test_a_baselined_product_file_passes_as_it_stands(run_engine):
    """The entries for this file cover exactly its blocking calls."""
    assert _run(run_engine, _real(_BASELINED), path=_BASELINED) == []


def test_a_new_call_in_a_baselined_product_file_is_flagged(run_engine):
    """The baseline names calls, not files: one more call here must fail the gate.

    The same edit also proves the entries still hold — the file's own four
    baselined calls stay exempt while the new one is the only finding.
    """
    source = _real(_BASELINED)
    assert _NEEDLE in source, "restart_webhooks.replay_held_webhooks moved; update this test"
    inserted = _NEEDLE + "    shutil.rmtree('/tmp/never-exists')\n"
    patched = source.replace(_NEEDLE, inserted, 1)
    added_line = source[: source.index(_NEEDLE)].count("\n") + 2
    assert _lines(_run(run_engine, patched, path=_BASELINED)) == [added_line]