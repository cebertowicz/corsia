import { flushSync, mount, unmount } from 'svelte';
import { writable } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({ store: null as unknown, open: vi.fn() }));
vi.mock('$lib/stores/unsavedDocuments', async () => {
	const { writable } = await import('svelte/store');
	mocks.store = writable([]);
	return { unsavedDocuments: mocks.store, openUnsaved: mocks.open };
});

import StatusNotices from './StatusNotices.svelte';
import { statusNoticeLayout } from '$lib/stores/statusNotices';
import { get } from 'svelte/store';
import { connectionInterrupted, drainStatus, securityAlert } from '$lib/stores/connection';
import type { UnsavedDocument } from '$lib/stores/unsavedDocuments';

const doc = (name: string): UnsavedDocument => ({ key: `tab-${name}`, name, threadId: 'chat' });
const unsaved = mocks.store as ReturnType<typeof writable<UnsavedDocument[]>>;
let host: HTMLElement;
let component: Record<string, unknown>;

beforeEach(() => {
	vi.useFakeTimers();
	vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: true, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
	vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
	host = document.createElement('main');
	document.body.append(host);
	component = mount(StatusNotices, { target: host });
	flushSync();
});
afterEach(() => {
	unmount(component);
	host.remove();
	unsaved.set([]);
	connectionInterrupted.set(false);
	drainStatus.set(null);
	securityAlert.set(null);
	mocks.open.mockReset();
	vi.useRealTimers();
	vi.unstubAllGlobals();
});

const line = () => host.querySelector<HTMLElement>('.notice:not(.leaving)');
const words = () => line()?.querySelector('.notice-text')?.textContent?.replace(/\s+/g, ' ').trim();
const action = () => line()?.querySelector<HTMLButtonElement>('.notice-action');
const set = (...names: string[]) => flushSync(() => unsaved.set(names.map(doc)));
async function wait(ms: number) {
	await vi.advanceTimersByTimeAsync(ms);
	flushSync();
}

describe('the line for a document that didn’t save', () => {
	it('names it, opens it at once, and stays for as long as it is unsaved', async () => {
		set('plan.md');
		expect(words()).toContain('Couldn’t save');
		expect(words()).toContain('plan.md');
		expect(line()?.getAttribute('role')).toBe('alert');
		await wait(60_000);
		expect(words()).toContain('plan.md');
		action()!.click();
		expect(mocks.open).toHaveBeenCalledExactlyOnceWith(doc('plan.md'));
		set();
		expect(line()).toBeNull();
	});

	it('counts several, and one with no name is a document', () => {
		set('a.md', 'b.md', 'c.md');
		expect(words()).toBe('Couldn’t save 3 documents');
		action()!.click();
		expect(mocks.open).toHaveBeenCalledExactlyOnceWith(doc('a.md'));
		set('');
		expect(words()).toBe('Couldn’t save a document');
	});

	it('comes after the connection line and before the security line', () => {
		securityAlert.set({ date: '2026-10-14', vulns: 2, errors: 1, report: '/audit.md' });
		set('plan.md');
		expect(line()?.classList).toContain('unsaved');
		flushSync(() => connectionInterrupted.set(true));
		expect(line()?.classList).toContain('connection');
		flushSync(() => connectionInterrupted.set(false));
		expect(line()?.classList).toContain('unsaved');
		set();
		expect(line()?.classList).toContain('security');
	});

	describe('its room', () => {
		beforeEach(() => {
			// Motion on, so a fading line would still be there, and a strip as tall as on a phone.
			vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: false, addEventListener: vi.fn(), removeEventListener: vi.fn() })));
			vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(70);
			const style = document.createElement('style');
			style.textContent = '.notice { animation-duration: 0.15s; }';
			host.append(style);
			unmount(component);
			component = mount(StatusNotices, { target: host });
			flushSync();
		});
		afterEach(() => { vi.restoreAllMocks(); });
		const room = () => get(statusNoticeLayout);

		it('goes with the line when Open shows the last document', async () => {
			set('plan.md');
			await wait(0);
			expect(room()).toMatchObject({ height: 70, readingHeight: 70 });
			mocks.open.mockImplementation(() => unsaved.set([]));
			action()!.click();
			flushSync();
			expect(room()).toMatchObject({ height: 0, readingHeight: 0, holdOnShrink: false, atOnce: true });
			await wait(0);
			expect(host.querySelector('.notice')).toBeNull();
		});

		it('stays when Open leaves another document waiting, and closes after the line has faded once that one is saved', async () => {
			set('a.md', 'b.md');
			await wait(0);
			mocks.open.mockImplementation(() => unsaved.set([doc('b.md')]));
			action()!.click();
			flushSync();
			expect(room()).toMatchObject({ height: 70, readingHeight: 70 });
			set();
			expect(room()).toMatchObject({ height: 0, readingHeight: 70, holdOnShrink: true, atOnce: false });
		});
	});

	it('takes focus off Open when it turns to the next document, so a second Enter opens nothing', async () => {
		// jsdom has no keyboard modality, so any focused action counts as focused from the keyboard.
		const matches = Element.prototype.matches;
		vi.spyOn(Element.prototype, 'matches').mockImplementation(function (this: Element, selector: string) {
			return matches.call(this, selector.replace(':focus-visible', ':focus'));
		});
		set('a.md', 'b.md');
		action()!.focus();
		set('b.md');
		await wait(0);
		expect(document.activeElement).toBe(host.querySelector('.status-notices'));
		await wait(1000);
		expect(action()!.disabled).toBe(false);
		expect(document.activeElement).toBe(host.querySelector('.status-notices'));
		vi.restoreAllMocks();
	});

	it('keeps Open from acting for a second after Retry goes, and after the last document it opened', async () => {
		set('a.md', 'b.md');
		flushSync(() => connectionInterrupted.set(true));
		flushSync(() => connectionInterrupted.set(false));
		for (const [left, opened] of [[['a.md', 'b.md'], 'a.md'], [['b.md'], 'b.md']] as const) {
			set(...left);
			await wait(999);
			action()!.click();
			expect(mocks.open).not.toHaveBeenCalled();
			await wait(1);
			action()!.click();
			expect(mocks.open).toHaveBeenCalledExactlyOnceWith(doc(opened));
			mocks.open.mockReset();
		}
	});
});
