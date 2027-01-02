"""The command path shared by agent tools and the visible browser pane."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import replace
from functools import partial
from typing import Any, Sequence

from host_access import browser_cdp, browser_cli, browser_control, browser_dom_write, browser_field_values, browser_identity as identity
from host_access import browser_agent_verbs, browser_editable_text, browser_file_chooser, browser_fill_marks, browser_grant_cleanup, browser_history, browser_login_capture, browser_login_ready, browser_own_open, browser_pane_state, browser_saved_fills, browser_script_review, browser_session_reap, browser_step_lifecycle, browser_upload, browser_wrapped_click
from host_access.browser_session_state import BrowserSessionCleanupError, BrowserSessionError, BrowserSetupError, nothing_sent
from host_access.browser_url import _javascript_url
from tools.private_runtime_files import BROWSER_STAGING_DIR, private_runtime_path
from infra.product_events import emit_product_event

# Pane commands are the person's, so the agent password guard does not refuse them.
_PANE_COMMANDS = {("open",), ("back",), ("forward",), ("reload",), ("get", "url"),
                  ("get", "title"), ("set", "viewport"), ("set", "media")}
_COOKIE_COMMANDS = {"cookies", "state", "storage", "auth", "profiles", "stream", "dashboard", "connect",
                    ("network", "har"), ("network", "requests"), ("get", "cdp-url")}
_SECRET_REFUSAL = "browser cookies, saved sign-ins and stored logins are not available to agents"
_SCRIPT_REFUSAL = ("This command is unavailable in a browser session with a saved sign-in. "
                   "Use the browser tools to navigate and interact with the page.")
_CHROME_RESTARTED = "The browser had closed, so it was started again. Open the page you were on again."
logger = logging.getLogger(__name__)
_SAVED_DROPDOWN_REFUSAL = ("That target is a dropdown, and in a browser session with a saved sign-in a fill can't "
                           "choose a dropdown's option. Nothing was changed. Choose it with browser_input's select.")


def require_settled(runtime: Any) -> None:
    """Keep an unsettled client owned until its completion can be verified."""
    if runtime.attempt is not None:
        runtime.attempt = runtime.attempt.settled()
        if runtime.attempt.completion == "unknown":
            raise BrowserSessionError(browser_cli.BROWSER_BUSY)


def cap_wait(args: Sequence[str], timeout: float) -> tuple[Sequence[str], bool]:
    """Numeric native waits ignore the daemon timeout and otherwise block later commands."""
    limit = max(0, int((timeout - 1) * 1000))
    capped = len(args) == 2 and args[0] == "wait" and args[1].isdigit() and int(args[1]) > limit
    return (("wait", str(limit)) if capped else args), capped


async def preserve_cancelled(owner: Any, runtime: Any) -> None:
    """Cancellation of a client does not prove its owned daemon has died."""
    attempt = runtime.attempt
    settlement = attempt.settlement if attempt else None
    failed = settlement is None or settlement.done() and (settlement.cancelled() or not settlement.result())
    if attempt and attempt.completion == "unknown" and failed:
        await asyncio.shield(owner._record_failure(runtime, BrowserSessionCleanupError("browser client settlement is unresolved")))
        return
    try:
        observed = await asyncio.shield(owner._observe(runtime))
        if observed.alive:
            return
    except BrowserSessionCleanupError:
        pass
    await asyncio.shield(owner._close_one(runtime))


SESSION_RESTARTED = "The browser restarted; you may need to sign in again."


def restart_notice(notices: dict[str, str], thread_id: str, notice: str | None) -> str | None:
    """Prefix a fresh session's notice, once, with why its browser started again."""
    restart = notices.pop(thread_id, None)
    if restart is None:
        return notice
    return f"{restart} {notice}" if notice else restart




def _script_config(config: dict) -> bool:
    """Refuse launch hooks and extensions from native config or the backend environment."""
    names = {"initscripts", "initscript", "extensions", "extension", "plugins", "enable", "restorecheckfn", "args"}
    configured = any(str(key).replace("_", "").replace("-", "").lower() in names and value
                     for key, value in config.items())
    env = ("AGENT_BROWSER_INIT_SCRIPTS", "AGENT_BROWSER_EXTENSIONS", "AGENT_BROWSER_PLUGINS",
           "AGENT_BROWSER_ENABLE", "AGENT_BROWSER_RESTORE_CHECK_FN")
    launch_args = os.environ.get("AGENT_BROWSER_ARGS", "").lower()
    return configured or any(os.environ.get(key) for key in env) or "--load-extension" in launch_args


def _reviewed_script(args: Sequence[str], *, pane: bool, trusted_navigation: bool, config: dict) -> bool:
    """An agent's eval of one script text, the one script form a saved sign-in admits after its review.

    Other eval forms (a base64 or stdin script, extra arguments) and launch-time script configuration stay refused.
    """
    return (len(args) == 2 and args[0] == "eval" and not args[1].startswith("-") and not pane and
            not trusted_navigation and not _script_config(config))


def _saved_command(args: Sequence[str], *, pane: bool, single_dash_fill: bool = False, upload_dir: os.PathLike[str] | None = None) -> bool:
    """Admit only command shapes produced by the public browser callers (uploads: staged copies in ``upload_dir``)."""
    command = args[0]
    if command == "open" and len(args) == 2 and _javascript_url(args[1]):
        return False
    # The native CLI scans all argv for global flags before parsing fill text.
    # Its single-dash global flags are -p, -v and -q, and an attached or combined
    # form (-pios, -vq) may parse as one, so refuse any fill text starting with
    # them; other single-dash fill values are positional. Keep long options
    # refused even as fill text.
    checked = args[1:]
    if (single_dash_fill and command == "fill" and len(args) == 3 and
            not args[2].startswith("--") and args[2][:2] not in {"-p", "-v", "-q"}):
        checked = args[1:2]
    if any(arg.startswith("-") for arg in checked) and tuple(args) not in {
        ("snapshot", "-i"), ("wait", "--load", "networkidle")
    } and tuple(args[:2]) != ("screenshot", "--full"):
        return False
    if pane:
        return (command == "open" and len(args) == 2 or
                command in {"back", "forward", "reload"} and len(args) == 1 or
                tuple(args) in {("get", "url"), ("get", "title")} or
                tuple(args[:2]) == ("set", "viewport") and len(args) == 5 or
                tuple(args[:2]) == ("set", "media") and len(args) == 3 and args[2] in {"dark", "light"})
    return (command == "open" and len(args) == 2 or
            tuple(args) in {("snapshot",), ("snapshot", "-i"), ("get", "title"), ("get", "url"),
                            ("reload",), ("wait", "--load", "networkidle")} or
            command == "click" and len(args) == 2 and not args[1].startswith("-") or
            command == "fill" and len(args) == 3 and not args[1].startswith("-") or
            command == "wait" and len(args) == 2 and not args[1].startswith("-") or
            command == "screenshot" and (len(args) == 2 or len(args) == 3 and args[1] == "--full") and browser_upload.is_staged(args[-1], private_runtime_path(BROWSER_STAGING_DIR)) or
            command == "tab" and (len(args) == 1 or len(args) == 2 and args[1].lower() not in {"new", "close"}) or
            command == "upload" and len(args) >= 3 and not args[1].startswith("-") and
            all(browser_upload.is_staged(path, upload_dir) for path in args[2:]) or
            command in browser_agent_verbs.VERBS and browser_agent_verbs.admitted(args))


async def run(owner: Any, thread_id: str, args: Sequence[str], *, lease_id: str | None,
              timeout: float, show_window: bool | None, session: str, pane: bool = False,
              navigation_url: str | None = None, notice: bool = True) -> str:
    """Guard agent commands; a connected pane's own commands pass, so the person can leave a password page."""
    _validate(thread_id, args, timeout, show_window, pane)
    from host_access import browser_navigation
    args = browser_navigation.normalize_command(args)
    if navigation_url is not None:
        normalized_url = browser_navigation.normalize_url(navigation_url)
        if tuple(args) == ("eval", f"location.href = {json.dumps(navigation_url)}; 'navigating'"):
            args = ("eval", f"location.href = {json.dumps(normalized_url)}; 'navigating'")
        navigation_url = normalized_url
    try:
        config = await asyncio.to_thread(browser_cli.check_local_mode, args)
    except identity.BrowserIdentityError as exc:
        raise BrowserSetupError(str(exc)) from exc
    with nothing_sent():
        await owner._pin_native()
        runtime = await browser_session_reap.admit(owner, thread_id, lease_id=lease_id, show_window=show_window, session=session)
        if not pane and runtime.chrome is not None and runtime.chrome.exited:
            runtime = await _start_again(owner, runtime, lease_id=lease_id, show_window=show_window, session=session)
        trusted_navigation, open_url = browser_own_open.own_open(
            args, None if navigation_url is None or pane or _javascript_url(navigation_url) else navigation_url)
        await browser_grant_cleanup.lift_stranded_fence(owner, runtime, pane=pane)
        browser_grant_cleanup.require_unfenced(runtime, pane=pane)
        reviewed = (runtime.record.saved_sign_in and _reviewed_script(args, pane=pane, trusted_navigation=trusted_navigation, config=config) and
                    not browser_saved_fills.saved_fill_session(thread_id, runtime.record.session))
        if reviewed:
            # Before the action lock: a review can take tens of seconds, and the person's pane shares the lock.
            await browser_script_review.check(thread_id, args[1])
    owner._queued_actions += 1
    try:
        await runtime.action_lock.acquire()
    finally:
        owner._queued_actions -= 1
    try:
        with nothing_sent():
            browser_grant_cleanup.require_unfenced(runtime, pane=pane)
            # Decided here because a saved fill may have held the lock, and set the limit, while this command waited.
            filled = browser_saved_fills.saved_fill_session(thread_id, runtime.record.session)
            if (saved_sign_in := runtime.record.saved_sign_in) or filled:
                upload_dir = browser_upload.staging_dir(owner.socket_dir, thread_id) if args[0] == "upload" else None
                if (scripted := _script_config(config)) or not (trusted_navigation or reviewed and not filled or _saved_command(args, pane=pane, single_dash_fill=owner._native.version == "0.31.2", upload_dir=upload_dir)):
                    raise BrowserSessionError(browser_agent_verbs.refusal(args, read_tools=saved_sign_in and not scripted, launch_scripts=scripted and not pane) or (_SCRIPT_REFUSAL if saved_sign_in else browser_saved_fills.SAVED_FILL_SESSION_REFUSED))
        rendered = await _run_action(owner, runtime, thread_id, args, lease_id, timeout, pane, open_url, blank=reviewed)
        if (show_window or pane) and not rendered.startswith("Error:"):
            # A connected pane already shows the page, so only an agent's share reveals it.
            await _share(runtime, thread_id, reveal=not pane)
        if notice and not pane and runtime.record.profile_notice and not runtime.profile_notice_sent:
            runtime.profile_notice_sent = True
            rendered += "\n" + runtime.record.profile_notice
        return rendered
    finally:
        runtime.action_lock.release()


async def _start_again(owner: Any, runtime: Any, *, lease_id: str | None, show_window: bool | None, session: str) -> Any:
    """Close a session whose Chrome died or was quit, and admit a fresh one on the same saved sign-in.

    Its agent-browser daemon outlives Chrome, so without this every later command fails its page check.
    The first command to see the dead browser claims the restart: it alone queues the notice, which the
    fresh record takes once, and reports it. Another command racing it only waits on the same close.
    """
    record = runtime.record
    claimed = owner._sessions.get(record.thread_id) is runtime and record.thread_id not in owner._restart_notices
    if claimed:
        logger.info("managed Chrome exited outside a close; starting the browser again")
        owner._restart_notices[record.thread_id] = _CHROME_RESTARTED
    await owner._close_runtime(runtime)
    fresh = await owner._admit(record.thread_id, lease_id=lease_id or record.lease_id,
                               show_window=record.shared if show_window is None else show_window, session=session)
    if claimed:
        await asyncio.to_thread(emit_product_event, "browser_pane", "chrome_restarted", thread_id=record.thread_id)
    return fresh


async def _run_action(owner: Any, runtime: Any, thread_id: str, args: Sequence[str],
                      lease_id: str | None, timeout: float, pane: bool, open_url: str | None = None, *, blank: bool = False) -> str:
    command = partial(_command, owner, runtime, lease_id)
    opening_unlaunched_session = args[0] == "open" and runtime.record.binding is None
    guarded = not pane and not opening_unlaunched_session
    # A pane command is never a DOM write (_PANE_COMMANDS), so a marked field is always the agent's.
    shared_write = browser_pane_state.has_pane(thread_id) and browser_dom_write.is_dom_write(args)
    if not pane and args[0] in browser_agent_verbs.PERSON_INPUT and browser_pane_state.has_pane(thread_id):
        await asyncio.to_thread(emit_product_event, "browser_pane", "agent_write_refused", thread_id=thread_id,
                                properties={"command": args[0], "reason": "person_input"})
        raise BrowserSessionError(browser_agent_verbs.PANE_INPUT_REFUSAL)
    agents = () if pane else args  # what the two watches below follow: a pane's command is the person's
    with nothing_sent():
        before, endpoint = await browser_login_capture.pick_page(runtime, command, agents, needed=guarded or shared_write)
        access = browser_control.PageAccess(None, False)
        if guarded:
            access = await browser_control.check_page_access(
                thread_id, partial(browser_cdp.page_password_probe, endpoint), browser_own_open.checked_args(args, open_url),
                resolve=partial(browser_dom_write.target_node, command, endpoint), session=runtime.record.session,
                current_session=partial(owner.session_identity, thread_id), navigation_url=open_url,
                # The saved-login lookup runs only where the guard would send this command to the person for a password.
                login_ready=partial(browser_login_ready.ready_login, thread_id, runtime, command, endpoint))
            timeout = await browser_editable_text.time_for_read(thread_id, command, endpoint, args, timeout) if access.filled_field_visit else timeout
            # In a saved-fill session a screenshot first reads the page's snapshot, so a page showing a saved value isn't shot.
            await browser_saved_fills.refuse_screenshot_showing_value(thread_id, runtime.record.session, args, command, timeout)
    # A command the guard let through marks against a saved-login fill; capture marks each document typing passes through.
    async with (browser_fill_marks.agent_command(thread_id, runtime.record.session, endpoint, agents, run=command, before=before, navigation=open_url is not None and args[0] == "eval", profile=runtime.record.site_profile) as finished,
                await browser_login_capture.agent_writes(thread_id, endpoint, agents, runtime.record.site_profile, before) as writes):
        if not pane:
            browser_pane_state.agent_acted(thread_id)
        if shared_write:
            written = await browser_dom_write.counted_shared_action(command, endpoint, args, thread_id, partial(browser_pane_state.agent_acted, thread_id))
            return _noted(written, access.note)
        saved_sign_in = runtime.record.saved_sign_in
        if guarded and args[0] == "fill" and len(args) == 3 and await browser_dom_write.is_dropdown(command, endpoint, args[1]):
            # The native fill clears a dropdown's choice and still reports it filled. With the pane open a fill
            # chooses the option by value or label (browser_dom_write), so this route does the same.
            if saved_sign_in:
                # A saved sign-in takes a dropdown choice only as browser_input's select (a fixed shape in
                # browser_agent_verbs), never as a fill turned into one here.
                raise BrowserSessionError(_SAVED_DROPDOWN_REFUSAL)
            args = ("select", args[1], args[2])
        if args[0] == "upload" and not guarded:
            raise BrowserSessionError("there is no page open to upload to")
        history = saved_sign_in and not pane and args[0] in {"back", "forward"}
        browser_pane_state.page_command_starting(thread_id, tuple(args))
        async with browser_history.after_history_move(owner, runtime, thread_id, command, active=history):
            try:
                if args[0] == "upload":  # attached on the checked page's own target, never by agent-browser
                    result, unfinished = browser_cli.CommandResult(0, await browser_upload.attach(command, endpoint, args[1], args[2:], timeout, thread_id), ""), False
                else:
                    result, unfinished = await browser_wrapped_click.click_or_run(
                        owner, runtime, command, endpoint, args, lease_id=lease_id, timeout=timeout, document=None if open_url else access.visit)
                finished(not unfinished and not result.timed_out, result)
            finally:
                # Rule 7's marks land before the held pane restarts, and it restarts however the command ends.
                await writes.settle(then=partial(browser_pane_state.page_command_finished, thread_id, tuple(args)))
    if args[0] == "wait":
        error = browser_cli.json_object(result.stdout).get("error", "")
        if result.timed_out or isinstance(error, str) and "timed out" in error.lower():
            return _noted(browser_cli.WAIT_TIMED_OUT, access.note)
    if access.filled_field_visit and args[0] == "snapshot":
        hidden = await asyncio.to_thread(  # a long page takes seconds
            browser_field_values.hidden_snapshot, result, interactive="-i" in args)
        if hidden is None:
            return _noted(browser_control.SAVED_FILL_SNAPSHOT_WITHHELD if access.saved_fill else browser_control.FILLED_FIELD_SNAPSHOT_WITHHELD, access.note)
        result = hidden
    if blank:
        # Behind the review, a reviewed script's output never shows the page's sign-in cookies or passwords.
        checked = await browser_script_review.blank_result(endpoint, result)
        if checked is None:
            return _noted(browser_script_review.WITHHELD, access.note)
        result = checked
    rendered = owner._model_result(result, runtime.record)
    if saved_sign_in and not pane:
        rendered = browser_agent_verbs.saved_result(args, rendered, unfinished)
    if args[0] == "upload":
        rendered = result.stdout  # the checked document's address, and what shows now if it changed
    if args[0] == "tab" and len(args) == 2 and args[1] != "list" and not unfinished and not rendered.startswith("Error:"):
        browser_pane_state.target_changed(thread_id)
    # Only the open that starts a session reveals the pane tab, so a tab the person closed stays shut until
    # the next session instead of coming back on every later open.
    if opening_unlaunched_session and runtime.record.shared and not unfinished and not rendered.startswith("Error:"):
        browser_control.announce_browser_opened(thread_id)
    return _noted(rendered, access.note)


def _noted(text: str, note: str | None) -> str:
    """The command's result, with the one line about a step that couldn't be recorded."""
    return f"{text}\n{note}" if note else text


async def page_endpoint(owner: Any, thread_id: str) -> str:
    """Resolve a pane's page target through the same resolver and session as agent commands."""
    await owner._pin_native()
    runtime = await owner._admit(thread_id, lease_id=None, show_window=None, session="existing")
    return await browser_cdp.page_endpoint(partial(_command, owner, runtime, None))


async def browser_endpoint(owner: Any, thread_id: str) -> str:
    """Resolve the browser-level CDP endpoint for target-change notifications."""
    await owner._pin_native()
    runtime = await owner._admit(thread_id, lease_id=None, show_window=None, session="existing")
    return await browser_cdp.browser_endpoint(partial(_command, owner, runtime, None), "This browser couldn't be checked")


async def _share(runtime: Any, thread_id: str, *, reveal: bool) -> None:
    """The one transition of a running session from headless to shared with the person's pane.

    A session starts shared only when created with show_window (_admit), and that first open reveals
    the pane itself (_run_action). Every later share comes through here, after its command succeeded.
    """
    if runtime.record.shared:
        return
    runtime.record = replace(runtime.record, shared=True)
    if reveal:
        browser_control.announce_browser_opened(thread_id)
        await asyncio.to_thread(emit_product_event, "browser_pane", "shared_on_demand", thread_id=thread_id)


async def declare_person_step(owner: Any, thread_id: str, instruction: str) -> None:
    """Give the current shared-browser page to the person and arrange its observed completion."""
    await owner._pin_native()
    runtime = await owner._admit(thread_id, lease_id=None, show_window=None, session="existing")
    browser_grant_cleanup.require_unfenced(runtime)
    command = partial(_command, owner, runtime, None)
    endpoint = await browser_cdp.page_endpoint(command)
    await browser_control.declare_person_step(
        thread_id, partial(browser_cdp.page_password_probe, endpoint), instruction, session=runtime.record.session,
        current_session=partial(owner.session_identity, thread_id))
    # Shared only once the step exists, so a refused declaration leaves the session as it was.
    await _share(runtime, thread_id, reveal=True)


async def close_thread(owner: Any, thread_id: str, *, agent_close: bool = False) -> str:
    """Guard a close before entering the common session-end path; only the agent's own close ends its step."""
    if not isinstance(thread_id, str) or not thread_id:
        raise BrowserSessionError("browser close requires exact thread identity")
    runtime = owner._sessions.get(thread_id)
    if runtime is None:
        return "Browser session is already closed."
    if not await browser_session_reap.reap_unverified(owner, runtime):
        if browser_step_lifecycle.has_step(thread_id):
            await guard_close(owner, runtime)
        await owner._close_runtime(runtime, agent_close=agent_close)
    return browser_session_reap.close_message(runtime)


async def guard_close(owner: Any, runtime: Any) -> None:
    """Refuse a healthy page still owned by a step; a declined step or an unreachable page cannot block cleanup."""
    if runtime.record.terminal_state != "running":
        return
    command = partial(_command, owner, runtime, None)
    try:
        endpoint = await browser_cdp.page_endpoint(command)
        await browser_control.require_page_access(
            runtime.record.thread_id, partial(browser_cdp.page_password_probe, endpoint),
            ("close",), session=runtime.record.session,
        )
    except BrowserSessionCleanupError:
        return
    except BrowserSessionError as exc:
        if str(exc) not in {browser_control.PAGE_CHECK_FAILED, browser_control.PAGE_CHECK_REFUSED, browser_cli.BROWSER_BUSY,
                            browser_control.PASSWORD_DECLINED}:
            raise


async def end_session(thread_id: str, session: str, *, agent_close: bool = False, shutdown: bool = False) -> None:
    """Keep a failed step hook observable without preventing producer teardown."""
    try:
        await browser_step_lifecycle.step_event(
            thread_id, browser_step_lifecycle.Event("session_ended", session=session, agent_close=agent_close,
                                                    shutdown=shutdown),
        )
    except Exception:
        logging.getLogger(__name__).exception("browser session-end step hook failed for %s", thread_id)
        browser_step_lifecycle.discard_session(thread_id)
    finally:
        browser_control.browser_closed(thread_id)
        browser_fill_marks.forget(thread_id)
        browser_file_chooser.session_ended(thread_id)
        browser_login_capture.session_ended(thread_id, browser_login_capture.session_key(thread_id, session))


async def _command(owner: Any, runtime: Any, lease_id: str | None, args: Sequence[str], timeout: float) -> browser_cli.CommandResult:
    try:
        result, _unfinished = await owner._run_admitted(runtime, args, lease_id=lease_id, timeout=timeout)
    except browser_cli.CommandCancelled as exc:
        # The session has kept its evidence by now. On Python 3.11 asyncio.timeout turns only a plain CancelledError into
        # TimeoutError, so a caller's time limit would otherwise end as a cancelled call.
        raise asyncio.CancelledError from exc
    if result.timed_out or result.completion == "interrupted":
        raise BrowserSessionError(browser_cli.BROWSER_BUSY)
    return result


def _validate(thread_id: str, args: Sequence[str], timeout: float, show_window: bool | None, pane: bool) -> None:
    if not isinstance(thread_id, str) or not thread_id:
        raise BrowserSessionError("browser command requires exact thread identity")
    invalid_preference = show_window is not None and not isinstance(show_window, bool)
    if not args or not all(isinstance(arg, str) and arg for arg in args) or timeout <= 0 or invalid_preference:
        raise BrowserSessionError("browser command is invalid")
    if args[0] in {"close", "quit", "exit"}:
        raise BrowserSessionError("browser close requires owned session teardown")
    if (args[0] in _COOKIE_COMMANDS or tuple(args[:2]) in _COOKIE_COMMANDS or
            any(arg.split("=", 1)[0] in {"--state", "--profile", "--restore", "--restore-save"} for arg in args)):
        raise BrowserSessionError(_SECRET_REFUSAL)
    if pane and tuple(args[:1]) not in _PANE_COMMANDS and tuple(args[:2]) not in _PANE_COMMANDS:
        raise BrowserSessionError("a browser pane only navigates, reads its page's address and title, and sizes the page")
