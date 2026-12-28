import { get, writable } from 'svelte/store';
import { ACCEPT_UNRECORDED_KEPT, SuggestionRefused } from '$lib/api/commentSuggestions';
import { docComments, type DocComment } from '$lib/stores/docComments';
import { clearRefusal } from '$lib/stores/suggestionRefusals';

/**
 * Suggestions whose accepted text stayed in the document while the acceptance went unrecorded, per document:
 * comment id to the server's words and the short error reference its log line has. Unlike `suggestionRefusals`
 * it says nothing about the card's text, and closing or opening the comments, loading them again and edits
 * leave it. It goes when that suggestion is decided.
 */
export type SuggestionLeftover = { message: string; reference: string | null };
export const suggestionLeftovers = writable<Record<string, Record<string, SuggestionLeftover>>>({});

/** Keeps what a refused accept said for each suggestion it left in the document; answers whether `error` was that refusal. */
export function recordLeftover(artifactId: string, error: unknown): boolean {
	if (!(error instanceof SuggestionRefused) || error.kind !== ACCEPT_UNRECORDED_KEPT) return false;
	suggestionLeftovers.update((all) => {
		const kept = { ...all[artifactId] };
		// A later refusal without a reference keeps the one already stored.
		for (const id of error.landed) kept[id] = { message: error.message, reference: error.reference ?? kept[id]?.reference ?? null };
		return { ...all, [artifactId]: kept };
	});
	// The text did land, so an earlier "the text changed" refusal no longer describes the card.
	for (const id of error.landed) clearRefusal(artifactId, id);
	return true;
}

export function clearLeftover(artifactId: string, commentId: string) {
	suggestionLeftovers.update((all) => !all[artifactId]?.[commentId] ? all : {
		...all, [artifactId]: Object.fromEntries(Object.entries(all[artifactId]).filter(([id]) => id !== commentId)),
	});
}

// A decision made anywhere else arrives with a load of the comments.
docComments.subscribe((loaded: Record<string, DocComment[]>) => {
	for (const [artifactId, kept] of Object.entries(get(suggestionLeftovers))) {
		for (const comment of loaded[artifactId] ?? []) if (comment.decision && kept[comment.id]) clearLeftover(artifactId, comment.id);
	}
});
