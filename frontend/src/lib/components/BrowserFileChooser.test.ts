import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import BrowserFileChooser, { acceptHint, fileChooser, type FileChooser } from './BrowserFileChooser.svelte';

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
vi.mock('$lib/api/browser', () => ({ attachPaneFiles: attach }));

const SINGLE: FileChooser = { id: 'c1', multiple: false, domain: 'example.org', accept: '.pdf,application/pdf', field: { x: 20, y: 300, width: 200, height: 24 } };
let host: HTMLDivElement;
let component: ReturnType<typeof mount> | null = null;
let closed: number;

const settle = async () => { for (let i = 0; i < 5; i++) { await tick(); await Promise.resolve(); } flushSync(); };
const button = (name: string) => [...document.querySelectorAll<HTMLButtonElement>('button')].find(node => node.textContent?.trim() === name);
const picker = () => document.querySelector<HTMLInputElement>('input[type=file]')!;

function open(chooser: FileChooser = SINGLE) {
	component = mount(BrowserFileChooser, { target: host, props: { threadId: 't1', chooser, anchor: () => new DOMRect(20, 300, 200, 24), onclose: () => { closed++; } } });
	flushSync();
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
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	document.body.innerHTML = '';
});

describe('BrowserFileChooser', () => {
	it('names the receiving site, the field\'s file kinds, and one Choose file for a single field', () => {
		open();
		expect(document.body.textContent).toContain('Attach to example.org');
		expect(document.body.textContent).toContain('PDF only');
		expect(button('Choose file')).toBeTruthy();
		expect(button('Cancel')).toBeTruthy();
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

	it('sends the picked files to the waiting field and lists each as Attached', async () => {
		attach.mockResolvedValue(['proof.pdf']);
		open();
		pick([new File(['%PDF'], 'proof.pdf', { type: 'application/pdf' })]);
		await settle();
		expect(attach).toHaveBeenCalledWith('t1', 'c1', [expect.objectContaining({ name: 'proof.pdf' })]);
		expect(document.body.textContent).toContain('proof.pdf');
		expect(document.body.textContent).toContain('Attached');
		expect(button('Choose file')).toBeUndefined();
	});

	it('shows the server\'s sentence when the field is no longer waiting, and keeps Choose file', async () => {
		attach.mockRejectedValue(new Error('This file field is no longer waiting for a file. Press its button on the page again.'));
		open();
		pick([new File(['x'], 'a.pdf')]);
		await settle();
		expect(document.querySelector('[role=alert]')?.textContent).toContain('no longer waiting');
		expect(button('Choose file')).toBeTruthy();
	});

	it('sends nothing on Cancel, or when the picker closes with no file', async () => {
		open();
		pick([]);
		await settle();
		button('Cancel')!.click();
		expect(attach).not.toHaveBeenCalled();
		expect(closed).toBe(1);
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
		expect(acceptHint('image/*, .pdf')).toBe('Images, PDF only');
		expect(acceptHint('')).toBeNull();
	});
});
