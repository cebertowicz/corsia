import { get } from 'svelte/store';
import { shellInfo } from '$lib/remoteShell';
import { isInFlight, type UpdateOperation } from './model';
import type { ScreenFailure } from './screenFailure';
import { CREEP_STALE_MS, drainCount, NO_PROCESS_WINDOW_MS, PHASE_SECONDS, remoteEstimate, TAKING_LONGER_MS, type ProgressInput, type ProgressModel, type StepId } from './screenProgress';
import type { StartupProgress } from './startupProgress';
import { updateStatus, type UpdateStatus } from './store';

/** A paired computer with no usual time allows twice the longest expected outage (a restart with a data upgrade), as it allows twice a known usual time. */
export const NO_HISTORY_LONGER_MS = 2_000 * (PHASE_SECONDS.restarting + PHASE_SECONDS.backing_up + PHASE_SECONDS.upgrading
	+ PHASE_SECONDS.checking_data + PHASE_SECONDS.starting);
/** The clock ticks each second; a longer silence means the page was asleep, in the background or stopped, not watching. */
export const WATCH_GAP_MS = 5_000;

const FILE_STEP: Record<Exclude<StartupProgress['phase'], 'failed'>, StepId> = {
	starting: 'restarting', backing_up: 'backing_up', migrating: 'upgrading', validating: 'checking_data', recovering: 'starting', serving: 'starting',
};

/** One update as the screen follows it: what it last read, and when each wait began. */
export interface Latch {
	operationId: string;
	model: ProgressModel;
	fromVersion: string | null;
	toVersion: string | null;
	downAt: number | null;
	seqChangedAt: number | null;
	lastSeq: number | null;
	lastPid: number | null;
	lateReading: { pid: number; seq: number } | null;
	estimateFrom: number | null;
	failure: ScreenFailure | null;
	doneAt: number | null;
	usualSeconds: number | null;
	drainDeadline: number | null;
	lastStatus: UpdateStatus | null;
	paused: { safe: number; total: number } | null;
}

export function httpStep(operation: UpdateOperation | null): StepId {
	switch (operation?.phase) {
		case 'ready': case 'restarting': return 'restarting';
		case 'resuming': return 'starting';
		case 'verifying': return 'verifying';
		default: return operation && !isInFlight(operation) ? 'verifying' : 'waiting';
	}
}

/** Where the update stands, from the service while it answers and from its startup record or the clock while it doesn't. */
export function readSources(now: number, l: Latch, operation: UpdateOperation | null, unreachable: boolean, file: StartupProgress | null, readError: 'unavailable' | null, hold: boolean): { input: ProgressInput; longer: boolean; estimated: boolean } {
	const usual = get(updateStatus)?.usual_seconds;
	if (typeof usual === 'number' && Number.isFinite(usual) && usual > 0) l.usualSeconds = usual;
	if (!unreachable) {
		l.downAt = null;
		l.lastSeq = null;
		l.seqChangedAt = null;
		l.lateReading = null;
		l.estimateFrom = null;
		const step = httpStep(operation);
		const drain = step === 'waiting' ? drainCount(operation?.drain_total, operation?.blocking) : null;
		return { input: { step, count: drain, alive: true, drainRemaining: step === 'waiting' ? operation?.hard_cap_remaining ?? null : null }, longer: false, estimated: false };
	}
	l.downAt ??= now;
	if (readError) return { input: { step: 'restarting', count: null, alive: false }, longer: false, estimated: false };
	if (shellInfo()?.mode !== 'local') {
		if (l.usualSeconds === null) return { input: { step: 'restarting', count: null, alive: false }, longer: now - l.downAt >= NO_HISTORY_LONGER_MS, estimated: false };
		l.estimateFrom ??= l.model.shown;
		const elapsed = now - l.downAt;
		if (!hold) l.model.lift(remoteEstimate(l.estimateFrom, now - Math.max(l.downAt, l.drainDeadline ?? l.downAt)));
		return { input: { step: 'restarting', count: null, alive: false }, longer: elapsed >= l.usualSeconds * 2_000, estimated: true };
	}
	// A still-running old service can report serving as HTTP goes away. Its PID is valid, but it says nothing about
	// the replacement. Only accept its late startup phases after an earlier phase from that same PID was observed.
	const latePhase = file?.phase === 'recovering' || file?.phase === 'serving';
	if (file && latePhase && file.pid !== l.lastPid) {
		if (l.lastPid === null && file.seq !== l.lastSeq) {
			l.lastSeq = file.seq;
			l.seqChangedAt = now;
		} else if (l.lastPid !== null) {
			if (l.lateReading?.pid === file.pid && l.lateReading.seq !== file.seq) l.seqChangedAt = now;
			l.lateReading = { pid: file.pid, seq: file.seq };
		}
		const frozen = now - (l.seqChangedAt ?? now);
		return { input: { step: 'restarting', count: null, alive: frozen < CREEP_STALE_MS }, longer: frozen >= TAKING_LONGER_MS, estimated: false };
	}
	if (file && file.phase !== 'failed') {
		if (file.seq !== l.lastSeq || file.pid !== l.lastPid) {
			l.lastSeq = file.seq;
			l.lastPid = file.pid;
			l.seqChangedAt = now;
		}
		const frozen = now - (l.seqChangedAt ?? now);
		const count = (file.phase === 'backing_up' || file.phase === 'migrating') && file.total ? { done: file.done ?? 0, total: file.total } : null;
		return { input: { step: FILE_STEP[file.phase], count, alive: frozen < CREEP_STALE_MS }, longer: frozen >= TAKING_LONGER_MS, estimated: false };
	}
	const since = Math.max(l.downAt, l.seqChangedAt ?? 0);
	return { input: { step: 'restarting', count: null, alive: now - since < NO_PROCESS_WINDOW_MS }, longer: now - since >= NO_PROCESS_WINDOW_MS, estimated: false };
}

/**
 * A page that sleeps or goes to the background stops reading, so its waits and its bar stop too: time it never watched
 * says nothing about CORSIA. The drain deadline is the server's own clock and keeps running, but the bar's estimate
 * starts from it, so one that has passed moves too, and one that passed unwatched counts as passing now.
 */
export function skipUnwatched(l: Latch, now: number, gap: number): void {
	if (gap < WATCH_GAP_MS) return;
	if (l.downAt !== null) l.downAt += gap;
	if (l.seqChangedAt !== null) l.seqChangedAt += gap;
	if (l.drainDeadline !== null && l.drainDeadline < now) l.drainDeadline = Math.min(l.drainDeadline + gap, now);
	l.model.skip(gap);
}
