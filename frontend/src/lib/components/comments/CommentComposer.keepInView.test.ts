import { flushSync, mount, unmount } from 'svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import CommentComposer from './CommentComposer.svelte';

afterEach(() => {
	vi.unstubAllGlobals();
	document.body.replaceChildren();
});

/** Focuses a composer drawn in the transcript, shortens the viewport under it, and returns how far the transcript moved. */
async function movedInTranscript(keepActionsVisible: boolean): Promise<number> {
	const viewport = Object.assign(new EventTarget(), { height: 800, offsetTop: 0 });
	vi.stubGlobal('visualViewport', viewport);
	vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => { callback(0); return 1; });
	vi.stubGlobal('cancelAnimationFrame', () => {});
	vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
	const transcript = document.body.appendChild(document.createElement('div'));
	transcript.setAttribute('data-reading-scroller', '');
	transcript.style.overflowY = 'auto';
	transcript.getBoundingClientRect = () => ({ top: 0, bottom: 800 }) as DOMRect;
	// jsdom lays nothing out, so the scroll offset is held here.
	let scrolled = 0;
	Object.defineProperty(transcript, 'scrollTop', { get: () => scrolled, set: (value: number) => { scrolled = value; } });
	const component = mount(CommentComposer, { target: transcript, props: { quote: 'a line', keepActionsVisible, onSubmit: async () => {}, onCancel: () => {} } });
	flushSync();
	const field = transcript.querySelector('textarea')!;
	field.getBoundingClientRect = () => ({ top: 660, bottom: 700, height: 40 }) as DOMRect;
	field.focus();
	flushSync();
	await Promise.resolve();
	transcript.scrollTop = 0;
	viewport.height = 400;
	viewport.dispatchEvent(new Event('resize'));
	const moved = transcript.scrollTop;
	unmount(component);
	return moved;
}

describe('CommentComposer keeping its field in view', () => {
	it('leaves the transcript where the person is reading when the viewport gets shorter', async () => {
		expect(await movedInTranscript(false)).toBe(0);
	});

	it('moves its scroller only where its actions are asked to stay visible', async () => {
		expect(await movedInTranscript(true)).toBe(300);
	});
});
