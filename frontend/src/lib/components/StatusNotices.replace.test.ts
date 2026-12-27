import { flushSync, mount, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import StatusNotices from './StatusNotices.svelte';
import { connectionInterrupted, drainStatus, securityAlert } from '$lib/stores/connection';
import type { DrainStatus } from '$lib/stores/connection';
import { token } from '$lib/stores/auth';
import { statusNoticeLayout } from '$lib/stores/statusNotices';
import { updateStatus } from '$lib/update/store';
import type { UpdateStatus } from '$lib/update/types';

// One notice takes another's place. A press meant for the first must never act on the second, or on anything else.
const alert = { date: '2026-10-14', vulns: 2, errors: 1, report: '/state/security/audit-2026-10-14.md' };
const restart: Exclude<DrainStatus, null> = {
	active: true, reason: 'update', activeProcesses: 0, activeTurns: 0, hostAccessSupervisors: 0, ownedProcessGroups: 0,
	browserCommands: 0, turnAdmissions: 0, countdown: null, blockingTurns: [],
};

let host: HTMLElement;
let component: Record<string, unknown>;
let stripHeight: number;
// Svelte keeps one observer for every measured element, across tests.
const measured = new Map<Element, (entries: ResizeObserverEntry[]) => void>();
const request = vi.fn(async () => new Response(null, { status: 204 }));
const pressed = vi.fn();

beforeEach(() => {
	vi.useFakeTimers();
	stripHeight = 46;
	vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
	vi.stubGlobal('ResizeObserver', class {
		constructor(private callback: ResizeObserverCallback) {}
		observe(node: Element) { measured.set(node, (entries) => this.callback(entries, this as unknown as ResizeObserver)); }
		unobserve(node: Element) { measured.delete(node); }
		disconnect() {}
	});
	vi.stubGlobal('fetch', request);
	vi.spyOn(Element.prototype, 'clientHeight', 'get').mockImplementation(() => stripHeight);
	// jsdom has no keyboard modality, so any focused action counts as focused from the keyboard.
	const matches = Element.prototype.matches;
	vi.spyOn(Element.prototype, 'matches').mockImplementation(function (this: Element, selector: string) {
		return matches.call(this, selector.replace(':focus-visible', ':focus'));
	});
	token.set('test-session');
	host = document.createElement('main');
	host.innerHTML = '<header class="shell-header"><button>Menu</button></header><div data-message-composer tabindex="0"></div><button>Done</button>';
	document.body.append(host);
	for (const control of host.querySelectorAll('button, [data-message-composer]')) control.addEventListener('keydown', pressed);
});

afterEach(() => {
	unmount(component);
	host.remove();
	connectionInterrupted.set(false);
	drainStatus.set(null);
	securityAlert.set(null);
	updateStatus.set(null);
	token.set(null);
	vi.clearAllMocks();
	vi.useRealTimers();
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

const show = {
	connection: () => connectionInterrupted.set(true),
	restart: () => drainStatus.set(restart),
	security: () => securityAlert.set(alert),
};
const clear = { connection: () => connectionInterrupted.set(false), restart: () => drainStatus.set(null) };
const action = () => host.querySelector<HTMLButtonElement>('.notice:not(.leaving) .notice-action');
const strip = () => host.querySelector<HTMLElement>('.status-notices')!;
const deleted = () => request.mock.calls.filter((call: unknown[]) => (call[1] as RequestInit | undefined)?.method === 'DELETE');

function start(...kinds: (keyof typeof show)[]) {
	for (const kind of kinds) show[kind]();
	component = mount(StatusNotices, { target: host });
	flushSync();
}
async function change(...steps: (() => void)[]) {
	flushSync(() => steps.forEach((step) => step()));
	await vi.advanceTimersByTimeAsync(0);
	flushSync();
}
async function wait(ms: number) {
	await vi.advanceTimersByTimeAsync(ms);
	flushSync();
}
/** Enter on whatever has focus: the browser sends the key, and a button turns it into a click. */
function pressEnter() {
	const target = document.activeElement as HTMLElement;
	target.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
	if (target.matches('button')) target.click();
}

describe('a notice that takes another’s place', () => {
	it.each(['connection', 'restart'] as const)('shows the alert at once but keeps Dismiss from acting for a second after the %s notice goes', async (kind) => {
		start(kind, 'security');
		await change(clear[kind]);
		const said = host.querySelector('.notice.security[role="alert"]')!.textContent;
		expect(said).toContain('Security audit found 3 problems');
		action()!.click();
		await wait(999);
		expect(action()?.disabled).toBe(true);
		action()!.click();
		expect(deleted()).toEqual([]);
		await wait(1);
		expect(action()?.disabled).toBe(false);
		// The alert is read out once: its words are the same before and after Dismiss comes in.
		expect(host.querySelector('.notice.security[role="alert"]')!.textContent).toBe(said);
		action()!.click();
		await wait(0);
		expect(deleted()).toHaveLength(1);
	});

	it('counts the second from the last time the connection came back', async () => {
		start('connection', 'security');
		await change(clear.connection);
		await wait(900);
		await change(show.connection);
		await change(clear.connection);
		await wait(900);
		expect(action()?.disabled).toBe(true);
		await wait(100);
		expect(action()?.disabled).toBe(false);
	});

	it('counts one second while an update’s restart is still being polled', async () => {
		start('restart', 'security');
		// The update takes over the restart, so its notice goes, but the restart is still on and read every second.
		await change(() => updateStatus.set({ operation: { operation_id: 'u', kind: 'update', status: 'in_flight', phase: 'draining' } } as UpdateStatus));
		expect(action()?.disabled).toBe(true);
		for (const ms of [300, 300, 300]) {
			await wait(ms);
			await change(() => drainStatus.set({ ...restart }));
			expect(action()?.disabled).toBe(true);
		}
		await wait(100);
		expect(action()?.disabled).toBe(false);
	});

	it('lets Dismiss act at once when no other notice was in its place', async () => {
		start();
		await change(show.security);
		expect(action()?.textContent).toBe('Dismiss');
		expect(action()?.disabled).toBe(false);
	});

	it('leaves a repeated Enter on Retry with nothing to act on, before and after Dismiss comes in', async () => {
		start('connection', 'security');
		action()!.focus();
		await change(clear.connection);
		expect(document.activeElement).toBe(strip());
		pressEnter();
		await wait(1000);
		expect(action()?.disabled).toBe(false);
		expect(document.activeElement).toBe(strip());
		pressEnter();
		expect(deleted()).toEqual([]);
		expect(pressed).not.toHaveBeenCalled();
	});

	it('leaves a repeated Enter on Dismiss with nothing to act on once the alert is gone', async () => {
		start('security');
		action()!.focus();
		pressEnter();
		await wait(0);
		expect(deleted()).toHaveLength(1);
		expect(get(securityAlert)).toBeNull();
		expect(document.activeElement).toBe(strip());
		pressEnter();
		expect(deleted()).toHaveLength(1);
		expect(pressed).not.toHaveBeenCalled();
	});

	it.each(['connection', 'restart'] as const)('leaves Enter on Dismiss with nothing to act on when the %s notice takes over', async (kind) => {
		start('security');
		action()!.focus();
		await change(show[kind]);
		expect(document.activeElement).toBe(strip());
		pressEnter();
		expect(deleted()).toEqual([]);
		expect(pressed).not.toHaveBeenCalled();
	});
});

describe('the reading place when the notice gets shorter', () => {
	async function resize(height: number) {
		stripHeight = height;
		measured.get(strip())!([{ target: strip() } as unknown as ResizeObserverEntry]);
		await wait(0);
	}

	it('is held when a shorter notice takes over', async () => {
		stripHeight = 69;
		start('security');
		await change(show.connection);
		await resize(46);
		expect(get(statusNoticeLayout)).toMatchObject({ readingHeight: 46, holdOnShrink: true });
	});

	it('is held when the same notice gets shorter', async () => {
		stripHeight = 69;
		start('restart');
		await change(() => drainStatus.set({ ...restart, countdown: 5 }));
		await resize(46);
		expect(get(statusNoticeLayout)).toMatchObject({ readingHeight: 46, holdOnShrink: true });
	});

	it('closes the space when the person dismisses the notice', async () => {
		start('security');
		action()!.click();
		await wait(0);
		expect(get(statusNoticeLayout)).toEqual({ height: 0, readingHeight: 0, holdOnShrink: false, atOnce: false });
	});
});
