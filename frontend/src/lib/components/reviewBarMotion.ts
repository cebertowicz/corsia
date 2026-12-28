/** The review ask shell's in-place motion, kept out of the shell that renders through it: the swap
 * that replaces one state with the next at the same height, and the capsule's exit slide. */
import { get } from 'svelte/store';
import { cubicIn } from 'svelte/easing';
import { prefersReducedMotion } from '$lib/stores/viewport';
import { ms } from '$lib/popoverMotion';

/** A new state replaces the old in place: the old row fades out as the new fades in, stacked in one grid cell, so the slot keeps its height (motion.md, content swaps in place). `content` fades only the ask's in-flow text, never the floating capsule, which has its own slide. */
export function swap(node: Element, { leaving, content = false }: { leaving: boolean; content?: boolean }) {
	const duration = ms('--dur-tight') * (leaving ? 0.7 : 1);
	if (content) return { duration, tick: (t: number) => (node as HTMLElement).style.setProperty('--rb-fade', String(t)) };
	return { duration, css: (t: number) => `opacity: ${t}` };
}

/** The capsule leaves by sliding back below the screen edge, opaque all the way; its entrance is the CSS keyframes. It slides only when an answer ends the ask (`atAsk`): a global transition keeps the whole viewer in the DOM until it ends, so a bar torn down with its viewer leaves at once. */
export function capsuleExit(node: Element, atAsk: boolean) {
	const capsule = node as HTMLElement;
	if (get(prefersReducedMotion) || atAsk || getComputedStyle(capsule).position !== 'fixed') return { duration: 0 };
	const distance = window.innerHeight - capsule.getBoundingClientRect().top;
	return { duration: ms('--dur-standard') * 0.7, easing: cubicIn, css: (_t: number, u: number) => `transform: translateY(${u * distance}px)` };
}