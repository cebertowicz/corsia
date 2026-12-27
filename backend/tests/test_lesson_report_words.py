"""What the ``lesson_report`` tool returns for Local only projects and chats.

The real tool and report over the scene of ``test_conductor_api_measurement_words``: the sealed chat's
lesson, in its project's folder, and the plain chat's. Every text of the first contains SEALED or
``sealed-lesson``.
"""
from __future__ import annotations

import json

import pytest

from infra.project_fence import WITHHELD_LOCAL_ONLY, WITHHELD_LOCAL_ONLY_CHAT
from tests.test_conductor_api_measurement_words import (
    LESSON, _installed, _mark, _read_once, _sealed, measured,  # noqa: F401 - fixture
)
from tests.test_conductor_api_words import _cloud_off, _shape, scene, workspace  # noqa: F401 - fixtures
from tools.lesson_report import LessonReportTool

pytestmark = pytest.mark.usefixtures("signed_in_defaults")

#: The scopes that reach another chat's lessons, and one opened lesson.
CALLS = {
    "all": {"scope": "all"},
    "project": {"scope": "project", "project": "beta"},
    "agent": {"scope": "agent", "project": "beta", "agent": "sealed"},
    "opened": {"scope": "all", "lesson_id": LESSON},
}
#: The workspace's lead, another project's lead, and a chat that leads nothing.
READERS = ("agent", "alpha-lead", "plain")


async def _report(scene, reader, **call):  # noqa: F811
    text = str(await LessonReportTool(scene["root"]).execute(_thread_id=reader, **call))
    answer = json.loads(text)
    assert "error" not in answer, text
    return answer


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("reader", READERS)
@pytest.mark.asyncio
async def test_a_local_only_projects_lessons_are_withheld(measured, reader, call):  # noqa: F811
    before = await _report(measured, reader, **CALLS[call])
    assert _sealed(before)
    _cloud_off(measured["db"])
    after = await _report(measured, reader, **CALLS[call])
    assert not _sealed(after) and WITHHELD_LOCAL_ONLY in json.dumps(after)
    assert _shape(after) == _shape(before)


@pytest.mark.parametrize("call", CALLS)
@pytest.mark.parametrize("reader", READERS)
@pytest.mark.asyncio
async def test_a_marked_chats_lessons_are_withheld_from_a_cloud_reader_only(
    measured, reader, call, monkeypatch,  # noqa: F811
):
    from infra import local_only

    _mark(measured["db"])
    after = await _report(measured, reader, **CALLS[call])
    text = json.dumps(after)
    assert not _sealed(after) and WITHHELD_LOCAL_ONLY_CHAT in text and WITHHELD_LOCAL_ONLY not in text
    monkeypatch.setattr(local_only, "_is_cloud", lambda selector, *, db: False)
    readable = await _report(measured, reader, **CALLS[call])
    assert _sealed(readable) and _shape(readable) == _shape(after)


@pytest.mark.asyncio
async def test_a_chat_reads_its_own_lessons(measured):  # noqa: F811
    before = await _report(measured, "sealed")
    assert _sealed(before)
    _cloud_off(measured["db"])
    _mark(measured["db"])
    assert await _report(measured, "sealed") == before


@pytest.mark.asyncio
async def test_a_readable_chats_lesson_stays(measured):  # noqa: F811
    before = await _report(measured, "agent", scope="all")
    _cloud_off(measured["db"])
    after = await _report(measured, "agent", scope="all")
    plain = LESSON.replace("5", "6")
    assert [row for row in after["rows"] if row["id"] == plain] == [row for row in before["rows"] if row["id"] == plain]
    assert len(after["rows"]) == len(before["rows"]) == 2


@pytest.mark.parametrize("deleted", [False, True])
@pytest.mark.parametrize("reader", READERS)
@pytest.mark.asyncio
async def test_an_earlier_version_is_withheld_with_the_file_it_came_from(measured, reader, deleted):  # noqa: F811
    """Listed and opened: no current file matches it, and no chat is recorded as its owner."""
    path = measured["root"] / "projects" / "beta" / "skills" / "sealed-lesson" / "SKILL.md"
    _installed(measured["db"], "plain", "a" * 64, path)
    if deleted:
        path.unlink()
    listed, opened = {"scope": "all"}, {"scope": "all", "lesson_id": LESSON, "version": "a" * 64}
    assert _sealed((await _report(measured, reader, **opened))["detail"])
    _cloud_off(measured["db"])
    rows = [row for row in (await _report(measured, reader, **listed))["rows"] if row["version"] == "a" * 64]
    detail = (await _report(measured, reader, **opened))["detail"]
    assert [row["id"] for row in [*rows, detail]] == [WITHHELD_LOCAL_ONLY] * 2 and not _sealed([rows, detail])


@pytest.mark.parametrize("reader", READERS)
@pytest.mark.asyncio
async def test_a_version_known_from_a_read_goes_by_its_files_chat(measured, monkeypatch, reader):  # noqa: F811
    """The one record of it is a readable chat's read of a file, gone since, in the marked chat's folder."""
    path = measured["root"] / ".threads" / "sealed" / "skills" / "sealed-lesson" / "SKILL.md"
    version = _read_once(measured, monkeypatch, path)
    opened = {"scope": "all", "lesson_id": LESSON, "version": version}
    assert _sealed((await _report(measured, reader, **opened))["detail"])
    _mark(measured["db"])
    rows = [row for row in (await _report(measured, reader, scope="all"))["rows"] if row["version"] == version]
    detail = (await _report(measured, reader, **opened))["detail"]
    assert [row["id"] for row in [*rows, detail]] == [WITHHELD_LOCAL_ONLY_CHAT] * 2 and not _sealed([rows, detail])


@pytest.mark.asyncio
async def test_a_page_of_unidentified_reads_names_no_withheld_file(measured, monkeypatch):  # noqa: F811
    """This page lists file reads where the others list lessons."""
    from tools import lesson_report

    _cloud_off(measured["db"])
    paths = [str(measured["root"] / "projects" / slug / "skills" / name / "SKILL.md")
             for slug, name in (("beta", "SEALED"), ("alpha", "a"))]
    rows = [{"thread_id": "plain", "id": None, "version": None, "kind": "guidance", "path": path} for path in paths]

    async def page(**_kwargs):
        return {"rows": rows, "coverage": {}, "next_cursor": None}

    monkeypatch.setattr(lesson_report, "report_for_tool", page)
    after = await _report(measured, "agent", evidence="unidentified_reads")
    assert [row["path"] for row in after["rows"]] == [WITHHELD_LOCAL_ONLY, paths[1]]
