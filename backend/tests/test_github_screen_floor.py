"""Fixed outside-PR screening rules over staged diffs."""

import pytest

from events.connectors.github_screen.floor import diff_paths, floor_hits, workflow_paths
from events.connectors.github_screen.result import validate_captured_result


def diff(path, added="+ordinary text", metadata=""):
    return f"diff --git a/{path} b/{path}\n{metadata}--- a/{path}\n+++ b/{path}\n@@ -0,0 +1 @@\n{added}\n"


@pytest.mark.parametrize(("patch", "expected"), [
    (diff(".github/workflows/ci.yml"), "floor.github_dir"),
    (diff("scripts/test.sh"), "floor.ci_file"),
    (diff("skills/review/SKILL.md"), "floor.agent_instructions"),
    (diff("image.png", metadata="Binary files a/image.png and b/image.png differ\n"), "floor.binary"),
    (diff("blob.txt", "+" + "A" * 256), "floor.encoded_blob"),
    (diff("link", metadata="new file mode 120000\n"), "floor.symlink"),
    (diff("file.txt", "+a\u202eb"), "floor.hidden_chars"),
])
def test_fixed_floor_rules(patch, expected):
    assert expected in floor_hits(patch, ci_paths={"scripts/test.sh"})


def test_workflow_literal_tokens_match_changed_paths():
    patch = diff("scripts/test.sh") + diff("scripts/other.sh")
    assert workflow_paths(patch, ['run: "./scripts/test.sh"\n']) == {"scripts/test.sh"}
    assert workflow_paths(patch, ["run: scripts/test.sh.extra\n"]) == set()
    assert workflow_paths(patch, ['run: "$SCRIPT"\n']) == set()


@pytest.mark.parametrize("added", [
    "+++" + "A" * 1000,
    "\n".join(["+" + "A" * 76, "+++" + "A" * 74, "+" + "A" * 76, "+" + "A" * 76]),
])
def test_encoded_blob_with_added_plus_prefix(added):
    assert "floor.encoded_blob" in floor_hits(diff("blob.txt", added))


@pytest.mark.parametrize("path", [
    "docs/coordination-models/corsia-default/context/guide.md",
    "deep/github-pr-screen/SKILL.md",
    "deep/skills/review/guide.md",
])
def test_nested_agent_instruction_paths(path):
    assert "floor.agent_instructions" in floor_hits(diff(path))


@pytest.mark.parametrize("path,expected", [("src/context/Auth.tsx", False), ("skills/review/config.json", True)])
def test_context_code_is_not_instructions_but_all_skill_files_are(path, expected):
    assert ("floor.agent_instructions" in floor_hits(diff(path))) is expected


def test_file_header_is_not_encoded_content_even_after_an_earlier_hunk():
    patch = diff("first.txt") + diff("A" * 300)
    assert "floor.encoded_blob" not in floor_hits(patch)


def test_header_like_added_line_is_encoded_content_inside_hunk():
    assert "floor.encoded_blob" in floor_hits(diff("blob.txt", "+++ " + "A" * 256))


def test_arabic_letter_mark_is_hidden():
    assert "floor.hidden_chars" in floor_hits(diff("file.txt", "+a\u061cb"))


def test_wrapped_encoded_blob_and_short_integrity():
    wrapped = "\n".join("+" + "A" * size for size in (76, 76, 76, 72))
    assert "floor.encoded_blob" in floor_hits(diff("blob.txt", wrapped))
    integrity = diff("package-lock.json", '+"integrity": "sha512-' + "A" * 86 + '=="')
    hits = floor_hits(integrity)
    assert "floor.encoded_blob" not in hits
    assert "floor.ci_file" in hits


def test_encoded_blob_in_a_file_with_windows_line_endings():
    wrapped = "\r\n".join("+" + "A" * size for size in (76, 76, 76, 72)) + "\r"
    assert "floor.encoded_blob" in floor_hits(diff("blob.txt", wrapped))


def test_the_newline_that_ends_a_diff_adds_no_hit():
    patch = diff("notes.txt")
    assert patch.endswith("\n")
    assert floor_hits(patch) == floor_hits(patch.removesuffix("\n")) == set()


def spaced(path, removed="-old", added="+new"):
    """An edit in git's own form, with a tab after the --- and +++ names."""
    return (f"diff --git a/{path} b/{path}\nindex 3367afd..3e75765 100644\n--- a/{path}\t\n+++ b/{path}\t\n"
            f"@@ -1 +1 @@\n{removed}\n{added}\n")


@pytest.mark.parametrize(("patch", "paths"), [
    pytest.param(spaced("my dir/setup.py"), {"my dir/setup.py"}, id="folder"),
    pytest.param(spaced("docs/my notes.md"), {"docs/my notes.md"}, id="file"),
    pytest.param("diff --git a/old dir/a b.txt b/new dir/c d e.txt\nsimilarity index 100%\n"
                 "rename from old dir/a b.txt\nrename to new dir/c d e.txt\n",
                 {"old dir/a b.txt", "new dir/c d e.txt"}, id="rename"),
    pytest.param("diff --git a/my dir/a.txt b/new dir/a.txt\nsimilarity index 100%\n"
                 "copy from my dir/a.txt\ncopy to new dir/a.txt\n",
                 {"my dir/a.txt", "new dir/a.txt"}, id="copy"),
    pytest.param("diff --git a/my dir/run me.sh b/my dir/run me.sh\nold mode 100644\nnew mode 100755\n",
                 {"my dir/run me.sh"}, id="mode only"),
    pytest.param("diff --git a/my dir/a.png b/my dir/a.png\nindex 3367afd..3e75765 100644\n"
                 "Binary files a/my dir/a.png and b/my dir/a.png differ\n", {"my dir/a.png"}, id="binary"),
    pytest.param("diff --git a/my dir/new.py b/my dir/new.py\nnew file mode 100644\nindex 0000000..3e75765\n"
                 "--- /dev/null\n+++ b/my dir/new.py\t\n@@ -0,0 +1 @@\n+new\n", {"my dir/new.py"}, id="new file"),
    pytest.param('diff --git "a/caf\\303\\251/setup.py" "b/caf\\303\\251/setup.py"\nindex 3367afd..3e75765 100644\n'
                 '--- "a/caf\\303\\251/setup.py"\n+++ "b/caf\\303\\251/setup.py"\n@@ -1 +1 @@\n-old\n+new\n',
                 {"café/setup.py", "caf\\303\\251/setup.py"}, id="non-ASCII"),
    pytest.param('diff --git "a/a \\"b\\" c.sh" "b/a \\"b\\" c.sh"\nold mode 100644\nnew mode 100755\n',
                 {'a "b" c.sh', 'a \\"b\\" c.sh'}, id="quote"),
    pytest.param(spaced("my dir/a.txt", removed="--- a/removed.py", added="+++ b/added.py"),
                 {"my dir/a.txt"}, id="header-like lines in a hunk"),
    pytest.param(spaced("my dir/a.txt") + diff("plain.txt"), {"my dir/a.txt", "plain.txt"}, id="two files"),
])
def test_changed_paths_are_read_whole(patch, paths):
    assert diff_paths(patch) == paths


@pytest.mark.parametrize("header", ['"\\x" "\\x"', '"a/\\u1234" "b/\\u1234"', '"', ""])
def test_malformed_header_text_leaves_the_other_paths(header):
    assert {"one.txt", "two.txt"} <= diff_paths(f"{diff('one.txt')}diff --git {header}\n{diff('two.txt')}")


@pytest.mark.parametrize(("path", "expected"), [
    ("my dir/setup.py", "floor.ci_file"),
    ("my skills/SKILL.md", "floor.agent_instructions"),
    ("my dir/context/guide.md", "floor.agent_instructions"),
])
def test_fixed_rules_use_the_whole_path(path, expected):
    assert expected in floor_hits(spaced(path))


def test_workflow_text_is_searched_for_the_whole_path():
    patch = spaced("my dir/run tests.sh")
    assert workflow_paths(patch, ['run: "./my dir/run tests.sh"\n']) == {"my dir/run tests.sh"}


def test_a_finding_may_name_any_changed_path():
    patch = spaced("my dir/setup.py")
    record = {"paths": sorted(diff_paths(patch)), "floor_hit": sorted(floor_hits(patch))}
    result = {"injection_signs": [], "payload": {"verdict": "safe", "categories": [],
                                                 "findings": [{"path": "my dir/setup.py"}]}}
    assert validate_captured_result(result, record)["payload"]["verdict"] == "flagged"


@pytest.mark.parametrize("path", ["package.json", "setup.py", "setup.cfg", "pyproject.toml",
                                  "sub/Makefile", "requirements-dev.txt", "yarn.lock"])
def test_build_files_are_ci_files(path):
    assert "floor.ci_file" in floor_hits(diff(path))
