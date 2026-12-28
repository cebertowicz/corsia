import { acceptAllSuggestions, SuggestionRefused, type SuggestionDecision } from '$lib/api/commentSuggestions';
import { flushDraft, seedDraft } from '$lib/stores/docSaveQueue';
import { versionRecorded } from '$lib/stores/recordedVersions';
import { loadComments, type DocComment } from '$lib/stores/docComments';
import type { DocViewerTarget } from '$lib/docViewerTarget';
import { recordLeftover } from '$lib/stores/suggestionLeftovers';
import { pendingSuggestion } from '$lib/docCanvasComments';

/** Open suggestions the review bar's accept can apply: the ones the comments pane offers to accept, not orphaned ones. */
export function openSuggestionCount(comments: DocComment[]): number {
	return comments.filter((comment) => pendingSuggestion(comment) && !comment.orphaned && !comment.textChanged).length;
}

/**
 * Accept every open suggestion on the shown document in one write, then put the accepted text on screen like a single accept does.
 * Returns how many it accepted (the server's own list). Throws when the document could not be saved first or the server refused, so the caller sends no verdict.
 * `shown` is the viewer's document now: by the time the server answers it may be another tab, whose screen is left alone.
 */
export async function acceptAllOpen(
	shown: () => DocViewerTarget | null, artifactId: string,
	hooks: { onText: (text: string, history?: { eventId: string; ids: string[] }) => void; onDocumentChanged: () => void },
): Promise<number> {
	const target = shown();
	const stillShown = () => { const now = shown(); return now && now.instanceId === target?.instanceId ? now : null; };
	/** Read the document again with its comments; the comments alone once another tab is shown. */
	const recover = () => { if (stillShown()) hooks.onDocumentChanged(); else void loadComments(artifactId).catch(() => undefined); };
	if (!target || !await flushDraft(target)) throw new Error("Couldn’t save the document before accepting the suggestions");
	let result: SuggestionDecision;
	try {
		result = await acceptAllSuggestions(artifactId);
	} catch (error) {
		// An edit applied but not recorded was written to the saved file, so what is on screen may be behind it,
		// whether the text was put back or stayed. What stayed is also said on each affected card.
		if (recordLeftover(artifactId, error) || (error instanceof SuggestionRefused && error.kind === 'unrecorded')) recover();
		throw error;
	}
	// The server has accepted them. A failure from here on is this side's follow-up, never a failed accept: the caller still sends its verdict.
	try {
		// Nothing to accept comes back with a null text and revision: the screen stays as it is.
		if (typeof result.text === 'string' && typeof result.revision === 'string') {
			if (result.version) versionRecorded(target.path);
			const now = stillShown();
			seedDraft(now ?? target, result.text, result.revision);
			if (now) {
				if (result.decision_event_id && result.accepted?.length) hooks.onText(result.text, { eventId: result.decision_event_id, ids: result.accepted });
				else hooks.onText(result.text);
			}
		}
		await loadComments(artifactId);
	} catch (followUpError) {
		console.error('[accept all] follow-up after the server applied it failed', followUpError);
		recover();
	}
	return result.accepted?.length ?? 0;
}
