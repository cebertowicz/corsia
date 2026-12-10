import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import BrowserFileChooser, { acceptHint, fileChooser, OFFLINE, type FileChooser } from './BrowserFileChooser.svelte';
import { BrowserPaneApiError } from '$lib/api/browser';

const phone = vi.hoisted(() => ({ value: false }));
vi.mock('$lib/stores/viewport', async (importOriginal) => {
	const { readable } = await import('svelte/store');
	return {
		...(await importOriginal<object>()),
		isMobile: { subscribe: (run: (value: boolean) => void) => readable(phone.value).subscribe(run) },
		prefersReducedMotion: readable(true),
	};
});
const attach = vi.hoisted(() => vi.fn());
vi.mock('$lib/api/browser', async (importOriginal) => ({ ...(await importOriginal<object>()), attachPaneFiles: attach }));

const SINGLE: FileChooser = { id: 'c1', multiple: false, domain: 'example.org', accept: '.pdf,application/pdf', field: { x: 20, y: 300, width: 200, height: 24 } };
let host: HTMLDivElement;
let component: ReturnType<typeof mount> | null = null;
let closed: number;
let activation: { isActive: boolean } | undefined;

const settle = async () => { for (let i = 0; i < 5; i++) { await tick(); await Promise.resolve(); } flushSync(); };
const button = (name: string) => [...document.querySelectorAll<HTMLButtonElement>('button')].find(node => node.textContent?.trim() === name);
const picker = () => document.querySelector<HTMLInputElement>('input[type=file]')!;

function open(chooser: FileChooser = SINGLE) {
	component = mount(BrowserFileChooser, { target: host, props: { threadId: 't1', chooser, anchor: () => new DOMRect(20, 300, 200, 24), onclose: () => { closed++; } } });
	flushSync();
}

function again() {
	if (component) unmount(component);
	component = null;
	document.body.innerHTML = '';
	host = document.createElement('div');
	document.body.append(host);
}

function pick(files: File[]) {
	Object.defineProperty(picker(), 'files', { configurable: true, value: files });
	picker().dispatchEvent(new Event('change', { bubbles: true }));
}

beforeEach(() => {
	host = document.createElement('div');
	document.body.append(host);
	closed = 0;
	phone.value = false;
	attach.mockReset();
	activation = undefined;
	Object.defineProperty(navigator, 'userActivation', { configurable: true, get: () => activation });
	HTMLInputElement.prototype.showPicker = vi.fn();
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	document.body.innerHTML = '';
});

describe('BrowserFileChooser', () => {
	it('opens the device picker at once on a computer while the press is still live, showing nothing', async () => {
		activation = { isActive: true };
		attach.mockResolvedValue(['proof.pdf']);
		open();
		expect(picker().showPicker).toHaveBeenCalledTimes(1);
		expect(document.querySelector('[role=dialog]')).toBeNull();
		pick([new File(['%PDF'], 'proof.pdf', { type: 'application/pdf' })]);
		await settle();
		expect(attach).toHaveBeenCalledWith('t1', 'c1', [expect.objectContaining({ name: 'proof.pdf' })]);
		expect(closed).toBe(1);
	});

	it('closes and sends nothing when the person cancels the picker opened at once', () => {
		activation = { isActive: true };
		open();
		picker().dispatchEvent(new Event('cancel'));
		expect(attach).not.toHaveBeenCalled();
		expect(closed).toBe(1);
	});

	it('offers the surface when the press has run out, the browser refuses, or on a phone', () => {
		open();
		expect(button('Choose file')).toBeTruthy();
		again();
		activation = { isActive: true };
		vi.mocked(HTMLInputElement.prototype.showPicker).mockImplementation(() => { throw new DOMException('no gesture', 'NotAllowedError'); });
		open();
		expect(button('Choose file')).toBeTruthy();
		again();
		vi.mocked(HTMLInputElement.prototype.showPicker).mockReset();
		phone.value = true;
		open();
		expect(HTMLInputElement.prototype.showPicker).not.toHaveBeenCalled();
		expect(button('Choose file')).toBeTruthy();
	});

	it('names the receiving site on one line, the field\'s file kinds, and one Choose file with no Cancel', () => {
		open();
		expect(document.body.textContent).toContain('Attach to example.org');
		expect(document.querySelector('[title="Attach to example.org"]')).toBeTruthy();
		expect(document.body.textContent).toContain('PDF only');
		expect(button('Choose file')).toBeTruthy();
		expect(button('Cancel')).toBeUndefined();
		expect(picker().multiple).toBe(false);
		expect(picker().accept).toBe('.pdf,application/pdf');
	});

	it('says Choose files for a multiple field and shows no kinds when the field takes any file', () => {
		open({ ...SINGLE, multiple: true, accept: '' });
		expect(button('Choose files')).toBeTruthy();
		expect(picker().multiple).toBe(true);
		expect(document.body.textContent).not.toContain('only');
	});

	it('opens the device picker inside the press itself', () => {
		open();
		const click = vi.spyOn(picker(), 'click');
		button('Choose file')!.click();
		expect(click).toHaveBeenCalledTimes(1);
	});

	it('keeps a long site\'s end whole and gives the full name as its tooltip, in the popover and the sheet', () => {
		const long = { ...SINGLE, domain: 'northwind-regional-supply-cooperative.example.org' };
		for (const onPhone of [false, true]) {
			phone.value = onPhone;
			open(long);
			const line = document.querySelector('[title="Attach to northwind-regional-supply-cooperative.example.org"]')!;
			expect(line.querySelector('.end')?.textContent).toBe('ve.example.org');
			// The split line is for the eye; a screen reader hears the name whole.
			expect(line.getAttribute('aria-hidden')).toBe('true');
			expect(line.previousElementSibling?.textContent).toBe('Attach to northwind-regional-supply-cooperative.example.org');
			expect(document.querySelector('[role=dialog]')?.getAttribute('aria-label')).toBe('Attach to northwind-regional-supply-cooperative.example.org');
			again();
		}
	});

	it('sends the picked files to the waiting field and closes, leaving the page\'s field to show them', async () => {
		attach.mockResolvedValue(['proof.pdf']);
		open();
		pick([new File(['%PDF'], 'proof.pdf', { type: 'application/pdf' })]);
		await settle();
		expect(attach).toHaveBeenCalledWith('t1', 'c1', [expect.objectContaining({ name: 'proof.pdf' })]);
		expect(closed).toBe(1);
		expect(document.body.textContent).not.toContain('Attached');
	});

	it('shows the server\'s sentence when the field is no longer waiting, and keeps Choose file', async () => {
		attach.mockRejectedValue(new BrowserPaneApiError(409, 'This file field is no longer waiting for a file. Press its button on the page again.'));
		open();
		pick([new File(['x'], 'a.pdf')]);
		await settle();
		expect(document.querySelector('[role=alert]')?.textContent).toContain('no longer waiting');
		expect(button('Choose file')).toBeTruthy();
		expect(closed).toBe(0);
	});

	it('says to check the connection, never the browser\'s own words, when the files never arrived', async () => {
		attach.mockRejectedValue(new TypeError('Failed to fetch'));
		activation = { isActive: true };
		open();
		pick([new File(['x'], 'a.pdf')]);
		await settle();
		expect(document.querySelector('[role=alert]')?.textContent).toBe(OFFLINE);
		expect(document.body.textContent).not.toContain('Failed to fetch');
		expect(button('Choose file')).toBeTruthy();
	});

	it('sends nothing and stays open when the surface\'s picker closes with no file', async () => {
		open();
		pick([]);
		await settle();
		expect(attach).not.toHaveBeenCalled();
		expect(closed).toBe(0);
		expect(button('Choose file')).toBeTruthy();
	});

	it('is a sheet with Close and no Cancel on a phone', () => {
		phone.value = true;
		open();
		expect(button('Close')).toBeTruthy();
		expect(button('Cancel')).toBeUndefined();
		expect(button('Choose file')).toBeTruthy();
	});
});

describe('file chooser messages', () => {
	it('reads the server message and refuses any other', () => {
		expect(fileChooser({ type: 'file_chooser', id: 'a', multiple: true, domain: 'example.org', accept: 'image/*', field: { x: 1, y: 2, width: 3, height: 4 } }))
			.toEqual({ id: 'a', multiple: true, domain: 'example.org', accept: 'image/*', field: { x: 1, y: 2, width: 3, height: 4 } });
		expect(fileChooser({ type: 'file_chooser', id: 'a' })).toEqual({ id: 'a', multiple: false, domain: null, accept: '', field: null });
		expect(fileChooser({ type: 'frame', id: 'a' })).toBeNull();
	});

	it('names accepted kinds in words', () => {
		expect(acceptHint('.pdf,application/pdf')).toBe('PDF only');
		expect(acceptHint('image/*, .pdf')).toBe('Images and PDF only');
		expect(acceptHint('image/*,video/*')).toBe('Images and videos only');
		expect(acceptHint('image/*,video/*,.pdf')).toBe('Images, videos and PDF only');
		expect(acceptHint('')).toBeNull();
	});
});
