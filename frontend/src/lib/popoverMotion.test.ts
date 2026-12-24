import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
const { prefersReducedMotion } = vi.hoisted(() => ({ prefersReducedMotion: { current: false } }));
vi.mock('$lib/stores/viewport', async () => {
	const { readable } = await import('svelte/store');
	return { prefersReducedMotion: { subscribe: (run: (value: boolean) => void) => readable(prefersReducedMotion.current).subscribe(run) } };
});
import { menuPop, ms, peerFade } from './popoverMotion';

const animate = vi.fn();

beforeEach(() => {
	animate.mockReset();
	document.documentElement.style.setProperty('--dur-tight', '120ms');
	document.documentElement.style.setProperty('--ease-snap', 'cubic-bezier(0.2, 0, 0, 1)');
	prefersReducedMotion.current = false;
});
afterEach(() => { prefersReducedMotion.current = false; });

function node() {
	const element = document.createElement('div');
	element.animate = animate as unknown as typeof element.animate;
	return element;
}

describe('ms', () => {
	// The dev server serves a token as written (`120ms`); the production build's minifier rewrites it (`.12s`).
	it.each([['120ms', 120], ['.12s', 120], ['0.22s', 220], ['.38s', 380], ['1s', 1000], [' .32s ', 320], ['0s', 0], ['', 0]])('reads %j as %d milliseconds', (written, expected) => {
		document.documentElement.style.setProperty('--dur-tight', written);
		expect(ms('--dur-tight')).toBeCloseTo(expected);
	});

	it('gives a menu its full length in a production build', () => {
		document.documentElement.style.setProperty('--dur-tight', '.12s');
		expect(menuPop(node(), undefined, { direction: 'in' }).duration).toBeCloseTo(120);
	});
});

describe('menuPop', () => {
	it('fades a menu in from its anchor over --dur-tight and leaves at 70% of it', () => {
		const entering = menuPop(node(), { origin: 'top right' }, { direction: 'in' });
		expect(entering.duration).toBe(120);
		expect(animate.mock.calls[0][0]).toEqual([{ opacity: 0, transform: 'translateY(-4px) scale(0.98)' }, { opacity: 1, transform: 'none' }]);
		expect(animate.mock.calls[0][1]).toMatchObject({ duration: 120, easing: 'cubic-bezier(0.2, 0, 0, 1)' });
		const leaving = menuPop(node(), undefined, { direction: 'out' });
		expect(leaving.duration).toBeCloseTo(84);
		expect(animate.mock.calls[1][0]).toEqual([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: 'translateY(-4px) scale(0.98)' }]);
		expect(animate.mock.calls[1][1]).toMatchObject({ fill: 'forwards' });
	});

	it('only fades under reduced motion', () => {
		prefersReducedMotion.current = true;
		menuPop(node(), undefined, { direction: 'in' });
		expect(animate.mock.calls[0][0]).toEqual([{ opacity: 0 }, { opacity: 1, transform: 'none' }]);
	});
});

describe('peerFade', () => {
	it('crossfades over --dur-tight with the exit at 70%', () => {
		expect(peerFade(node(), undefined, { direction: 'in' }).duration).toBe(120);
		expect(peerFade(node(), undefined, { direction: 'out' }).duration).toBeCloseTo(84);
		expect(animate.mock.calls[0][0]).toEqual([{ opacity: 0 }, { opacity: 1 }]);
	});

	it('cancels a finished exit when the leaving node comes back, so it is not left at opacity 0', () => {
		const cancel = vi.fn();
		const element = node();
		element.getAnimations = (() => [{ cancel }]) as unknown as typeof element.getAnimations;
		peerFade(element, undefined, { direction: 'out' });
		expect(cancel).not.toHaveBeenCalled();
		peerFade(element, undefined, { direction: 'in' });
		expect(cancel).toHaveBeenCalledTimes(1);
	});
});

describe('an exit with no entrance (out: alone)', () => {
	it('is cancelled when the leaving element comes back, so it is not left faded and shifted', () => {
		const cancel = vi.fn();
		animate.mockReturnValue({ cancel });
		const element = node();
		element.inert = true; // Svelte makes an element inert while it leaves
		const leaving = menuPop(element, undefined, { direction: 'out' }) as { tick?: (t: number, u: number) => void };
		leaving.tick?.(0.5, 0.5);
		leaving.tick?.(0, 1);
		expect(cancel, 'leaving, the exit runs to its end and holds it').not.toHaveBeenCalled();
		element.inert = false; // resumed: interactive again, then its exit is reset
		leaving.tick?.(1, 0);
		expect(cancel).toHaveBeenCalledTimes(1);
	});
});
