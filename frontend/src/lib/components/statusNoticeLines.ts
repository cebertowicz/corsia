import type { ConnectionState, DrainStatus, SecurityAlert } from '$lib/stores/connection';

/**
 * The app-wide status notices, one line per kind, top to bottom: the connection or restart line (only one of the
 * two; restart wins), then security. Signed-out accounts take their place between those two when they exist.
 * A line whose button needs the server (security's Dismiss) hides while the connection or restart line shows and
 * comes back when it clears. Several conditions of one kind fold into one line that names the count.
 */
export type StatusNoticeLine =
	| { kind: 'restart'; countdown: number; text: string }
	| { kind: 'restart'; countdown: null; text: string; title: string | null }
	| { kind: 'connection'; text: string }
	| { kind: 'security'; text: string; date: string | null; report: string };

export type StatusNoticeInputs = {
	connection: ConnectionState;
	drain: DrainStatus;
	/** The update's own progress toast shows this restart, so the restart line stays out of its way. */
	updateOwnsDrain: boolean;
	security: SecurityAlert;
};

const plural = (count: number, one: string, many: string): string => `${count} ${count === 1 ? one : many}`;

function restartLine(drain: Exclude<DrainStatus, null>): StatusNoticeLine {
	if (drain.countdown != null) {
		return { kind: 'restart', countdown: drain.countdown, text: `in ${plural(drain.countdown, 'second', 'seconds')}` };
	}
	// Every piece of running work the restart waits on, as one count: agents' turns, the commands and browser actions
	// they started, and turns about to start are all running tasks to the person.
	const waiting = Math.max(drain.activeProcesses, drain.blockingTurns.length);
	if (waiting === 0) return { kind: 'restart', countdown: null, text: 'Restart waits for running work to finish', title: null };
	if (waiting === 1 && drain.blockingTurns.length === 1) {
		return { kind: 'restart', countdown: null, text: 'Restart waits for', title: drain.blockingTurns[0].title };
	}
	return { kind: 'restart', countdown: null, text: `Restart waits for ${plural(waiting, 'running task', 'running tasks')}`, title: null };
}

/** "Dec 4" for the audit's day ("2026-12-04"), read as a local calendar day; null when the audit has no day. */
function auditDay(date: string): string | null {
	const day = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date);
	if (!day) return date && date !== 'unknown' ? date : null;
	return new Date(+day[1], +day[2] - 1, +day[3]).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

function securityLine(alert: Exclude<SecurityAlert, null>): StatusNoticeLine {
	// One count, so the line fits one line on a phone; the report carries the split into vulnerabilities and errors.
	// The server sends -1 counts when it cannot read the audit's summary; the report still says what it found.
	const problems = alert.vulns + alert.errors;
	const text = alert.vulns < 0 || alert.errors < 0 || problems === 0
		? 'Security audit found problems'
		: `Security audit found ${plural(problems, 'problem', 'problems')}`;
	return { kind: 'security', text, date: auditDay(alert.date), report: alert.report };
}

export function statusNoticeLines({ connection, drain, updateOwnsDrain, security }: StatusNoticeInputs): StatusNoticeLine[] {
	const lines: StatusNoticeLine[] = [];
	if (drain?.active && !updateOwnsDrain) lines.push(restartLine(drain));
	// A socket error closes the socket, and its close schedules the next try: either way CORSIA is reconnecting.
	else if (connection === 'disconnected' || connection === 'error') lines.push({ kind: 'connection', text: 'You’re offline. Reconnecting…' });
	const linkDown = lines.length > 0;
	if (security && !linkDown) lines.push(securityLine(security));
	return lines;
}
