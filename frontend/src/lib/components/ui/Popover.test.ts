import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from 'vitest';
import { createRawSnippet, flushSync, mount, unmount } from 'svelte';
import Popover, { ANCHOR_MOVED } from './Popover.svelte';

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
function anchor(left = 8, top = 8): DOMRect { return new DOMRect(left, top, 10, 10); }
function render(options: { open?: boolean; anchor?: DOMRect; fill?: boolean; width?: string; ariaLabel?: string; onPlace?: (card: HTMLElement) => void } = {}) {
	host = document.createElement('div'); document.body.appendChild(host);
	const onClose = vi.fn(); const restoreFocus = vi.fn();
	const children = (() => {}) as any;
	component = mount(Popover, { target: host, props: { anchor: options.anchor ?? anchor(), open: options.open ?? true, fill: options.fill, width: options.width, ariaLabel: options.ariaLabel, onPlace: options.onPlace, onClose, restoreFocus, children } });
	flushSync(); return { onClose, restoreFocus };
}
beforeEach(() => {
	// jsdom has no layout: match the dimensions provided by each geometry fixture.
	vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(function (this: HTMLElement) { return this.getBoundingClientRect().width; });
	vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) { return this.getBoundingClientRect().height; });
});
afterEach(() => { if (component) unmount(component); component = null; host?.remove(); vi.restoreAllMocks(); });
describe('Popover', () => {
	it('gives its content a bounded flex column only when asked to fill', () => {
		render();
		expect(document.body.querySelector('.popover')!.classList.contains('fill')).toBe(false);
		unmount(component!); host.remove();
		render({ fill: true });
		expect(document.body.querySelector('.popover')!.classList.contains('fill')).toBe(true);
	});
	it('takes a width when asked, and tells its owner each time it has placed the card', async () => {
		const onPlace = vi.fn();
		render({ width: '432px', onPlace });
		expect(document.body.querySelector<HTMLElement>('.popover')!.style.width).toBe('432px');
		await vi.waitFor(() => expect(onPlace).toHaveBeenCalled());
		expect(onPlace.mock.calls[0][0]).toBe(document.body.querySelector('.popover'));
		unmount(component!); host.remove();
		render();
		expect(document.body.querySelector<HTMLElement>('.popover')!.style.width).toBe('');
	});
	it('names its dialog when given a label, and leaves it unnamed otherwise', () => {
		render({ ariaLabel: 'Owner and supervisor' });
		expect(document.body.querySelector('.popover')!.getAttribute('aria-label')).toBe('Owner and supervisor');
		unmount(component!); host.remove();
		render();
		expect(document.body.querySelector('.popover')!.hasAttribute('aria-label')).toBe(false);
	});
	it('uses the subtle border token on the elevated surface', () => {
		const source = readFileSync(join(process.cwd(), 'src/lib/components/ui/Popover.svelte'), 'utf8');
		expect(source).toContain('border: 1px solid var(--border-subtle)');
	});

	it('clamps an anchored surface and closes on Escape', async () => {
		const { onClose, restoreFocus } = render({ anchor: anchor(window.innerWidth + 20, window.innerHeight + 20) });
		await Promise.resolve();
		expect(document.body.querySelector('.popover')).not.toBeNull();
		window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
		expect(onClose).toHaveBeenCalledOnce(); expect(restoreFocus).toHaveBeenCalledOnce();
	});
	it('clamps below the top edge when the anchor starts above the viewport', async () => {
		render({ anchor: anchor(8, -5) });
		await vi.waitFor(() => expect(document.body.querySelector<HTMLElement>('.popover')!.style.top).not.toBe('12px'));
		expect(document.body.querySelector<HTMLElement>('.popover')!.style.top).toBe('8px');
	});
	it('end-aligns a bottom surface that would overflow the right edge, and marks itself for the shell layer', async () => {
		const width = 200;
		const original = HTMLElement.prototype.getBoundingClientRect;
		HTMLElement.prototype.getBoundingClientRect = function () {
			return this.classList.contains('popover') ? new DOMRect(0, 0, width, 40) : original.call(this);
		};
		try {
			const right = window.innerWidth - 20;
			host = document.createElement('div'); document.body.appendChild(host);
			component = mount(Popover, { target: host, props: {
				anchor: new DOMRect(right - 10, 8, 10, 10), open: true, onClose: vi.fn(), placement: 'bottom', children: (() => {}) as any,
			} });
			flushSync();
			const surface = document.body.querySelector<HTMLElement>('.popover')!;
			expect(surface.hasAttribute('data-popover')).toBe(true);
			await vi.waitFor(() => expect(surface.style.left).toBe(`${right - width}px`));
		} finally {
			HTMLElement.prototype.getBoundingClientRect = original;
		}
	});
	it('opens a bottom surface above its anchor when there is no room below, instead of covering the anchor', async () => {
		const original = HTMLElement.prototype.getBoundingClientRect;
		HTMLElement.prototype.getBoundingClientRect = function () {
			return this.classList.contains('popover') ? new DOMRect(0, 0, 200, 100) : original.call(this);
		};
		try {
			const top = window.innerHeight - 30;
			host = document.createElement('div'); document.body.appendChild(host);
			component = mount(Popover, { target: host, props: {
				anchor: new DOMRect(40, top, 60, 20), open: true, onClose: vi.fn(), placement: 'bottom', children: (() => {}) as any,
			} });
			flushSync();
			const surface = document.body.querySelector<HTMLElement>('.popover')!;
			await vi.waitFor(() => expect(surface.style.top).toBe(`${top - 100 - 8}px`));
		} finally {
			HTMLElement.prototype.getBoundingClientRect = original;
		}
	});
	describe('pointer placement', () => {
		const original = HTMLElement.prototype.getBoundingClientRect;
		afterEach(() => { HTMLElement.prototype.getBoundingClientRect = original; });
		const cardAt = async (line: DOMRect) => {
			HTMLElement.prototype.getBoundingClientRect = function () { return this.classList.contains('popover') ? new DOMRect(0, 0, 300, 120) : original.call(this); };
			host = document.createElement('div'); document.body.appendChild(host);
			component = mount(Popover, { target: host, props: { anchor: line, open: true, onClose: vi.fn(), placement: 'pointer', children: (() => {}) as any } });
			flushSync();
			const surface = document.body.querySelector<HTMLElement>('.popover')!;
			return surface;
		};
		it('opens just under the clicked line and to the right of the pointer, wherever the line is', async () => {
			// The clicked line sits at the top of the screen: the card follows it up there instead of going to the bottom.
			const surface = await cardAt(new DOMRect(200, 100, 0, 20));
			await vi.waitFor(() => expect([surface.style.left, surface.style.top]).toEqual(['212px', '124px']));
		});
		it('flips to the left of the pointer at the right edge and above the line at the bottom', async () => {
			const x = window.innerWidth - 40, y = window.innerHeight - 40;
			const surface = await cardAt(new DOMRect(x, y, 0, 20));
			await vi.waitFor(() => expect([surface.style.left, surface.style.top]).toEqual([`${x - 12 - 300}px`, `${y - 4 - 120}px`]));
		});
	});
	it('closes on an outside pointerdown', () => {
		const { onClose } = render();
		document.body.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));
		expect(onClose).toHaveBeenCalledOnce();
	});
	describe('a press on the card\'s own text', () => {
		/** What a browser does with a press: focus moves to the nearest focusable element holding the target, else off any element. */
		function press(target: Element) {
			target.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));
			const focusable = target.closest<HTMLElement>('button, input, textarea, select, a[href], [tabindex]');
			if (focusable) focusable.focus(); else (document.activeElement as HTMLElement | null)?.blur();
		}
		const card = createRawSnippet(() => ({ render: () => '<div><p class="card-text">Agreed, ship it.</p><textarea aria-label="Reply"></textarea></div>' }));
		let closeDocument: Mock<() => void>;
		const documentEscape = (event: KeyboardEvent) => { if (event.key === 'Escape' && !event.defaultPrevented) closeDocument(); };
		beforeEach(() => { closeDocument = vi.fn(); window.addEventListener('keydown', documentEscape); });
		afterEach(() => window.removeEventListener('keydown', documentEscape));
		const open = async () => {
			host = document.createElement('div'); document.body.appendChild(host);
			const onClose = vi.fn();
			component = mount(Popover, { target: host, props: { anchor: anchor(), open: true, onClose, takeFocus: false, children: card } });
			flushSync();
			const surface = document.body.querySelector<HTMLElement>('.popover')!;
			await vi.waitFor(() => expect(surface.style.clipPath).toBe(''));
			return { surface, onClose };
		};
		it('puts the focus on the card, so Escape closes the card and not the page beneath it', async () => {
			const { surface, onClose } = await open();
			press(surface.querySelector('.card-text')!);
			expect(document.activeElement).toBe(surface);
			document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
			expect(onClose).toHaveBeenCalledOnce();
			expect(closeDocument).not.toHaveBeenCalled();
		});
		it('moves the focus from a reply field to the card, as a press on text blurs a field, and Escape still closes only the card', async () => {
			const { surface, onClose } = await open();
			surface.querySelector<HTMLTextAreaElement>('textarea')!.focus();
			press(surface.querySelector('.card-text')!);
			expect(document.activeElement).toBe(surface);
			document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
			expect(onClose).toHaveBeenCalledOnce();
			expect(closeDocument).not.toHaveBeenCalled();
		});
		it('shows no focus ring on the card itself', () => {
			const source = readFileSync(join(process.cwd(), 'src/lib/components/ui/Popover.svelte'), 'utf8');
			expect(source).toMatch(/\.popover:focus \{ outline: none; \}/);
		});
	});
	it('repositions on resize and closes when the anchor leaves the viewport', async () => {
		const { onClose } = render({ anchor: anchor(-50, -50) });
		await Promise.resolve();
		window.dispatchEvent(new Event('resize'));
		expect(onClose).toHaveBeenCalled();
	});
	describe('inside a canvas', () => {
		const original = HTMLElement.prototype.getBoundingClientRect;
		afterEach(() => { HTMLElement.prototype.getBoundingClientRect = original; });
		/** A canvas at `canvas` and a 380x170 surface; every other element measures as it would. */
		function measure(canvas: DOMRect) {
			HTMLElement.prototype.getBoundingClientRect = function () {
				if (this.classList.contains('popover')) return new DOMRect(0, 0, 380, 170);
				return this.hasAttribute('data-canvas') ? canvas : original.call(this);
			};
		}
		function mountIn(canvas: DOMRect, anchor: DOMRect | (() => DOMRect | null), onClose = vi.fn()) {
			measure(canvas);
			host = document.createElement('div'); document.body.appendChild(host);
			const bounds = document.createElement('div'); bounds.setAttribute('data-canvas', ''); host.appendChild(bounds);
			component = mount(Popover, { target: host, props: { anchor, bounds, open: true, onClose, children: (() => {}) as any } });
			flushSync();
			return document.body.querySelector<HTMLElement>('.popover')!;
		}
		it('opens beside the anchor and flips below it rather than leaving the canvas', async () => {
			const roomy = mountIn(new DOMRect(500, 0, 900, 700), new DOMRect(520, 100, 20, 20));
			await vi.waitFor(() => expect(roomy.style.left).toBe('548px'));
			expect(roomy.style.top).toBe('100px');
			unmount(component!); host.remove();
			// A canvas too narrow for the card on either side of the anchor: it goes under the anchor, clamped to the canvas.
			const narrow = mountIn(new DOMRect(500, 0, 420, 700), new DOMRect(700, 100, 20, 20));
			await vi.waitFor(() => expect(narrow.style.top).toBe('128px'));
			expect(narrow.style.left).toBe('532px');
		});
		it('sits below an anchor that spans the canvas, never over it', async () => {
			const surface = mountIn(new DOMRect(500, 0, 900, 700), new DOMRect(500, 300, 900, 50));
			await vi.waitFor(() => expect(surface.style.top).toBe('358px'));
			unmount(component!); host.remove();
			// Too low for a card under the anchor: above it.
			const low = mountIn(new DOMRect(500, 0, 900, 700), new DOMRect(500, 600, 900, 50));
			await vi.waitFor(() => expect(low.style.top).toBe('422px'));
		});
		it('uses empty canvas below an avoided image before covering another image tag', async () => {
			measure(new DOMRect(500, 0, 420, 700));
			host = document.createElement('div'); document.body.appendChild(host);
			const bounds = document.createElement('div'); bounds.setAttribute('data-canvas', ''); host.appendChild(bounds);
			component = mount(Popover, { target: host, props: {
				anchor: new DOMRect(700, 260, 20, 20), bounds, avoidRect: () => new DOMRect(560, 100, 300, 400),
				open: true, onClose: vi.fn(), children: (() => {}) as any,
			} });
			flushSync();
			const surface = document.body.querySelector<HTMLElement>('.popover')!;
			await vi.waitFor(() => expect(surface.style.top).toBe('508px'));
		});
		it('never flips onto the pane to the left of the canvas', async () => {
			const surface = mountIn(new DOMRect(500, 0, 520, 700), new DOMRect(900, 100, 20, 20));
			await vi.waitFor(() => expect(surface.style.left).not.toBe('12px'));
			expect(parseFloat(surface.style.left)).toBeGreaterThanOrEqual(508);
			expect(parseFloat(surface.style.left) + 380).toBeLessThanOrEqual(1012);
		});
		it('follows an anchor that moves when a scroller inside the canvas scrolls', async () => {
			let top = 400;
			const surface = mountIn(new DOMRect(500, 0, 900, 700), () => new DOMRect(520, top, 20, 20));
			await vi.waitFor(() => expect(surface.style.top).toBe('400px'));
			top = 150;
			const scroller = host.appendChild(document.createElement('div'));
			scroller.dispatchEvent(new Event('scroll'));
			await vi.waitFor(() => expect(surface.style.top).toBe('150px'));
		});
		it('hides a live anchor that is not drawn, without closing, and shows it again beside its text', async () => {
			let reading: DOMRect | null = new DOMRect(520, 100, 20, 20);
			const onClose = vi.fn();
			const surface = mountIn(new DOMRect(500, 0, 900, 700), () => reading, onClose);
			await vi.waitFor(() => expect(surface.style.top).toBe('100px'));
			reading = null;
			window.dispatchEvent(new Event('scroll'));
			await vi.waitFor(() => expect(surface.style.clipPath).toBe('inset(100%)'));
			expect(surface.inert).toBe(true);
			expect(surface.getAttribute('aria-hidden')).toBe('true');
			expect(onClose).not.toHaveBeenCalled();
			reading = new DOMRect(520, 300, 20, 20);
			window.dispatchEvent(new Event('scroll'));
			await vi.waitFor(() => expect(surface.style.clipPath).toBe(''));
			expect(surface.inert).toBe(false);
			expect(surface.hasAttribute('aria-hidden')).toBe(false);
			expect(surface.style.top).toBe('300px');
		});
		it('hides a live anchor scrolled out of the canvas instead of closing, while a fixed anchor still closes', async () => {
			let reading = new DOMRect(520, 100, 20, 20);
			const onClose = vi.fn();
			const surface = mountIn(new DOMRect(500, 0, 900, 700), () => reading, onClose);
			await vi.waitFor(() => expect(surface.style.top).toBe('100px'));
			reading = new DOMRect(520, 2000, 20, 20);
			window.dispatchEvent(new Event('scroll'));
			await vi.waitFor(() => expect(surface.style.clipPath).toBe('inset(100%)'));
			expect(surface.inert).toBe(true);
			expect(surface.getAttribute('aria-hidden')).toBe('true');
			expect(onClose).not.toHaveBeenCalled();
			reading = new DOMRect(520, 220, 20, 20);
			window.dispatchEvent(new Event('scroll'));
			await vi.waitFor(() => expect(surface.style.clipPath).toBe(''));
			expect(surface.inert).toBe(false);
			expect(surface.hasAttribute('aria-hidden')).toBe(false);
			expect(surface.style.top).toBe('220px');
			unmount(component!); host.remove();
			const fixed = vi.fn();
			mountIn(new DOMRect(500, 0, 900, 700), new DOMRect(520, 2000, 20, 20), fixed);
			await vi.waitFor(() => expect(fixed).toHaveBeenCalled());
		});
		it('leaves a card the person is typing in alone when the document scrolls under it, and still hides it for their own wheel scroll', async () => {
			let reading: DOMRect | null = new DOMRect(520, 100, 20, 20);
			const surface = mountIn(new DOMRect(500, 0, 900, 700), () => reading);
			await vi.waitFor(() => expect(surface.style.top).toBe('100px'));
			const box = surface.appendChild(document.createElement('textarea'));
			box.focus();
			reading = new DOMRect(520, 2000, 20, 20);
			window.dispatchEvent(new Event('scroll'));
			await Promise.resolve();
			expect(surface.inert).toBe(false);
			expect(surface.style.clipPath).toBe('');
			expect(document.activeElement).toBe(box);
			reading = null;
			window.dispatchEvent(new Event('scroll'));
			await Promise.resolve();
			expect(surface.inert).toBe(false);
			expect(document.activeElement).toBe(box);
			// A wheel over the card itself (a long comment) is not a scroll of the document.
			box.dispatchEvent(new Event('wheel', { bubbles: true }));
			reading = new DOMRect(520, 2500, 20, 20);
			window.dispatchEvent(new Event('scroll'));
			await Promise.resolve();
			expect(surface.inert).toBe(false);
			reading = new DOMRect(520, 2000, 20, 20);
			window.dispatchEvent(new Event('wheel'));
			window.dispatchEvent(new Event('scroll'));
			await vi.waitFor(() => expect(surface.style.clipPath).toBe('inset(100%)'));
			expect(surface.inert).toBe(true);
		});
		it('stays hidden when it is placed again before the browser has taken the focus out of it', async () => {
			let reading = new DOMRect(520, 100, 20, 20);
			const surface = mountIn(new DOMRect(500, 0, 900, 700), () => reading);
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
		it('keeps the focused editor visible when a viewport resize moves its anchor out of view', async () => {
			let reading = new DOMRect(520, 100, 20, 20);
			const surface = mountIn(new DOMRect(500, 0, 900, 700), () => reading);
			await vi.waitFor(() => expect(surface.style.top).toBe('100px'));
			const box = surface.appendChild(document.createElement('textarea'));
			box.focus();
			reading = new DOMRect(520, 2000, 20, 20);
			window.dispatchEvent(new Event('resize'));
			await Promise.resolve();
			expect(surface.inert).toBe(false);
			expect(surface.style.clipPath).toBe('');
			expect(document.activeElement).toBe(box);
		});
		it('keeps an anchor-clearing editor in its canvas when the anchor moves out during typing', async () => {
			let reading = new DOMRect(520, 100, 20, 20);
			measure(new DOMRect(500, 0, 520, 700));
			host = document.createElement('div'); document.body.appendChild(host);
			const bounds = document.createElement('div'); bounds.setAttribute('data-canvas', ''); host.appendChild(bounds);
			component = mount(Popover, { target: host, props: { anchor: () => reading, bounds, open: true, onClose: vi.fn(), placement: 'bottom', clearAnchor: true, children: (() => {}) as any } });
			flushSync();
			const surface = document.body.querySelector<HTMLElement>('.popover')!;
			await vi.waitFor(() => expect(surface.style.top).toBe('128px'));
			const box = surface.appendChild(document.createElement('textarea')); box.focus();
			reading = new DOMRect(520, 2000, 20, 20);
			window.dispatchEvent(new Event('scroll'));
			await vi.waitFor(() => {
				expect(parseFloat(surface.style.top)).toBeLessThan(700);
				expect(surface.style.maxHeight).not.toMatch(/, 0px\)$/);
			});
		});
		it('keeps a typing composer its own height when the anchor leaves it less room than it needs', async () => {
			let reading = new DOMRect(520, 150, 20, 20);
			measure(new DOMRect(500, 0, 520, 300));
			host = document.createElement('div'); document.body.appendChild(host);
			const bounds = document.createElement('div'); bounds.setAttribute('data-canvas', ''); host.appendChild(bounds);
			component = mount(Popover, { target: host, props: { anchor: () => reading, bounds, open: true, onClose: vi.fn(), placement: 'bottom', clearAnchor: true, children: (() => {}) as any } });
			flushSync();
			const surface = document.body.querySelector<HTMLElement>('.popover')!;
			// The card is 170 tall and its composer ends 150 into it; the anchor bands are 134 and 114, so clamping to
			// the anchor would cut the card below the composer and push Send out of it.
			const pinned = surface.appendChild(document.createElement('div'));
			pinned.setAttribute('data-reply-composer', '');
			pinned.getBoundingClientRect = () => new DOMRect(0, 0, 300, 150);
			const box = surface.appendChild(document.createElement('textarea')); box.focus();
			window.dispatchEvent(new Event('resize'));
			await vi.waitFor(() => {
				expect(parseFloat(surface.style.maxHeight)).toBeGreaterThanOrEqual(150 + 16);
				expect(parseFloat(surface.style.top) + 170).toBeLessThanOrEqual(300);
			});
			expect(document.activeElement).toBe(box);
		});
		describe('a new comment\'s box, whose field scrolls inside it', () => {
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
		});
		it('still follows a scroll the document caused when focus is on a button in the card, as a jump or step does', async () => {
			let reading: DOMRect | null = new DOMRect(520, 100, 20, 20);
			const surface = mountIn(new DOMRect(500, 0, 900, 700), () => reading);
			await vi.waitFor(() => expect(surface.style.top).toBe('100px'));
			const step = surface.appendChild(document.createElement('button'));
			step.focus();
			reading = new DOMRect(520, 300, 20, 20);
			window.dispatchEvent(new Event('scroll'));
			await vi.waitFor(() => expect(surface.style.top).toBe('300px'));
			reading = new DOMRect(520, 2000, 20, 20);
			window.dispatchEvent(new Event('scroll'));
			await vi.waitFor(() => expect(surface.style.clipPath).toBe('inset(100%)'));
		});
	});

	it('places the surface at once when its anchor is replaced, without a scroll or an edit', async () => {
		const { fromStore, writable } = await import('svelte/store');
		const current = writable<DOMRect | (() => DOMRect | null)>(() => new DOMRect(520, 100, 20, 20));
		const live = fromStore(current);
		host = document.createElement('div'); document.body.appendChild(host);
		component = mount(Popover, { target: host, props: { get anchor() { return live.current; }, open: true, onClose: vi.fn(), children: (() => {}) as any } });
		flushSync();
		const surface = () => document.body.querySelector<HTMLElement>('.popover')!;
		await vi.waitFor(() => expect(surface().style.top).toBe('100px'));
		current.set(new DOMRect(520, 300, 20, 20)); flushSync();
		await vi.waitFor(() => expect(surface().style.top).toBe('300px'));
	});
	it('keeps the card scrolled where it was when it re-measures, so a caret scrolled into view stays in view', async () => {
		render();
		const surface = document.body.querySelector<HTMLElement>('.popover')!;
		await vi.waitFor(() => expect(surface.style.top).not.toBe('12px'));
		// A browser clamps the scroll of a card measured at full height to 0; jsdom has no layout, so do it here.
		let scrollTop = 0;
		Object.defineProperty(surface, 'scrollTop', { configurable: true, get: () => scrollTop, set: (value: number) => { scrollTop = value; } });
		vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) { if (this === surface && this.style.maxHeight === '') scrollTop = 0; return this.getBoundingClientRect().height; });
		scrollTop = 120;
		window.dispatchEvent(new Event(ANCHOR_MOVED));
		expect(scrollTop).toBe(120);
	});
	it('watches content swapped in while it stays open, and re-places the card when that content grows', async () => {
		const watching: Element[] = []; let resized: () => void = () => {};
		vi.stubGlobal('ResizeObserver', class { constructor(callback: () => void) { resized = callback; } observe(el: Element) { watching.push(el); } unobserve(el: Element) { watching.splice(watching.indexOf(el), 1); } disconnect() {} });
		const onPlace = vi.fn();
		render({ onPlace });
		const surface = document.body.querySelector<HTMLElement>('.popover')!;
		const draft = document.createElement('div'); surface.append(draft);
		await vi.waitFor(() => expect(watching).toContain(draft));
		// The draft is replaced by the thread inside the same open card.
		const thread = document.createElement('div'); draft.replaceWith(thread);
		await vi.waitFor(() => expect(watching).toContain(thread));
		expect(watching).not.toContain(draft);
		await vi.waitFor(() => expect(onPlace).toHaveBeenCalled());
		await new Promise((resolve) => setTimeout(resolve, 50)); // let the swap's own placement finish
		const settled = onPlace.mock.calls.length;
		resized();
		await vi.waitFor(() => expect(onPlace.mock.calls.length).toBeGreaterThan(settled));
		vi.unstubAllGlobals();
	});
	it('stays open out of sight and reach while covered, leaving the cover its clicks and Escape', async () => {
		const { fromStore, writable } = await import('svelte/store');
		const cover = writable(false);
		const covered = fromStore(cover);
		const onClose = vi.fn();
		host = document.createElement('div'); document.body.appendChild(host);
		component = mount(Popover, { target: host, props: { anchor: anchor(), open: true, get covered() { return covered.current; }, onClose, children: (() => {}) as any } });
		flushSync();
		const surface = () => document.body.querySelector<HTMLElement>('.popover')!;
		await vi.waitFor(() => expect(surface().inert).toBe(false));
		cover.set(true); flushSync();
		expect(surface().inert).toBe(true);
		expect(surface().style.visibility).toBe('hidden');
		document.body.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true }));
		window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
		expect(onClose).not.toHaveBeenCalled();
		cover.set(false); flushSync();
		await vi.waitFor(() => expect(surface().inert).toBe(false));
		expect(surface().style.visibility).toBe('');
	});
});
