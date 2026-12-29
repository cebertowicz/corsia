from __future__ import annotations

import fnmatch
import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest
import yaml

from requirements_files import requirement_names


REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github/workflows/unit-tests.yml"
MACOS_WORKFLOW = REPO_ROOT / ".github/workflows/unit-tests-macos.yml"
INTEGRATION_WORKFLOW = REPO_ROOT / ".github/workflows/integration.yml"
RUNTIME_REQUIREMENTS = REPO_ROOT / "backend/requirements.txt"
TEST_REQUIREMENTS = REPO_ROOT / "backend/requirements-test.txt"
LOCKED_REQUIREMENTS = REPO_ROOT / "backend/requirements.lock"
E2E_PORT_HELPER = REPO_ROOT / "scripts/assign-e2e-runner-ports"
RELEVANCE_ACTION = REPO_ROOT / ".github/actions/relevance/action.yml"
RELEVANCE_ACTION_PATH = r"\.github/actions/relevance/action\.yml$"
RELEVANCE_ACTION_PATH_PATTERN = rf"^{RELEVANCE_ACTION_PATH}"
RELEVANCE_CONSUMER_JOBS = {
    "antipatterns.yml": ("antipatterns",),
    "code-health.yml": ("file-sizes",),
    "integration.yml": ("integration", "live-reviewer"),
    "lint.yml": ("ruff", "mypy"),
    "unit-tests.yml": ("backend", "frontend"),
    "unit-tests-macos.yml": ("backend-macos",),
}
RELEVANCE_PATTERN_ENV = {
    "lint.yml": "LINT_RELEVANCE_PATTERNS",
    "unit-tests.yml": "UNIT_TEST_RELEVANCE_PATTERNS",
    "unit-tests-macos.yml": "UNIT_TEST_RELEVANCE_PATTERNS",
}
# unit tests read or import these paths, so a change to only them must run them
_UNIT_TEST_PATTERN_CASES = {
    "must_run": ("backend/module.py", "frontend/app.ts", "frontend/package-lock.json",
                 ".github/workflows/integration.yml", ".github/workflows/e2e.yml",
                 "scripts/corsia", "scripts/corsia.d/service.sh", "desktop/scripts/corsia",
                 "qa/select-tests.mjs", "testdata/link-target-vectors.json", "bulletins/index.json",
                 "evals/scenarios/canonical/case.yaml", "benchmarks/harbor/proxy.py",
                 "tools/antipatterns/engine.py", "docs/coordination-models/corsia-default/context/guide.tmpl",
                 "README.md", "docs/observability.md", "skills/demo/SKILL.md", "skills/demo/corsia.yaml"),
    "must_skip": ("quality/file-size-limits.json", "docs/activity.png", "infra/github/labels.json",
                  "pyproject.toml"),
}
RELEVANCE_PATTERN_CASES = {
    "antipatterns.yml": {
        "must_run": ("backend/module.py", "frontend/app.ts", "tools/check.py", "scripts/check", "infra/config"),
        "must_skip": ("README.md",),
    },
    "code-health.yml": {
        "must_run": ("root_module.py", "frontend/app.ts", "frontend/App.svelte", "quality/file-size-limits.json"),
        "must_skip": ("README.md",),
    },
    "integration.yml": {
        "must_run": ("backend/module.py", "backend/requirements-test.txt"),
        "must_skip": ("frontend/app.ts",),
    },
    "lint.yml": {
        "must_run": ("backend/module.py", "tools/check.py", "pyproject.toml"),
        "must_skip": ("frontend/app.ts",),
    },
    "unit-tests.yml": _UNIT_TEST_PATTERN_CASES,
    "unit-tests-macos.yml": _UNIT_TEST_PATTERN_CASES,
}
HISTORICAL_SCENARIO_TESTS = (
    REPO_ROOT / "backend/tests/test_yaml_scenario_loading.py",
    REPO_ROOT / "backend/tests/test_yaml_scenario_solver.py",
)
LINUX_RUNNER = "runs-on: ubuntu-24.04"
# A Mac job whose preflight failed only reports that, so it runs on Linux instead of waiting for a Mac.
MACOS_RUNNER = "runs-on: ${{ needs.relevance.result == 'success' && 'macos-15' || 'ubuntu-24.04' }}"
MACOS_ONLY_TESTS = REPO_ROOT / "backend/tests/macos_only_tests.txt"
# Every job runs on a GitHub-hosted runner. macOS only where a job needs it:
# the L3 contract suite (Seatbelt + Safehouse) and the macOS-only L1 files.
LINUX_WORKFLOW_JOBS = {
    "antipatterns.yml": 2,
    "code-health.yml": 2,
    "docs-drift.yml": 1,
    "lint.yml": 3,
    "large-files.yml": 1,
    "fixed-in-dev.yml": 1,
    "e2e.yml": 2,
    "evals.yml": 1,
}
MACOS_WORKFLOW_JOBS: dict[str, int] = {}
MIXED_RUNNER_WORKFLOW_JOBS = {
    "integration.yml": (1, 2),
}
BLOCKING_CONTEXTS = {
    "antipatterns.yml": {"Anti-pattern detector (error-severity, blocking)"},
    "code-health.yml": {"File size ratchet"},
    "docs-drift.yml": {"Documentation drift check (citations + private-name scan)"},
    "integration.yml": {"Integration tests (L3)"},
    "large-files.yml": {"No file over 500 KB"},
    "lint.yml": {"mypy (regression gate)"},
    "unit-tests.yml": {
        "Backend unit tests",
        "Frontend unit tests",
    },
    "unit-tests-macos.yml": {
        "Backend unit tests (macOS-only files)",
    },
}
RELEVANCE_CONSUMER_JOB_COUNTS = {
    "antipatterns.yml": 1,
    "code-health.yml": 1,
    "integration.yml": 2,
    "lint.yml": 2,
    "unit-tests.yml": 2,
    "unit-tests-macos.yml": 1,
}

def _macos_only_files() -> list[str]:
    return [
        line.strip()
        for line in MACOS_ONLY_TESTS.read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def test_free_threaded_shards_cover_each_test_once() -> None:
    tests_dir = REPO_ROOT / "backend/tests"
    all_tests = set(tests_dir.rglob("test_*.py"))
    macos_only = {REPO_ROOT / path for path in _macos_only_files()}
    patterns = tuple(f"backend/tests/test_[{letters}]*.py" for letters in ("saweq", "cdguzv", "mlrofkjt"))
    named = [set(tests_dir.glob(f"test_[{letters}]*.py")) - macos_only for letters in ("saweq", "cdguzv", "mlrofkjt")]
    remainder = {
        path for path in all_tests - macos_only
        if not any(fnmatch.fnmatchcase(str(path.relative_to(REPO_ROOT)), pattern) for pattern in patterns)
    }
    groups = (*named, remainder, macos_only)
    assert all(groups)
    assert set.union(*groups) == all_tests
    assert sum(map(len, groups)) == len(all_tests)


def test_unit_jobs_use_hosted_runners_and_controlled_shards() -> None:
    workflow = WORKFLOW.read_text()
    macos_workflow = MACOS_WORKFLOW.read_text()
    relevance_job = _workflow_job(workflow, "relevance")
    backend_job = _workflow_job(workflow, "backend")
    macos_job = _workflow_job(macos_workflow, "backend-macos")
    frontend_job = _workflow_job(workflow, "frontend")

    for job in (relevance_job, frontend_job):
        assert LINUX_RUNNER in job
        assert "macos-15" not in job
    assert LINUX_RUNNER in backend_job
    assert "PYTHON_GIL" not in backend_job.split("    steps:", 1)[0]
    test_step = backend_job.split("- name: Run backend tests", 1)[1].split("- name:", 1)[0]
    assert 'timeout --kill-after=5s 120s .venv/bin/python scripts/ci/probe_free_threaded.py' in test_step
    assert 'wait "$inventory_pid" ||' in test_step
    assert ".venv/bin/python -X gil=0 -m pytest" in test_step
    assert ".venv/bin/python -X gil=0 -m pytest" in macos_job
    assert MACOS_RUNNER in macos_job
    assert LINUX_RUNNER not in macos_job
    for path in (WORKFLOW, MACOS_WORKFLOW):
        text = path.read_text()
        for forbidden in (
            "self-hosted", "hdiutil", "/private/tmp/corsia-ci-", "CORSIA_WORKSPACE=$RUNNER_TEMP", "pytest-xdist",
            "run_with_test_capacity.py", "backend-full-suite", "--maxfail", "BACKEND_SHARDS", "RUNNER_TOOL_CACHE",
        ):
            assert forbidden not in text, (path.name, forbidden)
    assert "uv venv --python 3.11 --managed-python --seed .venv-onnx" in backend_job
    # Both jobs resolve the same free-threaded interpreter (the one the desktop app bundles).
    free_threaded_venv = "uv venv --python 3.14.11t --managed-python --seed .venv"
    assert free_threaded_venv in backend_job
    assert "actions/setup-python" not in backend_job
    assert "CORSIA_BACKUP_FREE_FLOOR_BYTES:" in backend_job
    assert free_threaded_venv in macos_job
    assert "scripts/install-ci-safehouse" in macos_job
    assert "PYTHONUNBUFFERED: '1'" in workflow
    assert "CORSIA_TEST_MODE: '1'" in workflow
    assert 'local isolated_root="$CI_TEST_ROOT/corsia-ci-backend/${shard}"' in workflow
    assert '--basetemp="$isolated_root/pytest"' in workflow
    assert "-o tmp_path_retention_policy=failed" in workflow
    assert "Select test root" in backend_job
    assert 'CI_TEST_ROOT=$root' in backend_job
    assert 'root="/dev/shm/corsia-ci-l1"' in backend_job
    assert "actions/setup-node" not in backend_job
    assert "matrix:" not in backend_job
    assert 'WHEEL_CACHE_START' in backend_job
    assert 'backend-test-report-${{ runner.os }}-' in backend_job
    assert "name: Backend unit tests" in backend_job
    assert "timeout-minutes:" in backend_job
    assert "run_backend_shard()" in workflow
    for letters in ("saweq", "cdguzv", "mlrofkjt"):
        assert f'{letters}_files+=("$path"); done < <(non_macos_files backend/tests/test_[{letters}]*.py)' in workflow
        assert f'run_backend_shard core-{letters} "${{{letters}_files[@]}}"' in workflow
        assert f"'--ignore-glob=backend/tests/test_[{letters}]*.py'" in workflow
    assert "run_backend_shard remainder backend/tests" in workflow
    assert '"${macos_ignores[@]}"' in workflow
    assert workflow.count("--ignore-glob=") == 3
    assert workflow.index('run_backend_shard core-mlrofkjt') < workflow.index('for index in "${!pids[@]}"; do finish_shard "$index"; done')
    assert 'shard_timeout=(timeout --kill-after=15s 60m)' in workflow
    assert 'pids+=("$!")' in workflow
    assert 'wait "${pids[$index]}"' in workflow
    assert "--durations=50 --durations-min=0.25" in workflow
    assert '--junitxml="$RUNNER_TEMP/backend-junit-${shard}.xml"' in workflow
    assert "actions/upload-artifact@v4" in workflow
    assert "if: always()" in workflow
    assert "backend-junit-*.xml" in workflow
    assert "backend-*.log" in workflow
    assert 'Backend shard ${names[$index]} exit code: $shard_exit' in backend_job
    assert 'tail -n "$BACKEND_LOG_TAIL_LINES" "$RUNNER_TEMP/backend-${names[$index]}.log" | cut -c"1-$BACKEND_LOG_LINE_CHARS"' in backend_job
    assert "BACKEND_LOG_TAIL_LINES: '200'" in backend_job
    assert "BACKEND_LOG_LINE_CHARS: '4000'" in backend_job
    assert '::warning::Native extension inventory failed or timed out' in backend_job
    assert "Summarize backend test shards" in workflow
    assert "continue-on-error: true" in workflow
    assert "### Backend test shards" in workflow
    assert "Backend aggregate:" in workflow
    assert 'glob("backend-*.log")' in workflow
    assert "except (OSError, ET.ParseError)" in workflow
    assert "incomplete_logs = []" in workflow
    assert 'touch "$RUNNER_TEMP/backend-${names[$index]}.log.printed"' in workflow
    assert 'f"::group::Incomplete backend shard {shard} log "' in workflow
    assert 'f"({status}; log follows)"' in workflow
    assert 'if log.with_suffix(".log.printed").exists():' in workflow
    assert 'with log.open(errors="replace") as source:' in workflow
    assert 'deque(source, maxlen=int(os.environ["BACKEND_LOG_TAIL_LINES"]))' in workflow
    assert 'line[:int(os.environ["BACKEND_LOG_LINE_CHARS"])]' in workflow
    assert 'print(f"::warning::Unable to read {log.name}: {error}")' in workflow
    assert "{len(complete_rows)}/{len(shards)} reports" in workflow
    assert "Test the 3.11 classifier child" in backend_job


def test_l3_enables_contract_suite_for_integration_tests() -> None:
    workflow = (
        Path(__file__).resolve().parents[2] / ".github/workflows/integration.yml"
    ).read_text()

    assert "CORSIA_CONTRACT_SUITE: '1'" in workflow
    assert '-m "integration"' in workflow
    assert "branches: [main, dev]" in workflow


def test_blocking_contexts_have_no_path_filter() -> None:
    workflow_root = REPO_ROOT / ".github/workflows"

    for filename, contexts in BLOCKING_CONTEXTS.items():
        workflow = (workflow_root / filename).read_text()
        for context in contexts:
            assert f"\n    name: {context}\n" in workflow, (filename, context)

    for filename, expected_consumer_jobs in RELEVANCE_CONSUMER_JOB_COUNTS.items():
        workflow = (workflow_root / filename).read_text()
        pull_request = workflow.split("  pull_request:\n", 1)[1].split(
            "  workflow_dispatch:", 1
        )[0]
        assert "branches: [main, dev]" in pull_request, filename
        assert "paths:" not in pull_request, filename
        assert "paths-ignore:" not in pull_request, filename
        assert workflow.count("uses: ./.github/actions/relevance") == 1, filename
        assert workflow.count("\n    needs: relevance\n") == expected_consumer_jobs, filename


# Whole-tree baselines two PRs can break together while each passes on its own merge ref (#2972).
DEV_COMMIT_BASELINE_WORKFLOWS = ("antipatterns.yml", "code-health.yml", "lint.yml")


def test_baseline_gates_also_run_on_each_dev_commit() -> None:
    for filename in DEV_COMMIT_BASELINE_WORKFLOWS:
        workflow = (REPO_ROOT / ".github/workflows" / filename).read_text()
        triggers = workflow.split("\non:\n", 1)[1].split("\nconcurrency:\n", 1)[0]
        assert "\n  push:\n    branches: [dev]\n" in triggers, filename
        concurrency = workflow.split("\nconcurrency:\n", 1)[1].split("\n\n", 1)[0]
        # A shared group would let a later merge cancel an earlier merge's run, losing which merge broke it.
        assert "github.event_name == 'push' && github.sha" in concurrency, filename


def test_dev_commits_that_change_source_wheels_save_them_for_every_pull_request() -> None:
    workflow = WORKFLOW.read_text()
    triggers = workflow.split("\non:\n", 1)[1].split("\nconcurrency:\n", 1)[0]
    push = triggers.split("\n  push:\n", 1)[1]
    assert push.startswith("    branches: [dev]\n    paths:\n")
    # Every input to the wheel and pip cache keys, so dev saves a new copy when one changes.
    assert re.findall(r"^      - (\S+)$", push, re.MULTILINE) == [
        "backend/requirements.lock",
        "backend/requirements.txt",
        "backend/requirements-test.txt",
        "backend/requirements_314t.py",
        ".github/workflows/unit-tests.yml",
    ]
    concurrency = workflow.split("\nconcurrency:\n", 1)[1].split("\n\n", 1)[0]
    # A shared group would let a later merge cancel the run that saves the wheels.
    assert "github.event_name == 'push' && github.sha" in concurrency
    backend_job = _workflow_job(workflow, "backend")
    # Saved before the tests, so a failing test does not lose the wheels.
    assert backend_job.index("uses: actions/cache/save@v4") < backend_job.index("-m pytest")
    # The build commands and interpreter live in the workflow file. Without it in the key, a
    # change to them would restore the old wheels and pass without its own build ever running.
    assert (
        "key: source-wheels-${{ runner.os }}-py3.14t-"
        "${{ hashFiles('.ci-314t-source-builds.txt', '.github/workflows/unit-tests.yml') }}"
    ) in backend_job

    macos_workflow = MACOS_WORKFLOW.read_text()
    macos_triggers = macos_workflow.split("\non:\n", 1)[1].split("\nconcurrency:\n", 1)[0]
    macos_push = macos_triggers.split("\n  push:\n", 1)[1]
    assert macos_push.startswith("    branches: [dev]\n    paths:\n")
    # The same inputs, with the macOS workflow file itself in place of unit-tests.yml.
    assert re.findall(r"^      - (\S+)$", macos_push, re.MULTILINE) == [
        "backend/requirements.lock",
        "backend/requirements.txt",
        "backend/requirements-test.txt",
        "backend/requirements_314t.py",
        ".github/workflows/unit-tests-macos.yml",
    ]
    macos_concurrency = macos_workflow.split("\nconcurrency:\n", 1)[1].split("\n\n", 1)[0]
    assert "unit-macos-" in macos_concurrency
    # A shared group would let a later merge cancel the run that saves the wheels.
    assert "github.event_name == 'push' && github.sha" in macos_concurrency
    macos_job = _workflow_job(macos_workflow, "backend-macos")
    # Saved before the tests, so a failing test does not lose the wheels.
    assert macos_job.index("uses: actions/cache/save@v4") < macos_job.index("-m pytest")
    # The build commands and interpreter live in the workflow file. Without it in the key, a
    # change to them would restore the old wheels and pass without its own build ever running.
    assert (
        "key: source-wheels-${{ runner.os }}-py3.14t-"
        "${{ hashFiles('.ci-314t-source-builds.txt', '.github/workflows/unit-tests-macos.yml') }}"
    ) in macos_job


def test_live_reviewer_proof_is_a_separate_static_workflow_dispatch_job() -> None:
    workflow = (REPO_ROOT / ".github/workflows/integration.yml").read_text()
    integration = _workflow_job(workflow, "integration")
    live_reviewer = _workflow_job(workflow, "live-reviewer")

    assert "name: Integration tests (L3)" in integration
    assert "timeout-minutes: 35" in integration
    assert "Run integration tests" in integration
    assert "Run bounded live Haiku reviewer proof" not in integration
    assert "!(github.event_name == 'workflow_dispatch' && inputs.live_reviewer)" in integration

    assert "name: Live host reviewer proof (Haiku)" in live_reviewer
    assert "github.event_name == 'workflow_dispatch'" in live_reviewer
    assert "inputs.live_reviewer" in live_reviewer
    assert "timeout-minutes: 30" in live_reviewer
    assert "Run bounded live Haiku reviewer proof" in live_reviewer


def _workflow_job(workflow: str, job_name: str) -> str:
    start = workflow.index(f"  {job_name}:\n")
    next_job = re.search(r"^  [A-Za-z][A-Za-z0-9_-]*:\n", workflow[start + 1 :], re.MULTILINE)
    end = start + 1 + next_job.start() if next_job else len(workflow)
    return workflow[start:end]


def _workflow_jobs(workflow: str) -> list[tuple[str, str]]:
    matches = list(re.finditer(r"^  ([A-Za-z][A-Za-z0-9_-]*):\n", workflow, re.MULTILINE))
    jobs = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(workflow)
        jobs.append((match.group(1), workflow[match.start() : end]))
    return jobs


def _workflow_pattern_env_value(workflow: str, env_name: str) -> str:
    match = re.search(rf"^env:\n  {env_name}: '([^']+)'$", workflow, re.MULTILINE)
    assert match, env_name
    return match.group(1)


def _relevance_pattern(workflow: str) -> str:
    preflight = _workflow_job(workflow, "relevance")
    match = re.search(r"^          patterns: (.+)$", preflight, re.MULTILINE)
    assert match, "relevance"
    pattern_reference = match.group(1)
    env_reference = re.fullmatch(r"\$\{\{ env\.([A-Z_]+) \}\}", pattern_reference)
    return _workflow_pattern_env_value(workflow, env_reference.group(1)) if env_reference else pattern_reference.strip("'")


def _grep_matches(pattern: str, changed_path: str) -> int:
    return subprocess.run(
        ["grep", "-Eq", pattern], input=f"{changed_path}\n", text=True, check=False
    ).returncode


def test_relevance_action_is_the_shared_fail_closed_producer_for_every_gated_job() -> None:
    action = RELEVANCE_ACTION.read_text()
    assert "event_name:" in action
    assert "base_ref:" in action
    assert "patterns:" in action
    assert "value: ${{ steps.detect.outputs.relevant }}" in action
    assert "git fetch --no-tags origin" in action
    assert "git merge-base" in action
    assert "git diff --name-only --no-renames -z" in action
    assert 'echo "relevant=false"' in action

    workflow_root = REPO_ROOT / ".github/workflows"
    actual_consumers = {
        path.name: tuple(
            name for name, job in _workflow_jobs(path.read_text()) if "needs: relevance" in job
        )
        for path in sorted(workflow_root.glob("*.yml"))
    }
    actual_consumers = {filename: jobs for filename, jobs in actual_consumers.items() if jobs}
    assert actual_consumers == RELEVANCE_CONSUMER_JOBS

    for filename, jobs in actual_consumers.items():
        workflow = (workflow_root / filename).read_text()
        preflight = _workflow_job(workflow, "relevance")
        assert "uses: ./.github/actions/relevance" in preflight, filename
        assert workflow.count("uses: ./.github/actions/relevance") == 1, filename
        assert "runs-on: ubuntu-24.04" in preflight, filename
        assert "fetch-depth: 0" in preflight, filename
        assert "id: detect" in preflight, filename
        assert "event_name: ${{ github.event_name }}" in preflight, filename
        assert "base_ref: ${{ github.base_ref }}" in preflight, filename
        assert "relevant: ${{ steps.detect.outputs.relevant }}" in preflight, filename
        assert RELEVANCE_ACTION_PATH in _relevance_pattern(workflow), filename
        for job_name in jobs:
            job = _workflow_job(workflow, job_name)
            assert "needs: relevance" in job, (filename, job_name)
            assert "if: ${{ !cancelled() && (" in job, (filename, job_name)
            assert "needs.relevance.result != 'success'" in job, (filename, job_name)
            assert "needs.relevance.outputs.relevant == 'true'" in job, (filename, job_name)
            steps = job.split("    steps:\n", 1)[1]
            assert steps.startswith(
                "      - name: Fail when relevance preflight did not succeed\n"
                "        if: ${{ needs.relevance.result != 'success' }}\n"
                "        run: |\n"
            ), (filename, job_name)
            assert "exit 1" in steps.split("\n      - ", 1)[0], (filename, job_name)
            assert "fetch-depth: 1" in job, (filename, job_name)
            assert "fetch-depth: 0" not in job, (filename, job_name)


def test_relevance_patterns_have_one_workflow_local_source() -> None:
    workflow_root = REPO_ROOT / ".github/workflows"
    for filename, env_name in RELEVANCE_PATTERN_ENV.items():
        workflow = (workflow_root / filename).read_text()
        pattern = _workflow_pattern_env_value(workflow, env_name)
        assert workflow.count(pattern) == 1, filename
        expected_reference = f"patterns: ${{{{ env.{env_name} }}}}"
        assert expected_reference in _workflow_job(workflow, "relevance"), filename
        for job_name in RELEVANCE_CONSUMER_JOBS[filename]:
            assert expected_reference not in _workflow_job(workflow, job_name), (filename, job_name)


def test_every_relevance_consumer_pattern_matches_its_required_paths() -> None:
    workflow_root = REPO_ROOT / ".github/workflows"
    for filename, jobs in RELEVANCE_CONSUMER_JOBS.items():
        workflow = (workflow_root / filename).read_text()
        cases = RELEVANCE_PATTERN_CASES[filename]
        pattern = _relevance_pattern(workflow)
        for job_name in jobs:
            for changed_path in (*cases["must_run"], f".github/workflows/{filename}", ".github/actions/relevance/action.yml"):
                assert _grep_matches(pattern, changed_path) == 0, (filename, job_name, changed_path, pattern)
            for changed_path in cases["must_skip"]:
                assert _grep_matches(pattern, changed_path) == 1, (filename, job_name, changed_path, pattern)


def _run_git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)


def _scratch_relevance_repo(tmp_path: Path, changed_path: str) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _run_git(repo, "init")
    _run_git(repo, "config", "user.email", "ci@example.test")
    _run_git(repo, "config", "user.name", "CI test")
    (repo / "README.md").write_text("base\n")
    _run_git(repo, "add", "README.md")
    _run_git(repo, "commit", "-m", "base")
    _run_git(repo, "branch", "-M", "main")
    _run_git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    changed = repo / changed_path
    changed.parent.mkdir(parents=True, exist_ok=True)
    changed.write_text("change\n")
    _run_git(repo, "add", changed_path)
    _run_git(repo, "commit", "-m", "change")
    return repo


def _run_relevance_action(
    repo: Path, tmp_path: Path, *, base_ref: str, patterns: str, event_name: str = "pull_request"
) -> tuple[subprocess.CompletedProcess[str], Path]:
    action = RELEVANCE_ACTION.read_text()
    run = textwrap.dedent(action.split("      run: |\n", 1)[1])
    github_output = tmp_path / "github-output"
    github_output.parent.mkdir(parents=True, exist_ok=True)
    environment = {
        **os.environ,
        "EVENT_NAME": event_name,
        "BASE_REF": base_ref,
        "PATTERNS": patterns,
        "GITHUB_OUTPUT": str(github_output),
    }
    result = subprocess.run(
        ["/bin/bash", "-e", "-c", run],
        cwd=repo,
        env=environment,
        text=True,
        capture_output=True,
        check=False,
    )
    return result, github_output


def test_relevance_action_fails_closed_and_emits_only_successful_results(tmp_path: Path) -> None:
    bogus_repo = _scratch_relevance_repo(tmp_path / "bogus", "README.md")
    bogus, bogus_output = _run_relevance_action(
        bogus_repo, tmp_path / "bogus", base_ref="missing", patterns="^backend/"
    )
    assert bogus.returncode != 0
    assert "::error::unable to fetch pull_request base ref origin/missing" in bogus.stderr
    assert not bogus_output.exists() or not bogus_output.read_text()

    unrelated_repo = _scratch_relevance_repo(tmp_path / "unrelated", "README.md")
    unrelated, unrelated_output = _run_relevance_action(
        unrelated_repo, tmp_path / "unrelated", base_ref="main", patterns="^backend/"
    )
    assert unrelated.returncode == 0, unrelated.stderr
    assert unrelated_output.read_text() == "relevant=false\n"

    matching_repo = _scratch_relevance_repo(tmp_path / "matching", "backend/example.py")
    matching, matching_output = _run_relevance_action(
        matching_repo, tmp_path / "matching", base_ref="main", patterns="^backend/"
    )
    assert matching.returncode == 0, matching.stderr
    assert matching_output.read_text() == "relevant=true\n"

    # A matching path comes first and is followed by more than a typical pipe
    # buffer of unrelated names. A producer-side pipe can receive SIGPIPE when
    # grep exits after this early match under `set -o pipefail`.
    large_repo = _scratch_relevance_repo(tmp_path / "large", "backend/match.py")
    bulk_dir = large_repo / "docs"
    bulk_dir.mkdir()
    for index in range(2_048):
        (bulk_dir / f"unrelated-change-{index:05d}-abcdefghijklmnopqrstuvwxyz.md").write_text("x\n")
    _run_git(large_repo, "add", "docs")
    _run_git(large_repo, "commit", "-m", "large unrelated change set")
    changed_paths = subprocess.run(
        ["git", "diff", "--name-only", "origin/main...HEAD"],
        cwd=large_repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert changed_paths.splitlines()[0] == "backend/match.py"
    assert len(changed_paths) > 65_536
    large_match, large_match_output = _run_relevance_action(
        large_repo, tmp_path / "large", base_ref="main", patterns="^backend/"
    )
    assert large_match.returncode == 0, large_match.stderr
    assert large_match_output.read_text() == "relevant=true\n"

    action_repo = _scratch_relevance_repo(
        tmp_path / "action", ".github/actions/relevance/action.yml"
    )
    action_change, action_change_output = _run_relevance_action(
        action_repo,
        tmp_path / "action",
        base_ref="main",
        patterns=RELEVANCE_ACTION_PATH_PATTERN,
    )
    assert action_change.returncode == 0, action_change.stderr
    assert action_change_output.read_text() == "relevant=true\n"

    renamed_repo = _scratch_relevance_repo(tmp_path / "renamed", "backend/example.py")
    _run_git(renamed_repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    (renamed_repo / "docs").mkdir()
    _run_git(renamed_repo, "mv", "backend/example.py", "docs/example.py")
    _run_git(renamed_repo, "commit", "-m", "rename backend example")
    renamed, renamed_output = _run_relevance_action(
        renamed_repo, tmp_path / "renamed", base_ref="main", patterns="^backend/"
    )
    assert renamed.returncode == 0, renamed.stderr
    assert renamed_output.read_text() == "relevant=true\n"

    renamed_to_backend_repo = _scratch_relevance_repo(tmp_path / "renamed-to-backend", "docs/example.py")
    _run_git(renamed_to_backend_repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    (renamed_to_backend_repo / "backend").mkdir()
    _run_git(renamed_to_backend_repo, "mv", "docs/example.py", "backend/example.py")
    _run_git(renamed_to_backend_repo, "commit", "-m", "rename docs example")
    renamed_to_backend, renamed_to_backend_output = _run_relevance_action(
        renamed_to_backend_repo, tmp_path / "renamed-to-backend", base_ref="main", patterns="^backend/"
    )
    assert renamed_to_backend.returncode == 0, renamed_to_backend.stderr
    assert renamed_to_backend_output.read_text() == "relevant=true\n"

    unicode_path = "backend/résumé notes.py"
    unicode_repo = _scratch_relevance_repo(tmp_path / "unicode", unicode_path)
    _run_git(unicode_repo, "config", "core.quotePath", "true")
    unicode_change, unicode_output = _run_relevance_action(
        unicode_repo,
        tmp_path / "unicode",
        base_ref="main",
        patterns=r"^backend/résumé notes\.py$",
    )
    assert unicode_change.returncode == 0, unicode_change.stderr
    assert unicode_output.read_text() == "relevant=true\n"

    dispatched, dispatched_output = _run_relevance_action(
        matching_repo,
        tmp_path / "dispatched",
        base_ref="",
        patterns="[",
        event_name="workflow_dispatch",
    )
    assert dispatched.returncode == 0, dispatched.stderr
    assert dispatched_output.read_text() == "relevant=true\n"


@pytest.mark.parametrize(
    ("changed_paths", "relevant"),
    [
        (("CHANGELOG.md",), "false"),
        (("CHANGELOG.md", "README.md"), "true"),
        (("CHANGELOG.md", "backend/module.py"), "true"),
        (("docs/CHANGELOG.md",), "true"),
        (("changelog.d/a-note.md",), "false"),
        (("CHANGELOG.md", "changelog.d/a-note.md"), "false"),
        (("changelog.d/a-note.md", "backend/module.py"), "true"),
        (("docs/changelog.d/a-note.md",), "true"),
        (("CHANGELOG.md", "pyproject.toml"), "false"),
    ],
)
def test_release_notes_do_not_start_the_unit_tests(
    tmp_path: Path, changed_paths: tuple[str, ...], relevant: str
) -> None:
    repo = _scratch_relevance_repo(tmp_path, changed_paths[0])
    for changed_path in changed_paths[1:]:
        (repo / changed_path).parent.mkdir(parents=True, exist_ok=True)
        (repo / changed_path).write_text("another change\n")
        _run_git(repo, "add", changed_path)
        _run_git(repo, "commit", "-m", "another change")
    result, output = _run_relevance_action(
        repo, tmp_path, base_ref="main", patterns=_relevance_pattern(WORKFLOW.read_text())
    )
    assert result.returncode == 0, result.stderr
    assert output.read_text() == f"relevant={relevant}\n"


def test_docs_drift_runs_the_old_identifier_test_on_every_pull_request() -> None:
    [job] = yaml.safe_load((REPO_ROOT / ".github/workflows/docs-drift.yml").read_text())["jobs"].values()
    [step] = [step for step in job["steps"] if "test_legacy_identifier_guard.py" in step.get("run", "")]
    assert "if" not in step and "continue-on-error" not in step


def test_relevance_action_fails_closed_when_diff_fails(tmp_path: Path) -> None:
    repo = _scratch_relevance_repo(tmp_path, "backend/example.py")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    real_git = shutil.which("git")
    assert real_git is not None
    fake_git = fake_bin / "git"
    fake_git.write_text(
        "#!/usr/bin/env bash\n"
        "if [[ \"$1\" == \"diff\" ]]; then exit 42; fi\n"
        f"exec {real_git} \"$@\"\n"
    )
    fake_git.chmod(0o755)

    action = RELEVANCE_ACTION.read_text()
    run = textwrap.dedent(action.split("      run: |\n", 1)[1])
    github_output = tmp_path / "github-output"
    result = subprocess.run(
        ["/bin/bash", "-e", "-c", run],
        cwd=repo,
        env={
            **os.environ,
            "EVENT_NAME": "pull_request",
            "BASE_REF": "main",
            "PATTERNS": "^backend/",
            "GITHUB_OUTPUT": str(github_output),
            "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        },
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode != 0
    assert not github_output.exists() or not github_output.read_text()


def test_every_workflow_uses_its_hosted_runner() -> None:
    workflow_root = REPO_ROOT / ".github/workflows"

    for path in sorted(workflow_root.glob("*.yml")):
        workflow = path.read_text()
        assert "self-hosted" not in workflow, path.name
        assert "mac-python" not in workflow, path.name
        assert "/opt/homebrew" not in workflow, path.name

    for filename, expected_jobs in LINUX_WORKFLOW_JOBS.items():
        workflow = (workflow_root / filename).read_text()
        assert workflow.count(LINUX_RUNNER) == expected_jobs, filename
        assert "macos-15" not in workflow, filename

    for filename, expected_jobs in MACOS_WORKFLOW_JOBS.items():
        workflow = (workflow_root / filename).read_text()
        assert workflow.count(MACOS_RUNNER) == expected_jobs, filename
        assert LINUX_RUNNER not in workflow, filename

    for filename, (linux_jobs, macos_jobs) in MIXED_RUNNER_WORKFLOW_JOBS.items():
        workflow = (workflow_root / filename).read_text()
        assert workflow.count(LINUX_RUNNER) == linux_jobs, filename
        assert workflow.count(MACOS_RUNNER) == macos_jobs, filename

    integration = (workflow_root / "integration.yml").read_text()
    assert "scripts/install-ci-safehouse" in integration
    assert "CORSIA_REQUIRE_SAFEHOUSE: '1'" in integration


def test_fixed_in_dev_never_checks_out_or_runs_pull_request_code() -> None:
    # pull_request_target gives this job a write-scoped token on a fork's merge.
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/fixed-in-dev.yml").read_text())

    # Exact keys: `defaults`, `container` or a job `permissions` would widen it.
    assert workflow.keys() == {"name", True, "permissions", "concurrency", "jobs"}
    assert workflow["permissions"] == {"contents": "read", "issues": "write"}
    assert list(workflow["jobs"]) == ["fixed-in-dev"]
    job = workflow["jobs"]["fixed-in-dev"]
    assert job.keys() == {"name", "if", "runs-on", "timeout-minutes", "env", "steps"}
    assert job["env"] == {
        "EVENT_NAME": "${{ github.event_name }}",
        "PR_BODY": "${{ github.event.pull_request.body }}",
        "REPO": "${{ github.repository }}",
        "PR_NUMBER": "${{ github.event.pull_request.number }}",
        "MERGE_SHA": "${{ github.event.pull_request.merge_commit_sha }}",
        "MAIN_SHA": "${{ github.sha }}",
        "RUN_URL": "${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}",
        "GH_TOKEN": "${{ secrets.GITHUB_TOKEN }}",
    }
    checkout, script = job["steps"]
    assert checkout == {"uses": "actions/checkout@v4", "with": {"fetch-depth": 0}}
    assert script.keys() == {"name", "run"}
    assert script["run"] == "python3 scripts/fixed_in_dev.py"


def test_fixed_in_dev_runs_once_for_each_merge() -> None:
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/fixed-in-dev.yml").read_text())

    triggers = workflow[True]  # YAML 1.1 reads the key `on` as true
    merged_into_dev = {"types": ["closed"], "branches": ["dev"]}
    assert triggers == {
        "pull_request": merged_into_dev,
        "pull_request_target": merged_into_dev,
        "push": {"branches": ["main"]},
    }
    assert " ".join(workflow["jobs"]["fixed-in-dev"]["if"].split()) == (
        "github.event_name == 'push' || (github.event.pull_request.merged == true && "
        "(github.event_name == 'pull_request_target') == "
        "(github.event.pull_request.head.repo.full_name != github.repository))"
    )
    # A fork's pull_request run can wait for approval; it must not hold the other.
    assert "github.event_name" in workflow["concurrency"]["group"]


def test_macos_only_files_run_in_separate_free_threaded_job() -> None:
    files = _macos_only_files()
    assert files, "macos_only_tests.txt lists no files"
    assert len(files) == len(set(files))
    for path in files:
        assert (REPO_ROOT / path).is_file(), path
        assert path.startswith("backend/tests/test_") and path.endswith(".py"), path

    workflow = WORKFLOW.read_text()
    macos_workflow = MACOS_WORKFLOW.read_text()
    backend_job = workflow.split("  frontend:", 1)[0]
    macos_job = macos_workflow.split("  backend-macos:", 1)[1]
    # The main shards exclude these files; the separate macOS job runs them.
    assert "backend/tests/macos_only_tests.txt" in backend_job
    assert 'macos_ignores+=("--ignore=$path")' in backend_job
    assert '"${macos_ignores[@]}"' in backend_job
    assert "non_macos_files" in backend_job
    assert "backend/tests/macos_only_tests.txt" in macos_job
    assert '"${files[@]}"' in macos_job
    assert '-m "not integration and not cloud_required"' in macos_job


def test_mac_workflows_start_pull_request_tests_only_when_marked_ready() -> None:
    # A skipped job counts as passed for a required check, so the jobs must not
    # be created on a push; only the ready_for_review type starts them.
    for path in (INTEGRATION_WORKFLOW, MACOS_WORKFLOW):
        workflow = yaml.safe_load(path.read_text())
        triggers = workflow[True]  # YAML 1.1 reads the key `on` as true
        assert triggers["pull_request"] == {
            "branches": ["main", "dev"],
            "types": ["ready_for_review"],
        }, path.name


def test_mac_jobs_take_a_mac_only_after_a_successful_preflight() -> None:
    for path, job_names in ((INTEGRATION_WORKFLOW, ("integration", "live-reviewer")), (MACOS_WORKFLOW, ("backend-macos",))):
        jobs = yaml.safe_load(path.read_text())["jobs"]
        for job_name in job_names:
            expression = jobs[job_name]["runs-on"].removeprefix("${{").removesuffix("}}").strip()
            # `&&` and `||` return an operand here as `and` and `or` do in Python.
            as_python = expression.replace("&&", "and").replace("||", "or")
            chosen = {
                result: eval(as_python.replace("needs.relevance.result", repr(result)), {"__builtins__": {}})
                for result in ("success", "failure", "cancelled", "skipped")
            }
            assert chosen == {
                "success": "macos-15", "failure": "ubuntu-24.04", "cancelled": "ubuntu-24.04", "skipped": "ubuntu-24.04",
            }, (path.name, job_name)
            # Whichever machine runs it, the job's first step still turns the check red.
            first = jobs[job_name]["steps"][0]
            assert first["if"] == "${{ needs.relevance.result != 'success' }}", (path.name, job_name)
            assert first["run"].rstrip().endswith("exit 1"), (path.name, job_name)


def test_unit_tests_workflow_has_no_macos_job() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text())
    for job_name, job in workflow["jobs"].items():
        assert job["runs-on"] == "ubuntu-24.04", job_name


def test_macos_workflow_shares_the_unit_test_relevance_pattern() -> None:
    def pattern(path: Path) -> str:
        workflow = yaml.safe_load(path.read_text())
        return workflow["env"]["UNIT_TEST_RELEVANCE_PATTERNS"]

    assert pattern(MACOS_WORKFLOW) == pattern(WORKFLOW)


def test_integration_workflow_has_no_push_trigger() -> None:
    # A push trigger would create the L3 job as skipped on a dev commit, and
    # skipped counts as passed for a required check.
    workflow = yaml.safe_load(INTEGRATION_WORKFLOW.read_text())
    triggers = workflow[True]  # YAML 1.1 reads the key `on` as true
    assert "push" not in triggers
    assert set(triggers) == {"pull_request", "workflow_dispatch"}


def test_shard_file_filter_drops_only_listed_files(tmp_path: Path) -> None:
    workflow = WORKFLOW.read_text()
    start = workflow.index("          non_macos_files() {\n")
    end = workflow.index("          }\n", start) + len("          }\n")
    function = textwrap.dedent(workflow[start:end])
    script = (
        "macos_only=(backend/tests/test_a.py backend/tests/test_c.py)\n"
        + function
        + "non_macos_files backend/tests/test_a.py backend/tests/test_b.py backend/tests/test_c.py\n"
    )
    result = subprocess.run(
        ["/bin/bash", "-e", "-c", script], text=True, capture_output=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["backend/tests/test_b.py"]

def test_backend_ci_runs_the_contract_suite() -> None:
    workflow = WORKFLOW.read_text()
    backend_job = workflow.split("  frontend:", 1)[0].split("  backend:", 1)[1]

    assert "CORSIA_CONTRACT_SUITE: '1'" in backend_job


def test_runtime_image_dependency_is_declared() -> None:
    runtime_requirements = RUNTIME_REQUIREMENTS.read_text().casefold().splitlines()
    locked_requirements = LOCKED_REQUIREMENTS.read_text().casefold().splitlines()

    assert "pillow==13.0.0" in runtime_requirements
    assert "pillow==13.0.0" in locked_requirements


def test_the_test_dependency_set_has_exactly_one_owner() -> None:
    """Every workflow that runs or type-checks the tests installs one file.

    mypy type-checks ``backend/tests/``, so ``lint.yml`` needs these too: without
    them pytest resolves to ``Any`` under ``ignore_missing_imports``, mypy cannot
    see that ``pytest.fail`` is ``NoReturn``, and it reports missing returns in
    helpers that never return. Those errors appear only in CI, so they land on
    whichever PR happens to be open rather than on the change that caused them.

    A literal list repeated per workflow is what let the environments drift in
    the first place, so the list living in exactly one place is the property
    under test -- not merely that some list exists. The expected packages are
    therefore never restated here: both sets are read from their own files, so
    this test cannot itself become the second owner it exists to forbid.

    Scoped to the shared ``.venv``, which is the environment that runs and
    type-checks ``backend/tests/``, because that is the environment whose
    dependency set can drift. A purpose-built throwaway venv for a different
    test tree is a separate environment, not a second owner of this one:
    ``code-health.yml`` deliberately builds one to run ``scripts/tests/``,
    which ``backend/pytest.ini`` never collects. Widening this scan to every
    ``pip`` invocation would fail that legitimate line.
    """
    declared = requirement_names(TEST_REQUIREMENTS)
    assert declared, f"{TEST_REQUIREMENTS.name} declares no packages"

    # requirements.txt is installed before this file in every workflow that
    # uses it, so anything declared in both is a second owner that can only
    # drift from the pinned runtime version.
    also_runtime = declared & requirement_names(RUNTIME_REQUIREMENTS)
    assert not also_runtime, (
        f"{sorted(also_runtime)} are declared in both {TEST_REQUIREMENTS.name} "
        f"and {RUNTIME_REQUIREMENTS.name}. The runtime file is installed first "
        "everywhere, so remove the test-file declaration."
    )

    workflow_root = REPO_ROOT / ".github/workflows"
    for path in sorted(workflow_root.glob("*.yml")):
        for line in path.read_text().splitlines():
            lowered = line.casefold()
            if ".venv/bin/pip install" not in lowered or " -r " in lowered:
                continue
            for package in declared:
                assert package not in lowered, (
                    f"{path.name} installs '{package}' into the shared .venv "
                    f"inline: {line.strip()!r}. Add it to "
                    "backend/requirements-test.txt and install that file "
                    "instead, so one owner cannot drift from another."
                )


def test_historical_scenario_tests_require_explicit_opt_in() -> None:
    for path in HISTORICAL_SCENARIO_TESTS:
        source = path.read_text()
        assert "CORSIA_SPRINT1_SCENARIOS_DIR" in source
        assert "Path.home()" not in source


def _test_root_step() -> str:
    workflow = WORKFLOW.read_text()
    step = "      - name: Select test root\n"
    start = workflow.index(step)
    run_start = workflow.index("        run: |\n", start) + len("        run: |\n")
    run_end = workflow.index("\n      - name:", run_start)
    return textwrap.dedent(workflow[run_start:run_end])


def test_backend_test_root_is_tmpfs_or_runner_temp(tmp_path: Path) -> None:
    github_env = tmp_path / "github-env"
    env = {
        **os.environ,
        "RUNNER_TEMP": str(tmp_path / "runner-temp"),
        "GITHUB_ENV": str(github_env),
    }
    result = subprocess.run(
        ["/bin/bash", "-e", "-c", _test_root_step()], text=True, capture_output=True, check=False, env=env,
    )
    assert result.returncode == 0, result.stderr
    values = dict(line.split("=", 1) for line in github_env.read_text().splitlines())
    if Path("/dev/shm").is_dir() and os.access("/dev/shm", os.W_OK):
        assert values == {"CI_TEST_ROOT": "/dev/shm/corsia-ci-l1"}
    else:
        assert values == {"CI_TEST_ROOT": str(tmp_path / "runner-temp")}
        assert "::warning::/dev/shm unavailable" in result.stdout


def test_backend_test_root_warns_when_tmpfs_is_unavailable(tmp_path: Path) -> None:
    github_env = tmp_path / "github-env"
    env = {**os.environ, "RUNNER_TEMP": str(tmp_path), "GITHUB_ENV": str(github_env)}
    script = _test_root_step().replace('/dev/shm', str(tmp_path / 'missing-shm'))
    result = subprocess.run(['/bin/bash', '-e', '-c', script], text=True, capture_output=True, env=env)
    assert result.returncode == 0, result.stderr
    assert '::warning::' in result.stdout
    assert github_env.read_text().strip() == f'CI_TEST_ROOT={tmp_path}'


def _run_e2e_port_assignment(
    tmp_path: Path,
    runner_name: str,
    occupied_port: int | None = None,
    lsof_exit: int | None = 1,
    lsof_diagnostic: str = "",
    runner_environment: str = "self-hosted",
) -> tuple[subprocess.CompletedProcess[str], list[str], str]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(parents=True)
    lsof_log = tmp_path / "lsof.log"
    if lsof_exit is not None:
        (fake_bin / "lsof").write_text(
            "#!/usr/bin/env bash\n"
            "printf '%s\\n' \"$*\" >> \"$FAKE_LSOF_LOG\"\n"
            "if [ -n \"${FAKE_LSOF_DIAGNOSTIC:-}\" ]; then printf '%s\\n' \"$FAKE_LSOF_DIAGNOSTIC\" >&2; fi\n"
            "if [ -n \"${FAKE_OCCUPIED_PORT:-}\" ] && [[ \"$*\" == *\":${FAKE_OCCUPIED_PORT}\"* ]]; then printf '%s\\n' 999; exit 0; fi\n"
            "exit \"$FAKE_LSOF_EXIT\"\n",
        )
        (fake_bin / "lsof").chmod(0o755)
    github_env = tmp_path / "github-env"
    env = {
        **os.environ,
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}" if lsof_exit is not None else str(fake_bin),
        "RUNNER_NAME": runner_name,
        "RUNNER_ENVIRONMENT": runner_environment,
        "GITHUB_ENV": str(github_env),
        "FAKE_LSOF_LOG": str(lsof_log),
        "FAKE_LSOF_DIAGNOSTIC": lsof_diagnostic,
    }
    if lsof_exit is not None:
        env["FAKE_LSOF_EXIT"] = str(lsof_exit)
    if occupied_port is not None:
        env["FAKE_OCCUPIED_PORT"] = str(occupied_port)
    result = subprocess.run(
        [str(E2E_PORT_HELPER)], text=True, capture_output=True, check=False, env=env,
    )
    lines = github_env.read_text().splitlines() if github_env.exists() else []
    return result, lines, lsof_log.read_text() if lsof_log.exists() else ""


def test_e2e_port_helper_uses_disjoint_slot_ports_and_refuses_before_e2e_local(
    tmp_path: Path,
) -> None:
    e2e_workflow = (REPO_ROOT / ".github/workflows/e2e.yml").read_text()
    assert "run: scripts/assign-e2e-runner-ports" in e2e_workflow
    assert "group: e2e-${{ github.ref }}" in e2e_workflow
    assert "cancel-in-progress: true" in e2e_workflow
    assigned: set[int] = set()

    for slot in range(1, 5):
        result, lines, lsof_log = _run_e2e_port_assignment(
            tmp_path / str(slot), f"mac-studio-corsia-runner-{slot}",
        )
        assert result.returncode == 0, result.stderr
        values = dict(line.split("=", 1) for line in lines)
        pair = {int(values["CORSIA_E2E_BACKEND_PORT"]), int(values["CORSIA_E2E_FRONTEND_PORT"])}
        assert pair == {32000 + 2 * (slot - 1), 32001 + 2 * (slot - 1)}
        assert not pair & {3110, 5178}
        assert not pair & assigned
        assigned |= pair
        assert lsof_log.count("-iTCP:") == 2

    hosted, lines, lsof_log = _run_e2e_port_assignment(
        tmp_path / "hosted", "GitHub Actions 7", runner_environment="github-hosted",
    )
    assert hosted.returncode == 0, hosted.stderr
    assert dict(line.split("=", 1) for line in lines) == {
        "CORSIA_E2E_BACKEND_PORT": "32000", "CORSIA_E2E_FRONTEND_PORT": "32001",
    }
    assert lsof_log.count("-iTCP:") == 2

    unknown, lines, lsof_log = _run_e2e_port_assignment(tmp_path / "unknown", "unverified")
    assert unknown.returncode != 0
    assert "Unexpected ci-integration runner" in unknown.stderr
    assert lines == []
    assert lsof_log == ""

    occupied, lines, lsof_log = _run_e2e_port_assignment(
        tmp_path / "occupied", "mac-studio-corsia-runner-2", occupied_port=32002,
    )
    assert occupied.returncode != 0
    assert "already listening (PID(s): 999)" in occupied.stderr
    assert lines == []
    assert "-t -nP -iTCP:32002" in lsof_log

    frontend_occupied, lines, lsof_log = _run_e2e_port_assignment(
        tmp_path / "frontend-occupied", "mac-studio-corsia-runner-2", occupied_port=32003,
    )
    assert frontend_occupied.returncode != 0
    assert "already listening (PID(s): 999)" in frontend_occupied.stderr
    assert lines == []
    assert "-t -nP -iTCP:32003" in lsof_log

    unexpected, lines, lsof_log = _run_e2e_port_assignment(
        tmp_path / "unexpected", "mac-studio-corsia-runner-1", lsof_exit=2,
        lsof_diagnostic="lsof: unsupported probe",
    )
    assert unexpected.returncode != 0
    assert "Could not inspect assigned E2E port :32000 (lsof exit 2)" in unexpected.stderr
    assert lines == []
    assert "-iTCP:32000" in lsof_log

    denied, lines, lsof_log = _run_e2e_port_assignment(
        tmp_path / "denied", "mac-studio-corsia-runner-1",
        lsof_diagnostic="lsof: can't get PID byte count: Operation not permitted",
    )
    assert denied.returncode != 0
    assert "Could not inspect assigned E2E port :32000" in denied.stderr
    assert lines == []
    assert "-iTCP:32000" in lsof_log

    missing, lines, lsof_log = _run_e2e_port_assignment(
        tmp_path / "missing", "mac-studio-corsia-runner-1", lsof_exit=None,
    )
    assert missing.returncode != 0
    assert "Could not inspect assigned E2E port :32000" in missing.stderr
    assert lines == []
    assert lsof_log == ""
