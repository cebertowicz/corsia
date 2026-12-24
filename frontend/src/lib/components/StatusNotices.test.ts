import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { flushSync, mount, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import StatusNotices from './StatusNotices.svelte';
import ToastContainer from './ToastContainer.svelte';
import {
	connectionInterrupted,
	connectionState,
	drainStatus,
	securityAlert,
} from '$lib/stores/connection';
import type { DrainStatus } from '$lib/stores/connection';
import { token } from '$lib/stores/auth';
import { toasts } from '$lib/stores/toast';
import { toastTop } from '$lib/stores/toastTop';
import { statusNoticeLayout } from '$lib/stores/statusNotices';
import { get } from 'svelte/store';
import { resetUpdateStoreForTests, updateStatus } from '$lib/update/store';

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let toastContainer: Record<string, unknown> | null = null;

beforeEach(() => {
	vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
	connectionInterrupted.set(false);
	connectionState.set('connected');
	drainStatus.set(null);
	securityAlert.set(null);
	token.set(null);
	resetUpdateStoreForTests();
	host = document.createElement('main');
	document.body.appendChild(host);
});

afterEach(() => {
	if (component) unmount(component);
	if (toastContainer) unmount(toastContainer);
	for (const toast of get(toasts)) toasts.dismiss(toast.id);
	component = null;
	toastContainer = null;
	host.remove();
	connectionInterrupted.set(false);
	connectionState.set('disconnected');
	drainStatus.set(null);
	securityAlert.set(null);
	token.set(null);
	resetUpdateStoreForTests();
	vi.useRealTimers();
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

const drain = (overrides: Partial<Exclude<DrainStatus, null>> = {}): Exclude<DrainStatus, null> => ({
	active: true, reason: 'update', activeProcesses: 0, activeTurns: 0,
	hostAccessSupervisors: 0, ownedProcessGroups: 0, browserCommands: 0,
	turnAdmissions: 0, countdown: null, blockingTurns: [],
	...overrides,
});
const turn = (title: string, n: number) => ({
	threadId: `thread-${n}`, turnId: `turn-${n}`, turnOrder: n, executionClass: 'native', title,
	startedAt: '2026-08-03T21:47:32Z',
});
const alert = { date: '2026-10-14', vulns: 2, errors: 1, report: '/state/security/audit-2026-10-14.md' };
const kinds = () => [...host.querySelectorAll('.notice-stack > .notice:not(.leaving):not([inert])')].map((n) => n.classList[1]);
const text = (selector: string) => host.querySelector(selector)?.textContent?.replace(/\s+/g, ' ').trim();
const dismissalError = 'Couldn’t dismiss the security notice. Try again.';

function mountWithSecurityAlert() {
	token.set('test-session');
	securityAlert.set(alert);
	component = mount(StatusNotices, { target: host });
	flushSync();
	return host.querySelector<HTMLButtonElement>('.notice.security button')!;
}

async function refuseDismiss() {
	vi.spyOn(console, 'warn').mockImplementation(() => {});
	vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 503 })));
	mountWithSecurityAlert().click();
	await vi.waitFor(() => expect(get(toasts)).toEqual([expect.objectContaining({ message: dismissalError, type: 'error' })]));
}

describe('StatusNotices', () => {
	it('names the one task a restart waits for by its title, never its id', () => {
		drainStatus.set(drain({ activeProcesses: 1, activeTurns: 1, blockingTurns: [turn('Inspect Batch 2 history/tool storage', 1)] }));
		component = mount(StatusNotices, { target: host });
		flushSync();

		expect(text('.notice.restart .notice-lead')).toBe('Restart waits for');
		expect(text('.notice.restart .notice-quote .name-read')).toBe('Inspect Batch 2 history/tool storage');
		expect(host.querySelector('.notice.restart .notice-quote .name')?.getAttribute('title')).toBe('Inspect Batch 2 history/tool storage');
		expect(host.textContent).not.toContain('thread-1');
	});

	it('folds everything a restart waits for into one count, never called tasks', () => {
		drainStatus.set(drain({
			activeProcesses: 5, activeTurns: 2, ownedProcessGroups: 1, browserCommands: 2,
			blockingTurns: [turn('Inspect Batch 2 history/tool storage', 1), turn('Other turn', 2)],
		}));
		component = mount(StatusNotices, { target: host });
		flushSync();

		expect(host.querySelectorAll('.notice')).toHaveLength(1);
		expect(text('.notice.restart')).toBe('Restart waits for 5 things to finish');
		for (const word of ['task', 'turn', 'process', 'browser command', 'supervisor', 'admission', 'thread-']) {
			expect(host.textContent).not.toContain(word);
		}

		drainStatus.set(drain({ activeProcesses: 1, hostAccessSupervisors: 1 }));
		flushSync();
		expect(text('.notice.restart')).toBe('Restart waits for 1 thing to finish');

		drainStatus.set(drain());
		flushSync();
		expect(text('.notice.restart')).toBe('Restart waits for running work to finish');
	});

	it('suppresses the restart line only while an update owns the drain', () => {
		drainStatus.set(drain({ activeProcesses: 1 }));
		updateStatus.set({
			branch: 'dev', current_sha: 'a', remote_sha: 'b', commits_behind: 1,
			available: true, checked_at: 1, error: null,
			operation: { operation_id: 'update-1', kind: 'update', status: 'in_flight', phase: 'draining' },
		});
		component = mount(StatusNotices, { target: host });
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
			json: async () => drain({ activeProcesses: 1, activeTurns: 1, blockingTurns: [turn('Current blocker', 6)] }),
		}));
		drainStatus.set(drain({ activeProcesses: 1, activeTurns: 1, blockingTurns: [turn('Old blocker', 4)] }));

		component = mount(StatusNotices, { target: host });
		await vi.advanceTimersByTimeAsync(1000);
		flushSync();

		expect(fetch).toHaveBeenCalledWith(
			'/api/system/drain?token=test-token',
			{ cache: 'no-store', headers: { Authorization: 'Bearer test-token' } },
		);
		expect(text('.notice.restart')).toBe('Restart waits for “Current blocker”');
	});

	it('says how many problems the audit found in one line, with its day and report path under it', () => {
		const report = '/Users/alice/Library/Application Support/CORSIA/state/security/audit-2026-07-22.md';
		securityAlert.set({ vulns: 2, errors: 1, report, date: '2026-07-22' });

		component = mount(StatusNotices, { target: host });
		flushSync();

		expect(text('.notice.security .notice-text')).toBe('Security audit found 3 problems');
		const day = new Date(2026, 6, 22).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
		const detail = host.querySelector('.notice.security .notice-detail');
		expect(detail?.textContent?.startsWith(`${day}·Report:`)).toBe(true);
		const path = detail?.querySelector('.notice-path .name');
		// MiddleName keeps the file name as its fixed tail and carries the whole path for hover and screen readers.
		expect(path?.classList.contains('fitted')).toBe(true);
		expect(path?.getAttribute('title')).toBe(report);
		expect(path?.querySelector('.name-read')?.textContent).toBe(report);

		securityAlert.set({ vulns: 1, errors: 0, report, date: '2026-07-22' });
		flushSync();
		expect(text('.notice.security .notice-text')).toBe('Security audit found 1 problem');

		securityAlert.set({ vulns: 9, errors: 3, report, date: '2026-07-22' });
		flushSync();
		expect(text('.notice.security .notice-text')).toBe('Security audit found 12 problems');

		// The server's reading of an audit summary it could not parse: no counts and no day.
		securityAlert.set({ vulns: -1, errors: -1, report: '<STATE_ROOT>/security/ALERT', date: 'unknown' });
		flushSync();
		expect(text('.notice.security .notice-text')).toBe('Security audit found problems');
		expect(host.querySelector('.notice.security .notice-detail')).toBeNull();
		expect(text('.notice.security button')).toBe('Dismiss');
	});

	it('says CORSIA is reconnecting, after a lost or a failed socket alike, with a Retry', () => {
		connectionInterrupted.set(true);
		connectionState.set('disconnected');
		component = mount(StatusNotices, { target: host });
		flushSync();
		const notice = host.querySelector('.notice.connection');
		expect(notice?.getAttribute('role')).toBe('status');
		expect(notice?.getAttribute('aria-live')).toBe('polite');
		expect(text('.notice.connection .notice-text')).toBe('Not connected. Reconnecting…');
		expect(notice?.querySelector('button')?.textContent).toBe('Retry');

		connectionInterrupted.set(true);
		connectionState.set('error');
		flushSync();
		expect(text('.notice.connection .notice-text')).toBe('Not connected. Reconnecting…');

		connectionState.set('connecting');
		flushSync();
		expect(host.querySelector('.notice.connection button')).toBe(notice?.querySelector('button'));

		connectionInterrupted.set(false);
		connectionState.set('connected');
		flushSync();
		expect(kinds()).toEqual([]);
	});

	// APP-MAP B6: one line per kind, the connection or restart line first, then security.
	it('shows one notice at a time, giving restart priority over connection and security', () => {
		vi.useFakeTimers();
		connectionInterrupted.set(true);
		connectionState.set('disconnected');
		drainStatus.set(drain({ countdown: 5 }));
		component = mount(StatusNotices, { target: host });
		flushSync();
		expect(kinds()).toEqual(['restart']);

		drainStatus.set(null);
		flushSync();
		expect(kinds()).toEqual(['connection']);

		connectionInterrupted.set(false);
		connectionState.set('connected');
		securityAlert.set(alert);
		flushSync();
		vi.advanceTimersByTime(1000);
		flushSync();
		expect(kinds()).toEqual(['security']);
		expect(host.querySelector('.notice.security')?.getAttribute('role')).toBe('alert');
		expect(host.querySelector('.notice.security button')?.textContent).toBe('Dismiss');
	});

	it('hides security, whose Dismiss needs the server, while the connection or restart line shows, and brings it back after', () => {
		vi.useFakeTimers();
		securityAlert.set(alert);
		component = mount(StatusNotices, { target: host });
		flushSync();
		expect(kinds()).toEqual(['security']);

		connectionInterrupted.set(true);
		connectionState.set('error');
		flushSync();
		expect(kinds()).toEqual(['connection']);

		connectionInterrupted.set(false);
		connectionState.set('connected');
		drainStatus.set(drain({ activeProcesses: 2 }));
		flushSync();
		expect(kinds()).toEqual(['restart']);

		drainStatus.set(null);
		flushSync();
		vi.advanceTimersByTime(1000);
		flushSync();
		expect(kinds()).toEqual(['security']);
	});

	it('keeps a refused Dismiss actionable, coalesces pending presses and clears the error on retry', async () => {
		const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
		const composer = document.createElement('div');
		composer.tabIndex = 0;
		composer.setAttribute('data-message-composer', '');
		host.append(composer);
		let respond!: (response: Response) => void;
		const request = vi.fn(() => new Promise<Response>((resolveResponse) => { respond = resolveResponse; }));
		vi.stubGlobal('fetch', request);
		const button = mountWithSecurityAlert();
		const matches = button.matches.bind(button);
		// jsdom has no native pointer/keyboard modality for :focus-visible.
		vi.spyOn(button, 'matches').mockImplementation((selector) =>
			selector === '.notice-action:focus-visible' || matches(selector));
		button.focus();
		button.click();
		button.click();
		expect(request).toHaveBeenCalledTimes(1);
		respond(new Response(null, { status: 503 }));
		await vi.waitFor(() => expect(get(toasts)).toEqual([expect.objectContaining({ message: dismissalError, type: 'error' })]));
		expect(kinds()).toEqual(['security']);
		expect(warn).toHaveBeenCalledExactlyOnceWith('[security] notice dismissal failed', expect.objectContaining({ message: expect.stringContaining('503') }));
		expect(get(securityAlert)).toBe(alert);
		expect(document.activeElement).toBe(button);
		button.click();
		expect(request).toHaveBeenCalledTimes(2);
		respond(new Response(null, { status: 204 }));
		await vi.waitFor(() => expect(document.activeElement).toBe(host.querySelector('.status-notices')));
		expect(get(securityAlert)).toBeNull();
		expect(get(toasts)).toEqual([]);
	});

	it.each([
		['automatic clear', () => securityAlert.set(null), []],
		['connection loss', () => connectionInterrupted.set(true), ['connection']],
		['restart', () => drainStatus.set(drain()), ['restart']],
	] as const)('clears the Dismiss error on %s', async (_event, change, visible) => {
		await refuseDismiss();
		flushSync(change);
		expect(kinds()).toEqual(visible);
		expect(get(toasts)).toEqual([]);
	});

	it('keeps a newer unrelated toast when the security notice goes', async () => {
		await refuseDismiss();
		const newer = toasts.show('Project saved.', 'success');
		flushSync(() => securityAlert.set(null));
		expect(get(toasts).map(({ id }) => id)).toEqual([newer]);
	});

	it('keeps the focused Dismiss error on connection loss until its timer resumes on blur', async () => {
		vi.useFakeTimers();
		toastContainer = mount(ToastContainer, { target: host });
		await refuseDismiss();
		flushSync();
		const [error] = get(toasts);
		const close = host.querySelector<HTMLButtonElement>('.toast--error .toast-close')!;
		close.focus();
		expect(document.activeElement).toBe(close);

		flushSync(() => connectionInterrupted.set(true));
		expect(kinds()).toEqual(['connection']);
		expect(get(toasts)).toEqual([error]);
		expect(document.activeElement).toBe(close);
		vi.advanceTimersByTime(error.duration!);
		expect(get(toasts)).toEqual([error]);

		close.blur();
		vi.advanceTimersByTime(error.duration!);
		expect(get(toasts)).toEqual([]);
	});

	it('clears the Dismiss error when a pinned toast holds focus on connection loss', async () => {
		toastContainer = mount(ToastContainer, { target: host });
		await refuseDismiss();
		const pinned = toasts.pin('test-progress', { message: 'Saving project…', type: 'progress' });
		flushSync();
		const close = host.querySelector<HTMLButtonElement>('.toast--pinned .toast-close')!;
		close.focus();
		expect(document.activeElement).toBe(close);

		flushSync(() => connectionInterrupted.set(true));
		expect(kinds()).toEqual(['connection']);
		expect(get(toasts).map(({ id }) => id)).toEqual([pinned]);
		expect(document.activeElement).toBe(close);
	});

	it('keeps an unrelated toast throughout a Dismiss refusal after connection loss', async () => {
		const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
		const request = Promise.withResolvers<Response>();
		vi.stubGlobal('fetch', vi.fn().mockReturnValue(request.promise));
		mountWithSecurityAlert().click();
		flushSync(() => connectionInterrupted.set(true));
		const unrelated = toasts.show('Project saved.', 'success');
		const history: string[][] = [];
		const unsubscribe = toasts.subscribe((items) => history.push(items.map(({ id }) => id)));
		try {
			request.resolve(new Response(null, { status: 503 }));
			await vi.waitFor(() => expect(warn).toHaveBeenCalledOnce());
			flushSync();
			expect(kinds()).toEqual(['connection']);
			expect(history).toEqual([[unrelated]]);
			expect(get(toasts).map(({ id }) => id)).toEqual([unrelated]);
		} finally {
			unsubscribe();
		}
	});

	it('reports a thrown Dismiss request and keeps the notice', async () => {
		const toast = vi.spyOn(toasts, 'show').mockReturnValue('toast');
		const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
		const failure = new TypeError('Failed to fetch');
		vi.stubGlobal('fetch', vi.fn().mockRejectedValue(failure));
		token.set('test-session');
		securityAlert.set(alert);
		component = mount(StatusNotices, { target: host });
		flushSync();

		host.querySelector<HTMLButtonElement>('.notice.security button')!.click();
		await vi.waitFor(() => expect(toast).toHaveBeenCalledExactlyOnceWith('Couldn’t dismiss the security notice. Try again.', 'error'));
		expect(warn).toHaveBeenCalledExactlyOnceWith('[security] notice dismissal failed', failure);
		expect(get(securityAlert)).toBe(alert);
	});

	it.each(['refused', 'rejected'] as const)('keeps a %s Dismiss silent after the session changes', async (result) => {
		const toast = vi.spyOn(toasts, 'show').mockReturnValue('toast');
		const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
		const request = Promise.withResolvers<Response>();
		vi.stubGlobal('fetch', vi.fn().mockReturnValue(request.promise));
		token.set('old-session');
		securityAlert.set(alert);
		component = mount(StatusNotices, { target: host });
		flushSync();

		host.querySelector<HTMLButtonElement>('.notice.security button')!.click();
		token.set('new-session');
		if (result === 'refused') request.resolve(new Response(null, { status: 503 }));
		else request.reject(new TypeError('Failed to fetch'));
		await request.promise.catch(() => {});

		expect(toast).not.toHaveBeenCalled();
		expect(warn).not.toHaveBeenCalled();
		expect(get(securityAlert)).toBe(alert);
	});

	it('keeps the notice for the computed 0.12 second exit animation', async () => {
		vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: false })));
		securityAlert.set(alert);
		component = mount(StatusNotices, { target: host });
		flushSync();
		const notice = host.querySelector<HTMLElement>('.notice.security')!;
		// jsdom does not load the component CSS. These are the values Chrome reads from the built CSS.
		notice.style.animationDuration = '0.12s';
		notice.style.setProperty('--dur-tight', '.12s');
		const animate = vi.spyOn(notice, 'animate');
		try {
			flushSync(() => securityAlert.set(null));
			await vi.waitFor(() => expect(animate).toHaveBeenCalledWith(expect.anything(), expect.objectContaining({ duration: 120 })));
		} finally {
			animate.mockRestore();
		}
	});

	describe('the space under a leaving notice', () => {
		const layout = () => { const { height, readingHeight } = get(statusNoticeLayout); return { height, readingHeight }; };
		let finish: (() => void) | null;

		function mountNotice(reducedMotion: boolean) {
			vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: reducedMotion })));
			vi.spyOn(Element.prototype, 'clientHeight', 'get').mockReturnValue(70);
			// Svelte sets onfinish on each animation in turn. Run them by hand.
			finish = null;
			vi.spyOn(Element.prototype, 'animate').mockImplementation(() => ({
				cancel() {},
				set onfinish(next: (() => void) | null) { finish = next; },
			}) as unknown as Animation);
			securityAlert.set(alert);
			component = mount(StatusNotices, { target: host });
			flushSync();
			host.querySelector<HTMLElement>('.notice.security')!.style.animationDuration = '0.12s';
			expect(layout()).toEqual({ height: 70, readingHeight: 70 });
		}
		function runExit() {
			while (finish) { const next = finish; finish = null; next(); }
			flushSync();
		}

		it('closes only once the capsule has gone, while the header band leaves with it', async () => {
			mountNotice(false);
			flushSync(() => securityAlert.set(null));
			await vi.waitFor(() => expect(finish).not.toBeNull());
			expect(layout()).toEqual({ height: 0, readingHeight: 70 });
			runExit();
			expect(layout()).toEqual({ height: 0, readingHeight: 0 });
		});

		it('stays for a notice of another kind that takes over during the exit', async () => {
			mountNotice(false);
			flushSync(() => securityAlert.set(null));
			await vi.waitFor(() => expect(finish).not.toBeNull());
			flushSync(() => connectionInterrupted.set(true));
			runExit();
			expect(layout()).toEqual({ height: 70, readingHeight: 70 });
		});

		it('stays until the last capsule has gone when a second notice is dismissed during the first one’s exit', async () => {
			mountNotice(false);
			const ends = new Map<Element, () => void>();
			vi.spyOn(Element.prototype, 'animate').mockImplementation(function (this: Element) {
				const node = this;
				return { cancel() {}, set onfinish(next: (() => void) | null) { if (next) ends.set(node, next); else ends.delete(node); } } as unknown as Animation;
			});
			const end = (node: Element) => {
				for (let next = ends.get(node); next; next = ends.get(node)) { ends.delete(node); next(); }
				flushSync();
			};
			const first = host.querySelector<HTMLElement>('.notice.security')!;
			flushSync(() => { securityAlert.set(null); connectionInterrupted.set(true); });
			const second = host.querySelector<HTMLElement>('.notice.connection')!;
			second.style.animationDuration = '0.12s';
			flushSync(() => connectionInterrupted.set(false));
			await vi.waitFor(() => expect([...ends.keys()]).toEqual(expect.arrayContaining([first, second])));
			end(first);
			expect(layout()).toEqual({ height: 0, readingHeight: 70 });
			end(second);
			expect(layout()).toEqual({ height: 0, readingHeight: 0 });
		});

		it('gives up its place each time it leaves, also after coming back during an exit', async () => {
			mountNotice(false);
			flushSync(() => { securityAlert.set(null); connectionInterrupted.set(true); });
			runExit();
			const notice = host.querySelector<HTMLElement>('.notice.connection')!;
			notice.style.animationDuration = '0.12s';
			for (let leave = 0; leave < 2; leave++) {
				flushSync(() => drainStatus.set(drain()));
				await vi.waitFor(() => expect(notice.classList.contains('leaving')).toBe(true));
				flushSync(() => drainStatus.set(null));
				expect(host.querySelector('.notice.connection')).toBe(notice);
				expect(notice.classList.contains('leaving')).toBe(false);
			}
			expect(host.querySelectorAll('.notice:not(.leaving)')).toHaveLength(1);
		});

		it('closes at once under reduced motion', async () => {
			mountNotice(true);
			flushSync(() => securityAlert.set(null));
			await vi.waitFor(() => expect(layout()).toEqual({ height: 0, readingHeight: 0 }));
		});
	});

	// A notice is a compact capsule on the elevated surface, never a full-width tinted bar. jsdom cannot paint,
	// so read the rule from the component's own style.
	it('draws each notice as an elevated capsule and lets the headline wrap when needed', () => {
		const source = readFileSync(resolve(__dirname, 'StatusNotices.svelte'), 'utf8');
		const rule = source.match(/\.notice \{([^}]*)\}/)?.[1] ?? '';
		expect(rule).toMatch(/background:\s*var\(--bg-elevated\);/);
		expect(rule).toMatch(/border-radius:\s*var\(--radius-pill\);/);
		expect(rule).toMatch(/width:\s*min\(var\(--notice-max-width\)/);
		expect(rule).toMatch(/min-height:\s*calc\(var\(--notice-action-height\) \+ 2 \* var\(--space-1\) \+ 2 \* var\(--hairline\)\);/);
		const line = source.match(/\.notice-text \{([^}]*)\}/)?.[1] ?? '';
		expect(line).toMatch(/min-width:\s*0;/);
		expect(line).not.toMatch(/white-space:\s*nowrap|text-overflow:\s*ellipsis/);
	});

	// A taller notice on a wide window pushes the image viewer's toolbar under an open draft.
	it('gives the action a full touch target beside a mouse without making the notice taller', () => {
		const source = readFileSync(resolve(__dirname, 'StatusNotices.svelte'), 'utf8');
		expect(source).toMatch(/\.notice-action \{\s*position: relative;/);
		const area = source.match(/@media \(any-pointer: coarse\) \{ \.notice-action::after \{([^}]*)\}/)?.[1] ?? '';
		expect(area).toContain('position: absolute;');
		expect(area).toContain('inset: calc((var(--touch-target) - 100%) / -2) 0;');
		const tokens = readFileSync(resolve(__dirname, '../../app-tokens.css'), 'utf8');
		const query = tokens.match(/@media ([^{]*)\{\s*:root \{ --notice-gap/)?.[1].trim();
		expect(query).toBe('(max-width: 768px)');
	});

	it('floats the notices over the column, above the header band that reaches down behind them', () => {
		const source = readFileSync(resolve(__dirname, 'StatusNotices.svelte'), 'utf8');
		const rule = source.match(/\.status-notices \{([^}]*)\}/)?.[1] ?? '';
		expect(rule).toMatch(/position:\s*absolute;/);
		expect(rule).toMatch(/z-index:\s*10;/);
		expect(rule).toContain('var(--header-bottom)');
		expect(source).toMatch(/\.status-notices\.shown \{ padding: var\(--notice-gap\) 0; \}/);
		const header = readFileSync(resolve(__dirname, 'Header.svelte'), 'utf8');
		const band = header.slice(header.indexOf('.shell-header::before {'));
		const bandRule = band.slice(0, band.indexOf('}'));
		expect(bandRule).toContain('bottom: calc(-1 * var(--band-notice));');
		// The band waits for the view to make room, so it can't hide controls that are still under the notice.
		expect(bandRule).toContain('--band-notice: min(var(--status-notices-height, 0px), var(--status-reading-height, 0px));');
		// Beside a document or item, the notice and its band keep to the chat or list. Where the right panel lies over the
		// column, the notice keeps clear of it too, or Dismiss would be under the panel.
		expect(rule).toContain('right: calc(var(--artifact-header-inset, 0px) + var(--pane-overlay-inset, 0px));');
		expect(header).toContain('.shell-header.notice-beside::before { right: var(--artifact-header-inset); }');
		expect(header).toMatch(/\.notice-beside::after \{[^}]*--band-notice: 0px;/);
	});

	it('announces only the restart state, never the countdown that changes every second', () => {
		drainStatus.set(drain({ countdown: 7 }));
		component = mount(StatusNotices, { target: host });
		flushSync();

		const notice = host.querySelector('.notice.restart');
		const live = notice?.querySelectorAll('[aria-live], [role="status"], [role="alert"]');
		expect(notice?.getAttribute('role')).toBeNull();
		expect(live?.length).toBe(1);
		expect(live?.[0].textContent).toBe('Restarting');
		expect(text('.notice.restart')).toBe('Restarting in 7 seconds');
		expect(notice?.querySelector('button')).toBeNull();

		drainStatus.set(drain({ countdown: 1 }));
		flushSync();
		expect(text('.notice.restart')).toBe('Restarting in 1 second');
		expect(host.querySelector('.notice.restart [role="status"]')?.textContent).toBe('Restarting');
	});

	// The capsules enter with an 8px drop. Toasts must land under where the notice settles, so the toast slot is read
	// from the stack's laid-out box, which a child's transform does not move.
	it('puts the toast slot under the notices\' settled position, not their entrance offset', () => {
		const stack = { bottom: 116, height: 52 };
		const rect = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
			if (this.classList.contains('notice-stack')) return { ...stack, top: stack.bottom - stack.height } as DOMRect;
			// A capsule mid-entrance: 8px above its laid-out place.
			if (this.classList.contains('notice')) return { bottom: stack.bottom - 8, height: 52, top: stack.bottom - 60 } as DOMRect;
			return { bottom: 0, height: 0, top: 0 } as DOMRect;
		});
		connectionInterrupted.set(true);
		connectionState.set('error');
		component = mount(StatusNotices, { target: host });
		flushSync();

		expect(host.querySelector('.status-notices .notice.connection')).not.toBeNull();
		expect(get(toastTop)).toBe(116);
		rect.mockRestore();
	});
});
