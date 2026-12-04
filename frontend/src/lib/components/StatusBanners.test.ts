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

	it('renders the authoritative security audit report path', () => {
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

		expect(host.querySelector('.notice.security .notice-detail')?.textContent).toBe(report);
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
		expect(source).not.toMatch(/var\(--yellow\)|#dc2626/);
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

	it('announces a pending restart politely, with no action', () => {
		drainStatus.set({
			active: true, reason: 'update', activeProcesses: 0, activeTurns: 0,
			hostAccessSupervisors: 0, ownedProcessGroups: 0, browserCommands: 0,
			turnAdmissions: 0, countdown: 7, blockingTurns: [],
		});
		component = mount(StatusBanners, { target: host });
		flushSync();

		const notice = host.querySelector('.notice.restart');
		expect(notice?.getAttribute('role')).toBe('status');
		expect(notice?.textContent).toContain('Restarting in 7s...');
		expect(notice?.querySelector('button')).toBeNull();
	});
});
