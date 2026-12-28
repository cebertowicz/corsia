"""A rebuilt chat goes in the folder Claude Code itself uses for the working folder.

The expected names are written out from what Claude Code 2.1.358 made, never computed here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from subagents.cc_transcript_store import (
    _transcript_path_for_cwd,
    reconstruct_cc_transcript_from_corsia,
)
from tests.test_cc_prepared_context import _projection

SESSION_ID = "33333333-3333-4333-8333-333333333333"
LONG = "/private/tmp/ccf-vmk973fq/" + "x" * 120 + "/" + "y.z" * 40
LONG_NAME = "-private-tmp-ccf-vmk973fq-" + "x" * 120 + "-" + "y-z" * 17 + "y--7yec3e"


def _folder(working_dir: str, root: Path) -> str:
    path = Path(_transcript_path_for_cwd(
        claude_dir=str(root), working_dir=working_dir, cc_session_id=SESSION_ID))
    assert path.name == f"{SESSION_ID}.jsonl"
    assert path.parent.parent == root / "projects"
    return path.parent.name


@pytest.mark.parametrize(("working_dir", "name"), [
    ("/private/tmp/ccf-e5whl48z/plain", "-private-tmp-ccf-e5whl48z-plain"),
    ("/private/tmp/ccf-2azlxpwj/a.b_c d", "-private-tmp-ccf-2azlxpwj-a-b-c-d"),
    # One "-" for the accent, one for the space, two for the emoji.
    ("/private/tmp/ccf-06gtwty1/caf\u00e9 \U0001f600", "-private-tmp-ccf-06gtwty1-caf----"),
    # The same accents typed as a letter and a mark.
    ("/private/tmp/ccn-dpr7aip7/c3/re\u0301sume\u0301", "-private-tmp-ccn-dpr7aip7-c3-r-sum-"),
    (LONG, LONG_NAME),
], ids=["plain", "dot-underscore-space", "accent-emoji", "split-accent", "long"])
def test_folder_name_is_the_one_claude_code_makes(working_dir, name, tmp_path):
    assert _folder(working_dir, tmp_path.resolve()) == name


def test_a_name_is_shortened_only_past_200_characters(tmp_path):
    root = tmp_path.resolve()
    assert _folder("/" + "a" * 199, root) == "-" + "a" * 199
    shortened = _folder("/" + "a" * 200, root)
    assert shortened.startswith("-" + "a" * 199 + "-")
    assert shortened != _folder("/" + "a" * 201, root)


def test_a_linked_working_folder_uses_the_folder_it_points_to(tmp_path):
    root = tmp_path.resolve()
    (root / "real").mkdir()
    (root / "link").symlink_to(root / "real")
    assert _folder(str(root / "link"), root) == _folder(str(root / "real"), root)
    assert _folder(str(root / "link"), root).endswith("-real")


def test_a_chat_in_a_very_long_folder_path_is_rebuilt(tmp_path):
    """Its unshortened name is longer than a disk allows for one folder."""
    working_dir = str(tmp_path / ("x" * 150) / ("y" * 150))
    path = _transcript_path_for_cwd(
        claude_dir=str(tmp_path / "claude"), working_dir=working_dir, cc_session_id=SESSION_ID)
    rebuilt = reconstruct_cc_transcript_from_corsia(
        projection=_projection(("u", 1, "user", "hello"), ("a", 2, "assistant", "hi")),
        cc_session_id=SESSION_ID, path=path, working_dir=working_dir,
        destination_provider="anthropic", destination_effective_model="claude-sonnet-4-6",
    )
    rows = [json.loads(line) for line in Path(rebuilt.path).read_text().splitlines()]
    assert rebuilt.path == path
    assert [row["type"] for row in rows] == ["user", "assistant"]
    assert {row["cwd"] for row in rows} == {working_dir}
