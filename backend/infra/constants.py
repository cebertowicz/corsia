"""Centralized constants."""

#: Why a delegator archived its own worker (``delegate_stop``).
STOPPED_BY_DELEGATOR_REASON = "stopped_by_delegator"
#: Archive reasons that make a thread unavailable until someone deliberately brings it back.
EXPLICIT_ARCHIVE_REASONS = ("user", STOPPED_BY_DELEGATOR_REASON)

GREP_OUTPUT_CHAR_CAP = 20_000
READ_FILE_OUTPUT_CHAR_CAP = 30_000

LLM_MAX_RETRIES = 3
LLM_RETRY_DELAYS = [2, 5, 10]
# Longest one streamed provider call may send nothing before it is ended. The
# transport read timeout is per socket read, so heartbeat bytes defeat it.
LLM_STREAM_IDLE_TIMEOUT_S = 600.0

NIGHTLY_HOUR = 2
NIGHTLY_IDLE_THRESHOLD_HOURS = 4
NIGHTLY_CHECK_INTERVAL = 300
NIGHTLY_STARTUP_DELAY = 120

# Thread lifecycle & retention (tunable operating config; all in days).
# active --idle--> dormant --dormant--> archived. Age never deletes an archived thread.
LIFECYCLE_DORMANT_AFTER_DAYS = 14   # active -> dormant (no activity)
LIFECYCLE_ARCHIVE_AFTER_DAYS = 30   # dormant -> archived (days spent dormant)
LIFECYCLE_TOOL_TRIM_AFTER_DAYS = 30  # prune verbose tool-call payloads
LIFECYCLE_WORKING_TTL_DAYS = 7      # working/ tmp trim
