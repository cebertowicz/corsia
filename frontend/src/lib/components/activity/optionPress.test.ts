import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { selectingKeepsChoice } from './optionPress';

// Selecting an option's words must never choose it. A real press is played here event by event, as a browser sends it:
// the button goes down, the browser selects, and the click comes last and chooses through the label.

let host: HTMLElement, chosen: string, saved: string | null, stop: () => void;
const text = () => host.querySelector('b')!.firstChild as Text;
const input = () => host.querySelector<HTMLInputElement>('input')!;

beforeEach(() => {
	chosen = 'none'; saved = null;
	host = document.createElement('fieldset');
	host.innerHTML = '<label><input type="checkbox"><span><b>Keep the joint account</b> <i data-comment-ids="c1">commented</i></span></label>';
	document.body.append(host);
	input().addEventListener('change', () => { chosen = chosen === 'one' ? 'none' : 'one'; saved = chosen; });
	const kept = selectingKeepsChoice(host, { remember: () => { const was = [chosen, saved] as const; return () => { [chosen, saved] = was; }; } });
	stop = () => kept?.destroy?.();
});
afterEach(() => { stop(); host.remove(); document.getSelection()?.removeAllRanges(); });

const select = (from: number, to: number) => { const s = document.getSelection()!; s.removeAllRanges(); const r = document.createRange(); r.setStart(text(), from); r.setEnd(text(), to); s.addRange(r); };
function press(detail: number, whileDown: () => void = () => {}, on: Element = host.querySelector('b')!) {
	on.dispatchEvent(new Event('pointerdown', { bubbles: true }));
	on.dispatchEvent(new MouseEvent('mousedown', { bubbles: true, detail }));
	whileDown();
	on.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, detail }));
}

describe('selecting an option’s words', () => {
	it('a plain click or tap still chooses', () => {
		press(1);
		expect([chosen, saved]).toEqual(['one', 'one']);
	});
	it('a click that only clears an older selection chooses', () => {
		select(0, 4);
		press(1, () => document.getSelection()!.removeAllRanges());
		expect(chosen).toBe('one');
	});
	it('a click that leaves an older selection standing chooses', () => {
		select(0, 4);
		press(1);
		expect(chosen).toBe('one');
	});
	it('dragging over them, or holding on touch, chooses nothing', () => {
		press(1, () => select(5, 14));
		expect([chosen, saved]).toEqual(['none', null]);
	});
	it('a double-click puts back the choice and the saved draft from before its first click', () => {
		press(1);
		press(2, () => select(5, 8));
		expect([chosen, saved]).toEqual(['none', null]);
	});
	it('a triple-click does too, even where its last click selects nothing more', () => {
		press(1); press(2, () => select(0, 22)); press(3, () => select(0, 22));
		expect([chosen, saved]).toEqual(['none', null]);
	});
	it('two quick clicks that select nothing are two clicks', () => {
		press(1); press(2);
		expect(chosen).toBe('none');
		expect(saved).toBe('none');
	});
	it('pressing words that already have a comment chooses nothing', () => {
		press(1, undefined, host.querySelector('i')!);
		expect(chosen).toBe('none');
	});
	it('Space on the option chooses, whatever is selected', () => {
		select(0, 4);
		input().click();
		expect(chosen).toBe('one');
	});
});
