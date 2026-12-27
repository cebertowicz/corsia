"""The file-writing tool tells an agent that its own files are temporary and how to keep one.

The two sentences are instruction text that reaches every agent with the tool, so
they are held word for word, in their own paragraph, and the tool and pack they
name have to exist: an instruction that points at a tool nobody can load keeps
nothing.
"""

from __future__ import annotations

from tools.catalog import is_reachable, tool_pack
from tools.filesystem_rw import WriteFileTool

KEEP_PARAGRAPH = (
    "Anything in a working folder, in scratch or loose in your thread folder is temporary: "
    "what isn't kept is removed 7 days after its last change. For a file or folder you or "
    "the person will need after that, load keep_file from artifacts and call it on the path."
)


def test_the_keep_sentences_are_one_paragraph_of_their_own():
    paragraphs = WriteFileTool().description.split("\n\n")

    assert paragraphs.count(KEEP_PARAGRAPH) == 1


def test_they_sit_between_the_edit_file_line_and_the_live_editor_lines():
    paragraphs = WriteFileTool().description.split("\n\n")
    at = paragraphs.index(KEEP_PARAGRAPH)

    assert paragraphs[at - 1].startswith("IMPORTANT: Prefer edit_file")
    assert paragraphs[at + 1].startswith("When a document is open in the live editor")


def test_the_tool_and_pack_the_sentences_name_can_be_loaded():
    assert is_reachable("keep_file")
    assert tool_pack("keep_file") == "artifacts"
