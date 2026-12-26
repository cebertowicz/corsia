"""The app searches with the ripgrep it ships, by full path; other installs use the one on the PATH."""
from __future__ import annotations

import shutil

import pytest

import tools.grep as grep_module
from memory import knowledge_base
from tools import ripgrep_program as program_module, sandbox_config
from tools.grep import GrepTool

needs_ripgrep = pytest.mark.skipif(shutil.which("rg") is None, reason="runs the real ripgrep")


@pytest.fixture
def path_rg_calls(tmp_path, monkeypatch):
    """An ``rg`` found first on the PATH that records that it ran."""
    calls = tmp_path / "path-rg-calls"
    folder = tmp_path / "path-first"
    folder.mkdir()
    (folder / "rg").write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\n', encoding="utf-8")
    (folder / "rg").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
    return calls


@pytest.fixture
def app(tmp_path, monkeypatch):
    """An app bundle without a ripgrep yet; returns where its copy belongs."""
    bundle = tmp_path / "CORSIA.app"
    program = bundle / "Contents" / "Resources" / "libexec" / "rg"
    program.parent.mkdir(parents=True)
    monkeypatch.setattr(program_module, "app_bundle_root", lambda: bundle)
    return program


@pytest.fixture
def shipped(app):
    """The app with the real ripgrep as its copy; ask for it before ``path_rg_calls``."""
    shutil.copy(shutil.which("rg"), app)
    return app


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    folder = tmp_path / "ws"
    folder.mkdir()
    (folder / "note.txt").write_text("the needle\n", encoding="utf-8")
    monkeypatch.setattr(sandbox_config, "WORKSPACE", folder)
    monkeypatch.setattr(sandbox_config, "_STATIC_ALLOWED_RW", [folder])
    return folder


@pytest.fixture
def entries(tmp_path, monkeypatch):
    monkeypatch.setattr(knowledge_base, "KB_ROOT", tmp_path / "kb")
    knowledge_base.write_entry("Budget", "The cost (2026) is $5 per seat. What now? Ask [legal].", "facts")
    (tmp_path / "kb" / "README.md").write_text("The cost (2026) is explained here.\n", encoding="utf-8")


def test_a_source_install_uses_the_ripgrep_on_the_path(monkeypatch):
    monkeypatch.setattr(program_module, "app_bundle_root", lambda: None)

    assert program_module.ripgrep_program() == "rg"


def test_the_app_names_its_own_copy_by_full_path(app):
    app.write_text("", encoding="utf-8")

    assert program_module.ripgrep_program() == str(app)
    assert program_module.has_ripgrep()


@needs_ripgrep
async def test_the_apps_searches_run_its_own_copy(
    shipped, path_rg_calls, workspace, entries, tmp_path, monkeypatch,
):
    monkeypatch.setattr(grep_module, "_RG_AVAILABLE", True)

    found = await GrepTool(workspace=workspace).execute(pattern="needle")

    assert found == "note.txt"
    assert [e["title"] for e in knowledge_base._search_ripgrep("cost", knowledge_base._search_root(None, None), 10, None)] == ["Budget"]
    assert not path_rg_calls.exists()


async def test_an_app_without_its_copy_never_starts_the_one_on_the_path(app, path_rg_calls, workspace, entries, monkeypatch):
    assert not program_module.has_ripgrep()
    assert [e["title"] for e in knowledge_base.search_entries("cost")] == ["Budget"]

    # The copy can also go missing while the server runs: the search says so.
    monkeypatch.setattr(grep_module, "_RG_AVAILABLE", True)
    found = await GrepTool(workspace=workspace).execute(pattern="needle")

    assert "the app's own ripgrep is missing" in found
    assert not path_rg_calls.exists()


@pytest.fixture(params=["_search_ripgrep", "_search_python"])
def titles(request, entries):
    """The titles each of the two knowledge searches finds."""
    if request.param == "_search_ripgrep" and shutil.which("rg") is None:
        pytest.skip("runs the real ripgrep")
    search = getattr(knowledge_base, request.param)
    return lambda query: [e["title"] for e in search(query, knowledge_base._search_root(None, None), 10, None)]


@pytest.mark.parametrize("query", ["cost (2026)", "$5 per seat", "now? Ask", "[legal]", "COST"])
def test_knowledge_search_reads_its_query_as_text(titles, query):
    assert titles(query) == ["Budget"]


def test_knowledge_search_finds_an_entry_by_its_tag(titles):
    knowledge_base.write_entry("Clock", "Give times in Pacific.", "preferences", tags=["timezone"])

    assert titles("timezone") == ["Clock"]


@pytest.mark.parametrize("ignored", ["facts/", "kb/**"])
def test_knowledge_search_finds_an_entry_git_ignores(titles, tmp_path, ignored):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".gitignore").write_text(f"{ignored}\n", encoding="utf-8")

    assert titles("cost") == ["Budget"]
