import { acceptAllSuggestions, SuggestionRefused } from '$lib/api/commentSuggestions';
import { flushDraft, seedDraft } from '$lib/stores/docSaveQueue';
import { versionRecorded } from '$lib/stores/recordedVersions';
import { loadComments, type DocComment } from '$lib/stores/docComments';
import type { DocViewerTarget } from '$lib/docViewerTarget';
import { pendingSuggestion } from '$lib/docCanvasComments';

/** Open suggestions the review bar's accept can apply: the ones the comments pane offers to accept, not orphaned ones. */
export function openSuggestionCount(comments: DocComment[]): number {
	return comments.filter((comment) => pendingSuggestion(comment) && !comment.orphaned && !comment.textChanged).length;
}

/**
 * Accept every open suggestion on the shown document in one write, then put the accepted text on screen like a single accept does.
 * Returns how many it accepted (the server's own list). Throws when the document could not be saved first or the server refused, so the caller sends no verdict.
 */
export async function acceptAllOpen(
	target: DocViewerTarget | null, artifactId: string,
	hooks: { onText: (text: string, history?: { eventId: string; ids: string[] }) => void; onDocumentChanged: () => void },
): Promise<number> {
	if (!target || !await flushDraft(target)) throw new Error("Couldn’t save the document before accepting the suggestions");
	let accepted = 0;
	try {
		const result = await acceptAllSuggestions(artifactId);
		accepted = result.accepted?.length ?? 0;
		// Nothing to accept comes back with a null text and revision: the screen stays as it is.
		if (typeof result.text === 'string' && typeof result.revision === 'string') {
			if (result.version) versionRecorded(target.path);
			seedDraft(target, result.text, result.revision);
			if (result.decision_event_id && result.accepted?.length) hooks.onText(result.text, { eventId: result.decision_event_id, ids: result.accepted });
			else hooks.onText(result.text);
		}
	} catch (error) {
		// An edit applied but not recorded is in the saved file: the shown document is read again with its comments.
		if (error instanceof SuggestionRefused && error.kind === 'unrecorded') hooks.onDocumentChanged();
		throw error;
	}
	await loadComments(artifactId);
	return accepted;
}
