# Runtime helpers for local services.

lifecycle_log_prefix() {
    if [ "${_CORSIA_LIFECYCLE_ENVELOPE_ACTIVE:-false}" = true ]; then
        printf '%s ' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    fi
}

lifecycle_say() { lifecycle_log_prefix; printf '%s\n' "$1"; }

# Compare literal paths first, then their physical directories when they exist.
same_directory() {
    local left="$1" right="$2" left_real right_real
    [ "$left" != "$right" ] || return 0
    left_real="$(cd -P "$left" 2>/dev/null && pwd)" || return 1
    right_real="$(cd -P "$right" 2>/dev/null && pwd)" || return 1
    [ "$left_real" = "$right_real" ]
}

# CORSIA runs one backend, so a lifecycle verb takes no service selector.
# --force is the only argument these verbs accept. Anything else -- a bare
# word like `server`, or a mistyped option like `--forse` -- is rejected
# rather than ignored, so a command that does not mean what the user typed
# cannot proceed and report success.
#
# This must return nonzero: `fail` only echoes, and under `set -e` a dispatch
# branch ending in `fail` returns echo's 0 and reports success for a command
# that did nothing.
require_no_extra_lifecycle_args() {
    local verb="$1" arg
    shift
    for arg in "$@"; do
        [ "$arg" = "--force" ] && continue
        fail "Unexpected argument '$arg'. Usage: corsia $verb [--force]"
        return 1
    done
}

# Once the CORSIA app adopts an install it runs its own service on that state
# root and records it in service.json (its app folder, service_file). A second
# backend on the same state root would share one database, so start and restart
# from a source checkout refuse. The app runs this same script on that root and
# is never refused. A missing file, or one without state_dir, leaves the install
# unclaimed; a file that cannot be read is treated as claimed.
refuse_if_app_owns_install() {
    is_app_mode && return 0
    local verdict
    verdict="$(cd "$BACKEND_DIR" && "$PYTHON" -I -B -c '
import os, sys
sys.path.insert(0, sys.argv[1])
from infra.platform_paths import app_metadata_dir
from infra.service_file import SERVICE_FILE, service_file_state_dir
path = app_metadata_dir() / SERVICE_FILE
try:
    claimed = service_file_state_dir(path)
except ValueError:
    print("unreadable", path)
else:
    if claimed is not None and str(claimed) == os.path.realpath(sys.argv[2]):
        print("owned", path)
' "$BACKEND_DIR" "$CORSIA_STATE_DIR" 2>/dev/null)" || verdict="unreadable service.json"
    case "$verdict" in
        owned*)
            fail "The CORSIA app owns this install (${verdict#owned }). Use the CORSIA app to start or restart it."
            return 1
            ;;
        unreadable*)
            fail "Cannot read the CORSIA app's ${verdict#unreadable }, so this install may belong to the app. Use the CORSIA app, or fix that file."
            return 1
            ;;
    esac
    return 0
}

# The health check before update, restart and stop drains gets the window
# decided for this fix, shorter than the 60-second drain cap.
DRAIN_HEALTH_WINDOW_SECONDS=30
# Every request to this machine's own backend goes direct: a proxy may not reach
# this loopback, or may answer for a closed port.
loopback_curl() { curl --noproxy '*' "$@"; }

probe_backend_health() {
    loopback_curl -sf --max-time "${1:-3}" "http://127.0.0.1:$BACKEND_PORT/api/health" > /dev/null 2>&1
}

is_backend_running() { probe_backend_health "$@"; }

backend_listener_state() {
    local rc
    if probe_backend_health; then
        printf 'healthy\n'
    else
        rc=$?
        if [ -n "$(backend_pids)" ] || [ "$rc" -eq 28 ]; then
            printf 'unhealthy\n'
        else
            printf 'down\n'
        fi
    fi
}

# A healthy backend must publish readiness within one minute of its last visible
# progress. Before the port binds, progress is the service's own startup-progress
# file (backend/infra/startup_progress.py), which a schema migration keeps
# rewriting while it works; a service that never writes one gets one minute in
# total, as before. Provider catalog refresh and durable inbox recovery continue
# as owned post-readiness work; this bound covers only the critical database and
# continuity path.
CORSIA_HEALTH_WAIT_SECONDS="${CORSIA_HEALTH_WAIT_SECONDS:-60}"
# However long a start keeps progressing, it ends here: the larger of 15 minutes
# and 60 seconds per GiB of database. The slowest migration measured so far
# (backup, a whole-table rebuild and its checks) costs about 23 s per GiB.
CORSIA_STARTUP_CEILING_SECONDS="${CORSIA_STARTUP_CEILING_SECONDS:-900}"
CORSIA_STARTUP_SECONDS_PER_GIB="${CORSIA_STARTUP_SECONDS_PER_GIB:-60}"
CORSIA_DRAIN_MAX_WAIT="${CORSIA_DRAIN_MAX_WAIT:-60}"

runtime_epoch_seconds() { date +%s; }

startup_progress_file() { echo "${CORSIA_STATE_DIR:-}/runtime/startup-progress.json"; }

# "<pid> <seq> <phase>" from the starting service's progress file. The service
# writes pid, seq and phase first, so bash reads them without an interpreter.
read_startup_progress() {
    local file line=""
    file="$(startup_progress_file)"
    [ -f "$file" ] || return 1
    IFS= read -r line < "$file" || [ -n "$line" ] || return 1
    [[ "$line" =~ ^\{\"schema\":\ 1,\ \"pid\":\ ([0-9]+),\ \"seq\":\ ([0-9]+),\ \"phase\":\ \"([a-z_]+)\" ]] \
        || return 1
    echo "${BASH_REMATCH[1]} ${BASH_REMATCH[2]} ${BASH_REMATCH[3]}"
}

# launchd's process for the service being started, or nothing when no job is
# loaded or this shell does not manage one.
startup_service_pid() {
    declare -F service_loaded_pid > /dev/null || return 0
    service_is_loaded || return 0
    service_loaded_pid 2>/dev/null || :
}

startup_ceiling_seconds() {
    local db="${CORSIA_STATE_DIR:-}/corsia.db" bytes ceiling
    bytes="$(stat -c %s "$db" 2>/dev/null || stat -f %z "$db" 2>/dev/null)" || bytes=0
    case "$bytes" in ''|*[!0-9]*) bytes=0 ;; esac
    ceiling=$(( (bytes + 1073741823) / 1073741824 * CORSIA_STARTUP_SECONDS_PER_GIB ))
    [ "$ceiling" -ge "$CORSIA_STARTUP_CEILING_SECONDS" ] || ceiling="$CORSIA_STARTUP_CEILING_SECONDS"
    [ "$ceiling" -ge "$CORSIA_HEALTH_WAIT_SECONDS" ] || ceiling="$CORSIA_HEALTH_WAIT_SECONDS"
    echo "$ceiling"
}

# Waits while the service is starting and still visibly working. Fails at once
# when its process exits or launchd replaces it, or when it reports a failed
# startup; after a minute with no progress; or at the ceiling.
wait_for_backend_health() {
    local started_at now elapsed idle_since ceiling tty=0 line_open=0
    local pid first_pid="" progress last_progress="" phase="" shown_phase="" why=idle
    [ -t 1 ] && tty=1
    started_at="$(runtime_epoch_seconds)"
    idle_since="$started_at"
    ceiling="$(startup_ceiling_seconds)"
    while :; do
        if is_backend_running; then
            [ "$line_open" -eq 0 ] || echo
            return 0
        fi
        now="$(runtime_epoch_seconds)"
        elapsed=$(( now - started_at ))
        pid="$(startup_service_pid)"
        if [ -n "$first_pid" ] && [ "$pid" != "$first_pid" ]; then
            if [ -n "$pid" ]; then
                why=restarted
                break
            fi
            if ! kill -0 "$first_pid" 2>/dev/null; then
                why=exited
                break
            fi
        fi
        [ -n "$first_pid" ] || first_pid="$pid"
        if [ -n "$pid" ] && progress="$(read_startup_progress)" \
            && [ "${progress%% *}" = "$pid" ]; then
            phase="${progress##* }"
            if [ "$phase" = failed ]; then
                why=failed
                break
            fi
            if [ "$progress" != "$last_progress" ]; then
                last_progress="$progress"
                idle_since="$now"
            fi
        fi
        case "$phase" in
            backing_up|migrating|validating)
                if [ "$shown_phase" != upgrading ]; then
                    [ "$line_open" -eq 0 ] || echo
                    line_open=0
                    lifecycle_say "  CORSIA is upgrading its data; this can take several minutes on a large database…"
                    shown_phase=upgrading
                fi
                ;;
        esac
        if [ "$tty" -eq 1 ]; then
            if [ "$elapsed" -ge 10 ]; then
                printf '\r  Starting CORSIA… (%ss)' "$elapsed"
            else
                printf '\r  Starting CORSIA…'
            fi
            line_open=1
        elif [ "$elapsed" -eq 0 ] || [ "$elapsed" -eq 30 ]; then
            lifecycle_say "  Starting CORSIA…"
        fi
        if [ "$elapsed" -ge "$ceiling" ]; then
            why=ceiling
            break
        fi
        [ $(( now - idle_since )) -lt "$CORSIA_HEALTH_WAIT_SECONDS" ] || break
        sleep 1
    done
    [ "$line_open" -eq 0 ] || echo
    case "$why" in
        restarted) fail "CORSIA stopped while starting, and launchd started it again." ;;
        exited) fail "CORSIA stopped while starting." ;;
        failed) fail "CORSIA reported that it could not start." ;;
        ceiling) fail "CORSIA was still starting after ${elapsed} seconds, the most one start may take." ;;
        *)
            if [ -n "$last_progress" ]; then
                fail "CORSIA stopped making progress while starting: nothing changed for ${CORSIA_HEALTH_WAIT_SECONDS} seconds."
            else
                fail "CORSIA didn't finish starting within ${CORSIA_HEALTH_WAIT_SECONDS} seconds."
            fi
            ;;
    esac
    lifecycle_say "     Run 'corsia logs' to see why (log: ${BACKEND_LOG:-the backend log})."
    return 1
}

# The interface every CORSIA listener binds, from the one Python reader
# (backend/infra/bind_host.py). An unknown or mismatched setup refuses here,
# with the fix on stderr, before anything is stopped, drained or rendered.
resolve_bind_host() {
    (cd "$BACKEND_DIR" && "$PYTHON" -m cli bind-host ${BOOTSTRAP_CONFIG:+--bootstrap "$BOOTSTRAP_CONFIG"})
}

# Saved in Settings › System and printed only while Let other devices connect is on.
resolve_remote_address() {
    (cd "$BACKEND_DIR" && "$PYTHON" -m cli remote-address ${BOOTSTRAP_CONFIG:+--bootstrap "$BOOTSTRAP_CONFIG"})
}

print_endpoints() {
    echo "  Local:     http://localhost:$BACKEND_PORT"
    local outside_address
    outside_address="$(resolve_remote_address 2>/dev/null)" || outside_address=""
    [ -n "$outside_address" ] && echo "  Outside address: $outside_address"
    return 0
}

# `start --open`, the install's last step: recheck and summarize the model
# sources with a short-lived key, name the installed version, open the browser.
# The summary is information, never a reason to fail a healthy start.
open_after_start() {
    run_sources_cli recheck || :
    open_browser
}

# The installed release as a person reads it. A packaged app replaces it with
# its bundle version (corsia.d/app_mode.sh).
installed_release_label() {
    local version commit
    version="$(git -C "$CORSIA_DIR" describe --tags --always 2>/dev/null)" || version=unknown
    commit="$(git -C "$CORSIA_DIR" rev-parse --short HEAD 2>/dev/null)" || commit=unknown
    echo "CORSIA $version (commit $commit)"
}

open_browser() {
    local url="http://localhost:$BACKEND_PORT" release
    echo "     ready at $url"
    release="$(installed_release_label)"
    if command -v open > /dev/null 2>&1 && open "$url"; then
        echo "     Opening your browser…  Installed $release."
    else
        echo "     Open $url in your browser.  Installed $release."
    fi
}

# Release one exact operation. The server does so only while that operation is
# active, so it is asked directly: a status read first would leave the hold on,
# unmentioned, whenever that read failed.
cancel_failed_drain() {
    local drain_url="$1" operation_id="${2:-${CORSIA_RESTART_OPERATION_ID:-}}" answer status
    # A caller that terminates the service next sets DRAIN_FAILURE_ACTION=hold.
    # Releasing the hold for it would readmit work into the gap before teardown
    # and then kill that work without a recovery registration. The surviving
    # hold is safe: startup adopts any pre-bounce phase and settles it.
    if [ "${DRAIN_FAILURE_ACTION:-release}" = hold ] \
        || [ "${_CORSIA_LIFECYCLE_ENVELOPE_ACTIVE:-}" = true ]; then
        return 0
    fi
    if [ -z "$operation_id" ]; then
        warn "Could not cancel drain mode without its exact operation id"
        return 1
    fi
    answer="$(loopback_curl -sf --max-time 5 -o /dev/null --write-out '%{http_code}' \
        -X DELETE "${drain_url}&operation_id=${operation_id}" 2>/dev/null)" && return 0
    status=$?
    # 409: this operation holds nothing. 7: no server is listening to hold it.
    if [ "$answer" = 409 ] || [ "$status" -eq 7 ]; then
        return 0
    fi
    warn "Could not cancel drain mode after failed drain"
    return 1
}

# Release a direct CLI operation using the exact id available when its owner
# exits. The lifecycle command can acquire that id after this wrapper begins.
_corsia_manual_restart_cleanup() {
    local status="$1" operation_id="${CORSIA_RESTART_OPERATION_ID:-}"
    trap '' HUP INT TERM
    trap - EXIT
    if [ -z "$operation_id" ]; then
        :
    elif [ -z "${_corsia_update_stopping:-}" ]; then
        # Teardown has not begun, so the running backend survives and nothing
        # else will settle its hold. A signal that ends this shell inside the
        # drain wait reaches here with the wait's DRAIN_FAILURE_ACTION=hold still
        # set, and with status 0 for TERM, so neither may decide this.
        DRAIN_FAILURE_ACTION=release cancel_failed_drain \
            "$(current_drain_url)" "$operation_id" || :
    elif [ "$status" -ne 0 ] && [ "$status" -lt 128 ] \
        && [ "${_corsia_unconfirmed_bootout:-false}" != true ]; then
        # A teardown that a signal cut short, or that was never confirmed, keeps
        # the hold: the old backend may be dying, and startup settles it.
        cancel_failed_drain \
            "$(current_drain_url)" "$operation_id" || :
    fi
    return "$status"
}

# A detached restart shell is the existing lifecycle owner after the HTTP
# response returns. The outer envelope owns backend-launched failures. Direct
# CLI invocations retain normal errexit semantics and clean up on shell exit.
run_owned_restart_lifecycle() {
    if [ "${_CORSIA_LIFECYCLE_ENVELOPE_ACTIVE:-}" = true ]; then
        "$@"
        return $?
    fi
    local status
    trap '_corsia_manual_restart_cleanup "$?"' EXIT
    # A closed terminal signals twice: a command substitution that gets HUP sends
    # it to the whole process group again. Bash 5 dies on the second one without
    # finishing the EXIT clean-up, so HUP needs a handler. INT and TERM are not
    # sent again, and a handler would make TERM wait for the running command.
    # The `)` line: Bash 5.2 can run a handler while it reads a $(...), and then
    # refuses text without the closing `)`. At any other time `exit` comes first.
    trap $'trap "" HUP INT TERM; exit 129\n)' HUP
    "$@"
    status=$?
    _corsia_manual_restart_cleanup "$status" || :
    trap - HUP INT TERM
    return "$status"
}

parse_started_drain_operation() {
    local response="$1" requested_id="$2"
    printf '%s' "$response" | "$PYTHON" -I -B -c 'import json,sys
requested_id = sys.argv[1]
payload = json.load(sys.stdin)
if payload.get("ok") is not True or payload.get("operation_id") != requested_id:
    raise ValueError("drain start did not establish the requested operation")' "$requested_id" 2>/dev/null
}

parse_drain_refusal_detail() {
    local response="$1"
    printf '%s' "$response" | "$PYTHON" -I -B -c 'import json,sys
payload = json.load(sys.stdin)
detail = payload.get("detail")
if (
    not isinstance(detail, str)
    or not detail
    or len(detail) > 200
    or detail != detail.strip()
    or not detail.isprintable()
):
    raise ValueError("drain refusal detail must be a bounded printable string")
print(detail)' 2>/dev/null
}

legacy_settings_operation_id() {
    printf '%s' "$1" | "$PYTHON" -I -B -c 'import json,re,sys
payload = json.load(sys.stdin)
if payload.get("active") is not True:
    print("none")
    raise SystemExit
operation_id = payload.get("operation_id")
if (
    payload.get("reason") != "update"
    or not isinstance(operation_id, str)
    or re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{3}", operation_id) is None
):
    raise ValueError("active operation is not the legacy Settings Update handoff")
print(operation_id)' 2>/dev/null
}

# Sets CORSIA_RESTART_OPERATION_ID in the calling shell, so its exit can release the hold.
begin_legacy_settings_drain() {
    local drain_url="$1" operation_id response captured
    _capture loopback_curl -sf --max-time 5 "$drain_url" || return 1
    _capture legacy_settings_operation_id "$captured" || return 1
    operation_id="$captured"
    [ "$operation_id" != none ] || return 2
    export CORSIA_RESTART_OPERATION_ID="$operation_id"
    _capture loopback_curl -sf --max-time 5 -X POST "$drain_url" \
        -H "Content-Type: application/json" \
        -d "{\"reason\":\"update\",\"operation_id\":\"$operation_id\"}" || {
            cancel_failed_drain "$drain_url" "$operation_id" || :
            return 1
        }
    response="$captured"
    if ! printf '%s' "$response" | "$PYTHON" -I -B -c 'import json,sys
expected = sys.argv[1]
payload = json.load(sys.stdin)
if payload.get("ok") is not True or payload.get("operation_id") != expected:
    raise ValueError("legacy Settings drain changed operation")' "$operation_id" 2>/dev/null; then
        cancel_failed_drain "$drain_url" "$operation_id" || :
        return 1
    fi
}

current_drain_url() {
    local port="${1:-$BACKEND_PORT}"
    printf 'http://127.0.0.1:%s/api/system/drain?%s=%s' \
        "$port" "to""ken" "$CORSIA_TOKEN"
}

# Print what one drain status reply says: how much work is left, or that the
# operation ended or was replaced, then what is holding it up.
read_drain_status() {
    printf '%s' "$1" | "$PYTHON" -I -B -c 'import json,sys
expected = sys.argv[1]
payload = json.load(sys.stdin)
active_state = payload.get("active")
active = payload.get("activeProcesses")
if isinstance(active, bool) or not isinstance(active, int) or active < 0:
    raise ValueError("activeProcesses must be a non-negative integer")
if active_state is False:
    print("ended")
    print()
    raise SystemExit(0)
if active_state is not True:
    raise ValueError("drain must remain active")
actual = payload.get("operation_id")
if not isinstance(actual, str) or not actual:
    raise ValueError("active drain must identify its operation")
if actual != expected:
    print("replaced")
    print()
    raise SystemExit(0)
blocker = ""
turns = payload.get("blockingTurns", [])
valid_turns = []
if isinstance(turns, list):
    for turn in turns:
        if not isinstance(turn, dict):
            continue
        title = turn.get("title")
        thread_id = turn.get("threadId")
        if isinstance(title, str) and isinstance(thread_id, str):
            valid_turns.append((" ".join(title.split()), " ".join(thread_id.split())))
if valid_turns:
    blocker = f"{valid_turns[0][0]} ({valid_turns[0][1]})"
parts = []
active_turns = payload.get("activeTurns", 0)
if blocker:
    active_turns = max(active_turns, len(valid_turns)) - 1
labels = (
    ("turnAdmissions", "turn admission"),
    (None, "more active turn" if blocker else "active turn"),
    ("hostAccessSupervisors", "host-access supervisor"),
    ("ownedProcessGroups", "owned process group"),
    ("browserCommands", "browser command"),
)
for key, label in labels:
    value = active_turns if key is None else payload.get(key, 0)
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        suffix = "s" if value != 1 else ""
        parts.append(f"{value} {label}{suffix}")
details = ", ".join(parts)
if blocker and details:
    blocker = f"{blocker}; plus {details}"
elif not blocker:
    blocker = details
print(active)
print(blocker)' "$2" 2>/dev/null
}

# Run a command and set `captured` to what it prints. The wait uses this instead
# of $(...): there, Bash drops a Ctrl-C that arrives once the command has written
# its output, whatever handler is set. drain_and_wait opens 8 and 9 on one file,
# so each read takes only what this command added. Don't redirect a call to this:
# a handler that runs meanwhile would write its messages there too.
_capture() {
    local status=0
    ("$@") >&8 8>&- 9<&- || status=$?
    IFS= read -r -d '' captured <&9 || :
    while [[ "$captured" == *$'\n' ]]; do captured="${captured%$'\n'}"; done
    return "$status"
}

# Bash also drops a Ctrl-C when a command it runs directly finishes normally
# instead of dying of it, unless INT has a handler. The handler may not outlast
# the wait: once teardown begins, ending the command would leave no server
# running. The detached restart shell keeps the INT handler it already has.
drain_and_wait() {
    local wait_status=0 output_file direct=true
    [ "${_CORSIA_LIFECYCLE_ENVELOPE_ACTIVE:-}" != true ] || direct=false
    # `exit` and `)` are there for the reason given at the HUP handler.
    [ "$direct" = false ] || trap $'trap - INT; kill -INT $$; exit 130\n)' INT
    if output_file="$(mktemp "${TMPDIR:-/tmp}/corsia-drain.XXXXXX")"; then
        # Unlinked first, so no exit can leave it behind.
        { rm -f "$output_file"; _wait_for_drain "$@"; } 8> "$output_file" 9< "$output_file" || wait_status=$?
    else
        warn "Could not create a temporary file for the drain wait"
        wait_status=1
    fi
    [ "$direct" = false ] || trap - INT
    return "$wait_status"
}

_wait_for_drain() {
    local reason="${1:-restart}"
    local port="${2:-$BACKEND_PORT}"
    local drain_url
    drain_url="$(current_drain_url "$port")"
    local max_wait="$CORSIA_DRAIN_MAX_WAIT"
    local drain_base="${drain_url%%\?*}"
    local drain_query="${drain_url#*\?}"
    local ready_url="$drain_base/ready?$drain_query"
    local hard_cap_url="$drain_base/hard-cap?$drain_query"
    case "$max_wait" in
        ""|*[!0-9]*)
            warn "Invalid drain timeout: $max_wait"
            return 1
            ;;
    esac
    if [ "$max_wait" -gt 1800 ]; then
        warn "Drain timeout capped at 1800 seconds (was $max_wait)"
        max_wait=1800
    fi

    local captured operation_id="${CORSIA_RESTART_OPERATION_ID:-}"
    local compatibility_handoff="${3:-}" handoff_status
    if [ -z "$operation_id" ] && [ "$compatibility_handoff" = legacy-settings-update ]; then
        if begin_legacy_settings_drain "$drain_url"; then
            operation_id="$CORSIA_RESTART_OPERATION_ID"
        else
            handoff_status=$?
            if [ "$handoff_status" -ne 2 ]; then
                warn "Could not establish the exact prepared Update drain operation"
                return 1
            fi
        fi
    fi
    if [ -z "$operation_id" ]; then
        local requested_id start_response start_http_status start_refusal
        _capture "$PYTHON" -I -B -c 'import uuid; print(uuid.uuid4().hex)' \
            || { warn "Could not create an exact drain operation id"; return 1; }
        operation_id="$captured"
        # Known before the server can take the hold, so any exit from here on can release it.
        export CORSIA_RESTART_OPERATION_ID="$operation_id"
        requested_id="$operation_id"
        reason="$reason [corsia-operation:$requested_id]"
        # The running server makes the claim. It knows its own data; these files may be newer than it.
        # curl's errors go straight to the caller's stderr: mixed into the reply, they would break parsing it.
        if ! _capture loopback_curl -sS --max-time 5 \
            --write-out $'\n%{http_code}' \
            -X POST "$drain_url" \
            -H "Content-Type: application/json" \
            -d "{\"reason\":\"$reason\",\"operation_id\":\"$requested_id\"}"; then
            warn "Could not set drain mode"
            cancel_failed_drain "$drain_url" "$requested_id" || :
            return 1
        fi
        if [[ "$captured" != *$'\n'* ]]; then
            warn "Could not set drain mode"
            cancel_failed_drain "$drain_url" "$requested_id" || :
            return 1
        fi
        start_http_status="${captured##*$'\n'}"
        start_response="${captured%$'\n'*}"
        case "$start_http_status" in
            [0-9][0-9][0-9]) ;;
            *)
                warn "Could not set drain mode"
                cancel_failed_drain "$drain_url" "$requested_id" || :
                return 1
                ;;
        esac
        if [ "$start_http_status" != "200" ]; then
            if start_refusal="$(parse_drain_refusal_detail "$start_response")"; then
                warn "Could not set drain mode: $start_refusal"
            else
                warn "Could not set drain mode"
            fi
            cancel_failed_drain "$drain_url" "$requested_id" || :
            return 1
        fi
        parse_started_drain_operation "$start_response" "$requested_id" || {
            warn "Drain start response did not establish this restart operation"
            cancel_failed_drain "$drain_url" "$requested_id" || :
            return 1
        }
    fi

    lifecycle_say "  Drain started..."
    local started_at waited
    _capture runtime_epoch_seconds || :
    started_at="$captured"
    while :; do
        _capture runtime_epoch_seconds || :
        waited=$(( captured - started_at ))
        [ "$waited" -lt "$max_wait" ] || break
        if ! _capture loopback_curl -sf --max-time 5 "$drain_url"; then
            warn "Could not read drain status"
            cancel_failed_drain "$drain_url" "$operation_id" || :
            return 1
        fi
        if ! _capture read_drain_status "$captured" "$operation_id"; then
            warn "Drain status was malformed"
            cancel_failed_drain "$drain_url" "$operation_id" || :
            return 1
        fi
        local active="${captured%%$'\n'*}"
        local blocker=""
        if [[ "$captured" == *$'\n'* ]]; then
            blocker="${captured#*$'\n'}"
        fi
        case "$active" in
            ended)
                warn "Restart operation ended before drain completed"
                cancel_failed_drain "$drain_url" "$operation_id" || :
                return 1
                ;;
            replaced)
                warn "Restart operation was replaced before drain completed"
                cancel_failed_drain "$drain_url" "$operation_id" || :
                return 1
                ;;
        esac
        if [ "$active" = "0" ]; then
            local ready_response ready_http_status
            if ! _capture loopback_curl -s --max-time 5 \
                --write-out $'\n%{http_code}' \
                -X POST "$ready_url" \
                -H "Content-Type: application/json" \
                -d "{\"operation_id\":\"$operation_id\"}"; then
                warn "Could not mark drain ready"
                cancel_failed_drain "$drain_url" "$operation_id" || :
                return 1
            fi
            if [[ "$captured" != *$'\n'* ]]; then
                warn "Drain ready response was malformed"
                cancel_failed_drain "$drain_url" "$operation_id" || :
                return 1
            fi
            ready_http_status="${captured##*$'\n'}"
            ready_response="${captured%$'\n'*}"
            if [ "$ready_http_status" = "409" ] \
                && printf '%s' "$ready_response" |
                    "$PYTHON" -I -B -c 'import json,sys
if json.load(sys.stdin) != {"detail": "restart operation is not quiescent"}:
    raise ValueError("not the readiness race")' 2>/dev/null
            then
                sleep 2
                continue
            fi

            if [ "$ready_http_status" != "200" ]; then
                warn "Could not mark drain ready"
                cancel_failed_drain "$drain_url" "$operation_id" || :
                return 1
            fi
            if ! printf '%s' "$ready_response" |
                "$PYTHON" -I -B -c 'import json,sys
expected = sys.argv[1]
payload = json.load(sys.stdin)
if payload.get("ok") is not True or payload.get("operation_id") != expected:
    raise ValueError("ready response lost the exact operation")' "$operation_id" 2>/dev/null; then
                warn "Drain ready response was malformed"
                cancel_failed_drain "$drain_url" "$operation_id" || :
                return 1
            fi
            ok "Drain complete"
            return 0
        fi
        # The /ready endpoint, not a projected phase, owns quiescence.
        if [ -n "$blocker" ]; then
            lifecycle_say "  Waiting... $blocker (${waited}s)"
        else
            local plural=s
            [ "$active" != "1" ] || plural=
            lifecycle_say "  Waiting... $active blocking work item$plural (${waited}s)"
        fi
        sleep 2
    done

    # The cap stops tasks that resume only after the next start.
    [ "${_CORSIA_LIFECYCLE_ENVELOPE_ACTIVE:-}" = true ] || trap - INT
    warn "Drain timed out; enforcing hard cap"
    local hard_cap_response hard_cap_forced
    if ! hard_cap_response=$(loopback_curl -sf --max-time 30 \
        -X POST "$hard_cap_url" \
        -H "Content-Type: application/json" \
        -d "{\"operation_id\":\"$operation_id\"}" 2>/dev/null); then
        warn "Could not enforce drain hard cap; cancelling restart"
        cancel_failed_drain "$drain_url" "$operation_id" || :
        return 1
    fi
    if ! hard_cap_forced=$(printf '%s' "$hard_cap_response" |
        "$PYTHON" -I -B -c 'import json,sys
expected = sys.argv[1]
payload = json.load(sys.stdin)
if (
    payload.get("ok") is not True
    or payload.get("force_stop_ready") is not True
    or payload.get("operation_id") != expected
):
    raise ValueError("hard-cap response is not force-stop ready")
failures = payload.get("failures")
if failures is not None and not isinstance(failures, list):
    raise ValueError("hard-cap failures must be a list")
print(",".join(str(item) for item in (failures or [])))' "$operation_id" 2>/dev/null); then
        warn "Drain hard cap was not ready; cancelling restart"
        cancel_failed_drain "$drain_url" "$operation_id" || :
        return 1
    fi
    if [ -n "$hard_cap_forced" ]; then
        warn "Force-stopped task(s) that would not yield: $hard_cap_forced"
        warn "Each one is registered to resume after startup"
    fi
    ok "Drain hard cap complete"
    return 0
}

backend_pids() {
    local pids pid
    pids=$(lsof -nP -iTCP:"$BACKEND_PORT" -sTCP:LISTEN -t 2>/dev/null || true)
    for pid in $pids; do
        if ps -o command= -p "$pid" 2>/dev/null | grep -Eq "uvicorn|python"; then
            echo "$pid"
        fi
    done
}

# The directory a backend process runs from. Every supported launch (plist
# WorkingDirectory, start_backend's cd) makes that this checkout's backend dir,
# so it identifies which checkout a listener belongs to without guessing from
# ports or process names.
backend_pid_working_directory() {
    local cwd
    command -v lsof > /dev/null 2>&1 || return 1
    cwd="$(lsof -a -p "$1" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -1)"
    [ -n "$cwd" ] || return 1
    printf '%s\n' "$cwd"
}

backend_pid_serves_this_checkout() {
    local cwd
    cwd="$(backend_pid_working_directory "$1")" || return 1
    same_directory "$cwd" "$BACKEND_DIR"
}

# Direct-process verbs act on whatever listens on this checkout's port. Before
# they drain, stop, or replace it, every listener must be proven to run from
# this checkout; a listener that cannot be attributed is refused, not assumed.
# A launchd job under this checkout's label that owns the port is also refused
# here: killing it directly would only have KeepAlive bring it back.
require_port_served_by_this_checkout() {
    local pids pid cwd
    pids="$(backend_pids)"
    [ -n "$pids" ] || return 0
    if service_is_loaded; then
        require_loaded_service_owns_port || return 1
        fail "$(foreign_loaded_service_guidance "$(service_label)" "$(service_definition_path)")"
        return 1
    fi
    for pid in $pids; do
        if ! cwd="$(backend_pid_working_directory "$pid")"; then
            fail "Cannot prove the backend on :$BACKEND_PORT (PID $pid) runs from this checkout; refusing to manage it"
            return 1
        fi
        same_directory "$cwd" "$BACKEND_DIR" || {
            fail "Port :$BACKEND_PORT is served by another checkout ($cwd, PID $pid), not $BACKEND_DIR. Set BACKEND_PORT in this checkout's .env to run a second instance."
            return 1
        }
    done
}

start_backend() {
    local bind
    require_port_served_by_this_checkout || return 1
    local listener_state
    listener_state="$(backend_listener_state)"
    if [ "$listener_state" = healthy ]; then
        ok "Backend already running on :$BACKEND_PORT"
        return 0
    elif [ "$listener_state" = unhealthy ]; then
        if [ -n "$(backend_pids)" ]; then
            fail "CORSIA is running on :$BACKEND_PORT but not answering. Nothing was started; use corsia restart to replace it."
        else
            fail "The health check on :$BACKEND_PORT timed out. Nothing was started; check the process on that port before using corsia restart."
        fi
        return 1
    fi
    bind="$(resolve_bind_host)" || return 1
    lifecycle_say "  Starting CORSIA backend on :$BACKEND_PORT..."
    mkdir -p "$(dirname "$BACKEND_LOG")" || return 1
    cd "$BACKEND_DIR"
    [ ! -L "$BACKEND_LOG" ] || rm -f "$BACKEND_LOG" || return 1
    # Keep the previous run (a failed start's traceback) as .1; two runs at most.
    # A link at .1 is removed, never followed: mv would move the log into a linked folder.
    [ ! -L "$BACKEND_LOG.1" ] || rm -f "$BACKEND_LOG.1" || return 1
    [ ! -e "$BACKEND_LOG" ] || mv -f "$BACKEND_LOG" "$BACKEND_LOG.1" || return 1
    env -u CORSIA_RESTART_BACKEND_PORT -u CORSIA_RESTART_OPERATION_ID \
        -u CORSIA_TEST_MODE -u CORSIA_ALLOW_HOME_WORKSPACE_IN_CI \
        CORSIA_DEVICES_DISABLE=1 BACKEND_PORT="$BACKEND_PORT" \
        nohup "$PYTHON" -m uvicorn main:app --host "$bind" --port "$BACKEND_PORT" > "$BACKEND_LOG" 2>&1 7>&- &
}

read_backend_start_iso() {
    local port="${1:-$BACKEND_PORT}" payload parser
    if ! payload=$(loopback_curl -sf --max-time 5 \
        "http://127.0.0.1:$port/api/version" 2>/dev/null); then
        return 1
    fi
    parser="${PYTHON:-python3}"
    printf '%s' "$payload" | "$parser" -c 'import json,sys
value = (json.load(sys.stdin).get("backend") or {}).get("start_iso")
if not isinstance(value, str) or not value:
    raise ValueError("backend start identity is missing")
print(value)' 2>/dev/null
}

prove_backend_replaced() {
    local port="$1" before="${2:-}" after
    if ! after="$(read_backend_start_iso "$port")"; then
        fail "Backend is healthy, but its replacement identity could not be read"
        return 1
    fi
    if [ -n "$before" ] && [ "$after" = "$before" ]; then
        fail "Backend stayed on the original process after restart"
        return 1
    fi
}

print_backend_status() {
    local payload identity revision backend_dirty frontend_dirty checkout_dirty checkout topology pid
    if ! payload=$(loopback_curl -sf --max-time 5 \
        "http://127.0.0.1:$BACKEND_PORT/api/version" 2>/dev/null); then
        fail "Backend health responded, but build identity could not be read"
        return 1
    fi
    if ! identity=$(
        printf '%s' "$payload" |
            "$PYTHON" -I -B -c 'import json,sys
payload = json.load(sys.stdin)
backend = payload.get("backend") or {}
frontend = payload.get("frontend") or {}
backend_sha = backend.get("full_hash")
frontend_sha = frontend.get("full_hash")
current_sha = (backend.get("current_head") or {}).get("full_hash")
if not isinstance(backend_sha, str) or not backend_sha:
    raise ValueError("backend revision is missing")
if not isinstance(frontend_sha, str) or frontend_sha != backend_sha:
    raise ValueError("frontend and backend revisions differ")
if current_sha is not None and current_sha != backend_sha:
    raise ValueError("running backend and checkout revisions differ")
def state(value):
    return "dirty" if value is True else "clean" if value is False else "unknown"
print("\t".join((backend_sha, state(backend.get("dirty")),
                 state(frontend.get("dirty")), state((backend.get("current_head") or {}).get("dirty")))))' 2>/dev/null
    ); then
        fail "Backend is reachable, but backend, frontend, and checkout revisions do not agree"
        return 1
    fi

    IFS=$'\t' read -r revision backend_dirty frontend_dirty checkout_dirty <<< "$identity"
    checkout="$(serving_checkout_root)"
    if service_managed; then
        if [ "${CORSIA_SERVICE_MANAGER:-}" = systemd ]; then
            topology="systemd user service $(service_label)"
        else
            topology="launchd $(service_label)"
        fi
    else
        pid="$(backend_pids | head -1)"
        topology="legacy process PID ${pid:-unknown}"
    fi
    ok "Health: ok"
    lifecycle_say "  Serving on :$BACKEND_PORT"
    # An installed app has no checkout, so neither its folder nor its state is reported.
    is_app_mode || lifecycle_say "  Checkout: $checkout"
    lifecycle_say "  Revision: ${revision:0:12} (backend + frontend)"
    is_app_mode \
        || lifecycle_say "  Dirty state: backend $backend_dirty, frontend $frontend_dirty, checkout $checkout_dirty"
    lifecycle_say "  Process: $topology"
}

start_server() {
    if [ "${CORSIA_SERVICE_MANAGER:-}" = systemd ] && ! service_installed; then
        service_install || return 1
    fi
    if service_installed; then
        service_start || return 1
    else
        start_backend || return 1
    fi
    wait_for_backend_health || return 1
    print_backend_status
}

# Direct-process stop for this checkout's backend. Drains first unless forced,
# and only after the listener is proven to be this checkout's.
stop_direct_backend() {
    local drain_attempted=false
    require_port_served_by_this_checkout || return 1
    if [ "$FORCE" = "false" ] && is_backend_running "$DRAIN_HEALTH_WINDOW_SECONDS"; then
        # Same guarantee as the managed stop: the drain is bounded courtesy,
        # the stop is the promise, and the hold is kept across the gap.
        drain_attempted=true
        DRAIN_FAILURE_ACTION=hold drain_and_wait "stop" \
            || warn "Drain did not complete; stopping anyway"
    fi
    _corsia_update_stopping=1
    # A failed stop leaves the old backend serving with no restart coming to
    # settle the operation, so the hold has to come off here.
    if ! stop_backend; then
        [ "$drain_attempted" = false ] \
            || cancel_failed_drain "$(current_drain_url)" || :
        return 1
    fi
}

stop_backend() {
    local PID=$(backend_pids | head -1)
    if [ -n "$PID" ]; then
        backend_pid_serves_this_checkout "$PID" || {
            fail "Port :$BACKEND_PORT is served by a process from another checkout (PID $PID); refusing to stop it"
            return 1
        }
        kill "$PID" 2>/dev/null
        for _ in $(seq 1 15); do
            kill -0 "$PID" 2>/dev/null || { ok "Backend stopped (PID $PID)"; return 0; }
            sleep 1
        done
        # A non-zero kill here usually means the process exited during the TERM
        # wait above, so liveness - not kill's exit code - decides the outcome.
        kill -9 "$PID" 2>/dev/null || :
        sleep 1
        if kill -0 "$PID" 2>/dev/null; then
            fail "Backend remained running after forced stop (PID $PID)"
            return 1
        fi
        warn "Backend force-killed"
    elif [ "$(backend_listener_state)" != down ]; then
        fail "The process on :$BACKEND_PORT could not be found; stop it by hand before restarting."
        return 1
    else
        warn "Backend not running"
    fi
}

# Restart THIS backend (drain + bounce), routing a loaded or installed launchd
# service to its sole owner. Shared by `restart` and the sanctioned `redeploy`.
bounce_server() {
    local after_teardown="${1:-}" before_start_iso="" drain_attempted=false
    # Restart must remain available when a stalled backend cannot report identity.
    if is_backend_running; then
        if ! before_start_iso="$(read_backend_start_iso "$BACKEND_PORT")"; then
            fail "Backend is healthy, but its pre-restart identity could not be read"
            return 1
        fi
    fi
    if service_installed; then
        service_restart "$after_teardown" || return 1   # drains internally
    else
        require_port_served_by_this_checkout || return 1
        # Refuse a bad setup while the old backend is still serving.
        resolve_bind_host > /dev/null || return 1
        if [ "$FORCE" = "false" ] && is_backend_running "$DRAIN_HEALTH_WINDOW_SECONDS"; then
            drain_attempted=true
            DRAIN_FAILURE_ACTION=hold drain_and_wait "restart" \
                || warn "Drain did not complete; restarting anyway"
        fi
        # A failed stop leaves the old backend serving with no bounce coming to
        # settle the operation, so the hold has to come off here. Past this
        # point the backend is down and startup owns the surviving operation.
        _corsia_update_stopping=1
        if ! stop_backend; then
            [ "$drain_attempted" = false ] \
                || cancel_failed_drain "$(current_drain_url)" || :
            return 1
        fi
        sleep 1
        [ -z "$after_teardown" ] || "$after_teardown" || return 1
        start_backend || return 1
    fi
    wait_for_backend_health || return 1
    prove_backend_replaced "$BACKEND_PORT" "$before_start_iso" || return 1
    print_backend_status
}

# The checkout containing this corsia script = the serving checkout the backend
# spawned us from (resolved from the running code, no topology guess). Tests that
# source this file may override it via SELF_CHECKOUT; scripts/corsia clears it.
serving_checkout_root() {
    echo "${SELF_CHECKOUT:-$(dirname "$SCRIPT_DIR")}"
}

# The recovery rule is shared with backend controlled fast-forwards. Runtime
# supplies its existing update wording; the shared file itself has no runtime
# globals or top-level effects.
CORSIA_GIT_LOCK_RECOVERY_FAILURE_PREFIX="Redeploy refused: "
source "$(dirname "${BASH_SOURCE[0]}")/git_lock_recovery.sh"

# A stage has never been activated and is safe to discard when no rollback
# backup/absence marker exists. Kept as a seam for failure-path tests.
discard_stale_redeploy_stage() {
    rm -rf "$1"
}

frontend_release_paths() {
    local fe="$1/frontend" stage backup
    stage="$fe/node_modules/.corsia-dist-stage"
    backup="$fe/node_modules/.corsia-dist-previous"
    printf '%s\t%s\t%s\t%s\t%s\n' \
        "$fe" "$stage" "${stage}.prepared" "$backup" "${backup}.absent"
}

# Build into one checkout-local staging directory. Activation is deferred until
# drain succeeds, so every pre-bounce failure leaves live assets untouched.
redeploy_build() {
    local checkout="$1" fe stage prepared backup absent
    IFS=$'\t' read -r fe stage prepared backup absent \
        <<< "$(frontend_release_paths "$checkout")"
    [ -d "$fe" ] || return 0
    # Always sync from package-lock.json: the pull may have added a dependency
    # to an existing node_modules. Not `npm ci`, which deletes node_modules and
    # with it the dist stage/backup state below. --no-save keeps npm from
    # rewriting the tracked lock, which would leave the checkout dirty and
    # refuse every later Update.
    echo "  Installing locked frontend dependencies ..."
    ( cd "$fe" && npm install --no-audit --no-fund --no-save ) \
        || { fail "Redeploy refused: npm install failed — instance left serving the current build"; return 1; }
    # Backup/absence markers mean activation or rollback may have started and
    # remain fail-closed. A stage by itself was never activated, so discard that
    # exact disposable directory and rebuild it.
    if [ -e "$backup" ] || [ -e "$absent" ]; then
        fail "Redeploy refused: an earlier restart left rollback state in $fe/node_modules \
(.corsia-dist-previous / .corsia-dist-previous.absent). Confirm $fe/dist is the build \
you want before changing that recovery state."
        return 1
    fi
    if [ -e "$prepared" ]; then
        fail "Redeploy refused: a validated frontend update is already awaiting restart at $stage"
        return 1
    fi
    if [ -e "$stage" ]; then
        if ! discard_stale_redeploy_stage "$stage" || [ -e "$stage" ]; then
            fail "Redeploy refused: could not remove stale frontend stage $stage"
            return 1
        fi
        warn "Discarded stale unactivated frontend stage at $stage"
    fi
    mkdir "$stage" || { fail "Redeploy refused: could not stage the frontend build"; return 1; }
    echo "  Building frontend ..."
    if ! ( cd "$fe" && CORSIA_BUILD_OUTPUT="$stage" npm run build ); then
        rm -rf "$stage" || warn "Could not remove the failed staged frontend build"
        fail "Redeploy refused: frontend build failed — instance left serving the current build"
        return 1
    fi
    if ! : > "$prepared"; then
        rm -rf "$stage" || warn "Could not remove the unowned staged frontend build"
        fail "Redeploy refused: could not mark the staged frontend build as prepared"
        return 1
    fi
}

discard_redeploy_build() {
    local checkout="$1" fe stage prepared backup absent
    IFS=$'\t' read -r fe stage prepared backup absent \
        <<< "$(frontend_release_paths "$checkout")"
    rm -rf "$stage"
    rm -f "$prepared"
}

# The certificate settings for the pull, one NAME=value a line; none off a Mac,
# or when the person chose their own (infra/https_context.py, git_settings).
redeploy_git_settings() {
    [ "$(uname -s)" = "Darwin" ] || return 0
    "$PYTHON" -I -B -c '
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1] + "/backend")
from infra.https_context import git_settings
for setting in git_settings(Path(sys.argv[1])).items():
    print("=".join(setting))
' "$1"
}

# Install the pulled backend/requirements.lock into the serving venv, then
# validate it. Like the pull before it, this changes what the running process
# would load next; a failure leaves that process serving and prevents a bounce.
redeploy_sync_python_dependencies() {
    local lock="$1/backend/requirements.lock"
    echo "  Installing locked Python dependencies ..."
    if ! "$PYTHON" -m pip install -r "$lock"; then
        fail "Redeploy refused: pip install of backend/requirements.lock failed — instance left running; the venv may be partly updated until the next successful Update"
        return 1
    fi
    echo "  Checking Python dependencies ..."
    if ! "$PYTHON" -m pip check; then
        fail "Redeploy refused: Python dependency check failed — instance left running"
        return 1
    fi
}

UPDATE_PREPARE_FETCH_FAILED=41
UPDATE_PREPARE_BUILD_FAILED=42
# Refusals before any pull: nothing can change by retrying until the person acts.
UPDATE_PREPARE_INDEX_LOCKED=43
UPDATE_PREPARE_DETACHED=44
UPDATE_PREPARE_DIRTY=45
UPDATE_PREPARE_AWAITING_RESTART=46
UPDATE_PREPARE_NO_UPSTREAM=47
UPDATE_PREPARE_DIVERGED=48

# Pull, dependency-check, and stage a build from the serving checkout's CURRENT
# branch. The caller holds the Update mutex for this whole function.
prepare_redeploy_locked() {
    local checkout="$1" git_dir="$2" branch fe stage prepared backup absent git_settings pull_output ahead behind

    recover_stale_git_index_lock "$git_dir" || return "$UPDATE_PREPARE_INDEX_LOCKED"
    branch="$(git -C "$checkout" symbolic-ref --quiet --short HEAD 2>/dev/null || true)"
    if [ -z "$branch" ]; then
        fail "Redeploy refused: serving checkout is in detached HEAD — no branch to pull"
        return "$UPDATE_PREPARE_DETACHED"
    fi
    if [ -n "$(git -C "$checkout" status --porcelain 2>/dev/null)" ]; then
        fail "Redeploy refused: serving checkout has uncommitted changes (deployment surface must stay clean)"
        return "$UPDATE_PREPARE_DIRTY"
    fi
    IFS=$'\t' read -r fe stage prepared backup absent \
        <<< "$(frontend_release_paths "$checkout")"
    if [ -e "$prepared" ]; then
        if [ ! -d "$stage" ]; then
            fail "Redeploy refused: prepared frontend ownership marker has no matching staged build at $stage"
            return 1
        fi
        fail "Redeploy refused: a validated frontend update is already awaiting restart at $stage"
        return "$UPDATE_PREPARE_AWAITING_RESTART"
    fi
    # An install cut short can leave the venv without the package that holds the list. The lock already here restores it.
    if ! git_settings="$(redeploy_git_settings "$checkout")" &&
        ! { redeploy_sync_python_dependencies "$checkout" && git_settings="$(redeploy_git_settings "$checkout")"; }; then
        # Not fetch-failed: no download was tried. 1 is reported as "Couldn't prepare the update".
        fail "Redeploy refused: $PYTHON could not read the certificate settings for the pull — checkout left untouched"
        return 1
    fi
    echo "  Pulling --ff-only ($branch) in $checkout ..."
    if ! pull_output="$(
        while IFS= read -r setting; do [ -z "$setting" ] || export "$setting"; done <<< "$git_settings"
        LC_ALL=C git -C "$checkout" pull --ff-only 2>&1
    )"; then
        printf '%s\n' "$pull_output" >&2
        if [[ "$pull_output" == *"There is no tracking information for the current branch."* ]]; then
            fail "Redeploy refused: branch $branch has no upstream — checkout left untouched"
            return "$UPDATE_PREPARE_NO_UPSTREAM"
        fi
        if [[ "$pull_output" == *"Not possible to fast-forward, aborting."* ]]; then
            read -r ahead behind <<< "$(git -C "$checkout" rev-list --left-right --count 'HEAD...@{u}' 2>/dev/null)"
            if [[ "$ahead" =~ ^[0-9]+$ && "$behind" =~ ^[0-9]+$ ]] && (( ahead > 0 && behind > 0 )); then
                fail "Redeploy refused: branch $branch and its upstream have diverged — checkout left untouched"
                return "$UPDATE_PREPARE_DIVERGED"
            fi
        fi
        fail "Redeploy refused: git pull --ff-only failed — checkout left untouched"
        return "$UPDATE_PREPARE_FETCH_FAILED"
    fi
    [ -z "$pull_output" ] || printf '%s\n' "$pull_output"
    redeploy_sync_python_dependencies "$checkout" || return "$UPDATE_PREPARE_BUILD_FAILED"
    redeploy_build "$checkout" || return "$UPDATE_PREPARE_BUILD_FAILED"
    echo "  Pull + dependency check + build OK"
}

# The checkout Update mutex wrapper is shared with the installer.
# Serialize pull/build preparation. A completed frontend build also carries a
# durable `.prepared` marker until restart_prepared activates or discards it.
prepare_redeploy() {
    run_with_update_mutex \
        "$(serving_checkout_root)" "Redeploy refused" prepare_redeploy_locked
}

activate_prepared_frontend() {
    local checkout expected_sha release_mode fe stage prepared backup absent recovering=false
    checkout="${1:-$(serving_checkout_root)}"
    expected_sha="${2:-}"
    release_mode="${3:-}"
    IFS=$'\t' read -r fe stage prepared backup absent \
        <<< "$(frontend_release_paths "$checkout")"
    [ -d "$fe" ] || { REDEPLOY_FRONTEND_STATE=activated; return 0; }
    REDEPLOY_FRONTEND_STATE=failed

    if [ -e "$backup" ] || [ -e "$absent" ]; then
        recovering=true
        if [ -e "$fe/dist" ] || [ -z "$expected_sha" ] \
            || [ ! -f "$prepared" ] \
            || ! frontend_release_matches_sha "$stage" "$expected_sha" "$release_mode"
        then
            fail "Frontend activation recovery refused: incomplete state was preserved"
            return 1
        fi
        if [ -d "$backup" ] && [ ! -e "$absent" ] \
            && [ -s "$backup/index.html" ] \
            && frontend_release_sha "$backup" source > /dev/null
        then
            :
        elif [ ! -e "$backup" ] && [ -f "$absent" ]; then
            :
        else
            fail "Frontend activation recovery refused: rollback state was inconsistent and preserved"
            return 1
        fi
    fi

    if [ "$recovering" != true ] && [ -e "$fe/dist" ]; then
        if ! mv "$fe/dist" "$backup"; then
            fail "Frontend activation stopped after old-backend absence was confirmed: the prior build remains at $fe/dist and the prepared build remains at $stage. No service was bootstrapped."
            return 1
        fi
    elif [ "$recovering" != true ] && ! touch "$absent"; then
        fail "Frontend activation stopped after old-backend absence was confirmed: prior-build absence could not be recorded at $absent and the prepared build remains at $stage. No service was bootstrapped."
        return 1
    fi
    if ! mv "$stage" "$fe/dist"; then
        fail "Frontend activation failed after old-backend absence was confirmed. Prepared build: $stage. Prior build or absence marker: $backup / $absent. No service was bootstrapped; preserve these paths for recovery."
        return 1
    fi
    REDEPLOY_FRONTEND_STATE=activated
}

frontend_release_sha() {
    "$PYTHON" -c '
import json
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    payload = json.load(handle)
value = payload.get("full_hash")
if (
    not isinstance(value, str)
    or not value
    or value == "unknown"
    or (payload.get("dirty") is not False and not (len(sys.argv) > 2 and sys.argv[2] == "source" and payload.get("dirty") is True))
):
    raise SystemExit(1)
print(value)
' "$1/build-info.json" "${2:-}" 2>/dev/null
}

frontend_release_matches_sha() {
    local release_dir="$1" expected_sha="$2" actual_sha
    [ -d "$release_dir" ] && [ -s "$release_dir/index.html" ] || return 1
    actual_sha="$(frontend_release_sha "$release_dir" "${3:-}")" || return 1
    [ "$actual_sha" = "$expected_sha" ]
}

clear_frontend_release_state() {
    local checkout="$1" fe stage prepared backup absent result=0
    IFS=$'\t' read -r fe stage prepared backup absent \
        <<< "$(frontend_release_paths "$checkout")"
    rm -rf "$backup" || {
        warn "Could not remove the prior frontend build backup"
        result=1
    }
    rm -f "$absent" || {
        warn "Could not remove the frontend rollback marker"
        result=1
    }
    rm -f "$prepared" || {
        warn "Could not remove the prepared frontend marker"
        result=1
    }
    return "$result"
}

ensure_current_frontend_release_locked() {
    local checkout="$1" fe stage prepared backup absent head_sha worktree_status fresh_source_build=false recovered_source_build=false
    IFS=$'\t' read -r fe stage prepared backup absent \
        <<< "$(frontend_release_paths "$checkout")"
    [ -d "$fe" ] || return 0
    head_sha="$(git -C "$checkout" rev-parse HEAD 2>/dev/null || true)"
    if [ -z "$head_sha" ]; then
        fail "Frontend startup refused: could not resolve the serving checkout revision"
        return 1
    fi
    if ! worktree_status="$(git -C "$checkout" status --porcelain 2>/dev/null)"; then
        fail "Frontend startup refused: could not read checkout status"
        return 1
    fi
    local listener_state
    listener_state="$(backend_listener_state)"
    if [ "$listener_state" != down ]; then
        if [ ! -e "$prepared" ] &&
            [ ! -e "$backup" ] &&
            [ ! -e "$absent" ] &&
            frontend_release_matches_sha "$fe/dist" "$head_sha"
        then
            return 0
        fi
        if [ "$listener_state" = healthy ]; then
            fail "Frontend startup refused: another backend is still healthy; active assets and prepared state were preserved"
        else
            fail "Frontend startup refused: another backend is running but not answering health; active assets and prepared state were preserved"
        fi
        return 1
    fi

    if [ ! -d "$stage" ] &&
        frontend_release_matches_sha "$fe/dist" "$head_sha" source &&
        { [ -e "$prepared" ] || [ -e "$backup" ] || [ -e "$absent" ]; }
    then
        if ! clear_frontend_release_state "$checkout"; then
            fail "Frontend startup refused: completed activation cleanup did not finish"
            return 1
        fi
        if [ -z "$worktree_status" ] && frontend_release_matches_sha "$fe/dist" "$head_sha"; then
            return 0
        fi
    fi
    if { [ -e "$backup" ] || [ -e "$absent" ]; } \
        && { [ -e "$fe/dist" ] || [ ! -f "$prepared" ] \
            || ! frontend_release_matches_sha "$stage" "$head_sha" source; }
    then
        fail "Frontend startup refused: incomplete activation state remains in $fe/node_modules"
        return 1
    fi

    if [ -e "$prepared" ]; then
        if [ ! -d "$stage" ] || ! frontend_release_matches_sha "$stage" "$head_sha" source; then
            fail "Frontend startup refused: prepared build does not match checkout $head_sha; retained at $stage"
            return 1
        fi
        if ! frontend_release_matches_sha "$stage" "$head_sha"; then
            recovered_source_build=true
        fi
    elif [ -z "$worktree_status" ] && frontend_release_matches_sha "$fe/dist" "$head_sha"; then
        return 0
    else
        redeploy_build "$checkout" || return 1
        fresh_source_build=true
        if [ ! -e "$prepared" ] || [ ! -s "$stage/index.html" ] \
            || [ "$(frontend_release_sha "$stage" source)" != "$head_sha" ]
        then
            fail "Frontend startup refused: completed build does not match checkout $head_sha; retained at $stage"
            return 1
        fi
    fi

    activate_prepared_frontend "$checkout" "$head_sha" source || return 1
    if ! clear_frontend_release_state "$checkout"; then
        fail "Frontend startup refused: activated release cleanup did not complete"
        return 1
    fi
    if [ "$recovered_source_build" = true ]; then
        # The working tree may have changed since the interrupted build.
        ensure_current_frontend_release_locked "$checkout" || return 1
    elif [ "$fresh_source_build" = true ]; then
        [ -s "$fe/dist/index.html" ] && [ "$(frontend_release_sha "$fe/dist" source)" = "$head_sha" ] || {
            fail "Frontend startup refused: activated assets do not match checkout $head_sha"
            return 1
        }
    elif ! frontend_release_matches_sha "$fe/dist" "$head_sha"; then
        fail "Frontend startup refused: activated assets do not match checkout $head_sha"
        return 1
    elif [ -n "$worktree_status" ]; then
        # Resolve prepared update ownership before building the working tree.
        ensure_current_frontend_release_locked "$checkout" || return 1
    fi
}

ensure_current_frontend_release() {
    local checkout
    checkout="$(serving_checkout_root)"
    # A backend launched by the installed plist carries its generation stamp.
    # That backend must prove the loaded definition is this checkout's before
    # touching assets. A backend without one was not launched by any plist (a
    # worktree instance, a direct uvicorn), so no installed service can be its
    # owner and there is nothing to verify against.
    if [ -n "${CORSIA_SERVICE_GENERATION:-}" ]; then
        require_owned_service_definition || return 1
    fi
    run_with_update_mutex \
        "$checkout" "Frontend startup refused" ensure_current_frontend_release_locked
}

# Pre-stop checks run in the owning shell so their failure reason is retained.
# Drain while the old release is intact. The lifecycle owner invokes frontend
# activation only after it has confirmed that no old backend remains.
restart_prepared() {
    local checkout fe stage prepared backup absent original_force reason
    local drain_attempted=false
    checkout="$(serving_checkout_root)"
    IFS=$'\t' read -r fe stage prepared backup absent \
        <<< "$(frontend_release_paths "$checkout")"

    if [ -d "$fe" ]; then
        if [ ! -d "$stage" ]; then
            reason="Prepared frontend build is missing"
            fail "$reason"
            return 1
        fi
        if [ ! -e "$prepared" ]; then
            reason="Prepared frontend ownership marker is missing"
            fail "$reason"
            return 1
        fi
        if [ -e "$backup" ] || [ -e "$absent" ]; then
            reason="Prepared frontend rollback path already exists"
            fail "$reason"
            return 1
        fi
    fi
    # restart_prepared drains before bounce_server, so it must prove the same
    # owner bounce_server/service_restart would prove before that first effect.
    # Revalidation inside the bounce remains intentional across the drain gap.
    if service_installed; then
        if [ "${CORSIA_SERVICE_MANAGER:-}" = systemd ]; then
            require_manager_service_definition || return 1
        else
            require_owned_service_definition || return 1
        fi
        if service_is_loaded; then
            if [ "$(backend_listener_state)" != down ]; then
                require_loaded_service_owns_port || return 1
            fi
        else
            require_no_unmanaged_backend "$BACKEND_PORT" || return 1
        fi
    else
        require_port_served_by_this_checkout || return 1
    fi
    if [ "$FORCE" = "false" ]; then
        if ! is_backend_running "$DRAIN_HEALTH_WINDOW_SECONDS"; then
            reason="Safe update refused: the current backend is not healthy, so drain ownership cannot be proven. The prepared build was retained at $stage; recover the running service, or explicitly use --force if interruption is intended."
            fail "$reason"
            return 1
        fi
        # Update is the only path that pulls, so refusing here on an incomplete
        # drain means new code can never reach this machine -- and the only
        # escape left, --force, skips the drain entirely: no steering, no hard
        # cap, and no recovery registration for the work it kills. Proceeding
        # after a bounded drain is strictly the safer of the two. The teardown
        # sequencing below is unchanged, so release pairing still holds.
        drain_attempted=true
        if ! DRAIN_FAILURE_ACTION=hold drain_and_wait \
            "update and restart" "$BACKEND_PORT" legacy-settings-update
        then
            warn "Drain did not complete; updating anyway"
        fi
    fi
    REDEPLOY_FRONTEND_STATE=not_started
    original_force="$FORCE"
    FORCE=true
    if bounce_server activate_prepared_frontend; then
        FORCE="$original_force"
        clear_frontend_release_state "$checkout" || :
        return 0
    fi
    FORCE="$original_force"
    case "$REDEPLOY_FRONTEND_STATE" in
        activated)
            clear_frontend_release_state "$checkout" || :
            if [ -d "$fe" ]; then
                fail "Restart failed after release activation; the prepared frontend remains paired with the updated on-disk backend"
            else
                fail "Restart failed after release activation; no frontend assets were present and the updated on-disk backend was not bootstrapped"
            fi
            ;;
        failed)
            fail "Restart stopped because frontend activation failed; the prepared build remains at $stage and no service was bootstrapped"
            ;;
        *)
            # No teardown happened, so the old build keeps serving and no
            # bounce is coming to settle the operation at startup. Release the
            # hold here or ingress stays frozen on the instance that survived.
            # An unconfirmed teardown keeps it: that instance may be dying.
            [ "$drain_attempted" = false ] || [ "${_corsia_unconfirmed_bootout:-false}" = true ] \
                || cancel_failed_drain "$(current_drain_url)" || :
            fail "Restart failed before confirmed teardown; the prior frontend remains active and the prepared build remains at $stage"
            ;;
    esac
    return 1
}

# Restart never pulls. When an earlier explicit Update already prepared the
# current on-disk release, consume that exact stage so backend and frontend stay
# paired; otherwise bounce the current active build.
restart_current_release() {
    local checkout fe stage prepared backup absent
    checkout="$(serving_checkout_root)"
    IFS=$'\t' read -r fe stage prepared backup absent \
        <<< "$(frontend_release_paths "$checkout")"
    if [ -e "$prepared" ]; then
        [ -d "$stage" ] || {
            fail "Restart refused: prepared frontend ownership marker has no matching staged build at $stage"
            return 1
        }
        restart_prepared
        return $?
    fi
    bounce_server
}

# Execute the post-pull phase through the script now present in the serving
# checkout. The current shell sourced its functions before prepare_redeploy
# pulled, so calling restart_prepared in-process would run stale lifecycle code.
handoff_redeploy_restart() {
    local checkout="$1" script
    script="$checkout/scripts/corsia"
    if [ ! -x "$script" ]; then
        fail "Redeploy prepared successfully, but the updated lifecycle script is not executable: $script"
        return 1
    fi
    lifecycle_say "  Handing off to the updated lifecycle..."
    if [ "${_CORSIA_LIFECYCLE_ENVELOPE_ACTIVE:-}" = true ]; then
        if [ "$FORCE" = "true" ]; then
            source "$script" restart-prepared --force
            return $?
        fi
        source "$script" restart-prepared
        return $?
    fi
    if [ "$FORCE" = "true" ]; then
        exec "$script" restart-prepared --force
    fi
    exec "$script" restart-prepared
}

# Sanctioned self-redeploy: prepare the current branch, then replace this
# pre-pull shell with the lifecycle implementation from the updated checkout.
redeploy_self() {
    local checkout
    checkout="$(serving_checkout_root)"
    prepare_redeploy || return 1
    handoff_redeploy_restart "$checkout"
}
