"""Reading the backend's requirements files, for the tests that compare them."""

from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def requirement_names(path: Path) -> set[str]:
    """Distribution names a requirements file declares, PEP 503-normalized.

    Parsed rather than substring-matched: package names also appear in these
    files' explanatory comments, so a whole-file ``in`` check passes even when
    the declarations themselves are gone. Parsed rather than split on the
    version operators: a direct reference (``litellm @ git+https://...``)
    declares no operator, so splitting on ``=<>~!`` yields the whole line as
    the name. Normalizing is what lets ``Foo_Bar`` in one file meet
    ``foo-bar`` in another.
    """
    names: set[str] = set()
    for line in path.read_text().splitlines():
        declared = line.split("#", 1)[0].strip()
        # Option lines (--hash, -r) name no distribution.
        if not declared or declared.startswith("-"):
            continue
        names.add(canonicalize_name(Requirement(declared).name))
    return names
