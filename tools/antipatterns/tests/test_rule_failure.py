"""A rule that raises must fail the gate, not switch itself off."""

from __future__ import annotations

import pytest

from antipatterns import cli
from antipatterns.config import load_config
from antipatterns.engine import Engine
from antipatterns.rules._base import Rule


def _rule(rule_id, severity, check):
    return Rule(
        id=rule_id, severity=severity, description="", false_positive_examples=[],
        fix_hint="", check=check,
    )


@pytest.mark.parametrize("severity", ["error", "warning"])
def test_a_rule_that_raises_fails_the_gate_and_the_other_rules_still_run(
    tmp_path, monkeypatch, capsys, severity,
):
    ran = []

    def broken(ctx):
        raise ValueError("bad pattern")

    def healthy(ctx):
        ran.append(ctx)
        return []

    target = tmp_path / "backend" / "example.py"
    target.parent.mkdir()
    target.write_text("x = 1\n", encoding="utf-8")
    engine = Engine.from_config(
        load_config(), repo_root=tmp_path,
        rules=[_rule("broken-rule", severity, broken), _rule("healthy-rule", "error", healthy)],
    )
    monkeypatch.setattr(cli.Engine, "from_config", lambda *args, **kwargs: engine)
    monkeypatch.setenv("CORSIA_ANALYTICS_DISABLE", "1")

    code = cli.main(["--severity", "error", "--repo-root", str(tmp_path), "--paths", str(target)])

    assert code == 1
    out = capsys.readouterr().out
    assert "rule broken-rule raised ValueError: bad pattern" in out
    assert "This is a rule bug, not author code" in out
    assert len(ran) == 1


@pytest.mark.parametrize("broken", [
    "x = (1,\n",
    'x = """never closed\n',
    "if x:\n        a = 1\n    b = 2\n",
], ids=["open-bracket", "open-string", "bad-dedent"])
def test_no_shipped_rule_raises_on_a_file_that_does_not_parse(run_engine, broken):
    findings = run_engine("scripts/example.py", "# TODO: later\n" + broken)

    assert [(f.rule_id, f.severity, f.line) for f in findings] == [("untracked-todo", "warning", 1)]
    assert "comment has no tracking marker" in findings[0].message
