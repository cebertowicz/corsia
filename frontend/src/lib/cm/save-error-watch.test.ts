import { EditorState } from '@codemirror/state';
import { EditorView } from '@codemirror/view';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { watchSaveError } from './save-error-watch';

const rect = (top: number, bottom: number) => ({ top, bottom, left: 0, right: 400, width: 400, height: bottom - top, x: 0, y: top, toJSON: () => ({}) }) as DOMRect;

function setup(reviewBarHeight = 0) {
	const root = document.body.appendChild(document.createElement('div'));
	root.getBoundingClientRect = () => rect(100, 500);
	const view = new EditorView({ state: EditorState.create({ doc: 'hello' }), parent: root });
	view.scrollDOM.style.overflowY = 'auto';
	view.scrollDOM.getBoundingClientRect = () => rect(100, 500);
	let caret = rect(390, 410);
	vi.spyOn(view, 'coordsAtPos').mockImplementation(() => caret);
	vi.spyOn(view, 'requestMeasure').mockImplementation((request) => {
		if (request) request.write?.(request.read(view), view);
	});
	view.focus();
	const watch = watchSaveError(root, () => view, () => reviewBarHeight);
	const notice = document.createElement('div');
	notice.getBoundingClientRect = () => rect(400, 440);
	return { root, view, watch, notice, setCaret: (top: number, bottom: number) => { caret = rect(top, bottom); } };
}

afterEach(() => { document.body.innerHTML = ''; vi.restoreAllMocks(); });

describe('save error watch', () => {
	it('does not write scrollTop when the message must stand over the review bar', () => {
		const { root, view, watch, notice } = setup(350);
		const scrollWrite = vi.spyOn(view.scrollDOM, 'scrollTop', 'set');
		watch.prepare(true); root.appendChild(notice); watch.setNotice(notice);
		expect(root.style.getPropertyValue('--save-error-bottom')).toBe('12px');
		expect(root.style.getPropertyValue('--save-error-room')).toBe('0px');
		expect(scrollWrite).not.toHaveBeenCalled();
		watch.destroy(); view.destroy();
	});

	it('stays above the review bar when text is selected or the editor loses focus', () => {
		// Between them: room for the message and the letters of one line, not for a whole spaced line.
		const { root, view, watch, notice } = setup(320);
		view.contentDOM.style.fontSize = '15px';
		vi.spyOn(view, 'defaultLineHeight', 'get').mockReturnValue(34);
		vi.spyOn(view, 'coordsAtPos').mockImplementation(() => rect(120, 138));
		watch.prepare(true); root.appendChild(notice); watch.setNotice(notice);
		const place = () => root.style.getPropertyValue('--save-error-bottom');
		expect(place()).toBe('332px');
		view.dispatch({ selection: { anchor: 0, head: 4 } });
		document.dispatchEvent(new Event('selectionchange')); watch.remeasure();
		expect(place()).toBe('332px');
		view.contentDOM.blur(); watch.remeasure();
		expect(place()).toBe('332px');
		watch.destroy(); view.destroy();
	});

	it('does not read editor geometry in the input event', () => {
		const { root, view, watch } = setup();
		const pending: Array<() => void> = [];
		vi.mocked(view.requestMeasure).mockImplementation((request) => {
			if (request) pending.push(() => request.write?.(request.read(view), view));
		});
		vi.mocked(view.coordsAtPos).mockClear();
		view.contentDOM.dispatchEvent(new Event('input', { bubbles: true }));
		expect(view.coordsAtPos).not.toHaveBeenCalled();
		for (const run of pending) run();
		watch.destroy(); view.destroy();
	});

	it('reveals a previously visible caret and holds end room after the message leaves', () => {
		const { root, view, watch, notice } = setup();
		watch.prepare(true); root.appendChild(notice); watch.setNotice(notice);
		expect(root.style.getPropertyValue('--save-error-room')).toBe('100px');
		expect(view.scrollDOM.scrollTop).toBe(15);
		watch.setNotice(null); notice.remove();
		expect(root.style.getPropertyValue('--save-error-end-room')).toBe('116px');
		watch.destroy(); view.destroy();
	});

	it('leaves a caret that was scrolled away in place', () => {
		const { root, view, watch, notice, setCaret } = setup();
		watch.prepare(false); // A save-state update without a message must not hide subsequent scrolls.
		setCaret(520, 540); view.scrollDOM.dispatchEvent(new Event('scroll')); watch.prepare(true); root.appendChild(notice); watch.setNotice(notice);
		expect(view.scrollDOM.scrollTop).toBe(0);
		watch.destroy(); view.destroy();
	});

	it('keeps tracking a manual scroll after a message changes without resizing', () => {
		const { root, view, watch, notice, setCaret } = setup();
		watch.prepare(true); root.appendChild(notice); watch.setNotice(notice);
		watch.prepare(true); // The message changed, but its top stayed put.
		setCaret(520, 540); view.scrollDOM.dispatchEvent(new Event('scroll'));
		notice.getBoundingClientRect = () => rect(350, 440);
		watch.prepare(true);
		expect(view.scrollDOM.scrollTop).toBe(15);
		watch.destroy(); view.destroy();
	});

	it('does not move the text while a finger is down', () => {
		const { root, view, watch, notice } = setup();
		const down = new Event('pointerdown', { bubbles: true });
		Object.defineProperty(down, 'pointerType', { value: 'touch' });
		view.contentDOM.dispatchEvent(down);
		watch.prepare(true); root.appendChild(notice); watch.setNotice(notice);
		expect(view.scrollDOM.scrollTop).toBe(0);
		watch.destroy(); view.destroy();
	});

	it('keeps the last user position when the status row shifts the caret before the message', () => {
		const { root, view, watch, notice, setCaret } = setup();
		setCaret(520, 540);
		watch.prepare(true); root.appendChild(notice); watch.setNotice(notice);
		expect(view.scrollDOM.scrollTop).toBe(145);
		watch.destroy(); view.destroy();
	});

	it('keeps the pre-message visibility through a later selection notification', () => {
		const { root, view, watch, notice } = setup();
		const pending: Array<() => void> = [];
		vi.mocked(view.requestMeasure).mockImplementation((request) => {
			if (request) pending.push(() => request.write?.(request.read(view), view));
		});
		watch.prepare(true); root.appendChild(notice); watch.setNotice(notice);
		document.dispatchEvent(new Event('selectionchange'));
		for (const run of pending) run();
		expect(view.scrollDOM.scrollTop).toBe(15);
		watch.destroy(); view.destroy();
	});

	it('keeps the pre-message visibility through the editor layout scroll', () => {
		const { root, view, watch, notice } = setup();
		const pending: Array<() => void> = [];
		vi.mocked(view.requestMeasure).mockImplementation((request) => {
			if (request) pending.push(() => request.write?.(request.read(view), view));
		});
		watch.prepare(true); root.appendChild(notice); watch.setNotice(notice);
		view.scrollDOM.dispatchEvent(new Event('scroll'));
		for (const run of pending) run();
		expect(view.scrollDOM.scrollTop).toBe(15);
		watch.destroy(); view.destroy();
	});

	it('does not apply a queued measurement after the watcher is destroyed', () => {
		const { root, view, watch, notice } = setup();
		const pending: Array<() => void> = [];
		vi.mocked(view.requestMeasure).mockImplementation((request) => {
			if (request) pending.push(() => request.write?.(request.read(view), view));
		});
		watch.prepare(true); root.appendChild(notice); watch.setNotice(notice);
		watch.destroy();
		for (const run of pending) run();
		expect(view.scrollDOM.scrollTop).toBe(0);
		expect(root.style.getPropertyValue('--save-error-room')).toBe('');
		view.destroy();
	});

	it('does not move an editor with a selection', () => {
		const { root, view, watch, notice } = setup();
		view.dispatch({ selection: { anchor: 0, head: 4 } });
		watch.prepare(true); root.appendChild(notice); watch.setNotice(notice);
		expect(view.scrollDOM.scrollTop).toBe(0);
		watch.destroy(); view.destroy();
	});
});
