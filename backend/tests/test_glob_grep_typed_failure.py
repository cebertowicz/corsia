"""glob and grep say whether they failed; the first word of what they found does not.

A file called ``Error.log`` or a match line that starts with "Error" is a result,
not a failure. Each call runs through ``ToolRegistry.execute`` with the real tool,
its failure hint and the credential sanitizer, and reads the verdict the way a
consumer does (corsia#4149). read_file's source text, marked credential-safe like
grep's match lines, now carries the same verdict; its output leads with a line
number, so what it shows does not change.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from host_access.credential_sanitizer import CredentialSafeText
from infra.tool_result_errors import ToolResultText, is_error_result, reported_failure
from tools.filesystem_rw import ReadFileTool
from tools.glob import GlobTool
from tools.grep import GrepTool
import tools.grep as grep_mod
from tools.project_fence import Fence, FencedRoot
from tools.result_sanitizer import sanitize_result
from tools.search_fence import NOTICE, SearchFence

_CUR = "thread-CUR"
_HINT = "Analyze the error above"
_SEARCHES = ("ripgrep", "python")


@pytest.fixture()
def workspace(tmp_path, monkeypatch):
    from tools import sandbox_config

    ws = tmp_path / "ws"
    files = {
        ws / "Error.log": "disk full at 10:02\n",
        ws / "Errors" / "notes.md": "Error: the build broke on Tuesday\n",
        ws / "report.txt": "Error budget: 3 incidents left\nall fine otherwise\n",
        ws / "pkg" / "errors.py": 'Error = "disk full"\n',
    }
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(sandbox_config, "WORKSPACE", ws)
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RW", [ws])
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RO", [])
    monkeypatch.setattr(sandbox_config, "_list_authoritative_repo_policies", lambda: [])
    return ws


async def _call(ws: Path, monkeypatch, name: str, params: dict, *, search: str = "ripgrep") -> str:
    """One call through ``ToolRegistry.execute``; only thread identity and the reply reminder are faked."""
    from tools.registry import ToolRegistry

    if search == "ripgrep" and not grep_mod._RG_AVAILABLE:
        pytest.skip("ripgrep not available")
    monkeypatch.setattr(grep_mod, "_RG_AVAILABLE", search == "ripgrep")
    registry = ToolRegistry()
    registry.register(GrepTool(workspace=ws))
    registry.register(GlobTool(workspace=ws))
    registry.register(ReadFileTool(workspace=ws, allowed_dir=ws))

    async def _context(self):
        return {"id": _CUR, "project_id": None}, None

    async def _reminder(result, _name, _params):
        return result

    monkeypatch.setattr(ToolRegistry, "_load_thread_context", _context)
    monkeypatch.setattr("tools.registry.remind_current_turn", _reminder)
    return await registry.execute(name, params)


def _succeeded(result: str) -> None:
    assert result.startswith("Error"), result  # the case the prefix rule got wrong
    assert reported_failure(result) is False
    assert not is_error_result(result)
    assert _HINT not in result


def _failed(result: str) -> None:
    # A failure is plain "Error:" text; the prefix rule (or the base-class marker) reads it failed.
    assert result.startswith("Error")
    assert reported_failure(result) is not False
    assert is_error_result(result)
    assert _HINT in result


@pytest.mark.asyncio
@pytest.mark.parametrize("search", _SEARCHES)
@pytest.mark.parametrize("mode", ["files", "count"])
async def test_a_file_list_or_count_that_starts_with_error_is_not_failed(workspace, monkeypatch, search, mode):
    result = await _call(workspace, monkeypatch, "grep", {"pattern": "disk full at|build", "output_mode": mode}, search=search)

    _succeeded(result)
    assert sorted(line.split(":")[0] for line in result.splitlines()) == ["Error.log", "Errors/notes.md"]


@pytest.mark.asyncio
@pytest.mark.parametrize("search", _SEARCHES)
async def test_a_content_result_whose_first_match_line_starts_with_error_settles_done(workspace, monkeypatch, search):
    result = await _call(workspace, monkeypatch, "grep", {"pattern": "build broke", "output_mode": "content"}, search=search)

    _succeeded(result)
    assert "Errors/notes.md:1:" in result
    assert "Error: the build broke on Tuesday" in result


def test_the_reviewed_search_types_what_it_found(workspace):
    tool = GrepTool(workspace=workspace)
    files = tool._search_reviewed("disk full at|build", workspace, None, "files", False, 0, 50, _CUR, False)
    content = tool._search_reviewed("build broke", workspace, None, "content", False, 0, 50, _CUR, False)
    missing = tool._search_reviewed("no such text", workspace, None, "files", False, 0, 50, _CUR, False)
    invalid = tool._search_reviewed("(", workspace, None, "files", False, 0, 50, _CUR, False)

    assert files.startswith("Error") and reported_failure(files) is False
    assert isinstance(content, CredentialSafeText) and not is_error_result(content)
    assert reported_failure(missing) is False
    assert is_error_result(invalid)


@pytest.mark.asyncio
@pytest.mark.parametrize("search", _SEARCHES)
async def test_a_grep_failure_still_reads_failed(workspace, monkeypatch, search):
    result = await _call(workspace, monkeypatch, "grep", {"pattern": "(", "output_mode": "files"}, search=search)

    assert result.startswith("Error")
    assert is_error_result(result)
    assert _HINT in result


@pytest.mark.asyncio
async def test_grep_with_nothing_found_is_not_failed(workspace, monkeypatch):
    for search in _SEARCHES:
        if search == "ripgrep" and not grep_mod._RG_AVAILABLE:
            continue
        result = await _call(workspace, monkeypatch, "grep", {"pattern": "no such text"}, search=search)
        assert result.startswith("No matches")
        assert reported_failure(result) is False


@pytest.mark.asyncio
async def test_a_glob_listing_that_starts_with_error_is_not_failed(workspace, monkeypatch):
    result = await _call(workspace, monkeypatch, "glob", {"pattern": "Error*"}, search="python")

    _succeeded(result)
    assert result.splitlines()[0] in {"Error.log", "Errors"}


@pytest.mark.asyncio
async def test_a_glob_failure_still_reads_failed(workspace, monkeypatch):
    result = await _call(
        workspace, monkeypatch, "glob", {"pattern": "*", "path": str(workspace / "missing")}, search="python",
    )

    _failed(result)
    assert "Directory not found" in result


@pytest.mark.asyncio
async def test_read_file_source_text_reports_success(workspace, monkeypatch):
    # read_file output leads with its line-number column, so its first word was never
    # "Error"; a source file's text is marked safe, and safe text now says it succeeded.
    result = await _call(
        workspace, monkeypatch, "read_file", {"path": str(workspace / "pkg" / "errors.py")}, search="python",
    )

    assert 'Error = "disk full"' in result
    assert reported_failure(result) is False
    assert not is_error_result(result)
    assert _HINT not in result


def _fenced(tmp_path: Path) -> SearchFence:
    root = tmp_path / "root"
    (root / "private").mkdir(parents=True)
    fence = SearchFence(root, _CUR, Fence(roots=(FencedRoot(root / "private"),)))
    assert fence.has_exclusions
    return fence


@pytest.mark.parametrize("failed", [False, True])
def test_a_fenced_search_keeps_its_verdict_across_the_notice(tmp_path, failed):
    fence = _fenced(tmp_path)

    result = fence.notice(ToolResultText("Error.log", failed=failed))

    assert result == f"Error.log\n{NOTICE}"
    assert reported_failure(result) is failed


def test_fenced_safe_content_stays_safe_and_succeeded(tmp_path):
    fence = _fenced(tmp_path)

    result = fence.notice(CredentialSafeText("Errors/notes.md:1:Error: the build broke"))

    assert isinstance(result, CredentialSafeText)
    assert result.endswith(NOTICE)
    assert not is_error_result(result)


def test_safe_content_keeps_its_verdict_through_the_sanitizer():
    safe = CredentialSafeText("Error: the build broke on Tuesday")

    assert reported_failure(safe) is False
    sanitized = sanitize_result(safe)
    assert sanitized == "Error: the build broke on Tuesday"
    assert type(sanitized) is ToolResultText
    assert reported_failure(sanitized) is False


# --- settlement: the stored row a reload and the display read -----------------

_TURN_ID = "glob-grep-typed-turn"
_STEP, _CALL_ID = "glob-grep-typed-step", "glob-grep-typed-call"


def _native_step(name: str, arguments: dict):
    """One running native Turn whose Step declares one call of ``name``."""
    import json

    from core import step_handler
    from core.turn_core import TurnIdentity
    from infra import database
    from infra.queries import insert_message

    turn = TurnIdentity(_TURN_ID, 1)
    with database.write_transaction(None, scope="seed_glob_grep_typed_failure_test") as db:
        db.execute(
            "INSERT INTO threads (id,user_id,title,model,created_at,updated_at) "
            f"VALUES ('{_CUR}','fixture-user','t','test/model','t','t')",
        )
        db.execute(
            "INSERT INTO active_turns "
            "(id,thread_id,execution_epoch,model,status,started_at,boot_epoch) "
            f"VALUES ('{_TURN_ID}','{_CUR}',0,'test/model','running','t','fixture-boot')",
        )
        insert_message(_CUR, "user", "find errors", {"turn_id": _TURN_ID}, db=db)
        insert_message(_CUR, "assistant", "", {"turn_id": _TURN_ID, "llm_tool_calls": [{
            "id": _CALL_ID, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)},
        }]}, msg_id=_STEP, db=db)

    async def broadcast(_frame):
        return None

    handler = step_handler.StepHandler(_CUR, {"model": "test/model"}, broadcast, _TURN_ID)
    handler.bind_turn_identity(turn)
    handler.tool_step_id = _STEP
    handler.tool_calls = [{"id": _CALL_ID, "name": name, "args": json.dumps(arguments), "result": None}]
    return handler


def _stored_metadata() -> dict:
    import json

    from infra import database

    db = database.get_db()
    try:
        [row] = db.execute(
            "SELECT metadata FROM messages WHERE thread_id=? AND role='tool'", (_CUR,),
        ).fetchall()
    finally:
        db.close()
    return json.loads(row["metadata"])


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "params"), [
    ("grep", {"pattern": "disk full at|build", "output_mode": "files"}),
    ("grep", {"pattern": "build broke", "output_mode": "content"}),
    ("glob", {"pattern": "Error*"}),
    ("read_file", {"path": "pkg/errors.py"}),
])
async def test_the_stored_row_for_an_error_shaped_result_is_not_an_error(
    isolated_db, workspace, monkeypatch, name, params,
):
    from core import step_handler

    async def run_job(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(step_handler, "run_in_db", run_job)
    if name == "read_file":
        params = {"path": str(workspace / params["path"])}
    handler = _native_step(name, params)
    result = await _call(workspace, monkeypatch, name, params, search="python")
    assert _HINT not in result
    if name != "read_file":
        assert result.startswith("Error")  # the case the prefix rule got wrong

    portable = await handler.handle("tool_complete", {"id": _CALL_ID, "name": name, "result": result})

    metadata = _stored_metadata()
    assert metadata.get("is_error") is not True
    assert metadata.get("is_error_from_tool") is True
    assert portable.is_error is False
    assert handler.tool_calls[0]["outcome"] == "done"


@pytest.mark.asyncio
@pytest.mark.parametrize("search", _SEARCHES)
async def test_a_fenced_search_keeps_its_verdict_end_to_end(isolated_db, workspace, monkeypatch, search):
    """A fence that leaves a folder out appends its notice; the result still says it succeeded."""
    from core import step_handler
    from tools import project_fence

    private = workspace / "projects" / "Private"
    private.mkdir(parents=True)
    (private / "secret.txt").write_text("disk full at 11:40\n", encoding="utf-8")
    monkeypatch.setattr(project_fence, "fence_for_thread", lambda thread_id: Fence((FencedRoot(private),), thread_id))

    async def run_job(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(step_handler, "run_in_db", run_job)
    params = {"pattern": "disk full at|build", "output_mode": "files"}
    handler = _native_step("grep", params)
    result = await _call(workspace, monkeypatch, "grep", params, search=search)

    _succeeded(result)
    assert "secret.txt" not in result
    assert result.endswith(NOTICE)
    portable = await handler.handle("tool_complete", {"id": _CALL_ID, "name": "grep", "result": result})

    metadata = _stored_metadata()
    assert metadata.get("is_error") is not True
    assert metadata.get("is_error_from_tool") is True
    assert portable.is_error is False
