import { tick } from 'svelte';
import { derived, get, writable } from 'svelte/store';
import { shellInfo } from '$lib/remoteShell';
import { toasts } from '$lib/stores/toast';
import type { FailureCopy } from './failureCopy';
import { agentsSafe, isFailedOperation, isInFlight, isResolvedFailure, type UpdateOperation } from './model';
import { copyFor, currentFailure, type ScreenFailure } from './screenFailure';
import { drainCount, ProgressModel, STEP_LABEL, type StepId } from './screenProgress';
import { httpStep, readSources, skipUnwatched, type Latch } from './screenSources';
import { markOutcomeSeen } from './outcome';
import type { ScreenHandoff } from './shellHandoff';
import { startupProgress } from './startupProgress';
import { updateConfirmed, updateFailureVerdict, updateStatus, updateUnreachable, type UpdateStatus } from './store';

export type ScreenMode = 'progress' | 'longer' | 'start_failed' | 'failed' | 'done';

export interface UpdateScreenView {
	operationId: string;
	mode: ScreenMode;
	step: StepId;
	label: string;
	/** The real percentage; the screen counts a whole number up to it and the bar follows that number. */
	percent: number;
	/** A remote client's time-based guess while the main computer's service is down. */
	estimated: boolean;
	fromVersion: string | null;
	toVersion: string | null;
	failure: FailureCopy | null;
	serviceDown: boolean;
	/** The desktop shell cannot currently read the PID-validated local progress record. */
	startupProgressUnavailable?: boolean;
	paused?: { safe: number; total: number } | null;
}

/** After the new version is confirmed the screen stays this long at 100%, then leaves. */
export const EXIT_HOLD_MS = 1_000;
export const updateScreenView = writable<UpdateScreenView | null>(null);
export const updateScreenVisible = derived(updateScreenView, (view) => view !== null);

let latch: Latch | null = null;
/** A screen another page handed over, waiting for this page's own reading of the same operation. */
let handoff: { screen: ScreenHandoff; serviceDown: boolean } | null = null;
let dismissedFailureOperationId: string | null = null;
/** A confirmed operation stays gone while the last status poll still calls it in flight. */
let completedOperationId: string | null = null;
let timer: ReturnType<typeof setInterval> | null = null;
let exitTimer: ReturnType<typeof setTimeout> | null = null;
let lastRecomputeAt: number | null = null;
let returnToChat: (() => void | Promise<void>) | undefined;
let unsubscribers: Array<() => void> = [];

function activeOperation(operation: UpdateOperation | null | undefined): operation is UpdateOperation {
	if (!operation || !isInFlight(operation) || operation.kind !== 'update') return false;
	// The existing holding phase stays in the toast. The screen begins only when the operation enters restart work.
	return operation.phase === 'steering' || operation.phase === 'draining' || operation.phase === 'ready'
		|| operation.phase === 'restarting' || operation.phase === 'resuming' || operation.phase === 'verifying';
}

/** Only these durable results prove the restart began and failed; preparation failures stay in the toast and Settings. */
function failedAfterRestart(operation: UpdateOperation | null | undefined): boolean {
	return operation?.failure_code === 'rolled_back' || operation?.failure_code === 'version_unverified'
		|| operation?.failure_code === 'wrong_version_running';
}

/** Recompute from the existing update operation, current PID-validated file, and confirmed-version cue. */
export function tickUpdateScreen(now = Date.now()): void {
	const status = get(updateStatus);
	const operation = status?.operation ?? null;
	if (!latch && handoff) adoptHandoff(operation);
	if (!latch) {
		if (operation?.operation_id === completedOperationId) return;
		if (operation && completedOperationId !== null) completedOperationId = null;
		const terminalFailure = operation?.kind === 'update' && isFailedOperation(operation)
			&& failedAfterRestart(operation) && !isResolvedFailure(operation) && !operation.outcome_seen_at
			&& operation.operation_id !== dismissedFailureOperationId;
		if (!activeOperation(operation) && !terminalFailure) return;
		if (operation.operation_id !== dismissedFailureOperationId) dismissedFailureOperationId = null;
		latch = {
			operationId: operation.operation_id, model: new ProgressModel(),
			fromVersion: status?.current_version ?? null, toVersion: operation.target_version ?? status?.target_version ?? null,
			downAt: null, seqChangedAt: null, lastSeq: null, lastPid: null, lateReading: null, estimateFrom: null, failure: null, doneAt: null,
				usualSeconds: typeof status?.usual_seconds === 'number' && Number.isFinite(status.usual_seconds) && status.usual_seconds > 0 ? status.usual_seconds : null,
			drainDeadline: null, lastStatus: null, paused: null,
		};
	}
	const l = latch;
	const own = operation && operation.operation_id === l.operationId ? operation : null;
	if (status !== l.lastStatus) {
		l.lastStatus = status;
		if (own && httpStep(own) === 'waiting') l.paused = agentsSafe(own);
		if (own?.phase === 'draining' && typeof own.hard_cap_remaining === 'number' && Number.isFinite(own.hard_cap_remaining)) {
			l.drainDeadline = now + Math.max(0, own.hard_cap_remaining) * 1_000;
		} else if (own && ['ready', 'restarting', 'resuming', 'verifying'].includes(own.phase ?? '')) l.drainDeadline = null;
	}
	if (operation && operation.operation_id !== l.operationId && activeOperation(operation)) {
		latch = null;
		if (exitTimer !== null) clearTimeout(exitTimer);
		exitTimer = null;
		tickUpdateScreen(now);
		return;
	}
	const unreachable = get(updateUnreachable);
	const progress = get(startupProgress);
	const file = progress?.file ?? null;
	const confirmation = get(updateConfirmed);
	const currentConfirmation = confirmation?.operationId === l.operationId ? confirmation : null;
	l.toVersion = own?.target_version ?? l.toVersion;
	// The progress file's schema and version fields are intentionally never used as app-version labels.

	l.failure = currentFailure(l.failure, own, dismissedFailureOperationId);
	if (l.failure && !currentConfirmation) {
		updateScreenView.set({ operationId: l.operationId, mode: 'failed', step: l.model.step, label: STEP_LABEL[l.model.step], percent: l.model.percent, estimated: false, fromVersion: l.fromVersion, toVersion: l.toVersion, failure: copyFor(l.failure, own, unreachable), serviceDown: unreachable, startupProgressUnavailable: false });
		return;
	}
	if (currentConfirmation) {
		if (l.doneAt === null) {
			l.doneAt = now;
			completedOperationId = l.operationId;
			l.toVersion = currentConfirmation.version ?? l.toVersion;
			exitTimer = setTimeout(() => resetUpdateScreen(true), EXIT_HOLD_MS);
		}
		updateScreenView.set({ operationId: l.operationId, mode: 'done', step: 'verifying', label: STEP_LABEL.verifying, percent: 100, estimated: false, fromVersion: l.fromVersion, toVersion: l.toVersion, failure: null, serviceDown: false, startupProgressUnavailable: false });
		return;
	}
	if (unreachable && file?.phase === 'failed') {
		updateScreenView.set({ operationId: l.operationId, mode: 'start_failed', step: l.model.step, label: STEP_LABEL[l.model.step], percent: l.model.percent, estimated: false, fromVersion: l.fromVersion, toVersion: l.toVersion, failure: null, serviceDown: true, startupProgressUnavailable: false });
		return;
	}
	const restartSeen = own && ['ready', 'restarting', 'resuming', 'verifying'].includes(own.phase ?? '');
	// Early startup phases are evidence of the replacement process; a late serving record can belong to the old one.
	const startupSeen = shellInfo()?.mode === 'local' && file && ['starting', 'backing_up', 'migrating', 'validating'].includes(file.phase);
	const hold = unreachable && l.model.step === 'waiting' && !restartSeen && !startupSeen && (l.drainDeadline === null || now < l.drainDeadline);
	const { input, longer, estimated } = readSources(now, l, own, unreachable, file, progress?.readError ?? null, hold);
	l.model.update(now, hold ? { step: 'waiting', count: drainCount(own?.drain_total, own?.blocking), alive: false, drainRemaining: own?.hard_cap_remaining ?? null } : input);
	updateScreenView.set({ operationId: l.operationId, mode: longer ? 'longer' : 'progress', step: l.model.step, label: STEP_LABEL[l.model.step], percent: l.model.percent, estimated: hold ? false : estimated, fromVersion: l.fromVersion, toVersion: l.toVersion, failure: null, serviceDown: unreachable, startupProgressUnavailable: unreachable && progress?.readError === 'unavailable', paused: hold ? l.paused : null });
}

/** Dismiss a terminal service-up update failure without letting stale status polls remount it. */
export function dismissUpdateScreen(): void {
	const view = get(updateScreenView);
	if (!latch || view?.mode !== 'failed' || view.serviceDown) return;
	const operation = get(updateStatus)?.operation;
	dismissedFailureOperationId = latch.operationId;
	updateFailureVerdict.set(null);
	// The store owns the keyed terminal notice. It is this outcome only while the current durable row still names it.
	if (operation?.operation_id === latch.operationId && isFailedOperation(operation)) toasts.unpin('update');
	void markOutcomeSeen(latch.operationId);
	resetUpdateScreen(true);
}

function adoptHandoff(operation: UpdateOperation | null): void {
	const { screen, serviceDown } = handoff!;
	// The shell's page reads no update status: the service is down, which is why it holds the screen. A local-service
	// page continues the screen only once its own status names the same operation.
	if (!serviceDown && !operation) return;
	handoff = null;
	// An outcome some device already showed is history; the screen it was waiting for is gone.
	if (!serviceDown && (operation!.operation_id !== screen.operationId || (!isInFlight(operation) && operation!.outcome_seen_at))) return;
	latch = {
		operationId: screen.operationId, model: ProgressModel.restore(screen.model),
		fromVersion: screen.fromVersion, toVersion: screen.toVersion,
		downAt: screen.downAt, seqChangedAt: screen.seqChangedAt, lastSeq: screen.lastSeq, lastPid: screen.lastPid,
		lateReading: null, estimateFrom: null, failure: screen.failure && { code: screen.failure.code, detail: null, verdict: screen.failure.verdict },
		doneAt: null, usualSeconds: screen.usualSeconds, drainDeadline: screen.drainDeadline ?? null, lastStatus: null, paused: screen.paused ?? null,
	};
}

/** Continue a screen another page handed over, from the next recompute on. */
export function continueHandedOverScreen(screen: ScreenHandoff, serviceDown: boolean): void {
	handoff = { screen, serviceDown };
	tickUpdateScreen();
}

/** The screen as it stands, for the page it moves to; null when no update screen is showing. */
export function handOverScreen(theme: ScreenHandoff['theme'], route: string): ScreenHandoff | null {
	if (!latch) return null;
	const failure = latch.failure && { code: latch.failure.code, verdict: latch.failure.verdict };
	return {
		v: 1, operationId: latch.operationId, model: latch.model.snapshot(), fromVersion: latch.fromVersion, toVersion: latch.toVersion,
		usualSeconds: latch.usualSeconds, drainDeadline: latch.drainDeadline, paused: latch.paused, downAt: latch.downAt, seqChangedAt: latch.seqChangedAt, lastSeq: latch.lastSeq, lastPid: latch.lastPid,
		failure, theme, route,
	};
}

/** Leave the screen. Returning to chat hands the composer its focus back. */
export function resetUpdateScreen(focusComposer = false): void {
	latch = null;
	if (exitTimer !== null) clearTimeout(exitTimer);
	exitTimer = null;
	updateScreenView.set(null);
	updateConfirmed.set(null);
	if (!focusComposer || typeof document === 'undefined') return;
	void Promise.resolve(returnToChat?.()).then(tick).then(() => {
		document.querySelector<HTMLElement>('[role="textbox"][aria-label="Message CORSIA"]')?.focus();
	});
}

/** Follow update state while mounted; the static shell shares this clock for its native progress reading. */
export function startUpdateScreen(onReturnToChat?: () => void | Promise<void>, onClockTick?: () => void): () => void {
	stopUpdateScreen();
	returnToChat = onReturnToChat;
	const recompute = () => {
		const now = Date.now();
		if (latch && lastRecomputeAt !== null) skipUnwatched(latch, now, now - lastRecomputeAt);
		lastRecomputeAt = now;
		tickUpdateScreen(now);
	};
	unsubscribers = [updateStatus, updateUnreachable, startupProgress, updateConfirmed, updateFailureVerdict].map((source) => source.subscribe(recompute));
	timer = setInterval(() => { onClockTick?.(); recompute(); }, 1_000);
	return stopUpdateScreen;
}

export function stopUpdateScreen(): void {
	if (timer !== null) clearInterval(timer);
	timer = null;
	lastRecomputeAt = null;
	for (const unsubscribe of unsubscribers) unsubscribe();
	unsubscribers = [];
	returnToChat = undefined;
	dismissedFailureOperationId = null;
	handoff = null;
	resetUpdateScreen(false);
}
