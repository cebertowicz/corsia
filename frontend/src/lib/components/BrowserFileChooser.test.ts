import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushSync, mount, tick, unmount } from 'svelte';
import BrowserFileChooser, { acceptHint, ChooserAsker, fileChooser, offline, type FileChooser } from './BrowserFileChooser.svelte';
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
let restored: number;
let activation: { isActive: boolean } | undefined;

const settle = async () => { for (let i = 0; i < 5; i++) { await tick(); await Promise.resolve(); } flushSync(); };
const button = (name: string) => [...document.querySelectorAll<HTMLButtonElement>('button')].find(node => node.textContent?.trim() === name);
const picker = () => document.querySelector<HTMLInputElement>('input[type=file]')!;

function open(chooser: FileChooser = SINGLE) {
	component = mount(BrowserFileChooser, { target: host, props: { threadId: 't1', chooser, anchor: () => new DOMRect(20, 300, 200, 24), onclose: () => { closed++; }, onrestorefocus: () => { restored++; } } });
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
	restored = 0;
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

	it('opens the device picker at once on a narrow screen too, whenever the press is live', () => {
		activation = { isActive: true };
		phone.value = true;
		open();
		expect(picker().showPicker).toHaveBeenCalledTimes(1);
		expect(document.querySelector('[role=dialog]')).toBeNull();
	});

	it('offers the surface only when the press has run out, the browser has no picker call, or refuses it', () => {
		open();
		expect(HTMLInputElement.prototype.showPicker).not.toHaveBeenCalled();
		expect(button('Choose file')).toBeTruthy();
		again();
		activation = { isActive: true };
		const showPicker = HTMLInputElement.prototype.showPicker;
		// @ts-expect-error a browser without the picker call
		delete HTMLInputElement.prototype.showPicker;
		const click = vi.spyOn(HTMLInputElement.prototype, 'click');
		open();
		expect(click).not.toHaveBeenCalled();
		expect(button('Choose file')).toBeTruthy();
		click.mockRestore();
		HTMLInputElement.prototype.showPicker = showPicker;
		again();
		vi.mocked(HTMLInputElement.prototype.showPicker).mockImplementation(() => { throw new DOMException('no gesture', 'NotAllowedError'); });
		for (const onPhone of [false, true]) {
			phone.value = onPhone;
			open();
			expect(button('Choose file')).toBeTruthy();
			expect(!!button('Close')).toBe(onPhone);
			again();
		}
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

	it('sends the picked files to the waiting field, hands focus back to the pane, and leaves through its own close', async () => {
		for (const onPhone of [false, true]) {
			phone.value = onPhone;
			closed = 0;
			restored = 0;
			attach.mockResolvedValue(['proof.pdf']);
			open();
			pick([new File(['%PDF'], 'proof.pdf', { type: 'application/pdf' })]);
			await settle();
			expect(restored).toBe(1);
			expect(attach).toHaveBeenCalledWith('t1', 'c1', [expect.objectContaining({ name: 'proof.pdf' })]);
			expect(closed).toBe(1);
			expect(document.querySelector('[role=dialog]')).toBeNull();
			expect(document.body.textContent).not.toContain('Attached');
			again();
		}
	});

	it('closes through its own motion on Escape and on the phone\'s Close, sending nothing', async () => {
		open();
		document.querySelector<HTMLElement>('[data-popover]')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
		expect(closed).toBe(0);
		await settle();
		expect(closed).toBe(1);
		expect(restored).toBeGreaterThan(0);
		again();
		phone.value = true;
		closed = 0;
		open();
		button('Close')!.click();
		expect(closed).toBe(0);
		await settle();
		expect(closed).toBe(1);
		expect(attach).not.toHaveBeenCalled();
	});

	it('says the page isn\'t waiting now and takes Choose file away when the server says so', async () => {
		const now = 'The page isn’t waiting for a file. Press its button on the page to try again.';
		attach.mockRejectedValue(new BrowserPaneApiError(409, now));
		open({ ...SINGLE, multiple: true });
		pick([new File(['x'], 'a.pdf')]);
		await settle();
		const line = document.querySelector<HTMLElement>('[role=alert]')!;
		expect(line.textContent).toBe(now);
		expect(button('Choose files')).toBeUndefined();
		expect(document.activeElement).toBe(line);
		expect(closed).toBe(0);
	});

	it('shows the reference of a failure of CORSIA\'s own under the error line, and drops it when the next try has none', async () => {
		const failed = 'Something went wrong in CORSIA. Try again.';
		for (const onPhone of [false, true]) {
			phone.value = onPhone;
			attach.mockRejectedValueOnce(new BrowserPaneApiError(500, failed, 'K7Q2ZD'));
			open();
			pick([new File(['x'], 'a.pdf')]);
			await settle();
			const line = document.querySelector<HTMLElement>('[role=alert]')!;
			expect(line.textContent).toBe(failed);
			expect(line.nextElementSibling?.textContent).toBe('Reference: K7Q2ZD');
			expect(document.activeElement).toBe(button('Choose file'));
			for (const next of [new BrowserPaneApiError(422, 'This field takes one file'), new TypeError('Failed to fetch')]) {
				attach.mockRejectedValueOnce(next);
				pick([new File(['x'], 'a.pdf')]);
				await settle();
				expect(document.querySelector('[role=alert]')).toBeTruthy();
				expect(document.body.textContent).not.toContain('Reference');
			}
			again();
		}
	});

	it('says to check the connection in the button\'s own words, and puts focus back on it', async () => {
		attach.mockRejectedValue(new TypeError('Failed to fetch'));
		open();
		pick([new File(['x'], 'a.pdf')]);
		await settle();
		expect(document.querySelector('[role=alert]')?.textContent).toBe('Couldn’t attach the file. Check your connection, then press Choose file again.');
		expect(document.body.textContent).not.toContain('Failed to fetch');
		expect(document.activeElement).toBe(button('Choose file'));
		again();
		activation = { isActive: true };
		for (const onPhone of [false, true]) {
			phone.value = onPhone;
			open({ ...SINGLE, multiple: true });
			pick([new File(['x'], 'a.pdf'), new File(['y'], 'b.pdf')]);
			await settle();
			expect(document.querySelector('[role=alert]')?.textContent).toBe('Couldn’t attach the files. Check your connection, then press Choose files again.');
			expect(document.activeElement).toBe(button('Choose files'));
			again();
		}
		expect(offline('Choose files', 1)).toBe('Couldn’t attach the file. Check your connection, then press Choose files again.');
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

	it('offers a dialog only when the person pressed in the pane after the agent last acted', () => {
		const message = { type: 'file_chooser', id: 'a' };
		const clock = vi.spyOn(performance, 'now');
		const at = (time: number) => clock.mockReturnValueOnce(time);
		const asker = new ChooserAsker();
		expect(asker.admit(message)).toBeNull();
		at(10); asker.pressed();
		expect(asker.admit(message)?.id).toBe('a');
		at(20); asker.agentActed();
		expect(asker.admit(message)).toBeNull();
		at(30); asker.pressed();
		expect(asker.admit(message)?.id).toBe('a');
		clock.mockRestore();
	});

	it('names accepted kinds in words', () => {
		expect(acceptHint('.pdf,application/pdf')).toBe('PDF only');
		expect(acceptHint('image/*, .pdf')).toBe('Images and PDF only');
		expect(acceptHint('image/*,video/*')).toBe('Images and videos only');
		expect(acceptHint('image/*,video/*,.pdf')).toBe('Images, videos and PDF only');
		expect(acceptHint('')).toBeNull();
	});
});
