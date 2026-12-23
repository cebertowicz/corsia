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
	});

	it('reveals the open tab again when the strip changes size, until the person scrolls it', async () => {
		const realObserver = globalThis.ResizeObserver;
		let resized = () => {};
		globalThis.ResizeObserver = class {
			constructor(run: () => void) { resized = run; }
			observe() {} unobserve() {} disconnect() {}
		} as unknown as typeof ResizeObserver;
		try {
			component = mount(ArtifactTabStrip, {
				target: host, props: { tabs: [tab('a'), tab('b')], activeKey: 'b', onSelect: () => {}, onClose: () => {} },
			});
			flushSync();
			await tick();
			scrollIntoView.mockClear();

			resized();
			expect(scrollIntoView, 'the row was laid out again, so the open tab moved').toHaveBeenCalledOnce();
			expect(scrollIntoView).toHaveBeenCalledWith(expect.objectContaining({ behavior: 'auto' }));
			expect((scrollIntoView.mock.contexts[0] as HTMLElement).querySelector('[aria-label="Close b.md"]')).not.toBeNull();

			for (const own of [new WheelEvent('wheel', { deltaY: -40, bubbles: true }), new WheelEvent('wheel', { deltaX: -40, bubbles: true }), new Event('pointerdown', { bubbles: true })]) {
				resized();
				scrollIntoView.mockClear();
				host.querySelector('.tab')!.dispatchEvent(own);
				resized();
				expect(scrollIntoView, `${own.type}: their place in the strip is kept`).not.toHaveBeenCalled();
				host.querySelector<HTMLElement>('[data-tab-id="b"]')!.dispatchEvent(new FocusEvent('focus'));
			}
		} finally {
			globalThis.ResizeObserver = realObserver;
		}
	});
});
