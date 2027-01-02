import type { Snippet } from 'svelte';
import { writable } from 'svelte/store';

/**
 * One extra control a view puts in the app header's trailing tool group (Activity's set-aside control for the open item),
 * drawn by the header in the view's own scope.
 */
export const headerAside = writable<Snippet | null>(null);

/** Publishes `tool` until the returned function runs; it clears the store only while the store still holds this tool. */
export function publishHeaderAside(tool: Snippet): () => void {
	headerAside.set(tool);
	return () => headerAside.update((current) => (current === tool ? null : current));
}
