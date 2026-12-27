import { derived, writable } from 'svelte/store';

/**
 * The editors on screen now, by the draft's key (a tab instance). A document's save error shows beside its text, so while
 * its editor is on screen that bar says it; while it isn't, the status strip names the document (`unsavedDocuments`).
 */
const editors = writable<ReadonlyMap<Element, string>>(new Map());
export const documentsOnScreen = derived(editors, (shown) => new Set(shown.values()));

/** `use:showsSaveBar={key}` on the editor's wrapper. An editor can be mounted long before it is on screen, and after (a phone). */
export function showsSaveBar(node: Element, key: string) {
	let onScreen = false;
	const put = () => editors.update((shown) => {
		const next = new Map(shown);
		if (onScreen && key) next.set(node, key); else next.delete(node);
		return next;
	});
	const observer = typeof IntersectionObserver === 'undefined' ? null : new IntersectionObserver((entries) => {
		onScreen = entries.at(-1)?.isIntersecting ?? false;
		put();
	});
	observer?.observe(node);
	return {
		update(next: string) { key = next; put(); },
		destroy() { observer?.disconnect(); onScreen = false; put(); },
	};
}
