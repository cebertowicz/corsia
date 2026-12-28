/** The review ask shell's capsule exit slide, kept out of the shell that renders through it. */
import { get } from 'svelte/store';
import { cubicIn } from 'svelte/easing';
import { prefersReducedMotion } from '$lib/stores/viewport';
import { ms } from '$lib/popoverMotion';

/** The capsule leaves by sliding back below the screen edge, opaque all the way; its entrance is the CSS keyframes. It slides only when an answer ends the ask (`atAsk`): a global transition keeps the whole viewer in the DOM until it ends, so a bar torn down with its viewer leaves at once. */
export function capsuleExit(node: Element, atAsk: boolean) {
	const capsule = node as HTMLElement;
	if (get(prefersReducedMotion) || atAsk || getComputedStyle(capsule).position !== 'fixed') return { duration: 0 };
	const distance = window.innerHeight - capsule.getBoundingClientRect().top;
	return { duration: ms('--dur-standard') * 0.7, easing: cubicIn, css: (_t: number, u: number) => `transform: translateY(${u * distance}px)` };
}