import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createRawSnippet, flushSync, mount, unmount } from 'svelte';
import Popover, { ANCHOR_MOVED } from './Popover.svelte';

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
const original = HTMLElement.prototype.getBoundingClientRect;
beforeEach(() => {
	// jsdom has no layout: match the dimensions provided by each geometry fixture.
	vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(function (this: HTMLElement) { return this.getBoundingClientRect().width; });
	vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) { return this.getBoundingClientRect().height; });
});
afterEach(() => { if (component) unmount(component); component = null; host?.remove(); HTMLElement.prototype.getBoundingClientRect = original; vi.restoreAllMocks(); });
/** A canvas at `canvas` and a 380x170 surface; every other element measures as it would. */
function measure(canvas: DOMRect) {
	HTMLElement.prototype.getBoundingClientRect = function () {
		if (this.classList.contains('popover')) return new DOMRect(0, 0, 380, 170);
		return this.hasAttribute('data-canvas') ? canvas : original.call(this);
	};
}

describe('a new comment\'s box in a popover, whose field scrolls inside it', () => {
	/** The box in a 520-wide canvas: 170 tall with a field `field` tall that may shrink to 32. Focus stays outside it. */
	async function boxIn(canvas: DOMRect, passage: DOMRect, field: number, avoidRect?: () => DOMRect | null) {
		measure(canvas);
		const sized = HTMLElement.prototype.getBoundingClientRect;
		HTMLElement.prototype.getBoundingClientRect = function () { return this.hasAttribute('data-composer-field') ? new DOMRect(0, 0, 300, field) : sized.call(this); };
		host = document.createElement('div'); document.body.appendChild(host);
		const bounds = document.createElement('div'); bounds.setAttribute('data-canvas', ''); host.appendChild(bounds);
		const children = createRawSnippet(() => ({ render: () => '<div data-composer-field style="min-height: 32px"></div>' }));
		component = mount(Popover, { target: host, props: { anchor: () => passage, bounds, open: true, takeFocus: false, onClose: vi.fn(), placement: 'bottom', clearAnchor: true, avoidRect, children } });
		flushSync();
		const surface = document.body.querySelector<HTMLElement>('.popover')!;
		await vi.waitFor(() => expect(surface.style.clipPath).toBe(''));
		expect(surface.contains(document.activeElement)).toBe(false);
		return { top: parseFloat(surface.style.top), cap: parseFloat(surface.style.maxHeight.match(/([\d.]+)px\)$/)![1]) };
	}
	it('opens whole at the foot of the canvas when the passage fills it, before it has focus', async () => {
		const { top, cap } = await boxIn(new DOMRect(500, 0, 520, 600), new DOMRect(520, 10, 300, 580), 32);
		expect(cap).toBeGreaterThanOrEqual(170);
		expect(top + 170).toBe(600 - 8);
	});
	it('keeps the height it needs in a canvas shorter than that, reaching down past its foot and never up over what is above it', async () => {
		const { top, cap } = await boxIn(new DOMRect(500, 200, 520, 120), new DOMRect(520, 205, 300, 110), 32);
		expect(cap).toBe(170);
		expect(top).toBe(200 + 8);
	});
	it('gives up its own padding, then the space around it, before it would leave the window or cover the header', async () => {
		const padded = document.head.appendChild(document.createElement('style'));
		padded.textContent = '.popover { padding: 12px !important; }';
		try {
			// 170 with its padding, 154 with the least: 160 of window under the header leaves 3 above and below.
			const { top, cap } = await boxIn(new DOMRect(500, window.innerHeight - 160, 520, 120), new DOMRect(520, window.innerHeight - 155, 300, 110), 32);
			expect(cap).toBe(154);
			expect(top).toBe(window.innerHeight - 160 + 3);
			expect(document.body.querySelector<HTMLElement>('.popover')!.style.paddingBlock).toBe('4px');
		} finally { padded.remove(); }
	});
	it('scrolls inside the room under the header when even its least height does not fit there', async () => {
		const { top, cap } = await boxIn(new DOMRect(500, window.innerHeight - 130, 520, 120), new DOMRect(520, window.innerHeight - 125, 300, 110), 32);
		expect(cap).toBe(130);
		expect(top).toBe(window.innerHeight - 130);
	});
	it('sits above a control at the foot of the canvas while it fits there, and stays there when the control goes', async () => {
		let control: DOMRect | null = new DOMRect(740, 556, 36, 36);
		const { top, cap } = await boxIn(new DOMRect(500, 0, 520, 600), new DOMRect(520, 10, 300, 580), 32, () => control);
		expect(top + 170).toBe(556 - 8);
		expect(cap).toBe(556 - 16);
		control = null;
		window.dispatchEvent(new Event(ANCHOR_MOVED));
		await Promise.resolve(); flushSync();
		expect(document.body.querySelector<HTMLElement>('.popover')!.style.top).toBe(`${556 - 8 - 170}px`);
	});
	it('covers that control only when there is no room for the box above it', async () => {
		const { top, cap } = await boxIn(new DOMRect(500, 0, 520, 200), new DOMRect(520, 5, 300, 190), 32, () => new DOMRect(740, 156, 36, 36));
		expect(top + 170).toBe(200 - 8);
		expect(cap).toBe(200 - 16);
	});
	it('stays by the passage while its field can still scroll in the room there', async () => {
		// 170 tall with a 100-tall field: 102 is the least it needs, and 114 is left under the passage.
		const { top, cap } = await boxIn(new DOMRect(500, 0, 520, 600), new DOMRect(520, 10, 300, 460), 100);
		expect(top).toBe(478);
		expect(cap).toBe(114);
	});
	it('stays by the passage when only the padding under its buttons is short, and leaves it for the foot of the canvas past that', async () => {
		const padded = document.head.appendChild(document.createElement('style'));
		padded.textContent = '.popover { padding: 12px; }';
		try {
			// 102 is the least it needs, with 12 of that under its buttons: 97 is left under the first passage, 89 under the second.
			const near = await boxIn(new DOMRect(500, 0, 520, 600), new DOMRect(520, 10, 300, 477), 100);
			expect(near).toEqual({ top: 495, cap: 97 });
			expect(document.body.querySelector<HTMLElement>('.popover')!.style.paddingBlock).toBe('12px 7px');
			unmount(component!); component = null; host.remove();
			const past = await boxIn(new DOMRect(500, 0, 520, 600), new DOMRect(520, 10, 300, 485), 100);
			expect(past.top + 170).toBe(600 - 8);
			expect(document.body.querySelector<HTMLElement>('.popover')!.style.paddingBlock).toBe('');
		} finally { padded.remove(); }
	});

	describe('while someone types and a resize moves the passage out of sight', () => {
		/** Opens beside its passage in a tall canvas, focuses the field, then takes both to their new places in one resize. */
		async function resizedTo(canvas: DOMRect, passage: DOMRect) {
			const area = { now: new DOMRect(500, 60, 520, 540) }, at = { now: new DOMRect(520, 100, 300, 20) };
			const live = (one: { now: DOMRect }) => new Proxy({} as DOMRect, { get: (_, key) => Reflect.get(one.now, key) });
			await boxIn(live(area), live(at), 32);
			const surface = document.body.querySelector<HTMLElement>('.popover')!;
			const field = surface.querySelector('[data-composer-field]')!.appendChild(document.createElement('textarea'));
			field.focus();
			area.now = canvas; at.now = passage;
			window.dispatchEvent(new Event('resize'));
			await Promise.resolve(); flushSync();
			expect(document.activeElement).toBe(field);
			return { top: parseFloat(surface.style.top), cap: parseFloat(surface.style.maxHeight.match(/([\d.]+)px\)$/)![1]) };
		}
		it.each([['above', -400], ['below', 900]])('keeps the height it needs in a canvas too short for it, with the passage %s', async (_, top) => {
			expect(await resizedTo(new DOMRect(500, 60, 520, 120), new DOMRect(520, top, 300, 20))).toEqual({ top: 60 + 8, cap: 170 });
		});
		it('stays inside the canvas where it fits there', async () => {
			const { top, cap } = await resizedTo(new DOMRect(500, 60, 520, 300), new DOMRect(520, -400, 300, 20));
			expect(top).toBeGreaterThanOrEqual(60 + 8);
			expect(cap).toBeGreaterThanOrEqual(170);
			expect(top + 170).toBeLessThanOrEqual(360 - 8);
		});
	});
});

it('stays hidden when it is placed again before the browser has taken the focus out of it', async () => {
	let reading = new DOMRect(520, 100, 20, 20);
	measure(new DOMRect(500, 0, 900, 700));
	host = document.createElement('div'); document.body.appendChild(host);
	const bounds = document.createElement('div'); bounds.setAttribute('data-canvas', ''); host.appendChild(bounds);
	component = mount(Popover, { target: host, props: { anchor: () => reading, bounds, open: true, onClose: vi.fn(), children: (() => {}) as any } });
	flushSync();
	const surface = document.body.querySelector<HTMLElement>('.popover')!;
	await vi.waitFor(() => expect(surface.style.top).toBe('100px'));
	const box = surface.appendChild(document.createElement('textarea'));
	box.focus();
	reading = new DOMRect(520, 2000, 20, 20);
	window.dispatchEvent(new Event('wheel'));
	window.dispatchEvent(new Event('scroll'));
	expect(document.activeElement).toBe(box);
	window.dispatchEvent(new Event(ANCHOR_MOVED));
	await vi.waitFor(() => expect(surface.inert).toBe(true));
	window.dispatchEvent(new Event(ANCHOR_MOVED));
	await Promise.resolve();
	expect(surface.inert).toBe(true);
	reading = new DOMRect(520, 100, 20, 20);
	window.dispatchEvent(new Event('scroll'));
	await vi.waitFor(() => expect(surface.inert).toBe(false));
});
