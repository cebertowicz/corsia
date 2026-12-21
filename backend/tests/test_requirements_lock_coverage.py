"""Every package the backend runs on is in the file the installs read."""

from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNTIME_REQUIREMENTS = REPO_ROOT / "backend" / "requirements.txt"
LOCKED_REQUIREMENTS = REPO_ROOT / "backend" / "requirements.lock"


def _requirement_names(path: Path) -> set[str]:
    """Distribution names a requirements file declares, PEP 503-normalized.

    Parsed rather than split on the version operators: a direct reference
    (``litellm @ git+https://...``) declares no operator, so splitting on
    ``=<>~!`` yields the whole line as the name. Normalizing is what lets
    ``Foo_Bar`` in one file meet ``foo-bar`` in the other, which is how these
    two files are actually written against each other.
    """
    names: set[str] = set()
    for line in path.read_text().splitlines():
        declared = line.split("#", 1)[0].strip()
        # Option lines (--hash, -r) name no distribution.
        if not declared or declared.startswith("-"):
            continue
        names.add(canonicalize_name(Requirement(declared).name))
    return names


def _names_missing_from_lock(requirements: Path, lock: Path) -> set[str]:
    return _requirement_names(requirements) - _requirement_names(lock)


def test_every_runtime_requirement_is_locked() -> None:
    """A runtime package declared only in requirements.txt never ships.

    CI and a developer's venv install ``requirements.txt``, so a package added
    there is installed and green in every workflow. What a person runs is built
    from ``requirements.lock``: ``scripts/install.sh`` and the update path in
    ``scripts/corsia.d/runtime.sh`` install it, and the macOS bundle builds its
    ``backend-packages`` from it. So a name declared in one file and absent from
    the other passes every check and is missing from every install.
    """
    missing = _names_missing_from_lock(RUNTIME_REQUIREMENTS, LOCKED_REQUIREMENTS)
    assert not missing, (
        f"{', '.join(sorted(missing))} declared in {RUNTIME_REQUIREMENTS.name} but "
        f"absent from {LOCKED_REQUIREMENTS.name}. Add them to the lock: the "
        "installs, the update path and the app bundle install the lock, so the "
        "package would be missing from every install."
    )


def test_a_package_missing_from_the_lock_is_reported(tmp_path: Path) -> None:
    requirements = tmp_path / RUNTIME_REQUIREMENTS.name
    requirements.write_text("fastapi==0.137.0\nsome-new-package==1.0\n")
    lock = tmp_path / LOCKED_REQUIREMENTS.name
    lock.write_text("fastapi==0.137.0\n")
    assert _names_missing_from_lock(requirements, lock) == {"some-new-package"}


def test_names_are_normalized_and_option_and_comment_lines_are_skipped(
    tmp_path: Path,
) -> None:
    requirements = tmp_path / RUNTIME_REQUIREMENTS.name
    requirements.write_text(
        "# A package named in prose here is not a declaration.\n"
        "\n"
        "--hash=sha256:deadbeef\n"
        "Foo_Bar==1  # trailing comment\n"
        "extras[ssh,yaml]==2.0 ; python_version >= '3.11'\n"
        "litellm @ git+https://github.com/BerriAI/litellm.git@e1fc9554\n",
    )
    lock = tmp_path / LOCKED_REQUIREMENTS.name
    lock.write_text(
        "foo-bar==1\nextras==2.0\nlitellm @ git+https://example.test/litellm.git@abc\n",
    )
    assert _requirement_names(requirements) == {"foo-bar", "extras", "litellm"}
    assert _names_missing_from_lock(requirements, lock) == set()