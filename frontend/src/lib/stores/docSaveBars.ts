import { get, readonly, writable } from 'svelte/store';

/** A document counts as on screen this long after its last editor goes, so going from one view of it to another never names it. */
export const LEAVING_MS = 500;

const editors = new Map<Element, string>();
const leaving = new Map<string, ReturnType<typeof setTimeout>>();
const shown = writable<ReadonlySet<string>>(new Set());

/**
 * The documents on screen, by the draft's key (a tab instance). A document's save error shows beside its text, so while
 * its editor is on screen that bar says it; once it isn't, the status strip names the document (`unsavedDocuments`).
 */
export const documentsOnScreen = readonly(shown);

function settle(key: string | undefined) {
	if (!key) return;
	const counted = get(shown).has(key);
	if ([...editors.values()].includes(key)) {
		clearTimeout(leaving.get(key));
		leaving.delete(key);
		if (!counted) shown.update((keys) => new Set(keys).add(key));
	} else if (counted && !leaving.has(key)) {
		leaving.set(key, setTimeout(() => {
			leaving.delete(key);
			shown.update((keys) => new Set([...keys].filter((other) => other !== key)));
		}, LEAVING_MS));
	}
}

/** Open is bringing this document on screen, so it counts from now; if its editor never comes, it stops counting as any other does. */
export function comesOnScreen(key: string): void {
	shown.update((keys) => new Set(keys).add(key));
	settle(key);
}

/** `use:showsSaveBar={key}` on the editor's wrapper. An editor can be mounted long before it is on screen, and after (a phone). */
export function showsSaveBar(node: Element, key: string) {
	let onScreen = false;
	const put = () => {
		const before = editors.get(node);
		if (onScreen && key) editors.set(node, key); else editors.delete(node);
		settle(before);
		settle(key);
	};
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
