import { describe, expect, it, vi } from 'vitest';
import { fitChatName, fitMiddleEllipsis, fitPrefix } from './middleEllipsis';

// A monospace stand-in for the browser's measure: every character, "…" included, is 10 wide.
const wide = (text: string) => Array.from(text).length * 10;

describe('fitPrefix', () => {
	it('returns a start that already fits as it is, with no ellipsis', () => {
		expect(fitPrefix('drainage', wide, 80)).toBe('drainage');
		expect(fitPrefix('drainage', wide, 200)).toBe('drainage');
	});

	it('cuts to the longest start that fits with the ellipsis, leaving no spare room', () => {
		const out = fitPrefix('drainage_cut_and_bridge', wide, 100);
		expect(out).toBe('drainage_…');
		expect(wide(out)).toBe(100);
	});

	it('uses a fractional width without going over it', () => {
		const out = fitPrefix('drainage_cut_and_bridge', wide, 104.9);
		expect(out).toBe('drainage_…');
		expect(wide(out)).toBeLessThanOrEqual(104.9);
	});

	it('keeps whole characters, never half of a pair', () => {
		expect(fitPrefix('😀😀😀😀😀', wide, 30)).toBe('😀😀…');
	});

	it('cuts at word boundaries only when requested', () => {
		expect(fitPrefix('Release checks today', wide, 130)).toBe('Release chec…');
		expect(fitPrefix('Release checks today', wide, 130, true)).toBe('Release…');
	});

	it('falls to the bare ellipsis when not even one letter fits', () => {
		expect(fitPrefix('drainage', wide, 10)).toBe('…');
		expect(fitPrefix('drainage', wide, 5)).toBe('…');
	});
});

describe('fitMiddleEllipsis with fixed text', () => {
	it('fits only the name and keeps both fixed pieces even when room is extremely narrow', async () => {
		const node = document.createElement('span');
		const parent = document.createElement('div');
		parent.append(node);
		let width = 400;
		let measured: Node | null = null;
		const range = { selectNodeContents: (text: Node) => { measured = text; },
			getBoundingClientRect: () => ({ width: wide(measured?.textContent ?? '') }) };
		const createRange = vi.spyOn(document, 'createRange').mockReturnValue(range as unknown as Range);
		vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
		vi.spyOn(node, 'getBoundingClientRect').mockImplementation(() => ({ width }) as DOMRect);
		try {
			const action = fitMiddleEllipsis(node, { text: 'Northwind regional supply matching', wholeWords: true,
				prefix: 'Set up in the chat “', suffix: '”' });
			expect(node.textContent).toBe('Set up in the chat “Northwind…matching”');
			width = 10;
			action.update?.({ text: 'Northwind regional supply matching', wholeWords: true,
				prefix: 'Set up in the chat “', suffix: '”' });
			// Even when the fixed words alone exceed the width, they and the quotes are never shortened.
			expect(node.textContent).toBe('Set up in the chat “…”');
			await document.fonts?.ready;
			action.destroy?.();
		} finally {
			createRange.mockRestore();
			vi.unstubAllGlobals();
		}
	});
});

describe('shared caption budget', () => {
	it('shows the same fitted name in the first line and caption', async () => {
		const body = document.createElement('div');
		body.className = 'decision-body';
		const first = document.createElement('span');
		const caption = document.createElement('span');
		body.append(first, caption);
		let measured: Node | null = null;
		const range = { selectNodeContents: (text: Node) => { measured = text; },
			getBoundingClientRect: () => ({ width: wide(measured?.textContent ?? '') }) };
		const createRange = vi.spyOn(document, 'createRange').mockReturnValue(range as unknown as Range);
		vi.stubGlobal('ResizeObserver', class { observe() {} disconnect() {} });
		vi.spyOn(body, 'getBoundingClientRect').mockReturnValue({ width: 400 } as DOMRect);
		vi.spyOn(caption, 'getBoundingClientRect').mockReturnValue({ width: 400 } as DOMRect);
		const text = 'Northwind regional supply matching';
		const prefix = 'Set up in the chat “';
		const suffix = '”';
		try {
			const a = fitMiddleEllipsis(first, { text, wholeWords: true, measureAs: { prefix, suffix }, measureAgainst: '.decision-body' });
			const b = fitMiddleEllipsis(caption, { text, wholeWords: true, prefix, suffix });
			expect(first.textContent).toBe('Northwind…matching');
			expect(caption.textContent).toBe(prefix + first.textContent + suffix);
			await document.fonts?.ready;
			a.destroy?.(); b.destroy?.();
		} finally {
			createRange.mockRestore();
			vi.unstubAllGlobals();
		}
	});
});

describe('fitChatName', () => {
	it('keeps complete first and last words when shortened and restores the full name as room grows', () => {
		const name = 'Northwind regional supply cooperative vendor matching';
		expect(fitChatName(name, wide, 190)).toBe('Northwind…matching');
		expect(fitChatName(name, wide, 600)).toBe(name);
	});

	it('falls back to characters for a single very long word', () => {
		const out = fitChatName('Supercalifragilisticexpialidocious', wide, 120);
		expect(out).toBe('Supercalifr…');
		expect(wide(out)).toBeLessThanOrEqual(120);
	});

	it('falls back to characters when the last word is too wide', () => {
		const out = fitChatName('Chat Supercalifragilisticexpialidocious', wide, 120);
		expect(out).toBe('Chat Superc…');
		expect(wide(out)).toBeLessThanOrEqual(120);
	});
});
