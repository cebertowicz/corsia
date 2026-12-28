import { tick } from 'svelte';
import { get } from 'svelte/store';
import { clipFade } from '$lib/actions/clipFade';
import { prefersReducedMotion } from '$lib/stores/viewport';

/**
 * How the rows and counts of "Mistakes you corrected" arrive and leave. During a press that removes some, those close up;
 * otherwise they just go. All that leave one list in one change must do the same: Svelte never removes any of them when some
 * go at once and others take time. `rows` gives the rows on the page.
 */
export function rowMotion(rows: () => Element[]) {
	/** The rows there were before the press took any. */
	let before: Element[] | null = null;
	/** With reduced motion they just go too: a fade would keep a row's height until it ends, with the next row already under it. */
	const goes = (node: HTMLElement) => before && !get(prefersReducedMotion) ? clipFade(node) : { duration: 0 };
	/** A row that comes in at the end opens as those that left close. One above a row that stays is there at once: the section measures its place right after the change. */
	const comes = (node: HTMLElement) => {
		for (let row = before && node.nextElementSibling; row; row = row.nextElementSibling) {
			if (before!.includes(row) && !(row as HTMLElement).inert) return { duration: 0 };
		}
		return goes(node);
	};
	/** Makes a change a press asked for that can take rows away. */
	const removing = async (change: () => unknown) => {
		before = rows();
		await change();
		await tick();
		before = null;
	};
	return { goes, comes, removing };
}
