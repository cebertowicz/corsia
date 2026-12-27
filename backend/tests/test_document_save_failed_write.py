"""A document save whose disk write fails is refused, and the file is as it was."""

from __future__ import annotations

import errno
import hashlib
import logging
import os
from pathlib import Path
import stat
from urllib.parse import urlencode
import uuid

import pytest

from auth_fixtures import OWNER_TOKEN
from doceditor.document_file_write import write_plain
from doceditor.document_save_errors import CREATE_FAILED_MESSAGE, WRITE_FAILED_MESSAGE, DocumentSaveError
from registry import durable_write_preconditions, service

_AUTH = "?" + urlencode({"token": OWNER_TOKEN})
BASE = "# Plan\n\nThe budget is due Friday.\n"
TYPED = "# Plan\n\nTYPED-TEXT\n\nThe budget is due Friday.\n"


@pytest.fixture
def documents(integration_client, integration_workspace):
    """A project folder whose files are saved plainly, not as shared documents, and the project's id."""
    name = f"Failed Save {uuid.uuid4().hex[:8]}"
    created = integration_client.post("/api/projects" + _AUTH, json={"name": name})
    assert created.status_code == 200, created.text
    folder = integration_workspace / "projects" / name.lower().replace(" ", "-") / "notes"
    folder.mkdir(parents=True)
    return folder, created.json()["project"]["id"]


class _Disk:
    """Runs out of room halfway through writing the typed text, whichever call writes it."""

    def __init__(self) -> None:
        self._patch = pytest.MonkeyPatch()

    def fill(self) -> None:
        real_write = os.write

        def write(fd, data):
            raw = bytes(data)
            if b"TYPED-TEXT" not in raw:
                return real_write(fd, data)
            real_write(fd, raw[: len(raw) // 2])
            raise OSError(errno.ENOSPC, "No space left on device")

        def write_text(path, text, *args, **kwargs):
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text[: len(text) // 2])
            raise OSError(errno.ENOSPC, "No space left on device")

        self._patch.setattr(os, "write", write)
        self._patch.setattr(Path, "write_text", write_text)

    def free(self) -> None:
        self._patch.undo()


@pytest.fixture
def disk():
    disk = _Disk()
    yield disk
    disk.free()


def _save(client, path, project_id, text=TYPED, **extra):
    return client.put("/api/files/content" + _AUTH, json={
        "path": str(path), "text": text, "project_id": project_id, **extra})


def _refused(response, message):
    assert response.status_code == 503, response.text
    assert message in response.text


def _places(client, url):
    return [(c["id"], c["from_off"], c["to_off"], c["anchor_text"]) for c in client.get(url).json()["comments"]]


def test_a_failed_save_keeps_the_text_the_comments_and_the_record(integration_client, documents, disk):
    folder, project_id = documents
    path = folder / "plan.md"
    path.write_text(BASE, encoding="utf-8")
    registered = integration_client.post("/api/files/register" + _AUTH, json={"path": str(path), "project_id": project_id})
    assert registered.status_code == 200, registered.text
    comments_url = f"/api/artifacts/{registered.json()['artifact']['id']}/comments" + _AUTH
    start = BASE.index("budget")
    commented = integration_client.post(comments_url, json={
        "body": "Which one?", "from_off": start, "to_off": start + 6, "anchor_text": "budget",
        "delivery_policy": "immediate"})
    assert commented.status_code == 200, commented.text
    places = _places(integration_client, comments_url)
    assert places
    record = service.resolve_file_identity(str(path))
    files = sorted(p.name for p in folder.iterdir())
    disk.fill()

    _refused(_save(integration_client, path, project_id), WRITE_FAILED_MESSAGE)

    assert path.read_text(encoding="utf-8") == BASE
    assert sorted(p.name for p in folder.iterdir()) == files
    assert service.resolve_file_identity(str(path)) == record
    assert _places(integration_client, comments_url) == places


def test_the_next_try_saves_on_the_same_base(integration_client, documents, disk):
    folder, project_id = documents
    path = folder / "plan.md"
    path.write_text(BASE, encoding="utf-8")
    base = hashlib.sha256(BASE.encode()).hexdigest()
    disk.fill()
    _refused(_save(integration_client, path, project_id, expected_sha256=base), WRITE_FAILED_MESSAGE)
    disk.free()

    again = _save(integration_client, path, project_id, expected_sha256=base)

    assert again.status_code == 200, again.text
    assert path.read_text(encoding="utf-8") == TYPED


def test_a_failed_new_document_leaves_no_file(integration_client, documents, disk):
    folder, project_id = documents
    path = folder / "new.md"
    disk.fill()

    _refused(_save(integration_client, path, project_id, create=True), CREATE_FAILED_MESSAGE)

    assert list(folder.iterdir()) == []
    assert service.resolve_file_identity(str(path)) is None


def test_a_save_keeps_the_files_permissions_and_a_new_file_gets_the_usual_ones(integration_client, documents):
    folder, project_id = documents
    kept, new = folder / "plan.md", folder / "new.md"
    kept.write_text(BASE, encoding="utf-8")
    kept.chmod(0o640)
    previous = os.umask(0o022)
    try:
        saved = _save(integration_client, kept, project_id)
        created = _save(integration_client, new, project_id, create=True)
    finally:
        os.umask(previous)

    assert saved.status_code == created.status_code == 200, (saved.text, created.text)
    assert stat.S_IMODE(kept.stat().st_mode) == 0o640
    assert stat.S_IMODE(new.stat().st_mode) == 0o644


def test_a_file_with_two_names_still_saves_under_both(integration_client, documents):
    folder, project_id = documents
    path, other = folder / "plan.md", folder / "other.md"
    path.write_text(BASE, encoding="utf-8")
    os.link(path, other)

    saved = _save(integration_client, path, project_id, text="# Short\n")

    assert saved.status_code == 200, saved.text
    assert path.read_text(encoding="utf-8") == other.read_text(encoding="utf-8") == "# Short\n"
    assert path.samefile(other)


def test_a_writable_file_in_a_locked_folder_still_saves(integration_client, documents):
    folder, project_id = documents
    path = folder / "plan.md"
    path.write_text(BASE, encoding="utf-8")
    folder.chmod(0o555)
    try:
        saved = _save(integration_client, path, project_id, text="# Short\n")
    finally:
        folder.chmod(0o755)

    assert saved.status_code == 200, saved.text
    assert path.read_text(encoding="utf-8") == "# Short\n"


@pytest.mark.parametrize("exists", [True, False])
def test_a_document_with_the_longest_name_saves(integration_client, documents, exists):
    folder, project_id = documents
    path = folder / ("a" * 252 + ".md")
    if exists:
        path.write_text(BASE, encoding="utf-8")

    saved = _save(integration_client, path, project_id, text="# Short\n", create=not exists)

    assert saved.status_code == 200, saved.text
    assert path.read_text(encoding="utf-8") == "# Short\n"
    assert [entry.name for entry in folder.iterdir()] == [path.name]


def test_two_overlapping_saves_both_land_whole(tmp_path, monkeypatch):
    """Guidance saves can overlap, so one must not remove or publish the other's waiting text."""
    path = tmp_path / "plan.md"
    path.write_text(BASE, encoding="utf-8")
    replace = durable_write_preconditions.replace_if_expected
    seen = []

    def second_save_first(stage, target, prior_sha256):
        if not seen:
            seen.append(stage)
            write_plain(path, "# Second\n", create=False)
            seen.append(path.read_text(encoding="utf-8"))
        replace(stage, target, prior_sha256)

    monkeypatch.setattr(durable_write_preconditions, "replace_if_expected", second_save_first)

    write_plain(path, "# First\n", create=False)

    assert seen[1] == "# Second\n"
    assert path.read_text(encoding="utf-8") == "# First\n"
    assert [entry.name for entry in tmp_path.iterdir()] == [path.name]


def test_a_refused_write_logs_the_document_and_the_cause(tmp_path, caplog):
    path = tmp_path / "plan.md"
    path.write_text(BASE, encoding="utf-8")
    path.chmod(0o444)

    with pytest.raises(DocumentSaveError), caplog.at_level(logging.WARNING, "doceditor.document_file_write"):
        write_plain(path, TYPED, create=False)

    [record] = [r for r in caplog.records if r.name == "doceditor.document_file_write"]
    assert str(path) in record.getMessage()
    assert record.exc_info


def test_a_read_only_file_is_refused_and_not_replaced(integration_client, documents):
    folder, project_id = documents
    path = folder / "plan.md"
    path.write_text(BASE, encoding="utf-8")
    path.chmod(0o444)

    _refused(_save(integration_client, path, project_id), WRITE_FAILED_MESSAGE)

    assert path.read_text(encoding="utf-8") == BASE
    assert stat.S_IMODE(path.stat().st_mode) == 0o444
