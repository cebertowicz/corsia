import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ArtifactTabStrip from './ArtifactTabStrip.svelte';
import type { ArtifactTab } from '$lib/stores/artifactWorkspace';

const tab = (id: string): ArtifactTab => ({
	kind: 'document', instanceId: id, artifactId: `art-${id}`, path: `/${id}.md`, title: `${id}.md`, threadId: null,
	loadedRevision: 'r1', latestRevision: 'r1', status: 'ready',
});

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let original: PropertyDescriptor | undefined;
const scrollIntoView = vi.fn();

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	original = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollIntoView');
	Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: scrollIntoView });
	scrollIntoView.mockClear();
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
	if (original) Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', original);
	else Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView');
});

describe('ArtifactTabStrip reveal', () => {
	it('reveals the active tab when a tab opens, not when a save replaces the same tabs', async () => {
		const props = $state({ tabs: [tab('a'), tab('b')], activeKey: 'b' as string | null });
		component = mount(ArtifactTabStrip, {
			target: host,
			props: {
				get tabs() { return props.tabs; },
				get activeKey() { return props.activeKey; },
				onSelect: () => {}, onClose: () => {}, onCollapse: () => {},
			},
		});
		flushSync();
		await tick();
		expect(scrollIntoView).toHaveBeenCalledOnce();
		const revealed = scrollIntoView.mock.contexts[0] as HTMLElement;
		expect(revealed.querySelector('[aria-label="Close b.md"]'), 'its close is revealed with it').not.toBeNull();

		scrollIntoView.mockClear();
		props.tabs = props.tabs.map((t) => (t.instanceId === 'b' ? { ...t, loadedRevision: 'r2', latestRevision: 'r2' } : t));
		flushSync();
		await tick();
		expect(scrollIntoView).not.toHaveBeenCalled();

		props.tabs = [...props.tabs, tab('c')];
		props.activeKey = 'c';
		flushSync();
		await tick();
		expect(scrollIntoView).toHaveBeenCalledOnce();
		expect(scrollIntoView, 'a tab picked while the strip is up is scrolled to').toHaveBeenCalledWith(expect.objectContaining({ behavior: 'smooth' }));

		scrollIntoView.mockClear();
		props.tabs = [tab('d'), ...props.tabs];
		flushSync();
		await tick();
		expect(scrollIntoView, 'a tab that arrives before the open one doesn’t slide it').toHaveBeenCalledWith(expect.objectContaining({ behavior: 'auto' }));
	});

	it('reveals the open tab again when the strip or a tab changes size, until the person scrolls it', async () => {
		const realObserver = globalThis.ResizeObserver;
		let resized = (_target: Element) => {};
		const watched = new Set<Element>();
		globalThis.ResizeObserver = class {
			constructor(run: ResizeObserverCallback) { resized = (target) => run([{ target } as ResizeObserverEntry], this as unknown as ResizeObserver); }
			observe(target: Element) { watched.add(target); } unobserve() {} disconnect() {}
		} as unknown as typeof ResizeObserver;
		try {
			component = mount(ArtifactTabStrip, {
				target: host, props: { tabs: [tab('a'), tab('b')], activeKey: 'b', onSelect: () => {}, onClose: () => {} },
			});
			flushSync();
			await tick();
			scrollIntoView.mockClear();
			const strip = host.querySelector('[role="tablist"]')!;

			resized(strip);
			expect(scrollIntoView, 'the row was laid out again, so the open tab moved').toHaveBeenCalledOnce();
			expect(scrollIntoView).toHaveBeenCalledWith(expect.objectContaining({ behavior: 'auto' }));
			expect((scrollIntoView.mock.contexts[0] as HTMLElement).querySelector('[aria-label="Close b.md"]')).not.toBeNull();

			const wraps = [...host.querySelectorAll('.tab-wrap')];
			expect(wraps.every((wrap) => watched.has(wrap)), 'every tab is watched').toBe(true);
			scrollIntoView.mockClear();
			resized(wraps[0]);
			expect(scrollIntoView, 'a tab before it widened, so the open tab moved').toHaveBeenCalledOnce();
			expect(scrollIntoView, 'the strip was placed at once, so its correction is too').toHaveBeenCalledWith(expect.objectContaining({ behavior: 'auto' }));

			host.querySelector<HTMLElement>('[data-tab-id="a"]')!.dispatchEvent(new FocusEvent('focus'));
			scrollIntoView.mockClear();
			resized(wraps[0]);
			expect(scrollIntoView, 'a scroll under way is corrected without a jump').toHaveBeenCalledWith(expect.objectContaining({ behavior: 'smooth' }));

			for (const own of [new WheelEvent('wheel', { deltaY: -40, bubbles: true }), new WheelEvent('wheel', { deltaX: -40, bubbles: true }), new Event('pointerdown', { bubbles: true })]) {
				resized(strip);
				scrollIntoView.mockClear();
				host.querySelector('.tab')!.dispatchEvent(own);
				for (const changed of [strip, wraps[0]]) resized(changed);
				expect(scrollIntoView, `${own.type}: their place in the strip is kept`).not.toHaveBeenCalled();
				host.querySelector<HTMLElement>('[data-tab-id="b"]')!.dispatchEvent(new FocusEvent('focus'));
			}
		} finally {
			globalThis.ResizeObserver = realObserver;
		}
	});
});
