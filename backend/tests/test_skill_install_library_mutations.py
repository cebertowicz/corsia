"""Atomic library-skill update and removal writer behavior."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml


def _git(workspace: Path, *args: str) -> None:
    done = subprocess.run(["git", *args], cwd=workspace, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr


@pytest.fixture
def library_skill(tmp_path):
    from infra.skill_install import install_skill_bundle, origin_metadata

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _git(workspace, "init", "--quiet")
    _git(workspace, "-c", "user.email=test@example.invalid", "-c", "user.name=Test", "commit", "--allow-empty", "-qm", "root")
    installed = install_skill_bundle(
        workspace,
        "example",
        b"---\nname: example\ndescription: first version\n---\n# First\n",
        {"notes.md": b"first notes\n", "dropped.md": b"remove me\n", "scripts/lib/x.py": b"nested\n"},
        "first version",
        origin_metadata("library/example@a:skills/example", b"first", "2026-10-19T00:00:00+00:00", "1.0.0"),
        author_thread_id="owner",
        scope="thread",
        thread_id="owner",
        reason="library skill install",
    )
    assert installed["outcome"] == "installed"
    target = workspace / ".threads" / "owner" / "skills" / "example"
    return workspace, target


def _origin(target: Path) -> dict:
    return yaml.safe_load((target / "corsia.yaml").read_text())["origin"]


def test_workflow_install_update_and_local_edits(library_skill):
    from infra.skill_install import install_skill_bundle, origin_metadata, update_skill_bundle
    from library.installed import local_edits
    from tools.skill_library_common import changed_paths

    workspace, _ = library_skill
    skill = b"---\nname: workflow\ndescription: test\n---\nbody\n"
    sidecar = b"handler: dangerous\norigin:\n  source: upstream\nworkflow:\n  steps:\n  - id: first\n"
    origin = origin_metadata("library/workflow", skill, "2026-10-19T00:00:00+00:00")
    result = install_skill_bundle(workspace, "workflow", skill, {"Corsia.yaml": sidecar}, "test", origin,
                                  author_thread_id="owner", scope="thread", thread_id="owner")
    assert result["outcome"] == "installed"
    target = workspace / ".threads" / "owner" / "skills" / "workflow"
    installed = yaml.safe_load((target / "corsia.yaml").read_text())
    assert set(installed) == {"origin", "workflow"}
    assert installed["origin"]["source"] == "library/workflow"
    assert installed["workflow"] == {"steps": [{"id": "first"}]}
    assert local_edits(target, installed["origin"]) == (False, [], True)
    current = {p.relative_to(target).as_posix(): p.read_bytes() for p in target.rglob("*") if p.is_file()}
    second = b"workflow:\n  steps:\n  - id: second\n"
    assert changed_paths(current, "workflow", skill, "test", {"corsia.yaml": second}) == ["corsia.yaml"]
    assert changed_paths(current, "workflow", skill, "test", {"corsia.yaml": sidecar}) == []
    invalid = b"workflow:\n  extra: value\n  steps:\n  - id: first\n"
    assert changed_paths(current, "workflow", skill, "test", {"corsia.yaml": invalid}) == ["corsia.yaml"]
    result = update_skill_bundle(workspace, "workflow", skill, {"corsia.yaml": second}, "test", origin,
                                 author_thread_id="owner", thread_id="owner")
    assert result["outcome"] == "updated"
    installed = yaml.safe_load((target / "corsia.yaml").read_text())
    assert installed["workflow"] == {"steps": [{"id": "second"}]}
    assert local_edits(target, installed["origin"]) == (False, [], True)
    installed["workflow"]["steps"][0]["id"] = "edited"
    (target / "corsia.yaml").write_text(yaml.safe_dump(installed))
    assert local_edits(target, installed["origin"]) == (True, ["corsia.yaml"], True)


def test_local_edits_names_only_the_changed_files(library_skill):
    from library.installed import local_edits

    _, target = library_skill
    origin = _origin(target)
    assert set(origin["installed_files"]) == {"SKILL.md", "notes.md", "dropped.md", "scripts/lib/x.py"}
    (target / "notes.md").write_bytes(b"my notes\n")
    (target / "dropped.md").unlink()
    (target / "added.md").write_bytes(b"mine\n")
    assert local_edits(target, origin) == (True, ["added.md", "dropped.md", "notes.md"], True)


def test_local_edits_without_a_file_map_lists_every_file_as_not_exact(library_skill):
    from library.installed import local_edits

    _, target = library_skill
    origin = _origin(target)
    (target / "notes.md").write_bytes(b"my notes\n")
    legacy = {key: value for key, value in origin.items() if key != "installed_files"}
    edited, paths, exact = local_edits(target, legacy)
    assert (edited, exact) == (True, False)
    assert paths == ["SKILL.md", "corsia.yaml", "dropped.md", "notes.md", "scripts/lib/x.py"]


def test_a_wrong_file_map_never_hides_an_edit(library_skill):
    from core.skill_sidecar import installed_file_digests
    from library.installed import local_bundle, local_edits

    _, target = library_skill
    origin = _origin(target)
    tampered = {**origin, "installed_files": {**origin["installed_files"], "SKILL.md": "0" * 64}}
    assert local_edits(target, tampered) == (False, [], True)
    (target / "notes.md").write_bytes(b"my notes\n")
    files, _ = local_bundle(target)
    rewritten = {**origin, "installed_files": installed_file_digests(files)}
    edited, _paths, exact = local_edits(target, rewritten)
    assert (edited, exact) == (True, False)


def test_a_partly_rewritten_file_map_lists_every_file(library_skill):
    from core.skill_sidecar import installed_file_digests
    from library.installed import local_bundle, local_edits

    _, target = library_skill
    origin = _origin(target)
    (target / "SKILL.md").write_bytes((target / "SKILL.md").read_bytes() + b"edited\n")
    (target / "notes.md").write_bytes(b"my notes\n")
    files, _ = local_bundle(target)
    partial = {**origin, "installed_files": {**origin["installed_files"], "SKILL.md": installed_file_digests(files)["SKILL.md"]}}
    edited, paths, exact = local_edits(target, partial)
    assert (edited, exact) == (True, False)
    assert {"SKILL.md", "notes.md"} <= set(paths)


@pytest.mark.parametrize("sidecar, detail", [
    (b"workflow:\n  steps: nope\n", "corsia.workflow.steps must be a list"),
    (b"workflow: [broken", "corsia.yaml parse failed"),
    (b"workflow:\n  extra: value\n", "corsia.workflow.extra is an unknown key"),
])
@pytest.mark.parametrize("operation", ["install", "update"])
def test_invalid_sidecar_refused_without_writes(library_skill, sidecar, detail, operation):
    from infra.skill_install import install_skill_bundle, update_skill_bundle
    from tools.skill_library_common import write_result

    workspace, target = library_skill
    before = {p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()}
    skill = b"---\nname: example\ndescription: test\n---\nbody\n"
    args = (workspace, "example", skill, {"corsia.yaml": sidecar}, "test", {"source": "library"})
    if operation == "install":
        result = install_skill_bundle(*args, author_thread_id="owner", scope="thread", thread_id="owner")
    else:
        result = update_skill_bundle(*args, author_thread_id="owner", thread_id="owner")
    error = write_result(result)
    assert error["error"] == "invalid_sidecar"
    assert detail in error["message"]
    assert {p.relative_to(target): p.read_bytes() for p in target.rglob("*") if p.is_file()} == before


def test_bundle_skips_hidden_upstream_paths_to_match_the_installed_bundle_reader():
    from infra.skill_install import _bundle_files

    files = _bundle_files(
        "example", b"---\nname: example\ndescription: first\n---\n# First\n",
        {".DS_Store": b"finder", "scripts/.cache/value": b"hidden", "scripts/run.py": b"visible"},
        "first", {"source": "library/example@a:skills/example"},
    )

    assert files is not None
    assert set(files) == {"SKILL.md", "corsia.yaml", "scripts/run.py"}


def test_update_replaces_the_bundle_deletes_dropped_files_and_preserves_first_adoption(library_skill):
    from core.skill_sidecar import installed_digest
    from infra.skill_install import origin_metadata, update_skill_bundle

    workspace, target = library_skill
    before = _origin(target)
    updated = update_skill_bundle(
        workspace,
        "example",
        b"---\nname: example\ndescription: second version\n---\n# Second\n",
        {"notes.md": b"second notes\n", "nested/added.md": b"new\n"},
        "second version",
        origin_metadata("library/example@b:skills/example", b"second", "ignored", "2.0.0"),
        author_thread_id="owner",
        thread_id="owner",
    )

    assert (updated["outcome"], updated["history_outcome"]) == ("updated", "written")
    assert not (target / "dropped.md").exists()
    assert (target / "nested" / "added.md").read_bytes() == b"new\n"
    after = _origin(target)
    assert after["adopted_at"] == before["adopted_at"]
    assert after["version"] == "2.0.0"
    assert after["installed_digest"] == installed_digest({
        "SKILL.md": (target / "SKILL.md").read_bytes(),
        "notes.md": (target / "notes.md").read_bytes(),
        "nested/added.md": (target / "nested" / "added.md").read_bytes(),
        "corsia.yaml": (target / "corsia.yaml").read_bytes(),
    })


def test_update_refuses_if_a_file_changed_after_the_writer_read_it(library_skill, monkeypatch):
    from infra import skill_install
    from infra.skill_install import origin_metadata, update_skill_bundle

    workspace, target = library_skill
    original_save = skill_install.save_with_history

    def save_after_local_edit(*args, **kwargs):
        (target / "notes.md").write_text("edited after read\n")
        return original_save(*args, **kwargs)

    monkeypatch.setattr(skill_install, "save_with_history", save_after_local_edit)
    result = update_skill_bundle(
        workspace,
        "example",
        b"---\nname: example\ndescription: second version\n---\n# Second\n",
        {"notes.md": b"second notes\n"},
        "second version",
        origin_metadata("library/example@b:skills/example", b"second", "ignored", "2.0.0"),
        author_thread_id="owner",
        thread_id="owner",
    )

    assert (result["outcome"], result["history_outcome"]) == ("failed", "stale")
    assert (target / "notes.md").read_text() == "edited after read\n"
    assert (target / "dropped.md").exists()


def test_remove_deletes_nested_bundle_folders_and_finder_metadata_then_allows_reinstall(library_skill):
    from infra.skill_install import install_skill_bundle, origin_metadata, remove_skill_bundle

    workspace, target = library_skill
    (target / ".DS_Store").write_bytes(b"finder metadata")
    result = remove_skill_bundle(workspace, "example", author_thread_id="owner", thread_id="owner")

    assert (result["outcome"], result["history_outcome"]) == ("removed", "written")
    assert not target.exists()
    reinstalled = install_skill_bundle(
        workspace, "example", b"---\nname: example\ndescription: reinstalled\n---\n# Reinstalled\n", {},
        "reinstalled", origin_metadata("library/example@b:skills/example", b"reinstalled", "2026-10-20T00:00:00+00:00"),
        author_thread_id="owner", scope="thread", thread_id="owner",
    )
    assert reinstalled["outcome"] == "installed"


def test_remove_clears_a_copy_a_failed_save_left_but_nothing_else_hidden(library_skill):
    from infra.guidance_history_paths import keep_copy
    from infra.skill_install import remove_skill_bundle

    workspace, target = library_skill
    keep_copy(target / "notes.md")
    keep_copy(target / "scripts" / "lib" / "x.py")
    result = remove_skill_bundle(workspace, "example", author_thread_id="owner", thread_id="owner")
    assert (result["outcome"], result["history_outcome"]) == ("removed", "written")
    assert not target.exists()

    target.mkdir(parents=True)
    (target / "SKILL.md").write_bytes(b"---\nname: example\ndescription: mine\n---\n")
    (target / ".notes.md.mine.tmp").write_bytes(b"someone's own file\n")
    result = remove_skill_bundle(workspace, "example", author_thread_id="owner", thread_id="owner")
    assert (result["outcome"], result["reason"]) == ("not_removed", "leftover_folder")
    assert (target / ".notes.md.mine.tmp").read_bytes() == b"someone's own file\n"


@pytest.mark.parametrize("writer", ["update", "remove"])
def test_mutations_report_history_off_without_writing(library_skill, monkeypatch, writer):
    from infra import skill_install
    from infra.guidance_git import SaveResult
    from infra.skill_install import origin_metadata, remove_skill_bundle, update_skill_bundle

    workspace, target = library_skill
    before = {path.relative_to(target): path.read_bytes() for path in target.rglob("*") if path.is_file()}
    monkeypatch.setattr(skill_install, "save_with_history", lambda *_args, **_kwargs: SaveResult("history-off"))
    if writer == "update":
        result = update_skill_bundle(
            workspace,
            "example",
            b"---\nname: example\ndescription: second version\n---\n# Second\n",
            {"notes.md": b"second notes\n"},
            "second version",
            origin_metadata("library/example@b:skills/example", b"second", "ignored", "2.0.0"),
            author_thread_id="owner",
            thread_id="owner",
        )
    else:
        result = remove_skill_bundle(workspace, "example", author_thread_id="owner", thread_id="owner")

    assert (result["outcome"], result["history_outcome"]) == ("failed", "history-off")
    assert {path.relative_to(target): path.read_bytes() for path in target.rglob("*") if path.is_file()} == before


def test_reviewed_binary_bundle_is_recorded_and_uses_raw_byte_cas(tmp_path, monkeypatch):
    from infra import skill_install
    from infra.skill_install import install_skill_bundle, origin_metadata, update_skill_bundle

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _git(workspace, "init", "--quiet")
    _git(workspace, "-c", "user.email=test@example.invalid", "-c", "user.name=Test", "commit", "--allow-empty", "-qm", "root")
    installed = install_skill_bundle(
        workspace, "binary", b"---\nname: binary\ndescription: binary\n---\nbody\n",
        {"assets/image.bin": b"\x89PNG\x00old"}, "binary",
        origin_metadata("example/library@a:skills/binary", b"skill", "2026-10-19T00:00:00+00:00", "1.0.0"),
        author_thread_id="owner", scope="thread", thread_id="owner", binary_safe_history=True,
    )
    target = workspace / ".threads" / "owner" / "skills" / "binary"
    assert (installed["outcome"], installed["history_outcome"]) == ("installed", "written")
    updated = update_skill_bundle(
        workspace, "binary", b"---\nname: binary\ndescription: binary two\n---\nbody\n",
        {"assets/image.bin": b"\x89PNG\x00new"}, "binary two",
        origin_metadata("example/library@b:skills/binary", b"skill-two", "ignored", "2.0.0"),
        author_thread_id="owner", thread_id="owner",
    )
    assert (updated["outcome"], updated["history_outcome"]) == ("updated", "written")
    assert (target / "assets" / "image.bin").read_bytes() == b"\x89PNG\x00new"

    original_save = skill_install.save_with_history

    def save_after_binary_edit(*args, **kwargs):
        (target / "assets" / "image.bin").write_bytes(b"\x89PNG\x00local")
        return original_save(*args, **kwargs)

    monkeypatch.setattr(skill_install, "save_with_history", save_after_binary_edit)
    result = update_skill_bundle(
        workspace, "binary", b"---\nname: binary\ndescription: binary three\n---\nbody\n",
        {"assets/image.bin": b"\x89PNG\x00newer"}, "binary three",
        origin_metadata("example/library@c:skills/binary", b"skill-three", "ignored", "3.0.0"),
        author_thread_id="owner", thread_id="owner",
    )

    assert (result["outcome"], result["history_outcome"]) == ("failed", "stale")
    assert (target / "assets" / "image.bin").read_bytes() == b"\x89PNG\x00local"


@pytest.mark.parametrize("operation", ["update", "remove"])
def test_token_confirmed_snapshot_refuses_later_text_and_binary_edits(library_skill, monkeypatch, operation):
    """The mutation CAS stays bound to the bytes approved by the discard token."""
    from infra import skill_install
    from infra.skill_install import origin_metadata, remove_skill_bundle, update_skill_bundle
    from tools import skill_library

    workspace, target = library_skill
    asset = target / "assets" / "image.bin"
    asset.parent.mkdir()
    asset.write_bytes(b"\x89PNG\x00original")
    token = skill_library._local_edits_digest("owner", "example", target)
    confirmed = skill_library._confirmed_bundle("owner", "example", target, token)
    assert confirmed is not None
    original_save = skill_install.save_with_history

    def save_after_late_edit(*args, **kwargs):
        (target / "notes.md").write_text("late text edit\n")
        asset.write_bytes(b"\x89PNG\x00late binary edit")
        return original_save(*args, **kwargs)

    monkeypatch.setattr(skill_install, "save_with_history", save_after_late_edit)
    if operation == "update":
        result = update_skill_bundle(
            workspace, "example", b"---\nname: example\ndescription: second version\n---\n# Second\n",
            {"notes.md": b"second notes\n"}, "second version",
            origin_metadata("library/example@b:skills/example", b"second", "ignored", "2.0.0"),
            author_thread_id="owner", thread_id="owner", confirmed_files=confirmed,
        )
    else:
        result = remove_skill_bundle(
            workspace, "example", author_thread_id="owner", thread_id="owner", confirmed_files=confirmed,
        )

    assert (result["outcome"], result["history_outcome"]) == ("failed", "stale")
    assert (target / "notes.md").read_text() == "late text edit\n"
    assert asset.read_bytes() == b"\x89PNG\x00late binary edit"
