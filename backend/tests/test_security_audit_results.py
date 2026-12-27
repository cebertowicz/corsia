"""scripts/security-audit.sh: findings, a clean report, and an audit that could not run."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
AUDIT_SCRIPT = REPO_ROOT / "scripts" / "security-audit.sh"

# Shapes printed by pip-audit 2.10.1 and npm 11 for made-up projects.
PIP_CLEAN = {"dependencies": [{"name": "iniconfig", "version": "2.3.1", "vulns": []}], "fixes": []}
PIP_SKIPPED = {
    "dependencies": [
        {"name": "made-up", "skip_reason": "Dependency not found on PyPI and could not be audited: made-up (1.0)"}
    ],
    "fixes": [],
}
PIP_FOUND = {
    "dependencies": [
        {
            "name": "jinja2",
            "version": "2.11.2",
            "vulns": [
                {"id": "PYSEC-2021-66", "fix_versions": ["2.11.3"], "aliases": ["CVE-2020-28493"], "description": "a"},
                {"id": "PYSEC-2026-1473", "fix_versions": [], "aliases": [], "description": "b"},
            ],
        }
    ],
    "fixes": [],
}
NPM_CLEAN = {"auditReportVersion": 2, "vulnerabilities": {}, "metadata": {"vulnerabilities": {"total": 0}}}
NPM_FOUND = {
    "auditReportVersion": 2,
    "vulnerabilities": {
        "minimist": {
            "name": "minimist",
            "severity": "critical",
            "range": "1.0.0 - 1.2.5",
            "via": [{"title": "Prototype Pollution in minimist", "url": "https://github.com/advisories/GHSA-made-up"}],
        },
        "mkdirp": {"name": "mkdirp", "severity": "critical", "range": "0.5.1", "via": ["minimist"]},
    },
    "metadata": {"vulnerabilities": {"total": 2}},
}
NPM_FAILED = {
    "message": "request to http://127.0.0.1:9/ failed, reason: connect ECONNREFUSED 127.0.0.1:9",
    "error": {"summary": "", "detail": ""},
}


class Install:
    """A throwaway home folder whose audit tools print what a test tells them to."""

    def __init__(self, root: Path) -> None:
        self.home = root / "home"
        self.state = root / "state"
        self.workspace = root / "workspace"
        self.alert = self.state / "security" / "ALERT"
        self.bin = root / "bin"
        self.venv_bin = self.home / ".corsia" / ".venv" / "bin"
        self.venv_bin.mkdir(parents=True)
        (self.venv_bin / "python").symlink_to(sys.executable)
        (self.home / ".corsia" / ".venv" / "lib" / "python3" / "site-packages").mkdir(parents=True)
        (self.home / ".corsia" / "frontend").mkdir()
        self.bin.mkdir()
        self._tool(self.bin / "brew", "")
        self.pip(PIP_CLEAN)
        self.npm(NPM_CLEAN)

    def _tool(self, path: Path, body: str) -> None:
        path.write_text(f"#!/bin/bash\n{body}\n", encoding="utf-8")
        path.chmod(0o755)

    def _answers(self, path: Path, answer: object, *, fix: str, code: int, stderr: str) -> None:
        reply = path.with_name(path.name + ".reply")
        reply.write_text(answer if isinstance(answer, str) else json.dumps(answer), encoding="utf-8")
        self._tool(path, f'{fix}\necho "{stderr}" >&2\ncat "{reply}"\nexit {code}')

    def pip(self, answer: object, *, code: int = 0, stderr: str = "") -> None:
        fix = 'case " $* " in *" --fix "*) exit 0;; esac'
        self._answers(self.venv_bin / "pip-audit", answer, fix=fix, code=code, stderr=stderr)

    def npm(self, answer: object, *, code: int = 0, stderr: str = "") -> None:
        fix = 'case " $* " in *" fix "*) exit 0;; esac'
        self._answers(self.bin / "npm", answer, fix=fix, code=code, stderr=stderr)

    def earlier_alert(self) -> None:
        self.alert.parent.mkdir(parents=True)
        self.alert.write_text('{"vulns": 5, "errors": 0}', encoding="utf-8")

    def run(self) -> tuple[subprocess.CompletedProcess[str], str]:
        result = subprocess.run(
            ["/bin/bash", str(AUDIT_SCRIPT)],
            capture_output=True,
            text=True,
            env={
                "HOME": str(self.home),
                "PATH": f"{self.bin}:/usr/bin:/bin",
                "CORSIA_WORKSPACE": str(self.workspace),
                "CORSIA_STATE_DIR": str(self.state),
            },
        )
        reports = list(self.alert.parent.glob("audit-*.md"))
        return result, reports[0].read_text(encoding="utf-8") if reports else ""

    def counts(self) -> tuple[int, int]:
        alert = json.loads(self.alert.read_text(encoding="utf-8"))
        return alert["vulns"], alert["errors"]


@pytest.fixture
def install(tmp_path: Path) -> Install:
    return Install(tmp_path)


def _python_environments() -> int:
    """How many Python environments the script audits here: the install's own, and any of Homebrew's.

    The stand-in pip-audit gives each of them the same answer.
    """
    return 1 + sum(
        len(list(Path(prefix).glob("lib/python3.*/site-packages"))) for prefix in ("/opt/homebrew", "/usr/local")
    )


def test_two_clean_reports_clear_an_earlier_alert(install: Install) -> None:
    install.earlier_alert()

    result, report = install.run()

    assert result.returncode == 0, result.stderr
    assert not install.alert.exists()
    assert "**Audit errors:** 0" in report


@pytest.mark.parametrize(
    "answer",
    ["", NPM_FAILED, {"error": {"code": "ENOLOCK", "summary": "This command requires an existing lockfile."}}, "[]"],
    ids=["nothing", "offline", "no lock file", "another shape"],
)
def test_an_npm_audit_that_could_not_run_is_an_error(install: Install, answer: object) -> None:
    install.earlier_alert()
    install.npm(answer, code=1, stderr="npm error audit endpoint returned an error")

    result, report = install.run()

    assert result.returncode == 1
    assert install.counts() == (0, 1)
    assert "npm error audit endpoint returned an error" in report
    assert "Some audits failed to run" in report


def test_npm_asks_the_registry_even_when_its_own_settings_say_offline(install: Install) -> None:
    """With `offline` set, npm 11 asks nothing and prints a clean report, unless the command says --no-offline."""
    install.earlier_alert()
    install.npm(NPM_FAILED, code=1)
    npm = install.bin / "npm"
    clean = install.bin / "npm.offline"
    clean.write_text(json.dumps(NPM_CLEAN), encoding="utf-8")
    asks = npm.read_text(encoding="utf-8").removeprefix("#!/bin/bash\n")
    install._tool(npm, f'case " $* " in *" --no-offline "*) ;; *) cat "{clean}"; exit 0;; esac\n{asks}')

    result, _ = install.run()

    assert result.returncode == 1
    assert install.counts() == (0, 1)


@pytest.mark.parametrize("answer", ["", "Traceback: ProxyError", NPM_FAILED], ids=["nothing", "text", "another shape"])
def test_a_pip_audit_that_could_not_run_is_an_error(install: Install, answer: object) -> None:
    install.earlier_alert()
    install.pip(answer, code=1, stderr="requests.exceptions.ProxyError: Unable to connect to proxy")

    result, report = install.run()

    assert result.returncode == 1
    assert install.counts() == (0, _python_environments())
    assert "ProxyError: Unable to connect to proxy" in report


def test_a_web_app_that_could_not_be_audited_is_an_error(install: Install) -> None:
    install.earlier_alert()
    shutil.rmtree(install.home / ".corsia" / "frontend")

    result, report = install.run()

    assert result.returncode == 1
    assert install.counts() == (0, 1)
    assert "the web app folder or npm wasn't found" in report


def test_findings_are_counted_and_listed(install: Install) -> None:
    install.pip(PIP_FOUND, code=1, stderr="Found 2 known vulnerabilities in 1 package")
    install.npm(NPM_FOUND, code=1)

    result, report = install.run()

    assert result.returncode == 0
    assert install.counts() == (2 * _python_environments() + 1, 0)
    assert "jinja2 2.11.2: PYSEC-2021-66 (CVE-2020-28493), fixed in 2.11.3" in report
    assert "jinja2 2.11.2: PYSEC-2026-1473, no fixed version listed" in report
    assert "minimist 1.0.0 - 1.2.5: critical" in report
    assert "Prototype Pollution in minimist - https://github.com/advisories/GHSA-made-up" in report
    assert "mkdirp 0.5.1: depends on a vulnerable minimist" in report


def test_a_package_pip_audit_skipped_is_named_and_is_no_error(install: Install) -> None:
    install.pip(PIP_SKIPPED)

    result, report = install.run()

    assert result.returncode == 0
    assert not install.alert.exists()
    assert "made-up: not checked. Dependency not found on PyPI" in report
