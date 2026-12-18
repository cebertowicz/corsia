"""Tests for the function-complexity ratchet (scripts/complexity_limits.py).

The `complexity` fixture mirrors conftest's `ratchet` fixture pointed at
`complexity_limits` instead of `file_size_limits`: a synthesized tmp_path repo
root, Git tracking stubbed, everything downstream running for real.
"""

from __future__ import annotations

import json

import pytest

radon = pytest.importorskip(
    "radon",
    reason="install scripts/complexity/requirements.txt to run these tests",
)


def _branchy(name: str, branches: int) -> str:
    """Source for a function whose radon complexity is exactly 1 + branches.

    Verified against radon 6.0.1: an if/elif chain of n branches scores n + 1.
    """
    lines = [f"def {name}(x):"]
    for i in range(branches):
        keyword = "if" if i == 0 else "elif"
        lines.append(f"    {keyword} x == {i}:")
        lines.append("        return 1")
    lines.append("    return 0")
    return "\n".join(lines) + "\n"


class ComplexityHarness:
    """Thin harness around `complexity_limits` pointed at a scratch root."""

    def __init__(self, module, root):
        self.module = module
        self.root = root

    def write_source(self, rel_path: str, text: str) -> None:
        target = self.root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def write_function(self, rel_path: str, name: str, branches: int) -> str:
        """Write a file holding one function of known complexity, return text."""
        text = _branchy(name, branches)
        self.write_source(rel_path, text)
        return text

    def write_baseline(self, limits: dict[str, int] | None = None) -> None:
        payload = {"_comment": ["test baseline"], "limits": limits or {}}
        self.module._LIMITS.parent.mkdir(parents=True, exist_ok=True)
        self.module._LIMITS.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def read_baseline(self) -> dict:
        return json.loads(self.module._LIMITS.read_text(encoding="utf-8"))

    def run(self, argv: list[str]) -> int:
        return self.module.main(argv)


@pytest.fixture
def complexity(tmp_path, monkeypatch):
    import complexity_limits as module
    import size_limit_scan

    monkeypatch.setattr(module, "_ROOT", tmp_path)
    monkeypatch.setattr(
        module, "_LIMITS", tmp_path / "quality" / "complexity-limits.json"
    )

    def _tracked(_root):
        return sorted(
            path.relative_to(tmp_path).as_posix()
            for path in tmp_path.rglob("*")
            if path.is_file()
        )

    monkeypatch.setattr(size_limit_scan, "tracked_paths", _tracked)
    return ComplexityHarness(module, tmp_path)


# --- the check ------------------------------------------------------------


def test_clean_tree_passes(complexity, capsys):
    """A tree exactly at its recorded limits passes with no failures."""
    complexity.write_function("backend/core/thing.py", "big", 24)
    complexity.write_baseline(limits={"backend/core/thing.py::big": 25})

    rc = complexity.run([])

    assert rc == 0
    assert "none over their limit" in capsys.readouterr().out


def test_growth_past_limit_fails_naming_key_and_both_numbers(complexity, capsys):
    """A function that grew past its limit fails, with the way through."""
    complexity.write_function("backend/core/thing.py", "big", 24)
    complexity.write_baseline(limits={"backend/core/thing.py::big": 23})

    rc = complexity.run([])

    err = capsys.readouterr().err
    assert rc == 1
    assert "backend/core/thing.py::big complexity 25 > limit 23" in err
    assert "Split the function" in err
    assert "--write --adopt" in err


def test_new_function_over_standard_fails(complexity, capsys):
    """A brand-new complex function gets no legacy grace."""
    complexity.write_function("backend/core/thing.py", "big", 24)
    complexity.write_baseline()

    rc = complexity.run([])

    err = capsys.readouterr().err
    assert rc == 1
    assert "backend/core/thing.py::big complexity 25 > standard 14" in err
    assert "Split the function" in err


def test_function_at_the_standard_passes_without_an_entry(complexity):
    """Complexity 14 meets EAS24's 'under 15' budget and needs no entry."""
    complexity.write_function("backend/core/thing.py", "big", 13)
    complexity.write_baseline()

    assert complexity.run([]) == 0


def test_function_one_over_the_standard_fails(complexity):
    """Complexity 15 is over EAS24's budget."""
    complexity.write_function("backend/core/thing.py", "big", 14)
    complexity.write_baseline()

    assert complexity.run([]) == 1


def test_shrink_fails_until_write_then_passes(complexity, capsys):
    """A split must lower the limit, or the complexity can grow back."""
    complexity.write_function("backend/core/thing.py", "big", 20)
    complexity.write_baseline(limits={"backend/core/thing.py::big": 25})

    assert complexity.run([]) == 1
    out = capsys.readouterr().out
    assert '"backend/core/thing.py::big": 21,   (was 25)' in out

    assert complexity.run(["--write"]) == 0
    assert complexity.read_baseline()["limits"] == {"backend/core/thing.py::big": 21}
    assert complexity.run([]) == 0


def test_removed_function_entry_dropped_by_write(complexity):
    """--write removes a tracked entry for a function that no longer exists."""
    complexity.write_baseline(limits={"backend/core/gone.py::vanished": 30})

    assert complexity.run([]) == 1
    assert complexity.run(["--write"]) == 0
    assert "backend/core/gone.py::vanished" not in complexity.read_baseline()["limits"]


# --- --write and --adopt guards ---------------------------------------------


def test_write_refuses_new_over_standard_without_adopt(complexity, capsys):
    """Running the printed remediation cannot launder new complexity debt in."""
    complexity.write_function("backend/core/thing.py", "big", 24)
    complexity.write_baseline()

    assert complexity.run(["--write"]) == 1
    err = capsys.readouterr().err
    assert "refusing to raise limits without --adopt" in err
    assert "backend/core/thing.py::big: 25" in err
    assert "backend/core/thing.py::big" not in complexity.read_baseline()["limits"]


def test_adopt_records_a_new_entry(complexity):
    """--write --adopt is the one path that records a new ceiling."""
    complexity.write_function("backend/core/thing.py", "big", 24)
    complexity.write_baseline()

    assert complexity.run(["--write", "--adopt"]) == 0
    assert complexity.read_baseline()["limits"] == {"backend/core/thing.py::big": 25}


def test_write_refuses_to_raise_a_grown_limit_without_adopt(complexity):
    """--write must not launder growth into a higher ceiling."""
    complexity.write_function("backend/core/thing.py", "big", 24)
    complexity.write_baseline(limits={"backend/core/thing.py::big": 23})

    assert complexity.run(["--write"]) == 1
    assert complexity.read_baseline()["limits"] == {"backend/core/thing.py::big": 23}


def test_adopt_raises_a_grown_limit_deliberately(complexity):
    """--write --adopt is the deliberate way to accept a higher ceiling."""
    complexity.write_function("backend/core/thing.py", "big", 24)
    complexity.write_baseline(limits={"backend/core/thing.py::big": 23})

    assert complexity.run(["--write", "--adopt"]) == 0
    assert complexity.read_baseline()["limits"] == {"backend/core/thing.py::big": 25}


def test_adopt_refuses_new_and_grown_entries_in_one_run(complexity, capsys):
    """Adopting a new entry must not also raise a grown one by accident.

    The size ratchet's guard, applied here through resolve_dimension.
    """
    complexity.write_source(
        "backend/core/thing.py", _branchy("big", 24) + _branchy("fresh", 20)
    )
    complexity.write_baseline(limits={"backend/core/thing.py::big": 23})

    assert complexity.run(["--write", "--adopt"]) == 1
    err = capsys.readouterr().err
    assert "both brand-new over-standard function(s)" in err
    assert complexity.read_baseline()["limits"] == {"backend/core/thing.py::big": 23}


def test_write_refuses_when_a_file_cannot_be_measured(complexity, capsys):
    """An unparseable file blocks --write instead of looking deleted."""
    complexity.write_source("backend/core/broken.py", "def nope(:\n")
    complexity.write_baseline(limits={"backend/core/broken.py::nope": 30})

    assert complexity.run(["--write"]) == 1
    assert "real complexity is unknown" in capsys.readouterr().err
    assert complexity.read_baseline()["limits"] == {"backend/core/broken.py::nope": 30}


# --- scope -----------------------------------------------------------------


def test_test_files_are_excluded(complexity):
    """A test file over the standard is never measured, never fails."""
    complexity.write_function("backend/tests/test_something.py", "big", 200)
    complexity.write_baseline()

    assert complexity.run([]) == 0


def test_unparseable_file_is_reported_not_skipped(complexity, capsys):
    """A syntax error is a gate failure, not a silently unmeasured file."""
    complexity.write_source("backend/core/broken.py", "def nope(:\n")
    complexity.write_baseline()

    assert complexity.run([]) == 1
    assert "Python syntax error" in capsys.readouterr().err


def test_unparseable_file_does_not_report_its_functions_as_deleted(complexity, capsys):
    """The printed remediation must never discard real baseline debt."""
    complexity.write_source("backend/core/broken.py", "def nope(:\n")
    complexity.write_baseline(limits={"backend/core/broken.py::nope": 30})

    assert complexity.run([]) == 1
    captured = capsys.readouterr()
    assert "Python syntax error" in captured.err
    assert "no longer exists" not in captured.out
    assert "no longer exists" not in captured.err


# --- key naming -------------------------------------------------------------


def test_keys_match_size_limit_scan_naming(complexity):
    """Methods, closures and repeated names get exactly the size ratchet's keys.

    Both ratchets measure through size_limit_scan's one walk, so they agree
    on what a function IS: `path::Class.method`, closures under their
    enclosing function, and a repeated name in the same scope as `name#2`.
    """
    import size_limit_scan

    text = (
        "class First:\n    def dup(self):\n        return 1\n"
        "class Second:\n    def dup(self):\n        return 2\n"
        "def outer():\n    def inner():\n        return 3\n    return inner\n"
        "def same():\n    pass\ndef same():\n    pass\n"
    )
    complexity.write_source("backend/core/scopes.py", text)

    measured, _files, _unreadable, errors = complexity.module.measure(complexity.root)
    assert errors == []
    _sizes, spans, _unreadable, _errors = size_limit_scan.measure(complexity.root)
    assert (
        set(measured)
        == set(spans)
        == {
            "backend/core/scopes.py::First.dup",
            "backend/core/scopes.py::Second.dup",
            "backend/core/scopes.py::outer",
            "backend/core/scopes.py::outer.inner",
            "backend/core/scopes.py::same",
            "backend/core/scopes.py::same#2",
        }
    )


def test_class_in_function_methods_are_measured_and_keyed(complexity):
    """The shape cc_visit drops must still be governed.

    radon's cc_visit never reports methods of classes nested inside function
    bodies; the per-node measurement path does. If this ever regresses, a
    blind spot returns silently -- this test is the guard.
    """
    text = (
        "def factory(a):\n"
        "    class Helper:\n"
        "        def get(self, x):\n"
        "            if x and a:\n"
        "                return x\n"
        "            return a\n"
        "    return Helper()\n"
    )
    complexity.write_source("backend/core/factory.py", text)

    measured, _files, _unreadable, errors = complexity.module.measure(complexity.root)

    assert errors == []
    assert measured == {
        "backend/core/factory.py::factory": 1,
        "backend/core/factory.py::factory.Helper.get": 3,
    }


# --- equivalence with the audits' measure -----------------------------------


def test_per_node_measurement_equals_cc_visit_blocks():
    """Every per-node number equals the cc_visit block for the same def.

    The ratchet measures with the per-node ComplexityVisitor path because
    cc_visit drops class-in-function methods; this pins that the two agree
    everywhere they overlap, so a future radon bump that diverges fails here
    loudly instead of quietly changing the numbers the audits report.
    """
    import ast

    from radon.complexity import cc_visit

    from complexity_limits import node_complexity

    text = (
        "import functools\n"
        "\n"
        "@functools.lru_cache(maxsize=None)\n"
        "def decorated(x):\n"
        "    if x:\n"
        "        return 1\n"
        "    return 2\n"
        "\n"
        "class A:\n"
        "    def method(self, a, b):\n"
        "        def nested(c):\n"
        "            if c and b:\n"
        "                return c\n"
        "            return a\n"
        "        return nested(1)\n"
        "\n"
        "async def agen(x):\n"
        "    for i in x:\n"
        "        if i:\n"
        "            continue\n"
        "    return x\n"
    )

    def flatten(blocks):
        out = []
        stack = list(blocks)
        while stack:
            block = stack.pop()
            if type(block).__name__ == "Function":
                out.append(block)
                stack.extend(getattr(block, "closures", ()))
        return out

    cc_blocks = {b.lineno: b.complexity for b in flatten(cc_visit(text))}
    tree = ast.parse(text)
    seen = 0
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            seen += 1
            if node.lineno in cc_blocks:
                assert node_complexity(node) == cc_blocks[node.lineno], (
                    f"radon diverged at line {node.lineno} "
                    f"({node.name}): per-node vs cc_visit"
                )
    # The fixture must exercise methods, closures and a decorated def, or this
    # test silently stops proving anything.
    assert seen == 4
    assert len(cc_blocks) == 4  # every def here has a cc_visit counterpart
