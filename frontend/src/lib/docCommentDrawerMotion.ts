import { get } from 'svelte/store';
import { prefersReducedMotion } from '$lib/stores/viewport';
import { ms } from '$lib/popoverMotion';

/**
 * The margin column leaves fading: the section stays mounted for the spring duration while the editor scroller's right
 * padding closes over the same time (DocViewer.css, from the surface's `marginShown`). Reduced motion has no animation.
 */
export function marginOut(_node: Element) {
	if (get(prefersReducedMotion)) return { duration: 0 };
	return { duration: ms('--dur-spring') || 380, css: (t: number) => `opacity: ${t}` };
}
