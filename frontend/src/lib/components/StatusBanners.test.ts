import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { flushSync, mount, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import StatusBanners from './StatusBanners.svelte';
import {
	connectionState,
	drainStatus,
	securityAlert,
} from '$lib/stores/connection';
import { token } from '$lib/stores/auth';
import { toastTop } from '$lib/stores/toastTop';
import { get } from 'svelte/store';
import { resetUpdateStoreForTests, updateStatus } from '$lib/update/store';

let host: HTMLElement;
let component: Record<string, unknown> | null = null;

beforeEach(() => {
	connectionState.set('connected');
	drainStatus.set(null);
	securityAlert.set(null);
	token.set(null);
	resetUpdateStoreForTests();
	host = document.createElement('div');
	document.body.appendChild(host);
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
	connectionState.set('disconnected');
	drainStatus.set(null);
	securityAlert.set(null);
	token.set(null);
	resetUpdateStoreForTests();
	vi.useRealTimers();
	vi.unstubAllGlobals();
});

describe('StatusBanners', () => {
	it('names the active thread blocking restart', () => {
		drainStatus.set({
			active: true,
			reason: 'update',
			activeProcesses: 5,
			activeTurns: 2,
			hostAccessSupervisors: 0,
			ownedProcessGroups: 1,
			browserCommands: 2,
			turnAdmissions: 0,
			countdown: null,
			blockingTurns: [{
				threadId: 'thread-815f581e',
				turnId: 'turn-1',
				turnOrder: 4,
				executionClass: 'native',
				title: 'Inspect Batch 2 history/tool storage',
				startedAt: '2026-08-03T21:47:32Z',
			}, {
				threadId: 'thread-other',
				turnId: 'turn-2',
				turnOrder: 5,
				executionClass: 'native',
				title: 'Other turn',
				startedAt: '2026-08-03T21:48:32Z',
			}],
		});

		component = mount(StatusBanners, { target: host });
		flushSync();

		expect(host.textContent).toContain(
			'waiting on “Inspect Batch 2 history/tool storage” (thread-815f581e)',
		);
		expect(host.textContent).toContain('1 more active turn');
		expect(host.textContent).toContain('1 owned process group');
		expect(host.textContent).toContain('2 browser commands');
	});

	it('suppresses the generic banner only while an update owns the drain', () => {
		drainStatus.set({
			active: true, reason: 'update', activeProcesses: 1, activeTurns: 0,
			hostAccessSupervisors: 0, ownedProcessGroups: 0, browserCommands: 0,
			turnAdmissions: 0, countdown: null, blockingTurns: [],
		});
		updateStatus.set({
			branch: 'dev', current_sha: 'a', remote_sha: 'b', commits_behind: 1,
			available: true, checked_at: 1, error: null,
			operation: { operation_id: 'update-1', kind: 'update', status: 'in_flight', phase: 'draining' },
		});
		component = mount(StatusBanners, { target: host });
		flushSync();
		expect(host.querySelector('.notice.restart')).toBeNull();

		updateStatus.update((status) => ({
			...status!, operation: { operation_id: 'restart-1', kind: 'restart', status: 'in_flight', phase: 'draining' },
		}));
		flushSync();
		expect(host.querySelector('.notice.restart')).not.toBeNull();
	});

	it('refreshes the exact drain blocker while restart is pending', async () => {
		vi.useFakeTimers();
		token.set('test-token');
		vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
			ok: true,
			json: async () => ({
				active: true,
				reason: 'update',
				activeProcesses: 1,
				activeTurns: 1,
				hostAccessSupervisors: 0,
				ownedProcessGroups: 0,
				browserCommands: 0,
				turnAdmissions: 0,
				countdown: null,
				blockingTurns: [{
					threadId: 'thread-new',
					turnId: 'turn-new',
					turnOrder: 6,
					executionClass: 'native',
					title: 'Current blocker',
					startedAt: '2026-08-03T21:49:32Z',
				}],
			}),
		}));
		drainStatus.set({
			active: true,
			reason: 'update',
			activeProcesses: 1,
			activeTurns: 1,
			hostAccessSupervisors: 0,
			ownedProcessGroups: 0,
			browserCommands: 0,
			turnAdmissions: 0,
			countdown: null,
			blockingTurns: [{
				threadId: 'thread-old',
				turnId: 'turn-old',
				turnOrder: 4,
				executionClass: 'native',
				title: 'Old blocker',
				startedAt: '2026-08-03T21:47:32Z',
			}],
		});

		component = mount(StatusBanners, { target: host });
		await vi.advanceTimersByTimeAsync(1000);
		flushSync();

		expect(fetch).toHaveBeenCalledWith(
			'/api/system/drain?token=test-token',
			{ cache: 'no-store', headers: { Authorization: 'Bearer test-token' } },
		);
		expect(host.textContent).toContain(
			'waiting on “Current blocker” (thread-new)',
		);
	});

	it('says to review the authoritative report, its path cut in the middle so the file name stays', () => {
		const report =
			'/Users/alice/Library/Application Support/CORSIA/state/security/audit-2026-07-22.md';
		securityAlert.set({
			vulns: 2,
			errors: 0,
			report,
			date: '2026-07-22',
		});

		component = mount(StatusBanners, { target: host });
		flushSync();

		const detail = host.querySelector('.notice.security .notice-detail');
		expect(detail?.textContent?.trim().startsWith('Review')).toBe(true);
		const path = detail?.querySelector('.notice-path .name');
		// MiddleName keeps the file name as its fixed tail and carries the whole path for hover and screen readers.
		expect(path?.classList.contains('fitted')).toBe(true);
		expect(path?.getAttribute('title')).toBe(report);
		expect(path?.querySelector('.name-read')?.textContent).toBe(report);
		expect(host.textContent).not.toContain('workspace/security');
	});

	// A notice is a compact capsule on the elevated surface, never a full-width tinted bar. jsdom cannot paint,
	// so read the rule from the component's own style.
	it('draws every notice as one capsule on the elevated surface', () => {
		const source = readFileSync(resolve(__dirname, 'StatusBanners.svelte'), 'utf8');
		const rule = source.match(/\.notice \{([^}]*)\}/)?.[1] ?? '';
		expect(rule).toMatch(/background:\s*var\(--bg-elevated\);/);
		expect(rule).toMatch(/border-radius:\s*var\(--radius-pill\);/);
		expect(rule).toMatch(/width:\s*min\(var\(--notice-max-width\)/);
	});

	it('floats the notices over the column instead of taking room in its flow', () => {
		const source = readFileSync(resolve(__dirname, 'StatusBanners.svelte'), 'utf8');
		const rule = source.match(/\.status-notices \{([^}]*)\}/)?.[1] ?? '';
		expect(rule).toMatch(/position:\s*absolute;/);
		expect(rule).toContain('var(--header-bottom)');
	});

	it('stacks security above connection, each with its own role and action', () => {
		connectionState.set('error');
		securityAlert.set({ date: '2026-10-14', vulns: 1, errors: 0, report: 'report.md' });
		component = mount(StatusBanners, { target: host });
		flushSync();

		const notices = [...host.querySelectorAll('.status-notices > .notice')];
		expect(notices.map((n) => n.classList.contains('security') ? 'security' : 'connection')).toEqual(['security', 'connection']);
		expect(notices[0].getAttribute('role')).toBe('alert');
		expect(notices[1].getAttribute('role')).toBe('status');
		expect(notices[1].getAttribute('aria-live')).toBe('polite');
		expect(notices[0].querySelector('button')?.textContent).toBe('Dismiss');
		expect(notices[1].querySelector('button')?.textContent).toBe('Retry');
		expect(notices[1].textContent).toContain('Connection error');
	});

	it('announces only the restart state, never the countdown that changes every second', () => {
		const drain = {
			active: true, reason: 'update', activeProcesses: 0, activeTurns: 0,
			hostAccessSupervisors: 0, ownedProcessGroups: 0, browserCommands: 0,
			turnAdmissions: 0, countdown: 7 as number | null, blockingTurns: [],
		};
		drainStatus.set(drain);
		component = mount(StatusBanners, { target: host });
		flushSync();

		const notice = host.querySelector('.notice.restart');
		const live = notice?.querySelectorAll('[aria-live], [role="status"], [role="alert"]');
		expect(notice?.getAttribute('role')).toBeNull();
		expect(live?.length).toBe(1);
		expect(live?.[0].textContent).toBe('Restarting');
		expect(notice?.textContent?.replace(/\s+/g, ' ').trim()).toBe('Restarting in 7s...');
		expect(notice?.querySelector('button')).toBeNull();

		drainStatus.set({ ...drain, countdown: 6 });
		flushSync();
		expect(live?.[0].textContent).toBe('Restarting');

		drainStatus.set({ ...drain, countdown: null });
		flushSync();
		expect(notice?.querySelector('[role="status"]')?.textContent).toBe('Restart pending');
		expect(notice?.textContent?.replace(/\s+/g, ' ').trim()).toBe('Restart pending — draining...');
	});

	// The capsules enter with an 8px drop. Toasts must land under where the notice settles, so the toast slot is read
	// from the strip's laid-out box, which a child's transform does not move.
	it('puts the toast slot under the notices\' settled position, not their entrance offset', () => {
		const strip = { bottom: 116, height: 60 };
		const rect = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
			if (this.classList.contains('status-notices')) return { ...strip, top: strip.bottom - strip.height } as DOMRect;
			// A capsule mid-entrance: 8px above its laid-out place.
			if (this.classList.contains('notice')) return { bottom: strip.bottom - 8, height: 44, top: strip.bottom - 52 } as DOMRect;
			return { bottom: 0, height: 0, top: 0 } as DOMRect;
		});
		connectionState.set('error');
		component = mount(StatusBanners, { target: host });
		flushSync();

		expect(host.querySelector('.status-notices .notice.connection')).not.toBeNull();
		expect(get(toastTop)).toBe(116);
		rect.mockRestore();
	});
});
