from pathlib import Path

import pytest

from registry.file_types import extension_type
from registry.presentation import resolve_descriptor


@pytest.mark.parametrize(
    "name",
    ["a.pdf", "A.PDF", "a.docx", "a.xlsx", "a.zip", "a.parquet", "a.bin"],
)
def test_non_code_files_classify_as_file_and_do_not_get_the_code_icon(name):
    kind = extension_type(Path("/ws/" + name))
    assert kind == "file"
    descriptor = resolve_descriptor("workspace", kind)
    assert descriptor.icon != "file-code"


@pytest.mark.parametrize("name", ["a.py", "a.ts", "a.json", "noext"])
def test_source_files_still_classify_as_code(name):
    assert extension_type(Path("/ws/" + name)) == "code"
    assert resolve_descriptor("workspace", "code").icon == "file-code"
