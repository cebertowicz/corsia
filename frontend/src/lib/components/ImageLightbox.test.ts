import { readFileSync } from 'node:fs';
import { createRawSnippet, flushSync, mount, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const viewport = vi.hoisted(() => ({
	mobile: null as unknown as import('svelte/store').Writable<boolean>,
	reduced: null as unknown as import('svelte/store').Writable<boolean>,
}));
vi.mock('$lib/stores/viewport', async () => {
	const { writable: make } = await import('svelte/store');
	viewport.mobile = make(false);
	viewport.reduced = make(false);
	return { isMobile: viewport.mobile, prefersReducedMotion: viewport.reduced };
});

import ImageLightbox from './ImageLightbox.svelte';
import ImageLightboxTestHost from './ImageLightboxTestHost.test.svelte';

// The image is 1000 x 500 in a 548 x 400 viewport: Fit is 0.5 (500 of room over 1000).
const NATURAL = { width: 1000, height: 500 };
const imageLightboxSource = readFileSync('src/lib/components/ImageLightbox.svelte', 'utf8');
let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let realRO: typeof ResizeObserver;
const sizes = { width: 548, height: 400 };

function define(name: string, get: () => number) {
	Object.defineProperty(HTMLElement.prototype, name, { configurable: true, get });
}
const settle = async () => { for (let i = 0; i < 8; i++) { await Promise.resolve(); flushSync(); } };

function render(props: Record<string, unknown> = {}) {
	component = mount(ImageLightbox, { target: host, props: { src: '/api/files/content?path=%2Fws%2Fa.png', alt: 'Mock screen', ...props } });
	flushSync();
	return host.querySelector<HTMLImageElement>('.pad img')!;
}
async function loaded(props: Record<string, unknown> = {}) {
	const img = render(props);
	Object.defineProperty(img, 'naturalWidth', { configurable: true, value: NATURAL.width });
	Object.defineProperty(img, 'naturalHeight', { configurable: true, value: NATURAL.height });
	img.dispatchEvent(new Event('load'));
	await settle();
	return img;
}
const button = (name: string | RegExp) => [...host.querySelectorAll<HTMLButtonElement>('button')].find((b) => (b.getAttribute('aria-label') ?? b.textContent ?? '').match(name))!;
const width = (img: HTMLImageElement) => Number.parseFloat((img.closest('.frame') as HTMLElement).style.width);

beforeEach(() => {
	realRO = globalThis.ResizeObserver;
	globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver;
	define('clientWidth', () => sizes.width);
	define('clientHeight', () => sizes.height);
	viewport.mobile.set(false);
	host = document.createElement('div');
	document.body.appendChild(host);
});
afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
	globalThis.ResizeObserver = realRO;
	delete (HTMLElement.prototype as unknown as Record<string, unknown>).clientWidth;
	delete (HTMLElement.prototype as unknown as Record<string, unknown>).clientHeight;
	vi.unstubAllGlobals();
});

describe('ImageLightbox', () => {
	it('shows the image at Fit with a margin once it has loaded, and never above its own size', async () => {
		const img = await loaded();
		expect(width(img)).toBeCloseTo(500);
		expect(button('Fit').getAttribute('aria-pressed')).toBe('true');
		expect(host.querySelector('.level')!.textContent).toBe('50%');
	});

	it('opens an image with a readable scale there when it does not fit, with Fit one press away', async () => {
		const img = await loaded({ readableScale: 0.75 });
		expect(width(img)).toBeCloseTo(750);
		expect(button('Fit').getAttribute('aria-pressed')).toBe('false');
		button('Fit').click();
		await settle();
		expect(width(img)).toBeCloseTo(500);
		expect(button('Fit').getAttribute('aria-pressed')).toBe('true');
	});

	it('opens at Fit when the image already fits at its readable scale', async () => {
		expect(width(await loaded({ readableScale: 0.4 }))).toBeCloseTo(500);
		expect(button('Fit').getAttribute('aria-pressed')).toBe('true');
	});

	it('marks Fit whenever the shown scale is Fit: at a near-Fit snap, and after the window outgrows a kept zoom', async () => {
		// Within a point of Fit the readable scale snaps to Fit.
		expect(width(await loaded({ readableScale: 0.505 }))).toBeCloseTo(500);
		expect(button('Fit').getAttribute('aria-pressed')).toBe('true');
		unmount(component!);
		component = null;
		host.replaceChildren();

		// A kept zoom of 75% in a viewport where Fit is 50%; the viewport then shrinks to where Fit is 80%, so the shown scale clamps to Fit.
		const observers: Array<() => void> = [];
		globalThis.ResizeObserver = class { constructor(callback: () => void) { observers.push(callback); } observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver;
		const img = await loaded({ readableScale: 0.75 });
		expect(width(img)).toBeCloseTo(750);
		expect(button('Fit').getAttribute('aria-pressed')).toBe('false');
		sizes.width = 848;
		sizes.height = 448;
		for (const notify of observers) notify();
		await settle();
		expect(host.querySelector('.level')!.textContent).toBe('80%');
		expect(button('Zoom out').disabled).toBe(true);
		expect(button('Fit').getAttribute('aria-pressed')).toBe('true');
		sizes.width = 548;
		sizes.height = 400;
	});

	it('keeps a saved camera hidden until its scale and offsets are both restored', async () => {
		const img = render({ place: { scale: 1, scrollLeft: 123, scrollTop: 45 } });
		Object.defineProperty(img, 'naturalWidth', { configurable: true, value: NATURAL.width });
		Object.defineProperty(img, 'naturalHeight', { configurable: true, value: NATURAL.height });
		img.dispatchEvent(new Event('load'));
		flushSync();
		expect(host.querySelector('.viewport')!.classList).toContain('pending');
		await settle();
		const viewportEl = host.querySelector<HTMLElement>('.viewport')!;
		expect(viewportEl.classList).not.toContain('pending');
		expect(width(img)).toBe(1000);
		expect([viewportEl.scrollLeft, viewportEl.scrollTop]).toEqual([123, 45]);
	});

	it('never enlarges an image that fits at its own size', async () => {
		sizes.width = 4000; sizes.height = 4000;
		const img = await loaded();
		expect(width(img)).toBe(1000);
		expect(button('Zoom out').disabled).toBe(true);
		sizes.width = 548; sizes.height = 400;
	});

	it('draws the bar with Back, Fit, 100%, minus, the level and plus on a desktop', async () => {
		await loaded({ onBack: () => {}, docName: 'walkthrough.md' });
		expect(button('Back to walkthrough.md')).toBeDefined();
		for (const name of ['Fit', '100%', 'Zoom out', 'Zoom in']) expect(button(name), name).toBeDefined();
	});

	it('keeps the canvas ring keyboard-only', async () => {
		await loaded();
		const canvas = host.querySelector<HTMLElement>('.viewport')!;
		expect(document.activeElement).not.toBe(canvas);
		expect(imageLightboxSource).toMatch(/\.viewport:focus-visible[^}]*outline/);
		expect(imageLightboxSource).not.toMatch(/\.viewport\s*\{[^}]*outline/);
		canvas.focus();
		expect(document.activeElement).toBe(canvas);
	});

	it('zooms to 100% and steps in and out, and Fit returns to the fitted size', async () => {
		const img = await loaded();
		button('100%').click();
		await settle();
		expect(width(img)).toBeCloseTo(1000);
		expect(button('100%').getAttribute('aria-pressed')).toBe('true');
		expect(button('Fit').getAttribute('aria-pressed')).toBe('false');

		button('Zoom in').click();
		await settle();
		expect(width(img)).toBeCloseTo(1250);
		button('Zoom out').click();
		await settle();
		expect(width(img)).toBeCloseTo(1000);

		button('Fit').click();
		await settle();
		expect(width(img)).toBeCloseTo(500);
		expect(button('Zoom out').disabled).toBe(true);
	});

	it.each([
		['offsetHeight', true],
		['offsetWidth', false],
	] as const)('keeps its place under an arriving notice only while it can pan up and down (%s)', async (side, holds) => {
		const drawn = () => host.querySelector<HTMLElement>('.pad .frame')?.style;
		define(side, () => side === 'offsetWidth'
			? Math.max(sizes.width, Number.parseFloat(drawn()?.width ?? '') || 0)
			: Math.max(sizes.height, Number.parseFloat(drawn()?.height ?? '') || 0));
		try {
			await loaded();
			const pan = host.querySelector('.viewport')!;
			expect(pan.hasAttribute('data-notice-scroll')).toBe(false);
			button('100%').click();
			await settle();
			expect(pan.classList.contains('pannable')).toBe(true);
			expect(pan.hasAttribute('data-notice-scroll')).toBe(holds);
			button('Fit').click();
			await settle();
			expect(pan.hasAttribute('data-notice-scroll')).toBe(false);
		} finally {
			delete (HTMLElement.prototype as unknown as Record<string, unknown>)[side];
		}
	});

	it('resizes the image with no transition, so Reduce Motion cannot leave the pan measured at the last zoom', () => {
		// app.css gives every element a 0.01ms transition under Reduce Motion; jsdom lays nothing out, so this reads the rules.
		for (const part of ['pad', 'frame']) expect(imageLightboxSource, part).toMatch(new RegExp(`\\n\\t\\.${part} \\{[^}]*transition-property: none;`));
	});

	it('does not count a comment tag still on its way from the last zoom as image to pan', async () => {
		// Zooming back to Fit: the image already fits its pane, while the tag still hangs where the larger image put it.
		define('scrollHeight', () => 900);
		define('offsetHeight', () => sizes.height);
		try {
			await loaded();
			const pan = host.querySelector('.viewport')!;
			expect(pan.classList.contains('pannable')).toBe(false);
			expect(pan.hasAttribute('data-notice-scroll')).toBe(false);
		} finally {
			for (const name of ['scrollHeight', 'offsetHeight']) delete (HTMLElement.prototype as unknown as Record<string, unknown>)[name];
		}
	});

	it('does not hold a notice’s space when only that space makes the image taller than its pane', async () => {
		define('offsetHeight', () => Math.max(sizes.height, Number.parseFloat(host.querySelector<HTMLElement>('.pad .frame')?.style.height ?? '') || 0));
		// At 100% the image is 500 tall: 40 more than this pane has with a 70px notice, 30 less than it has without one.
		const before = sizes.height;
		sizes.height = 460;
		try {
			await loaded();
			const pan = host.querySelector<HTMLElement>('.viewport')!;
			// The shell sets it and the viewer inherits it; jsdom doesn't inherit custom properties.
			pan.style.setProperty('--status-reading-height', '70px');
			button('100%').click();
			await settle();
			expect(pan.classList.contains('pannable')).toBe(true);
			expect(pan.hasAttribute('data-notice-scroll')).toBe(false);
		} finally {
			sizes.height = before;
			delete (HTMLElement.prototype as unknown as Record<string, unknown>).offsetHeight;
		}
	});

	it('stops at 8x', async () => {
		const img = await loaded();
		for (let i = 0; i < 20; i++) { button('Zoom in').click(); await settle(); }
		expect(width(img)).toBeCloseTo(8000);
		expect(button('Zoom in').disabled).toBe(true);
	});

	it('zooms on Cmd-scroll and on a trackpad pinch, and leaves a plain scroll to the browser', async () => {
		await loaded();
		const region = host.querySelector<HTMLElement>('.viewport')!;
		const img = host.querySelector<HTMLImageElement>('.pad img')!;
		const plain = new WheelEvent('wheel', { deltaY: -40, bubbles: true, cancelable: true });
		region.dispatchEvent(plain);
		expect(plain.defaultPrevented).toBe(false);
		expect(width(img)).toBeCloseTo(500);

		const meta = new WheelEvent('wheel', { deltaY: -40, metaKey: true, bubbles: true, cancelable: true });
		region.dispatchEvent(meta);
		expect(meta.defaultPrevented).toBe(true);
		expect(width(img)).toBeGreaterThan(500);
		const afterMeta = width(img);

		region.dispatchEvent(new WheelEvent('wheel', { deltaY: -10, ctrlKey: true, bubbles: true, cancelable: true }));
		expect(width(img)).toBeGreaterThan(afterMeta);
	});

	it('zooms on the keyboard from the focused image, but not with a browser-zoom chord', async () => {
		const img = await loaded();
		const region = host.querySelector<HTMLElement>('.viewport')!;
		const press = (key: string, init: KeyboardEventInit = {}) => region.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true, ...init }));
		press('1');
		await settle();
		expect(width(img)).toBeCloseTo(1000);
		press('=', { metaKey: true });
		await settle();
		expect(width(img)).toBeCloseTo(1000);
		press('0');
		await settle();
		expect(width(img)).toBeCloseTo(500);
	});

	it('goes Back from its button and on Escape, once, and Escape means nothing without a Back', async () => {
		const back = vi.fn();
		await loaded({ onBack: back, docName: 'doc.md' });
		button('Back to doc.md').click();
		expect(back).toHaveBeenCalledTimes(1);
		const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
		window.dispatchEvent(esc);
		expect(back).toHaveBeenCalledTimes(2);
		expect(esc.defaultPrevented).toBe(true);

		const claimed = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
		claimed.preventDefault();
		window.dispatchEvent(claimed);
		expect(back).toHaveBeenCalledTimes(2);

	});

	it('has no Back and ignores Escape when it is not opened from a document', async () => {
		await loaded();
		const esc = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
		window.dispatchEvent(esc);
		expect(esc.defaultPrevented).toBe(false);
		expect(host.querySelector('.back')).toBeNull();
	});

	it('offers only Back and Fit on a phone', async () => {
		viewport.mobile.set(true);
		await loaded({ onBack: () => {}, docName: 'walkthrough.md' });
		const labels = [...host.querySelectorAll('button')].map((b) => b.getAttribute('aria-label') ?? b.textContent?.trim());
		expect(labels).toEqual(['Back to walkthrough.md', 'Fit']);
		// The bar's own width picks the label (a container query jsdom does not lay out): the short label is there for a narrow bar.
		expect(host.querySelector('.back-word')!.textContent).toBe('Back');
		expect(host.querySelector('.back-text')!.textContent).toBe('Back to walkthrough.md');
	});

	it('labels Back with the word alone when it does not come from a named document', async () => {
		await loaded({ onBack: () => {} });
		expect(host.querySelector('.back-text')).toBeNull();
		expect(host.querySelector('.back-word.only')!.textContent).toBe('Back');
		expect(button('Back')).toBeDefined();
	});

	it('leaves room in the bar for another action, drawn before the zoom controls', async () => {
		const seam = createRawSnippet(() => ({ render: () => '<button type="button">Seam</button>' }));
		await loaded({ barActions: seam });
		const labels = [...host.querySelectorAll('.bar button')].map((b) => b.textContent?.trim());
		expect(labels[0]).toBe('Seam');
		expect(labels).toContain('Fit');
	});

	it('draws an overlay inside a frame of exactly the image\'s size, once the image has loaded, with the scale', async () => {
		const layer = createRawSnippet<[{ scale: number }]>((args) => ({ render: () => `<i class="layer">${args().scale}</i>` }));
		const img = render({ overlay: layer });
		expect(host.querySelector('.layer')).toBeNull();
		Object.defineProperty(img, 'naturalWidth', { configurable: true, value: NATURAL.width });
		Object.defineProperty(img, 'naturalHeight', { configurable: true, value: NATURAL.height });
		img.dispatchEvent(new Event('load'));
		await settle();

		const frame = host.querySelector<HTMLElement>('.frame')!;
		expect(frame.contains(host.querySelector('.layer'))).toBe(true);
		expect(host.querySelector('.layer')!.textContent).toBe('0.5');
		expect([frame.style.width, frame.style.height]).toEqual(['500px', '250px']);
		button('100%').click();
		await settle();
		expect([frame.style.width, frame.style.height]).toEqual(['1000px', '500px']);
	});

	it('glides a fraction of the image to the centre of the viewport on request, and stays put when nothing is loaded', async () => {
		let api: { revealFraction: (x: number, y: number) => void } | undefined;
		component = mount(ImageLightbox, { target: host, props: { src: '/a.png', alt: 'a' } });
		api = component as unknown as typeof api;
		flushSync();
		const region = host.querySelector<HTMLElement>('.viewport')!;
		const scrollTo = vi.fn();
		region.scrollTo = scrollTo as unknown as typeof region.scrollTo;
		api!.revealFraction(0.5, 0.5);
		expect(scrollTo).not.toHaveBeenCalled();

		const img = host.querySelector<HTMLImageElement>('.pad img')!;
		Object.defineProperty(img, 'naturalWidth', { configurable: true, value: NATURAL.width });
		Object.defineProperty(img, 'naturalHeight', { configurable: true, value: NATURAL.height });
		img.dispatchEvent(new Event('load'));
		await settle();
		// The viewport spans x 0..548 and y 0..400; the image is drawn from x -300, y -100 at 1000 x 500.
		vi.spyOn(region, 'getBoundingClientRect').mockReturnValue({ left: 0, top: 0, width: 548, height: 400, right: 548, bottom: 400, x: 0, y: 0, toJSON() {} } as DOMRect);
		vi.spyOn(img, 'getBoundingClientRect').mockReturnValue({ left: -300, top: -100, width: 1000, height: 500, right: 700, bottom: 400, x: -300, y: -100, toJSON() {} } as DOMRect);
		api!.revealFraction(0.9, 2);
		// 0.9 of the width is at x 600, to be centred at 274; the vertical fraction clamps to the bottom edge, y 400 to 200.
		expect(scrollTo).toHaveBeenLastCalledWith({ left: expect.closeTo(326), top: expect.closeTo(200), behavior: 'smooth' });
		// Reduced motion moves there at once.
		viewport.reduced.set(true);
		api!.revealFraction(0.9, 2);
		expect(scrollTo).toHaveBeenLastCalledWith(expect.objectContaining({ behavior: 'auto' }));
		viewport.reduced.set(false);
	});

	it('centres a revealed place above the covering sheet', async () => {
		component = mount(ImageLightbox, { target: host, props: { src: '/a.png', alt: 'a', visibleBottom: () => 200 } });
		flushSync();
		const region = host.querySelector<HTMLElement>('.viewport')!;
		const scrollTo = vi.fn();
		region.scrollTo = scrollTo as unknown as typeof region.scrollTo;
		const img = host.querySelector<HTMLImageElement>('.pad img')!;
		Object.defineProperty(img, 'naturalWidth', { configurable: true, value: NATURAL.width });
		Object.defineProperty(img, 'naturalHeight', { configurable: true, value: NATURAL.height });
		img.dispatchEvent(new Event('load'));
		await settle();
		vi.spyOn(region, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 548, 400));
		vi.spyOn(img, 'getBoundingClientRect').mockReturnValue(new DOMRect(-300, -100, 1000, 500));
		(component as unknown as { revealFraction: (x: number, y: number) => void }).revealFraction(0.5, 0.5);
		expect(scrollTo).toHaveBeenLastCalledWith(expect.objectContaining({ top: 50 }));
		expect(host.querySelector<HTMLElement>('.pad')!.style.getPropertyValue('--covered-height')).toBe('200px');
	});

	it('keeps a revealed place centred while the viewport settles, until the reader touches the image', async () => {
		// The pane a viewer opens in may still be growing: a centre set at the first size is not the centre at the last.
		let resized: () => void = () => {};
		globalThis.ResizeObserver = class { constructor(callback: () => void) { resized = callback; } observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver;
		component = mount(ImageLightbox, { target: host, props: { src: '/a.png', alt: 'a' } });
		flushSync();
		const region = host.querySelector<HTMLElement>('.viewport')!;
		const scrollTo = vi.fn();
		region.scrollTo = scrollTo as unknown as typeof region.scrollTo;
		const img = host.querySelector<HTMLImageElement>('.pad img')!;
		Object.defineProperty(img, 'naturalWidth', { configurable: true, value: NATURAL.width });
		Object.defineProperty(img, 'naturalHeight', { configurable: true, value: NATURAL.height });
		img.dispatchEvent(new Event('load'));
		await settle();
		vi.spyOn(region, 'getBoundingClientRect').mockReturnValue({ left: 0, top: 0, width: 548, height: 400, right: 548, bottom: 400, x: 0, y: 0, toJSON() {} } as DOMRect);
		vi.spyOn(img, 'getBoundingClientRect').mockReturnValue({ left: -300, top: -100, width: 1000, height: 500, right: 700, bottom: 400, x: -300, y: -100, toJSON() {} } as DOMRect);
		(component as unknown as { revealFraction: (x: number, y: number) => void }).revealFraction(0.5, 0.5);
		expect(scrollTo).toHaveBeenCalledTimes(1);
		expect(scrollTo).toHaveBeenLastCalledWith(expect.objectContaining({ behavior: 'smooth' }));
		// The viewport changes size: the same place is centred again, at once.
		resized();
		expect(scrollTo).toHaveBeenCalledTimes(2);
		expect(scrollTo).toHaveBeenLastCalledWith(expect.objectContaining({ behavior: 'auto' }));
		// The reader takes hold of the image: it stays where they put it.
		region.setPointerCapture = vi.fn();
		region.dispatchEvent(new Event('pointerdown', { bubbles: true }));
		resized();
		expect(scrollTo).toHaveBeenCalledTimes(2);
	});

	it('leaves a revealed box alone on growth and corrects it when a shrink clips its margin', async () => {
		let resized: () => void = () => {};
		globalThis.ResizeObserver = class { constructor(callback: () => void) { resized = callback; } observe() {} disconnect() {} } as unknown as typeof ResizeObserver;
		component = mount(ImageLightbox, { target: host, props: { src: '/a.png', alt: 'a', readableScale: 1 } });
		flushSync();
		const region = host.querySelector<HTMLElement>('.viewport')!;
		const scrollTo = vi.fn();
		region.scrollTo = scrollTo as unknown as typeof region.scrollTo;
		const img = host.querySelector<HTMLImageElement>('.pad img')!;
		Object.defineProperty(img, 'naturalWidth', { configurable: true, value: NATURAL.width });
		Object.defineProperty(img, 'naturalHeight', { configurable: true, value: NATURAL.height });
		img.dispatchEvent(new Event('load'));
		await settle();
		let view = new DOMRect(0, 0, 548, 400);
		vi.spyOn(region, 'getBoundingClientRect').mockImplementation(() => view);
		vi.spyOn(img, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 1000, 500));
		(component as unknown as { revealRegion: (x: number, y: number, w: number, h: number) => void }).revealRegion(0.1, 0.1, 0.2, 0.2);
		expect(scrollTo).toHaveBeenCalledTimes(1);
		view = new DOMRect(0, 0, 600, 450);
		resized();
		expect(scrollTo).toHaveBeenCalledTimes(1);
		view = new DOMRect(0, 0, 250, 150);
		resized();
		expect(scrollTo).toHaveBeenCalledTimes(2);
	});

	it('keeps opening zoom when the subject fits and zooms out to fit the whole subject when it does not', async () => {
		const img = await loaded({ readableScale: 1 });
		const view = host.querySelector<HTMLElement>('.viewport')!;
		const scrollTo = vi.fn();
		view.scrollTo = scrollTo as unknown as typeof view.scrollTo;
		vi.spyOn(view, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 548, 400));
		vi.spyOn(img, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 1000, 500));
		const reveal = (component as unknown as { revealRegion: (x: number, y: number, w: number, h: number, subject: { x: number; y: number; w: number; h: number }) => void }).revealRegion;
		reveal(0.4, 0.2, 0.05, 0.1, { x: 0.2, y: 0.2, w: 0.3, h: 0.1 });
		expect(scrollTo).toHaveBeenLastCalledWith(expect.objectContaining({ left: 76, behavior: 'auto' }));
		expect(width(img)).toBeCloseTo(1000);
		reveal(0.4, 0.2, 0.05, 0.1, { x: 0.05, y: 0.2, w: 0.85, h: 0.1 });
		expect(width(img)).toBeCloseTo(522 / 0.85);
		expect(scrollTo).toHaveBeenLastCalledWith(expect.objectContaining({ left: 201, behavior: 'auto' }));
	});

	it('ignores a delayed failure detail after the source changes', async () => {
		let finish: (value: { status: number; body: null }) => void;
		vi.stubGlobal('fetch', vi.fn(() => new Promise((resolve) => { finish = resolve; })));
		component = mount(ImageLightboxTestHost, { target: host });
		flushSync();
		host.querySelector<HTMLImageElement>('.pad img')!.dispatchEvent(new Event('error'));
		await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
		(component as unknown as { setSource: (src: string) => void }).setSource('/second.png');
		await settle();
		finish!({ status: 404, body: null });
		await settle();
		expect(host.querySelector('.load-error')).toBeNull();
		expect(host.querySelector<HTMLImageElement>('.pad img')?.getAttribute('src')).toBe('/second.png');
	});

	it('ignores a delayed failure detail after retrying the same source', async () => {
		let finish: (value: { status: number; body: null }) => void;
		vi.stubGlobal('fetch', vi.fn(() => new Promise((resolve) => { finish = resolve; })));
		const failed = render();
		failed.dispatchEvent(new Event('error'));
		await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
		button('Retry').click();
		await settle();

		const retried = host.querySelector<HTMLImageElement>('.pad img')!;
		Object.defineProperty(retried, 'naturalWidth', { configurable: true, value: NATURAL.width });
		Object.defineProperty(retried, 'naturalHeight', { configurable: true, value: NATURAL.height });
		retried.dispatchEvent(new Event('load'));
		await settle();
		finish!({ status: 404, body: null });
		await settle();

		expect(host.querySelector('.load-error')).toBeNull();
		expect(host.querySelector<HTMLImageElement>('.pad img')).toBe(retried);
	});

	it('shows why an image did not load, with a way to try again, and the bar stays', async () => {
		vi.stubGlobal('fetch', vi.fn(async () => ({ status: 404, body: null })));
		const failed = vi.fn();
		const img = render({ onBack: () => {}, docName: 'doc.md', onFailed: failed });
		img.dispatchEvent(new Event('error'));
		await vi.waitFor(() => expect(host.querySelector('.load-error code')?.textContent).toBe('Mock screen · Image not found'));
		expect(failed).toHaveBeenCalled();
		expect(host.querySelector('.load-error')!.getAttribute('role')).toBe('alert');
		expect(button('Back to doc.md')).toBeDefined();
		expect(host.querySelector('.pad img')).toBeNull();

		button('Retry').click();
		await settle();
		expect(host.querySelector('.pad img')).not.toBeNull();
		expect(host.querySelector('.load-error')).toBeNull();
	});

	it('hands the retry to the host when it has its own reload', async () => {
		vi.stubGlobal('fetch', vi.fn(async () => ({ status: 500, body: null })));
		const retry = vi.fn();
		render({ onRetry: retry });
		host.querySelector('.pad img')!.dispatchEvent(new Event('error'));
		await vi.waitFor(() => expect(host.querySelector('.load-error')).not.toBeNull());
		expect(host.querySelector('.load-error code')).toBeNull();
		button('Retry').click();
		expect(retry).toHaveBeenCalledTimes(1);
	});

	it('draws a pending image hidden behind a load bar until it has loaded', async () => {
		render();
		expect(host.querySelector('.loadbar')).not.toBeNull();
		expect(host.querySelector('.viewport')!.classList.contains('pending')).toBe(true);
		const img = host.querySelector<HTMLImageElement>('.pad img')!;
		Object.defineProperty(img, 'naturalWidth', { configurable: true, value: 10 });
		Object.defineProperty(img, 'naturalHeight', { configurable: true, value: 10 });
		img.dispatchEvent(new Event('load'));
		await settle();
		expect(host.querySelector('.loadbar')).toBeNull();
		expect(host.querySelector('.viewport')!.classList.contains('pending')).toBe(false);
	});
});
