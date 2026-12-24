"""Codex's version-pinned, bridge-only untrusted-worker launch boundary.

The credential-free capture test checked the entire Responses tools array,
including hosted tools, on start and resume for each listed version. Other
versions must refuse until captured.
The harness process itself is not OS-sandboxed; paths are enforced by CORSIA.
"""
from __future__ import annotations

import asyncio
import logging
import tomllib
from pathlib import Path

from infra.database import get_db
from infra.thread_confinement import ConfinementRecordDamaged, read_dirs
from subagents.cc_confinement import ConfinementRefused
from subagents.codex_versions import CAPTURED_CODEX_VERSIONS, captured_versions
from tools.confined_reads import UNTRUSTED_READ_TOOLS

log = logging.getLogger(__name__)

_NOT_LIMITED_TO_READING = (
    "Couldn’t start this read-only agent on Codex: it couldn’t be limited to reading files. Choose another model."
)

# Each listed version passed the full-array capture on start and resume.
# CONFIG keys appear in core/config.schema.json for every listed version;
# tools/spec_plan.rs and the capture cover tool planning and observed requests.
# Environment tools independently enable apply_patch, even with shell disabled.
CONFIG = (
    # Prevent plugin startup sync's hard-coded GitHub/ChatGPT requests too.
    "features.plugins=false",
    "features.stable_environment_tools=false",
    "features.view_image=false",
    "features.deferred_executor=false",
    "features.token_budget=false",
    "features.current_time_reminder=false",
    "features.send_message_to_user_async=false",
    "features.tool_suggest=false",
    "features.tool_search=false",
    "notify=[]",
)
# Codex's config/read reply leaves these launch settings out, so a start can't compare them.
# The capture test covers what they turn off, and fails if a version starts reporting them.
UNREPORTED_SETTINGS = frozenset({
    "tools.experimental_request_user_input.enabled",
    "tools.update_plan.enabled",
})


def confined_dirs(thread_id: str | None):
    if not thread_id:
        return None
    db = get_db()
    try:
        try:
            return read_dirs(thread_id, db)
        except ConfinementRecordDamaged as exc:
            raise ConfinementRefused(str(exc)) from exc
    finally:
        db.close()


def neutral_working_dir(thread_id: str) -> str:
    """Create the worker's empty launch directory outside staged content."""
    from infra.config import RUNTIME_DIR

    # Not the staged content, its ancestors, a repository, or the auth home.
    directory = RUNTIME_DIR / "codex-confined-cwd" / thread_id
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return str(directory.resolve())


def assert_tools(definitions) -> None:
    """Refuse any surface other than exactly the four bridge read functions."""
    names = []
    for definition in definitions:
        tool = definition.get("function", definition)
        if definition.get("type") != "function" or tool.get("name") not in UNTRUSTED_READ_TOOLS:
            raise ConfinementRefused(_NOT_LIMITED_TO_READING)
        names.append(tool["name"])
    if len(names) != len(UNTRUSTED_READ_TOOLS) or set(names) != UNTRUSTED_READ_TOOLS:
        raise ConfinementRefused(_NOT_LIMITED_TO_READING)


def prepare_launch(session) -> None:
    """Bind persisted confinement to every ordinary or alternate launch path."""
    session.confined = confined_dirs(session.corsia_thread_id) is not None
    if not session.confined:
        return
    if session.fork_id is not None:
        from core.fork_types import ProviderForkRejected

        raise ProviderForkRejected("Couldn’t start this read-only agent on Codex: it can’t fork. Choose another model.")
    if session.control_only:
        raise ConfinementRefused("Couldn’t start this read-only agent on Codex: CORSIA can’t run this request. Choose another model.")
    if session.sandbox_mode != "read-only" or session.approval_policy != "never":
        raise ConfinementRefused("Couldn’t start this read-only agent on Codex: CORSIA couldn’t keep it read-only. Choose another model.")
    assert_tools(session.dynamic_tools)
    session.working_dir = neutral_working_dir(session.corsia_thread_id)


async def verify_version(binary: str | None = None) -> None:
    """Admit only the binary version whose complete model request was captured."""
    if binary is None:
        from infra.db_async import run_in_db
        from subagents.codex_runtime_config import codex_binary, codex_connection

        binary = await run_in_db(lambda: codex_binary(codex_connection()))
    process = await asyncio.create_subprocess_exec(
        binary, "--version", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), 10)
    except BaseException:
        if process.returncode is None:
            process.kill()
            await process.wait()
        raise
    version = output.decode(errors="replace").strip()
    if process.returncode != 0 or version not in CAPTURED_CODEX_VERSIONS:
        versions = captured_versions()
        supported = ", ".join(versions[:-1]) + " and " + versions[-1] if len(versions) > 1 else versions[0]
        raise ConfinementRefused(
            f"Couldn’t start this read-only agent on Codex {version.removeprefix('codex-cli ') or '(version unknown)'}: "
            f"read-only agents work only on Codex {supported}. "
            "Switch Codex to one of those, or choose another model."
        )


def _launch_args() -> list[str]:
    from subagents.managed_launch import codex_app_server_governance_args

    return [*codex_app_server_governance_args(), *config_args()]


def launch_settings() -> dict[str, object]:
    """Every setting other than a feature that a confined launch fixes, with its value."""
    args = _launch_args()
    pairs = [value.partition("=") for flag, value in zip(args, args[1:]) if flag == "-c"]
    return {
        name: tomllib.loads(f"value={raw}")["value"]
        for name, _, raw in pairs if not name.startswith("features.")
    }


def features_off() -> frozenset[str]:
    """Every Codex feature a confined launch turns off, read from its own switches."""
    args = _launch_args()
    disabled = {name for flag, name in zip(args, args[1:]) if flag == "--disable"}
    return frozenset(disabled | {
        value.removeprefix("features.").removesuffix("=false")
        for value in args if value.startswith("features.") and value.endswith("=false")
    })


async def assert_captured_launch(session) -> None:
    """Refuse a confined start unless Codex reports the features and settings the capture ran with.

    Asks Codex what it resolved, not what CORSIA passed. A partial or unreadable
    reply refuses too, and so does no reply or Codex exiting. UNREPORTED_SETTINGS
    are the launch settings this can't see.
    """
    if not session.confined:
        return
    try:
        changed = await _changed_features(session) or await _changed_settings(session)
    except (RuntimeError, OSError, AttributeError, KeyError, TypeError, ValueError) as exc:
        # The error can quote the settings themselves, so only its kind is kept.
        log.warning("Read-only Codex agent refused: Codex settings unreadable: %s", type(exc).__name__)
        raise ConfinementRefused(_NOT_LIMITED_TO_READING) from None
    if changed:
        log.warning("Read-only Codex agent refused: not as checked: %s", ", ".join(sorted(changed)))
        raise ConfinementRefused(_NOT_LIMITED_TO_READING)


async def _changed_features(session) -> set[str]:
    """Features that differ from the version's own defaults minus what CORSIA turns off.

    Turning a default feature off is fine. A switched-off feature missing from the reply is not.
    """
    # Above the number of features any listed version has, so one page holds all.
    reply = await session._request("experimentalFeature/list", {"limit": 1000})
    rows = {row["name"]: (row["enabled"], row["defaultEnabled"]) for row in reply["data"]}
    if reply.get("nextCursor"):
        raise ValueError("the list is longer than one page")
    off = features_off()
    return (off - rows.keys()) | {
        name for name, (on, default) in rows.items()
        if on is not False and (name in off or default is not True)
    }


async def _changed_settings(session) -> set[str]:
    """Settings whose resolved value differs from the one the capture ran with."""
    from subagents.codex_env import governed_codex_model_catalog_path

    home = Path(session.codex_home) if session.codex_home else None
    captured = {
        **launch_settings(),
        "mcp_servers": {},
        "model_catalog_json": str(governed_codex_model_catalog_path(home, confined=True)),
    }
    reply = await session._request("config/read", {"includeLayers": False, "cwd": session.working_dir})
    return {
        name for name, value in captured.items()
        if name not in UNREPORTED_SETTINGS and _reported(reply["config"], name) != value
    }


def _reported(config: dict, name: str) -> object:
    """The value at a dotted setting name; one that is missing raises."""
    value: object = config
    for part in name.split("."):
        value = value[part]  # type: ignore[index]
    return value


def tool_surface(working_dir: str, session, confined: bool = False):
    """Freeze the shared read projection, or validate the existing live handle."""
    from subagents.codex_runtime_errors import CodexPreparedContextStale

    if session is not None:
        registry = getattr(session, "tool_registry", None)
        if registry is None:
            raise CodexPreparedContextStale(
                "Codex app-server handle has no frozen CORSIA tool registry"
            )
        tools = tuple(getattr(session, "dynamic_tools", ()) or ())
        if confined:
            assert_tools(tools)
            if not getattr(session, "confined", False):
                raise CodexPreparedContextStale("Confined Codex requires a confined live handle")
        return registry, tools
    from subagents.harness_tool_bridge import build_tool_registry, dynamic_tool_definitions

    registry = build_tool_registry(working_dir)
    return registry, dynamic_tool_definitions(registry, confined)


def config_args() -> list[str]:
    """Render pinned native-tool controls after all ordinary launch overrides."""
    return [part for value in CONFIG for part in ("-c", value)]
