import type { DrainStatus, SecurityAlert } from '$lib/stores/connection';
import type { UnsavedDocument } from '$lib/stores/unsavedDocuments';

/**
 * The app shows at most one status notice: restart first, then connection, then documents that didn't save, then security.
 * A save and security's Dismiss both need the server, so those lines return when the restart or connection line clears.
 * Security stays until it is dismissed, so it comes last: above unsaved text it would hide it.
 * Several conditions of one kind fold into one line that names the count.
 */
export type StatusNoticeLine =
	| { kind: 'restart'; countdown: number; text: string }
	| { kind: 'restart'; countdown: null; text: string; title: string | null }
	| { kind: 'connection'; text: string }
	| { kind: 'unsaved'; text: string; name: string | null; opens: UnsavedDocument }
	| { kind: 'security'; text: string; date: string | null; report: string | null };

export type StatusNoticeInputs = {
	connectionInterrupted: boolean;
	drain: DrainStatus;
	/** The update's own progress toast shows this restart, so the restart line stays out of its way. */
	updateOwnsDrain: boolean;
	unsaved: UnsavedDocument[];
	security: SecurityAlert;
};

const plural = (count: number, one: string, many: string): string => `${count} ${count === 1 ? one : many}`;

function restartLine(drain: Exclude<DrainStatus, null>): StatusNoticeLine {
	if (drain.countdown != null) {
		return { kind: 'restart', countdown: drain.countdown, text: `in ${plural(drain.countdown, 'second', 'seconds')}` };
	}
	// Every piece of running work the restart waits on, as one count: agents' turns, the commands and browser actions
	// they started, and turns about to start. "Task" is a plan item to the person, so the count doesn't use it.
	const waiting = Math.max(drain.activeProcesses, drain.blockingTurns.length);
	if (waiting === 0) return { kind: 'restart', countdown: null, text: 'Restart waits for running work to finish', title: null };
	if (waiting === 1 && drain.blockingTurns.length === 1) {
		return { kind: 'restart', countdown: null, text: 'Restart waits for', title: drain.blockingTurns[0].title };
	}
	return { kind: 'restart', countdown: null, text: `Restart waits for ${plural(waiting, 'thing', 'things')} to finish`, title: null };
}

/** "Dec 4" for the audit's day ("2026-12-04"), read as a local calendar day; null when the audit has no day. */
function auditDay(date: string): string | null {
	const day = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date);
	if (!day) return date && date !== 'unknown' ? date : null;
	return new Date(+day[1], +day[2] - 1, +day[3]).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

function securityLine(alert: Exclude<SecurityAlert, null>): StatusNoticeLine {
	// One count, so the line fits one line on a phone; the report carries the split into vulnerabilities and errors.
	// Negative counts mean the server couldn't read the audit. Its fallback path isn't a report.
	if (alert.vulns < 0 || alert.errors < 0) {
		return { kind: 'security', text: 'Security audit found problems', date: null, report: null };
	}
	const problems = alert.vulns + alert.errors;
	const text = problems === 0
		? 'Security audit found problems'
		: `Security audit found ${plural(problems, 'problem', 'problems')}`;
	return { kind: 'security', text, date: auditDay(alert.date), report: alert.report };
}

function unsavedLine(unsaved: UnsavedDocument[]): StatusNoticeLine {
	const [opens] = unsaved;
	if (unsaved.length > 1) return { kind: 'unsaved', text: `Couldn’t save ${unsaved.length} documents`, name: null, opens };
	return { kind: 'unsaved', text: opens.name ? 'Couldn’t save' : 'Couldn’t save a document', name: opens.name || null, opens };
}

export function statusNoticeLines({ connectionInterrupted, drain, updateOwnsDrain, unsaved, security }: StatusNoticeInputs): StatusNoticeLine[] {
	const lines: StatusNoticeLine[] = [];
	if (drain?.active && !updateOwnsDrain) lines.push(restartLine(drain));
	else if (connectionInterrupted) lines.push({ kind: 'connection', text: 'Not connected. Reconnecting…' });
	else if (unsaved.length) lines.push(unsavedLine(unsaved));
	else if (security) lines.push(securityLine(security));
	return lines;
}
