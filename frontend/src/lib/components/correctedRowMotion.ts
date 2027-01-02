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
	let before: Set<Element> | null = null;
	/** With reduced motion they just go too: a fade would keep a row's height until it ends, with the next row already under it. */
	const goes = (node: HTMLElement) => before && !get(prefersReducedMotion) ? clipFade(node) : { duration: 0 };
	/**
	 * A row opens only as one its list loses closes, so what is under them stays put. Any other is there at once, since the
	 * section measures its place right after the change: one above a row that stays, and one that makes its list longer.
	 */
	const comes = (node: HTMLElement) => {
		if (!before) return { duration: 0 };
		const list = [...node.parentElement!.children] as HTMLElement[];
		const now = list.filter((row) => !row.inert);
		const place = now.indexOf(node);
		const replaces = place < list.filter((row) => before!.has(row)).length && !now.slice(place).some((row) => before!.has(row));
		return replaces ? goes(node) : { duration: 0 };
	};
	/** Makes a change a press asked for that can take rows away. */
	const removing = async (change: () => unknown) => {
		before = new Set(rows());
		await change();
		await tick();
		before = null;
	};
	return { goes, comes, removing };
}
