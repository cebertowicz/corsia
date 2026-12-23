import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { get } from 'svelte/store';
import { token } from '$lib/stores/auth';
import { toasts } from '$lib/stores/toast';
import { clearStartupProgress, refreshStartupProgress, startupProgress } from './startupProgress';
import { countUp, FLOOR_RATE, GAP_RATE } from './percentCountUp';
import { CREEP_STALE_MS, PHASE_SECONDS, remoteCeiling } from './screenProgress';
import { continueHandedOverScreen, dismissUpdateScreen, EXIT_HOLD_MS, handOverScreen, startUpdateScreen, stopUpdateScreen, tickUpdateScreen, updateScreenView } from './screenStore';
import { NO_HISTORY_LONGER_MS } from './screenSources';
import { loadUpdateStatus, resetUpdateStoreForTests, updateConfirmed, updateFailureVerdict, updateStatus, updateUnreachable, type UpdateStatus } from './store';
import type { UpdateOperation } from './model';

type ShellWindow = Window & {
	__CORSIA_SHELL__?: unknown;
	__TAURI_INTERNALS__?: { invoke?: (command: string) => Promise<unknown> };
};

let progress: unknown;
let readerFails = false;
let invoke: (command: string) => Promise<unknown>;

function inFlight(operationId = 'update-1'): UpdateOperation {
	return { operation_id: operationId, kind: 'update', status: 'in_flight', phase: 'restarting', target_version: '2026.10.13' };
}

function status(operation: UpdateOperation, usualSeconds: number | null = 45): UpdateStatus {
	return {
		branch: 'dev', current_sha: 'old', remote_sha: 'new', commits_behind: 1, available: true,
		checked_at: 0, error: null, current_version: '2026.10.12', running_version: '2026.10.12', target_version: '2026.10.13', usual_seconds: usualSeconds,
		operation,
	};
}

beforeEach(() => {
	vi.useFakeTimers();
	vi.setSystemTime(0);
	token.set('test-token');
	resetUpdateStoreForTests();
	clearStartupProgress();
	progress = null;
	readerFails = false;
	invoke = vi.fn(async (command: string) => {
		expect(command).toBe('read_startup_progress');
		if (readerFails) throw new Error('reader unavailable');
		return progress;
	});
	const shell = window as ShellWindow;
	shell.__CORSIA_SHELL__ = { mode: 'local' };
	shell.__TAURI_INTERNALS__ = { invoke };
	vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })));
	startUpdateScreen();
});

afterEach(() => {
	stopUpdateScreen();
	clearStartupProgress();
	resetUpdateStoreForTests();
	token.set(null);
	const shell = window as ShellWindow;
	delete shell.__CORSIA_SHELL__;
	delete shell.__TAURI_INTERNALS__;
	vi.unstubAllGlobals();
	vi.clearAllTimers();
	vi.useRealTimers();
});

/** Time the page is there for: its clock ticks each second. A bare `setSystemTime` jump is a page that was asleep. */
function watchUntil(at: number): void {
	vi.advanceTimersByTime(at - Date.now());
}

describe('update screen store', () => {
	it.each(['local', 'remote'])('keeps the drain share during intermittent slow reads on %s', async (mode) => {
		(window as ShellWindow).__CORSIA_SHELL__ = mode === 'remote' ? { mode, name: 'Paired computer' } : { mode };
		const draining = status({ ...inFlight(), phase: 'draining', drain_total: 26, blocking: 25, hard_cap_remaining: 300 });
		let reads = 0;
		vi.stubGlobal('fetch', vi.fn(async (url: string) => {
			if (url.startsWith('/api/version')) return { ok: true, json: async () => ({}) };
			reads++;
			if (reads > 1 && reads % 2 === 0) {
				await new Promise((resolve) => setTimeout(resolve, 8_000));
				throw new Error('slow read');
			}
			return { ok: true, json: async () => draining };
		}));
		await loadUpdateStatus();
		for (let seconds = 0; seconds < 180; seconds++) {
			await vi.advanceTimersByTimeAsync(1_000);
			expect(get(updateScreenView)).toMatchObject({ step: 'waiting', mode: 'progress' });
			expect(get(updateScreenView)!.percent).toBeLessThan(90);
		}
		expect(reads).toBeGreaterThan(10);
		expect(get(updateFailureVerdict)).toBeNull();
	});
	it('holds until the last drain cap expires, then estimates and confirms recovery', async () => {
		(window as ShellWindow).__CORSIA_SHELL__ = { mode: 'remote', name: 'Paired computer' };
		const operation = { ...inFlight(), phase: 'draining' as const, drain_total: 26, blocking: 25, hard_cap_remaining: 10 };
		let online = true;
		let complete = false;
		const hash = 'a'.repeat(40);
		vi.stubGlobal('fetch', vi.fn(async (url: string) => {
			if (!online) throw new Error('offline');
			if (url.startsWith('/api/version')) return { ok: true, json: async () => ({ frontend: { full_hash: hash }, backend: { full_hash: hash, current_head: { full_hash: hash } } }) };
			if (url.includes('/outcome-seen')) return { ok: true, json: async () => ({}) };
			return { ok: true, json: async () => status(complete ? { ...operation, status: 'complete', phase: 'verifying' } : operation) };
		}));
		await loadUpdateStatus();
		online = false;
		await loadUpdateStatus();
		const held = get(updateScreenView)!.percent;
		await vi.advanceTimersByTimeAsync(9_000);
		expect(get(updateScreenView)).toMatchObject({ step: 'waiting', percent: held, estimated: false });
		await vi.advanceTimersByTimeAsync(3_000);
		expect(get(updateScreenView)).toMatchObject({ step: 'restarting', estimated: true });
		online = true;
		complete = true;
		await vi.advanceTimersByTimeAsync(1_000);
		expect(get(updateScreenView)).toMatchObject({ mode: 'done', percent: 100 });
	});

	it.each([['local page', 300], ['shell handoff', 300], ['shell handoff', null]] as const)('follows validated startup phases during a hold on the %s (cap %s)', async (surface, cap) => {
		updateStatus.set(status({ ...inFlight('hold-file'), phase: 'draining', hard_cap_remaining: cap }));
		updateUnreachable.set(true);
		progress = { schema: 1, pid: 90, seq: 500, phase: 'serving', done: null, total: null };
		await refreshStartupProgress();
		expect(get(updateScreenView)!.step).toBe('waiting');
		if (surface === 'shell handoff') {
			const handoff = handOverScreen('light', '/');
			stopUpdateScreen();
			updateStatus.set(null);
			continueHandedOverScreen(handoff!, true);
		}
		progress = { schema: 1, pid: 91, seq: 1, phase: 'backing_up', done: 1, total: 3 };
		await refreshStartupProgress();
		tickUpdateScreen();
		expect(get(updateScreenView)!.step).toBe('backing_up');
		progress = { schema: 1, pid: 91, seq: 2, phase: 'migrating', done: 1, total: 3 };
		await refreshStartupProgress();
		tickUpdateScreen();
		expect(get(updateScreenView)!.step).toBe('upgrading');
	});

	it.each(['local', 'remote'])('treats ready as the end of draining on %s even if status becomes unreachable', (mode) => {
		(window as ShellWindow).__CORSIA_SHELL__ = mode === 'remote' ? { mode, name: 'Paired computer' } : { mode };
		updateStatus.set(status({ ...inFlight('ready'), phase: 'draining', hard_cap_remaining: 300 }));
		updateStatus.set(status({ ...inFlight('ready'), phase: 'ready' }));
		updateUnreachable.set(true);
		expect(get(updateScreenView)!.step).toBe('restarting');
	});

	it('keeps reader-unavailable feedback while the drain bar holds', async () => {
		updateStatus.set(status({ ...inFlight('hold-reader'), phase: 'draining', hard_cap_remaining: 300 }));
		updateUnreachable.set(true);
		const held = get(updateScreenView)!.percent;
		readerFails = true;
		await refreshStartupProgress();
		expect(get(updateScreenView)).toMatchObject({ step: 'waiting', percent: held, startupProgressUnavailable: true });
	});

	it('keeps taking-longer feedback on schedule while the drain bar holds', () => {
		updateStatus.set(status({ ...inFlight('hold-longer'), phase: 'draining', hard_cap_remaining: 300 }));
		updateUnreachable.set(true);
		const held = get(updateScreenView)!.percent;
		vi.advanceTimersByTime(29_000);
		expect(get(updateScreenView)).toMatchObject({ mode: 'progress', step: 'waiting', percent: held });
		vi.advanceTimersByTime(1_000);
		expect(get(updateScreenView)).toMatchObject({ mode: 'longer', step: 'waiting', percent: held });
	});

	it('retains the last paused count during a hold and across shell handoff', () => {
		updateStatus.set(status({ ...inFlight('held-count'), phase: 'draining', drain_total: 26, blocking: 25, hard_cap_remaining: 300 }));
		updateUnreachable.set(true);
		expect(get(updateScreenView)).toMatchObject({ step: 'waiting', paused: { safe: 1, total: 26 } });
		const handoff = handOverScreen('light', '/');
		stopUpdateScreen();
		updateStatus.set(null);
		continueHandedOverScreen(handoff!, true);
		expect(get(updateScreenView)).toMatchObject({ step: 'waiting', paused: { safe: 1, total: 26 } });
	});

	it('holds preparation without a drain cap and retains the cap across a shell handoff', () => {
		updateStatus.set(status({ ...inFlight('handoff-cap'), phase: 'steering' }));
		updateUnreachable.set(true);
		vi.advanceTimersByTime(180_000);
		expect(get(updateScreenView)).toMatchObject({ step: 'waiting', percent: 0 });
		updateUnreachable.set(false);
		updateStatus.set(status({ ...inFlight('handoff-cap'), phase: 'draining', hard_cap_remaining: 10 }));
		updateUnreachable.set(true);
		const held = get(updateScreenView)!.percent;
		const handoff = handOverScreen('light', '/');
		stopUpdateScreen();
		continueHandedOverScreen(handoff!, true);
		vi.advanceTimersByTime(9_000);
		tickUpdateScreen();
		expect(get(updateScreenView)).toMatchObject({ step: 'waiting', percent: held });
		vi.advanceTimersByTime(1_000);
		tickUpdateScreen();
		expect(get(updateScreenView)?.step).toBe('restarting');
	});

	it('keeps a replacement visible when the previous operation had finished', () => {
		updateStatus.set(status(inFlight('a')));
		updateConfirmed.set({ operationId: 'a', version: '2026.10.13' });
		expect(get(updateScreenView)?.mode).toBe('done');
		updateStatus.set(status(inFlight('b')));
		expect(get(updateScreenView)?.operationId).toBe('b');
		vi.advanceTimersByTime(EXIT_HOLD_MS);
		expect(get(updateScreenView)?.operationId).toBe('b');
	});

	it('shares its existing clock with the shell reader without rereading on store notifications', () => {
		const read = vi.fn();
		const stop = startUpdateScreen(undefined, read);
		updateStatus.set(status(inFlight()));
		startupProgress.set({ file: null, readAt: 0, readError: null });
		expect(read).not.toHaveBeenCalled();
		vi.advanceTimersByTime(2_000);
		expect(read).toHaveBeenCalledTimes(2);
		startupProgress.set({ file: null, readAt: 2_000, readError: null });
		expect(read).toHaveBeenCalledTimes(2);
		stop();
		vi.advanceTimersByTime(2_000);
		expect(read).toHaveBeenCalledTimes(2);
	});
	it('follows a replacement migration after a stopping service still reports serving', async () => {
		updateStatus.set(status(inFlight()));
		updateUnreachable.set(true);
		progress = { schema: 1, pid: 90, seq: 500, phase: 'serving', done: null, total: null };
		await refreshStartupProgress();
		vi.setSystemTime(5_000);
		progress = { schema: 1, pid: 91, seq: 1, phase: 'migrating', done: 1, total: 3 };
		await refreshStartupProgress();
		expect(get(updateScreenView)).toMatchObject({ step: 'upgrading', mode: 'progress' });
		expect(get(updateScreenView)!.percent).toBeLessThan(68);
	});

	it('uses a late-phase heartbeat for liveness without treating it as a replacement step', async () => {
		updateStatus.set(status(inFlight()));
		updateUnreachable.set(true);
		for (let at = 0; at <= 90_000; at += 10_000) {
			watchUntil(at);
			progress = { schema: 1, pid: 90, seq: at / 10_000, phase: 'serving', done: null, total: null };
			await refreshStartupProgress();
			expect(get(updateScreenView)).toMatchObject({ step: 'restarting', mode: 'progress' });
		}
		watchUntil(150_000);
		await refreshStartupProgress();
		expect(get(updateScreenView)).toMatchObject({ step: 'restarting', mode: 'longer' });
	});

	it('ignores a late old-process serving record after the replacement begins migrating', async () => {
		updateStatus.set(status(inFlight()));
		updateUnreachable.set(true);
		progress = { schema: 1, pid: 91, seq: 1, phase: 'migrating', done: 1, total: 3 };
		await refreshStartupProgress();
		watchUntil(50_000);
		progress = { schema: 1, pid: 90, seq: 500, phase: 'serving', done: null, total: null };
		await refreshStartupProgress();
		expect(get(updateScreenView)).toMatchObject({ step: 'upgrading', mode: 'progress' });
		watchUntil(60_000);
		progress = { schema: 1, pid: 91, seq: 1, phase: 'migrating', done: 1, total: 3 };
		await refreshStartupProgress();
		expect(get(updateScreenView)).toMatchObject({ step: 'upgrading', mode: 'longer' });
		progress = { schema: 1, pid: 91, seq: 2, phase: 'migrating', done: 1, total: 3 };
		await refreshStartupProgress();
		expect(get(updateScreenView)).toMatchObject({ step: 'upgrading', mode: 'progress' });
	});

	it('keeps liveness when a later process is first seen recovering', async () => {
		updateStatus.set(status(inFlight()));
		updateUnreachable.set(true);
		progress = { schema: 1, pid: 91, seq: 1, phase: 'migrating', done: 1, total: 3 };
		await refreshStartupProgress();
		for (let at = 10_000; at <= 90_000; at += 10_000) {
			watchUntil(at);
			progress = { schema: 1, pid: 92, seq: at / 10_000, phase: 'recovering', done: null, total: null };
			await refreshStartupProgress();
			expect(get(updateScreenView)).toMatchObject({ step: 'upgrading', mode: 'progress' });
		}
		watchUntil(150_000);
		await refreshStartupProgress();
		expect(get(updateScreenView)).toMatchObject({ mode: 'longer' });
	});

	it('keeps an advancing 245-second progress replay monotone, then stops creeping once its source freezes', async () => {
		updateStatus.set(status(inFlight()));
		tickUpdateScreen(0);
		updateUnreachable.set(true);
		let previousPercent = get(updateScreenView)!.percent;
		let lastDisplayedChangeAt = 0;
		let longestUnchangedDisplayedMs = 0;
		for (let at = 5_000, seq = 1; at <= 245_000; at += 5_000, seq += 1) {
			watchUntil(at);
			progress = { schema: 1, pid: 91, seq, phase: 'migrating', done: 2, total: 4 };
			await refreshStartupProgress();
			tickUpdateScreen(at);
			const alive = get(updateScreenView)!;
			expect(alive.mode).toBe('progress');
			expect(alive.percent).toBeGreaterThanOrEqual(previousPercent);
			if (alive.percent !== previousPercent) {
				longestUnchangedDisplayedMs = Math.max(longestUnchangedDisplayedMs, at - lastDisplayedChangeAt);
				lastDisplayedChangeAt = at;
			}
			previousPercent = alive.percent;
		}

		expect(longestUnchangedDisplayedMs).toBeLessThanOrEqual(CREEP_STALE_MS);
		expect(get(updateScreenView)).toMatchObject({ mode: 'progress', step: 'upgrading', fromVersion: '2026.10.12', toVersion: '2026.10.13' });
		const displayedWhileAlive = previousPercent;

		const creepStoppedAt = 245_000 + CREEP_STALE_MS;
		watchUntil(creepStoppedAt);
		await refreshStartupProgress();
		tickUpdateScreen(creepStoppedAt);
		expect(get(updateScreenView)!.mode).toBe('progress');
		const stoppedAt = get(updateScreenView)!.percent;
		expect(stoppedAt).toBeGreaterThanOrEqual(displayedWhileAlive);

		const frozenAt = 245_000 + 60_000;
		watchUntil(frozenAt);
		await refreshStartupProgress();
		tickUpdateScreen(frozenAt);
		expect(get(updateScreenView)).toMatchObject({ mode: 'longer', step: 'upgrading', percent: stoppedAt });
	});

	it('keeps a reader failure distinct from a validated absent record', async () => {
		updateStatus.set(status(inFlight()));
		tickUpdateScreen(0);
		updateUnreachable.set(true);
		readerFails = true;
		watchUntil(60_000);
		await refreshStartupProgress();
		tickUpdateScreen(60_000);
		expect(get(startupProgress)).toMatchObject({ file: null, readError: 'unavailable' });
		expect(get(updateScreenView)).toMatchObject({ mode: 'progress', estimated: false, startupProgressUnavailable: true });

		readerFails = false;
		await refreshStartupProgress();
		tickUpdateScreen(60_001);
		expect(get(startupProgress)).toMatchObject({ file: null, readError: null });
		expect(get(updateScreenView)).toMatchObject({ mode: 'longer', startupProgressUnavailable: false });
	});

	it('logs one sanitized reader failure until a successful read resets the bound', async () => {
		const warning = vi.spyOn(console, 'warn').mockImplementation(() => undefined);
		updateStatus.set(status(inFlight()));
		updateUnreachable.set(true);
		readerFails = true;
		await refreshStartupProgress();
		await refreshStartupProgress();
		expect(warning).toHaveBeenCalledTimes(1);
		expect(warning).toHaveBeenCalledWith('[update] startup progress is unavailable');

		readerFails = false;
		await refreshStartupProgress();
		readerFails = true;
		await refreshStartupProgress();
		expect(warning).toHaveBeenCalledTimes(2);
		warning.mockRestore();
	});

	it('does not invent a remote estimate without history, still says when it is taking longer, and retains a known usual time', () => {
		const shell = window as ShellWindow;
		shell.__CORSIA_SHELL__ = { mode: 'remote', name: 'Studio Mac' };
		updateStatus.set(status(inFlight(), null));
		tickUpdateScreen(0);
		updateUnreachable.set(true);
		tickUpdateScreen(1_000);
		expect(get(updateScreenView)).toMatchObject({ mode: 'progress', estimated: false });
		// A normal restart and one with a data upgrade both stay in progress, with no instructions.
		const plain = (PHASE_SECONDS.restarting + PHASE_SECONDS.starting + PHASE_SECONDS.verifying) * 1_000;
		const upgrade = plain + (PHASE_SECONDS.backing_up + PHASE_SECONDS.upgrading + PHASE_SECONDS.checking_data) * 1_000;
		tickUpdateScreen(1_000 + plain);
		expect(get(updateScreenView)).toMatchObject({ mode: 'progress', estimated: false });
		tickUpdateScreen(1_000 + upgrade);
		expect(get(updateScreenView)).toMatchObject({ mode: 'progress', estimated: false });
		tickUpdateScreen(1_000 + NO_HISTORY_LONGER_MS);
		expect(get(updateScreenView)).toMatchObject({ mode: 'longer', estimated: false });

		stopUpdateScreen();
		updateScreenView.set(null);
		updateStatus.set(status(inFlight(), 45));
		startUpdateScreen();
		tickUpdateScreen(0);
		updateStatus.set(status(inFlight(), null));
		updateUnreachable.set(true);
		tickUpdateScreen(1_000);
		expect(get(updateScreenView)).toMatchObject({ estimated: true });
	});

	for (const answer of ['verifying', 'resuming'] as const) it(`paired computer: the host is down for a real restart and answers in ${answer} with no jump`, () => {
		const shell = window as ShellWindow;
		shell.__CORSIA_SHELL__ = { mode: 'remote', name: 'Studio Mac' };
		const op = (phase: UpdateOperation['phase']): UpdateOperation => ({ ...inFlight(`update-paired-${answer}`), phase });
		const seen: number[] = [];
		const read = (second: number) => {
			watchUntil(second * 1_000);
			tickUpdateScreen(second * 1_000);
			const view = get(updateScreenView);
			seen.push(view?.mode === 'done' ? 100 : view?.percent ?? 0);
		};
		updateStatus.set(status(op('draining'), 45));
		for (let second = 0; second <= 8; second += 1) read(second);
		watchUntil(9_000);
		updateStatus.set(status(op('restarting'), 45));
		read(9);
		updateUnreachable.set(true);
		// restart ~14 s, then ~17 s of startup, then the host answers
		for (let second = 10; second <= 41; second += 1) read(second);
		watchUntil(42_000);
		updateUnreachable.set(false);
		updateStatus.set(status(op(answer), 45));
		for (let second = 42; second <= 45; second += 1) read(second);
		watchUntil(46_000);
		updateStatus.set(status(op('verifying'), 45));
		for (let second = 46; second <= 49; second += 1) read(second);
		updateConfirmed.set({ operationId: `update-paired-${answer}`, version: '2026.10.13' });
		read(49);
		expect(seen.at(-1)).toBe(100);
		// Each reading is a second apart; the largest step the screen is asked to count up, reaching done included.
		const steps = seen.slice(1).map((value, i) => value - seen[i]);
		expect(Math.max(...steps)).toBeLessThanOrEqual(5);
		for (let i = 1; i < seen.length; i += 1) expect(seen[i]).toBeGreaterThanOrEqual(seen[i - 1]);
	});

	it('counts a remote screen up across the restart and the handoff to real steps, never back and never in a jump', () => {
		const shell = window as ShellWindow;
		shell.__CORSIA_SHELL__ = { mode: 'remote', name: 'Studio Mac' };
		updateStatus.set(status(inFlight('update-remote'), 45));
		tickUpdateScreen(0);
		const seen: number[] = [];
		const read = (at: number) => { tickUpdateScreen(at); seen.push(get(updateScreenView)?.mode === 'done' ? 100 : get(updateScreenView)?.percent ?? 0); };
		updateUnreachable.set(true);
		for (let at = 1_000; at <= 120_000; at += 1_000) read(at);
		expect(Math.max(...seen)).toBeLessThanOrEqual(remoteCeiling(0));
		updateUnreachable.set(false);
		updateStatus.set(status({ ...inFlight('update-remote'), phase: 'resuming' }, 45));
		for (let at = 121_000; at <= 131_000; at += 1_000) read(at);
		updateStatus.set(status({ ...inFlight('update-remote'), phase: 'verifying' }, 45));
		for (let at = 132_000; at <= 136_000; at += 1_000) read(at);
		updateConfirmed.set({ operationId: 'update-remote', version: '2026.10.13' });
		read(137_000);
		expect(seen.at(-1)).toBe(100);
		for (let i = 1; i < seen.length; i += 1) expect(seen[i]).toBeGreaterThanOrEqual(seen[i - 1]);

		// What the screen draws: each reading becomes the target, and the number counts up to it frame by frame.
		let shown = seen[0];
		for (const target of seen) {
			for (let elapsed = 0; elapsed < 1_000; elapsed += 16) {
				const next = countUp(shown, target, 16);
				expect(next).toBeGreaterThanOrEqual(shown);
				expect(next - shown).toBeLessThanOrEqual(Math.max((target - shown) * GAP_RATE, FLOOR_RATE) * 0.016 + 1e-9);
				shown = next;
			}
			expect(shown).toBe(target);
		}
	});

	it.each(['fetch_failed', 'disk_space', 'launch_failed', null] as const)('keeps %s preparation or unknown failure out of the restart screen', (failureCode) => {
		updateStatus.set(status({ ...inFlight(), status: 'failed', failure_code: failureCode, settled_at: '2026-10-13T00:00:00Z' }));
		tickUpdateScreen(1_000);
		expect(get(updateScreenView)).toBeNull();
	});

	it('leaves waiting immediately when the latched operation settles failed', () => {
		const waiting = { ...inFlight(), phase: 'draining' as const, drain_total: 12, blocking: 9 };
		updateStatus.set(status(waiting));
		expect(get(updateScreenView)).toMatchObject({ mode: 'progress', step: 'waiting' });
		updateStatus.set(status({ ...waiting, status: 'failed', failure_code: 'launch_failed' }));
		expect(get(updateScreenView)).toMatchObject({ mode: 'failed', serviceDown: false, failure: { retryLabel: expect.any(String) } });
	});

	it('keeps post-restart failures on the restart screen and completes only for the matching operation', () => {
		updateStatus.set(status({ ...inFlight(), status: 'failed', failure_code: 'rolled_back', settled_at: '2026-10-13T00:00:00Z' }));
		tickUpdateScreen(1_000);
		expect(get(updateScreenView)?.mode).toBe('failed');

		updateStatus.set(status(inFlight('update-2')));
		tickUpdateScreen(3_000);
		updateConfirmed.set({ operationId: 'another-update', version: '2026.10.99' });
		tickUpdateScreen(3_001);
		expect(get(updateScreenView)?.mode).not.toBe('done');

		updateConfirmed.set({ operationId: 'update-2', version: '2026.10.13' });
		tickUpdateScreen(3_002);
		expect(get(updateScreenView)).toMatchObject({ mode: 'done', percent: 100, toVersion: '2026.10.13' });
		vi.advanceTimersByTime(EXIT_HOLD_MS);
		tickUpdateScreen(4_003);
		expect(get(updateScreenView)).toBeNull();
	});

	/** A page that watched its update run, then slept while another device showed the outcome. */
	async function wakeAfterOutcomeShownElsewhere(operationId: string, frontendHash: string): Promise<void> {
		const hash = 'a'.repeat(40);
		const versions = { frontend: { full_hash: frontendHash }, backend: { full_hash: hash, current_head: { full_hash: hash } } };
		let row = status(inFlight(operationId));
		vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true, json: async () => (String(url).startsWith('/api/version') ? versions : row) })));
		await loadUpdateStatus();
		vi.advanceTimersByTime(60_000);
		expect(get(updateScreenView)?.mode).not.toBe('done');
		row = status({ ...inFlight(operationId), status: 'complete', phase: undefined, outcome_seen_at: '2026-10-13T00:00:05Z' });
		await loadUpdateStatus();
	}

	it('leaves when its update finished and another device already showed the outcome', async () => {
		await wakeAfterOutcomeShownElsewhere('update-seen', 'a'.repeat(40));
		await vi.advanceTimersByTimeAsync(10);
		expect(get(updateScreenView)).toMatchObject({ mode: 'done', percent: 100, toVersion: '2026.10.13' });
		await vi.advanceTimersByTimeAsync(EXIT_HOLD_MS);
		expect(get(updateScreenView)).toBeNull();
		await loadUpdateStatus();
		await vi.advanceTimersByTimeAsync(5_000);
		expect(get(updateScreenView)).toBeNull();
	});

	it('fails rather than finishes when its own versions disagree after another device showed the outcome', async () => {
		await wakeAfterOutcomeShownElsewhere('update-seen-mismatch', 'b'.repeat(40));
		await vi.advanceTimersByTimeAsync(12_000);
		expect(get(updateScreenView)?.mode).toBe('failed');
	});

	it('keeps its own version-mismatch failure when a later read finds the outcome seen', () => {
		updateStatus.set(status(inFlight('update-mismatch')));
		tickUpdateScreen(1_000);
		updateStatus.set(status({ ...inFlight('update-mismatch'), status: 'complete', phase: undefined }));
		updateFailureVerdict.set({ kind: 'version_mismatch', message: 'Versions differ.' });
		tickUpdateScreen(2_000);
		expect(get(updateScreenView)?.mode).toBe('failed');

		updateStatus.set(status({ ...inFlight('update-mismatch'), status: 'complete', phase: undefined, outcome_seen_at: '2026-10-13T00:00:05Z' }));
		tickUpdateScreen(32_000);
		expect(get(updateScreenView)?.mode).toBe('failed');
		vi.advanceTimersByTime(EXIT_HOLD_MS);
		tickUpdateScreen(34_000);
		expect(get(updateScreenView)?.mode).toBe('failed');
	});

	it('shows the next update running when the last one ended in a version mismatch nobody dismissed', async () => {
		let response = status(inFlight('update-1'));
		const versions = { frontend: { full_hash: 'a'.repeat(40) }, backend: { full_hash: 'b'.repeat(40), current_head: { full_hash: 'b'.repeat(40) } } };
		vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true, json: async () => (url.includes('/api/version') ? versions : response) })));
		await loadUpdateStatus();
		response = status({ ...inFlight('update-1'), status: 'complete', phase: undefined });
		await vi.advanceTimersByTimeAsync(15_000);
		expect(get(updateScreenView)).toMatchObject({ operationId: 'update-1', mode: 'failed' });

		response = status(inFlight('update-2'));
		await loadUpdateStatus();
		expect(get(updateScreenView)).toMatchObject({ operationId: 'update-2', mode: 'progress' });
	});

	it('dismisses its matching terminal screen and toast together', async () => {
		const response = status({ ...inFlight('update-1'), status: 'failed', failure_code: 'rolled_back', settled_at: '2026-10-13T00:00:00Z' });
		vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => response })));

		await loadUpdateStatus();
		expect(get(updateScreenView)?.mode).toBe('failed');
		expect(get(toasts).find((toast) => toast.pinned?.key === 'update')?.type).toBe('error');
		dismissUpdateScreen();
		expect(get(updateScreenView)).toBeNull();
		expect(get(toasts).find((toast) => toast.pinned?.key === 'update')).toBeUndefined();
	});

	it('does not dismiss a newer operation toast from a stale terminal screen', async () => {
		const first = status({ ...inFlight('update-1'), status: 'failed', failure_code: 'rolled_back', settled_at: '2026-10-13T00:00:00Z' });
		const next = status({ ...inFlight('update-2'), status: 'failed', failure_code: 'rolled_back', settled_at: '2026-10-13T00:01:00Z' });
		let response = first;
		vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => response })));

		await loadUpdateStatus();
		response = next;
		await loadUpdateStatus();
		expect(get(updateScreenView)?.mode).toBe('failed');
		expect(get(toasts).find((toast) => toast.pinned?.key === 'update')?.type).toBe('error');
		dismissUpdateScreen();
		expect(get(toasts).find((toast) => toast.pinned?.key === 'update')?.type).toBe('error');
	});

	describe('a page that slept or sat in the background during the restart', () => {
		const hash = 'a'.repeat(40);
		let online: boolean;
		let row: UpdateStatus;
		let modes: string[];

		/** The service went down while the page watched; then the page stops: time passes and none of its timers run. */
		async function sleepMidRestart(mode: 'local' | 'remote', operationId: string, forMs: number): Promise<void> {
			(window as ShellWindow).__CORSIA_SHELL__ = mode === 'remote' ? { mode, name: 'Paired computer' } : { mode };
			online = true;
			row = status(inFlight(operationId));
			vi.stubGlobal('fetch', vi.fn(async (url: string) => {
				if (!online) throw new Error('offline');
				if (url.startsWith('/api/version')) return { ok: true, json: async () => ({ frontend: { full_hash: hash }, backend: { full_hash: hash, current_head: { full_hash: hash } } }) };
				return { ok: true, json: async () => row };
			}));
			await loadUpdateStatus();
			online = false;
			progress = { schema: 1, pid: 91, seq: 1, phase: 'migrating', done: 1, total: 3 };
			await loadUpdateStatus();
			await vi.advanceTimersByTimeAsync(5_000);
			expect(get(updateScreenView)).toMatchObject({ mode: 'progress', serviceDown: true });
			modes = [];
			unsubscribe = updateScreenView.subscribe((view) => { modes.push(view?.mode ?? 'gone'); });
			vi.setSystemTime(Date.now() + forMs);
		}
		let unsubscribe: () => void = () => undefined;
		afterEach(() => unsubscribe());

		it.each(['local', 'remote'] as const)('shows the finished update on return, never a stall first (%s)', async (mode) => {
			await sleepMidRestart(mode, `slept-done-${mode}`, 600_000);
			online = true;
			row = status({ ...inFlight(`slept-done-${mode}`), status: 'complete', phase: undefined });
			await vi.advanceTimersByTimeAsync(5_000);
			expect(modes).toContain('done');
			expect(modes).not.toContain('longer');
			expect(modes).not.toContain('failed');
		});

		it.each([['local', 60_000], ['remote', 90_000]] as const)('still reports a real stall after the same watched time (%s)', async (mode, limit) => {
			await sleepMidRestart(mode, `slept-stuck-${mode}`, 600_000);
			await vi.advanceTimersByTimeAsync(limit - 10_000);
			expect(modes).not.toContain('longer');
			await vi.advanceTimersByTimeAsync(10_000);
			expect(get(updateScreenView)!.mode).toBe('longer');
		});

		it.each(['local', 'remote'] as const)('keeps the bar where it was instead of counting the time asleep (%s)', async (mode) => {
			await sleepMidRestart(mode, `slept-bar-${mode}`, 0);
			await vi.advanceTimersByTimeAsync(2_000);
			const awake = get(updateScreenView)!.percent;
			vi.setSystemTime(Date.now() + 600_000);
			await vi.advanceTimersByTimeAsync(1_000);
			// One watched second moves it by about as much as the one before the sleep.
			expect(get(updateScreenView)!.percent - awake).toBeLessThan(5);
		});

		it.each([
			['had passed before the sleep', 20, 25_000, 'restarting'],
			['passed during the sleep', 300, 40_000, 'restarting'],
			['is still ahead', 3_000, 40_000, 'waiting'],
		] as const)('keeps a paired computer’s bar where it was when the drain cap %s', async (_when, cap, watched, step) => {
			(window as ShellWindow).__CORSIA_SHELL__ = { mode: 'remote', name: 'Paired computer' };
			updateStatus.set(status({ ...inFlight(`slept-cap-${cap}`), phase: 'draining', drain_total: 26, blocking: 25, hard_cap_remaining: cap }, 120));
			updateUnreachable.set(true);
			watchUntil(watched);
			const awake = get(updateScreenView)!.percent;
			vi.setSystemTime(Date.now() + 600_000);
			vi.advanceTimersByTime(1_000);
			expect(get(updateScreenView)!.step).toBe(step);
			expect(get(updateScreenView)!.percent - awake).toBeLessThan(5);
			// The estimate then goes on from there.
			vi.advanceTimersByTime(10_000);
			if (step === 'waiting') expect(get(updateScreenView)!.percent).toBe(awake);
			else expect(get(updateScreenView)!.percent).toBeGreaterThan(awake + 5);
		});

		it('does not add up the minutes between a background page’s slowed timers', async () => {
			await sleepMidRestart('local', 'slowed-timers', 0);
			for (let minute = 0; minute < 10; minute += 1) {
				vi.setSystemTime(Date.now() + 59_000);
				await vi.advanceTimersByTimeAsync(1_000);
			}
			expect(modes).not.toContain('longer');
		});
	});

	describe('a screen handed between pages', () => {
		/** A new page: nothing carried over in memory, only what the handoff holds. */
		function freshPage(serviceDown: boolean): void {
			stopUpdateScreen();
			resetUpdateStoreForTests();
			clearStartupProgress();
			startUpdateScreen();
			updateUnreachable.set(serviceDown);
		}

		async function runningUpgrade(until: number, operationId = 'update-1'): Promise<number> {
			updateStatus.set(status(inFlight(operationId)));
			tickUpdateScreen(0);
			updateUnreachable.set(true);
			for (let at = 5_000, seq = 1; at <= until; at += 5_000, seq += 1) {
				vi.setSystemTime(at);
				progress = { schema: 1, pid: 91, seq, phase: 'migrating', done: 2, total: 4 };
				await refreshStartupProgress();
				tickUpdateScreen(at);
			}
			return get(updateScreenView)!.percent;
		}

		it('continues on the shell page at the same percentage, step, versions and stall clock', async () => {
			const shown = await runningUpgrade(120_000);
			const frozenFor = 50_000;
			watchUntil(120_000 + frozenFor);
			await refreshStartupProgress();
			tickUpdateScreen(120_000 + frozenFor);
			const before = get(updateScreenView)!;
			expect(before).toMatchObject({ mode: 'progress', step: 'upgrading' });
			const handoff = handOverScreen('light', '/');
			expect(handoff).not.toBeNull();

			// The shell page reads the progress record before it continues the screen, as shellEntry.ts does.
			freshPage(true);
			await refreshStartupProgress();
			continueHandedOverScreen(handoff!, true);
			expect(get(updateScreenView)).toMatchObject({ mode: 'progress', step: 'upgrading', percent: before.percent, fromVersion: '2026.10.12', toVersion: '2026.10.13', serviceDown: true });
			expect(before.percent).toBeGreaterThanOrEqual(shown);

			// The same frozen record on the shell page reaches "longer" when the original page would have, not 60 s later.
			const longerAt = 120_000 + 60_000;
			watchUntil(longerAt);
			await refreshStartupProgress();
			tickUpdateScreen(longerAt);
			expect(get(updateScreenView)).toMatchObject({ mode: 'longer', percent: before.percent });
		});

		it.each([
			[false, 'CORSIA is still on 2026.10.12.'],
			[true, "CORSIA’s version didn’t change."],
		])('words a failure from the running version only while the service answers (down=%s)', (down, body) => {
			updateStatus.set(status(inFlight()));
			tickUpdateScreen(1_000);
			// The service is already down when the last status read it answered with is stale.
			updateUnreachable.set(down);
			// The update has already put 2026.10.13 on disk; the process that is running started on 2026.10.12.
			updateStatus.set({ ...status({ ...inFlight(), status: 'failed', failure_code: 'launch_failed', settled_at: '2026-10-13T00:00:00Z' }), current_version: '2026.10.13', running_version: '2026.10.12' });
			tickUpdateScreen(1_001);
			expect(get(updateScreenView)).toMatchObject({ mode: 'failed', failure: { title: 'Update failed', body } });
		});

		it('never names the on-disk version when no running version was reported', () => {
			updateStatus.set(status(inFlight()));
			tickUpdateScreen(1_000);
			updateStatus.set({ ...status({ ...inFlight(), status: 'failed', failure_code: 'launch_failed', settled_at: '2026-10-13T00:00:00Z' }), current_version: '2026.10.13', running_version: null });
			tickUpdateScreen(1_001);
			expect(get(updateScreenView)).toMatchObject({ mode: 'failed', failure: { body: "CORSIA’s version didn’t change." } });
		});

		it('keeps a latched launch failure across the shell handoff', () => {
			updateStatus.set(status(inFlight()));
			tickUpdateScreen(1_000);
			updateStatus.set(status({ ...inFlight(), status: 'failed', failure_code: 'launch_failed', settled_at: '2026-10-13T00:00:00Z' }));
			tickUpdateScreen(1_001);
			const handoff = handOverScreen('dark', '/');
			expect(handoff?.failure).toMatchObject({ code: 'launch_failed' });

			freshPage(true);
			continueHandedOverScreen(handoff!, true);
			expect(get(updateScreenView)).toMatchObject({ mode: 'failed', failure: { title: 'Update failed' }, serviceDown: true });
		});

		it('continues back on the service page only for the same operation, then confirms and leaves', async () => {
			await runningUpgrade(60_000);
			const percent = get(updateScreenView)!.percent;
			const handoff = handOverScreen('dark', '/');

			freshPage(false);
			continueHandedOverScreen(handoff!, false);
			expect(get(updateScreenView)).toBeNull();

			updateStatus.set(status({ ...inFlight('update-1'), phase: 'verifying' }));
			tickUpdateScreen(61_000);
			expect(get(updateScreenView)).toMatchObject({ step: 'verifying', fromVersion: '2026.10.12' });
			expect(get(updateScreenView)!.percent).toBeGreaterThanOrEqual(percent);

			updateConfirmed.set({ operationId: 'update-1', version: '2026.10.13' });
			tickUpdateScreen(62_000);
			expect(get(updateScreenView)).toMatchObject({ mode: 'done', percent: 100 });
		});

		it('drops a handoff for another operation or an outcome already shown', async () => {
			await runningUpgrade(10_000, 'update-3');
			const handoff = handOverScreen('dark', '/')!;

			freshPage(false);
			continueHandedOverScreen(handoff, false);
			updateStatus.set(status({ operation_id: 'update-9', kind: 'update', status: 'complete', target_version: '2026.10.13' }));
			tickUpdateScreen(11_000);
			expect(get(updateScreenView)).toBeNull();

			freshPage(false);
			continueHandedOverScreen(handoff, false);
			updateStatus.set(status({ operation_id: 'update-3', kind: 'update', status: 'complete', target_version: '2026.10.13', outcome_seen_at: '2026-10-24T21:00:00Z' }));
			tickUpdateScreen(12_000);
			expect(get(updateScreenView)).toBeNull();
		});
	});
});

describe('the shell’s ready address', () => {
	it('is kept beside the record, and alone does not count as a record', async () => {
		progress = { schema: 1, pid: 91, seq: 3, phase: 'migrating', done: 1, total: 4, ready_url: 'http://127.0.0.1:47895' };
		await refreshStartupProgress();
		expect(get(startupProgress)).toMatchObject({ file: { seq: 3 }, readyUrl: 'http://127.0.0.1:47895' });
		progress = { ready_url: 'http://127.0.0.1:47895' };
		await refreshStartupProgress();
		expect(get(startupProgress)).toMatchObject({ file: null, readyUrl: 'http://127.0.0.1:47895' });
	});

	it.each([null, { schema: 1, pid: 91, seq: 3, phase: 'migrating', done: 1, total: 4 }, { ready_url: 42 }, { ready_url: '' }])('is absent from %j', async (reading) => {
		progress = reading;
		await refreshStartupProgress();
		expect(get(startupProgress)?.readyUrl ?? null).toBeNull();
	});
});
