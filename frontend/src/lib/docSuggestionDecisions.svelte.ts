import type { DocComment } from '$lib/stores/docComments';
import { loadComments } from '$lib/stores/docComments';
import { authorsWithOpenSuggestions as groupOpenSuggestions } from '$lib/docCommentDrawer';
import { ACCEPT_UNRECORDED_KEPT, decideSuggestion, SuggestionBlocked, SuggestionRefused, type SuggestionDecision } from '$lib/api/commentSuggestions';
import { flushDraft, seedDraft } from '$lib/stores/docSaveQueue';
import { versionRecorded } from '$lib/stores/recordedVersions';
import { recordRefusal, clearRefusal, clearRefusals } from '$lib/stores/suggestionRefusals';
import { recordLeftover, clearLeftover, suggestionLeftovers, type SuggestionLeftover } from '$lib/stores/suggestionLeftovers';
import type { DocViewerTarget } from '$lib/docViewerTarget';
import { get } from 'svelte/store';

/** What the comments surface hands the suggestion decisions: the shown comments and document, and the callbacks that keep the editor in step. */
export type SuggestionDecisionInputs = {
	comments: () => DocComment[];
	artifactId: () => string | null;
	target: () => DocViewerTarget | null;
	open: () => boolean;
	onSuggestionBusy?: (busy: boolean, id?: string) => void;
	onSuggestionAccepted?: (text: string, history?: { eventId: string; ids: string[] }) => void;
	onDocumentChanged?: () => void;
};

/** Accept, reject and accept-all for one comments surface, with what one opening of it shows from them. Call it while a component initialises. */
export function createSuggestionDecisions(inputs: SuggestionDecisionInputs) {
		const authorsWithOpenSuggestions = $derived(groupOpenSuggestions(inputs.comments()));
		// Whose accept-all is running. It disables every accept-all on purpose, across documents: one request at a time.
		let acceptAllBusy = $state<string | null>(null);
		// What one opening of the surface shows from its decisions: each card's failure (the surface makes the request, and a
		// card that moves groups remounts and would lose its own), the accept-all error, the skipped list and whose accept-all
		// it shows as running. A new document or opening replaces it; a decision writes only through `settle`, to the outcome
		// it started with, so nothing of it lands on what replaced it.
		// `followed` is the leftover a card had when its failure was set: one recorded since, by the review bar too, is newer and shows
		// instead. A Map, so each leftover is kept as itself and not as a reactive copy that would never equal it.
		type Outcome = { errors: Record<string, string>; followed: Map<string, SuggestionLeftover | undefined>; acceptAllError: string; skipped: { id: string; reason: string }[]; acceptAllShownBusy: string | null };
		const fresh = (): Outcome => ({ errors: {}, followed: new Map(), acceptAllError: '', skipped: [], acceptAllShownBusy: null });
		let outcome = $state<Outcome>(fresh());
		function settle(started: Outcome, change: (current: Outcome) => void) { if (started === outcome) change(outcome); }
		function setCardError(current: Outcome, artifact: string | null, id: string, text: string) {
			current.errors = { ...current.errors, [id]: text };
			current.followed = new Map(current.followed).set(id, artifact ? get(suggestionLeftovers)[artifact]?.[id] : undefined);
		}
		// The reset ends this document's refusals too: reopening the comments offers Accept again. It follows the surface opening and
		// closing only, never a move from one card or view to another inside it.
		const open = $derived(inputs.open());
		$effect(() => {
			const artifact = inputs.artifactId(); void open;
			outcome = fresh();
			return () => { if (artifact) clearRefusals(artifact); };
		});
		// A refusal the server wrote for a person, or this side's own sentence, is shown as it is. Anything else (a crash, a dropped
		// connection) is runtime text, so the card says what the review bar says, and the console keeps the error itself.
		type DecisionContext = { id: string; decision: 'accept' | 'reject'; allFromAuthor?: boolean };
		function reason(error: unknown, fallback: string, context: DecisionContext) {
			if (error instanceof SuggestionRefused || error instanceof SuggestionBlocked) return error.message;
			console.error('[suggestion decision] failed', context, error);
			return fallback;
		}
		// Edits are re-read the way an applied-but-unrecorded decision is: the shown document with its comments, else the comments alone.
		function recover(doc: DocViewerTarget | null, artifact: string | null) {
			if (doc && inputs.target()?.instanceId === doc.instanceId) inputs.onDocumentChanged?.();
			else if (artifact) void loadComments(artifact).catch(() => undefined);
		}
		async function submitSuggestionDecision(id: string, decision: 'accept' | 'reject', allFromAuthor = false) {
			// The document this decision is for. The props may name another one by the time it settles.
			const started = outcome, doc = inputs.target(), artifact = inputs.artifactId(), busyId = decision === 'accept' ? id : undefined;
			// Released with the same id: another decision may still be running when this one ends.
			inputs.onSuggestionBusy?.(true, busyId);
			try {
				if (decision === 'accept') {
					if (!doc || !await flushDraft(doc)) throw new SuggestionBlocked('Couldn’t save the document before accepting. Try again.');
				}
				const result: SuggestionDecision = allFromAuthor
					? await decideSuggestion(id, decision, true)
					: await decideSuggestion(id, decision);
				const batch = allFromAuthor ? result.comment as unknown as SuggestionDecision | undefined : undefined;
				settle(started, (current) => { current.skipped = batch?.skipped ?? result.skipped ?? []; });
				// The server has applied the decision. A failure from here on is this side's follow-up, never "try again": the card
				// would offer to repeat what is already done. It is logged and the document and comments are read again.
				try {
					if (decision === 'accept' && result.text !== undefined && result.revision !== undefined && doc) {
						// The accepted text goes on screen only while that document's tab is still the one shown; closing the surface does not change that.
						const current = inputs.target(), shown = current?.instanceId === doc.instanceId ? current : null;
						if (result.version) versionRecorded(doc.path);
						seedDraft(shown ?? doc, result.text, result.revision);
						if (shown) {
								const eventId = batch?.decision_event_id ?? result.decision_event_id ?? result.comment?.decision_event_id;
								const ids = batch?.accepted ?? result.accepted ?? (result.comment ? [result.comment.id] : []);
								if (eventId && ids.length) inputs.onSuggestionAccepted?.(result.text, { eventId, ids });
								else inputs.onSuggestionAccepted?.(result.text);
							}
					}
					if (artifact) await loadComments(artifact);
				} catch (followUpError) {
					console.error('[suggestion decision] follow-up after the server applied it failed', { id, decision, allFromAuthor }, followUpError);
					recover(doc, artifact);
				}
			} catch (error) {
				// Bound to the document, like the accepted text. A decision made elsewhere comes back with a comments load; an
				// edit applied but not recorded was written to the saved file, so the shown document is read again with its
				// comments, whether the text was put back or stayed.
				const kind = error instanceof SuggestionRefused ? error.kind : null;
				if ((artifact && recordLeftover(artifact, error)) || kind === 'unrecorded') recover(doc, artifact);
				else if (kind === 'decided' && artifact) void loadComments(artifact).catch(() => undefined);
				throw error;
			} finally {
				inputs.onSuggestionBusy?.(false, busyId);
			}
		}
		async function decideOne(id: string, decision: 'accept' | 'reject') {
			const started = outcome, artifact = inputs.artifactId();
			started.errors = { ...started.errors, [id]: '' };
			try {
				await submitSuggestionDecision(id, decision);
				if (artifact) { clearRefusal(artifact, id); clearLeftover(artifact, id); }
			} catch (error) {
				// Changed text or a missing file keeps the card orphaned with this reason until it is decided or the surface resets.
				const kind = decision === 'accept' && error instanceof SuggestionRefused && (error.kind === 'stale' || error.kind === 'no_such_file') ? error.kind : null;
				const text = reason(error, `Couldn’t ${decision} this suggestion. Try again.`, { id, decision });
				// An accept whose text stayed in the document is already recorded as a leftover, which the card shows.
				if (error instanceof SuggestionRefused && error.kind === ACCEPT_UNRECORDED_KEPT) return;
				settle(started, (current) => {
					if (kind && artifact) recordRefusal(artifact, id, text, kind);
					else setCardError(current, artifact, id, text);
				});
			}
		}
		/** Resolves a decided suggestion's card through `request`: on a refusal (`false`) the card says so until this opening ends. Answers whether it was taken. */
		async function resolveDecided(id: string, request: () => unknown): Promise<boolean> {
			const started = outcome, artifact = inputs.artifactId();
			started.errors = { ...started.errors, [id]: '' };
			const taken = (await request()) !== false;
			if (!taken) settle(started, (current) => setCardError(current, artifact, id, 'Couldn’t resolve this. Try again.'));
			return taken;
		}
		async function acceptAllFrom(author: string, id: string): Promise<boolean> {
			if (acceptAllBusy !== null) return false;
			const started = outcome;
			acceptAllBusy = author; started.acceptAllShownBusy = author; started.acceptAllError = '';
			try {
				await submitSuggestionDecision(id, 'accept', true);
				return true;
			} catch (error) {
				const text = reason(error, 'Couldn’t accept the suggestions. Try again.', { id, decision: 'accept', allFromAuthor: true });
				// An accept whose text stayed in the document says so on each affected card, not one message beside the button.
				if (!(error instanceof SuggestionRefused && error.kind === ACCEPT_UNRECORDED_KEPT)) settle(started, (current) => { current.acceptAllError = text; });
				return false;
			} finally {
				acceptAllBusy = null;
				settle(started, (current) => { current.acceptAllShownBusy = null; });
			}
		}

	return {
		get authorsWithOpenSuggestions() { return authorsWithOpenSuggestions; },
		get acceptAllBusy() { return acceptAllBusy; },
		get outcome() { return outcome; },
		decideOne,
		resolveDecided,
		acceptAllFrom,
	};
}
