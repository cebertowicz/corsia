import { get } from 'svelte/store';
import { fetchContent, fetchRevision, type DocContent } from '$lib/api/docs';
import type { DocumentFreshness } from '$lib/docFreshness';
import type { DocOwnership } from '$lib/api/docOwnership';
import type { EmailDraftInfo } from '$lib/emailDraft';
import type { DocViewerTarget } from '$lib/docViewerTarget';
import { DocOpenError, docOpenRefusal, liveUnavailable, SNAPSHOT_REFUSAL_MESSAGE, type DocOpenRefusal, type LiveUnavailable } from '$lib/docOpenRefusal';
import { withDraftArtifactId, enrichDraftTarget, existingDraft, flushDraft, type DocSaveDraft } from '$lib/stores/docSaveQueue';
import { commentDraftScope, dropCommentDraft } from '$lib/stores/commentDraft';
import { liveDocumentBindings, openLiveDocument } from '$lib/stores/liveDocuments';
import { isMissing } from '$lib/docViewerFailure';
import type { LiveDocumentSession } from '$lib/stores/liveDocumentSession';
import type { TabLoadSignal } from '$lib/artifactTabs';

export interface ViewerContent {
	text: string;
	artifactId: string | null;
	writable: boolean;
	freshness: DocumentFreshness | null;
	ownership?: DocOwnership | null;
	revision: string | null;
	live: LiveDocumentSession | null;
	/** Why a live open answered non-live, when the server said. */
	liveUnavailable?: LiveUnavailable | null;
	/** The file has recorded versions to show in History. */
	history?: boolean;
	/** CORSIA keeps this file's versions, whether or not the open found one. */
	historyPath?: string | null;
	/** Set when the file's draft record makes it an email draft; absent when the load had no content response to read. */
	emailDraft?: EmailDraftInfo | null;
}
/** The viewer's form of an HTTP content response, which never carries a live session. */
export function viewerContent(response: DocContent, fallbackArtifactId: string | null): ViewerContent {
	return { text: response.text, artifactId: response.artifact?.id ?? fallbackArtifactId, writable: response.writable !== false,
		freshness: response.freshness, ownership: response.ownership, revision: response.revision ?? null, live: null, liveUnavailable: liveUnavailable(response),
		history: response.history === true, historyPath: response.history_path ?? null, emailDraft: response.email_draft ?? null };
}
interface LoadOptions {
	target: DocViewerTarget;
	isCurrent: () => boolean;
	onReady: (content: ViewerContent) => void;
	onSnapshot: (text: string) => void;
	onUnavailable: () => void;
}

/** The design owner approved this body for a refused tab showing the file snapshot. */
export { SNAPSHOT_REFUSAL_MESSAGE } from '$lib/docOpenRefusal';
/** A disconnected tab keeps the snapshot disclosure truthful while saying it will reopen. */
export const NOT_CONNECTED_SNAPSHOT_REFUSAL_MESSAGE = "This tab shows the last saved version of the file. Changes from this browser that weren't saved yet aren't shown here. It reopens when the connection returns.";

/** What a refused tab's editor shows; a refusal never reads the device copy. */
export type RefusedView = 'draft' | 'snapshot' | 'none';

/**
 * The body a refusal may carry for what its editor shows. The server's body
 * may say text in this tab is kept, which holds only while the editor shows
 * this tab's draft. Showing the file snapshot instead, the body says exactly
 * that and claims nothing kept; title and code, and so Copy and Retry, stay.
 */
export function refusalForView(refusal: DocOpenRefusal, view: RefusedView): DocOpenRefusal {
	if (view !== 'snapshot') return refusal;
	return { ...refusal, message: refusal.code === 'not_connected' ? NOT_CONNECTED_SNAPSHOT_REFUSAL_MESSAGE : SNAPSHOT_REFUSAL_MESSAGE };
}

/** How a tab's document shows the moment it mounts, before the loader answers. */
export interface DraftOpen {
	/** The text its draft holds, shown at once; null when the tab waits for the loader. */
	text: string | null;
	/** Unsaved local text wins over server content, but not over write authority: it stays read-only until the loader re-checks write access. */
	unsaved: boolean;
	/** Saved text, read-only while the loader confirms it against the live document. */
	confirming: boolean;
	signal: Omit<TabLoadSignal, 'instanceId'>;
}

/** Leaves the tab shown before `next`, returning `next` as the tab now shown. */
export function leavePreviousTarget(previous: DocViewerTarget | null, next: DocViewerTarget): DocViewerTarget {
	// Switching stays immediate: flush the previous target's draft in
	// the background rather than awaiting it here.
	if (previous && previous.instanceId !== next.instanceId) {
		void flushDraft(previous);
		dropCommentDraft(commentDraftScope(previous));
	}
	return next;
}

/** A tab whose draft holds its text shows that text at once; one without waits for the loader. */
export function openFromDraft(draft: DocSaveDraft | undefined, artifactId: string | null): DraftOpen {
	if (!draft) return { text: null, unsaved: false, confirming: false, signal: { status: 'loading' } };
	const unsaved = draft.editText !== draft.savedText;
	// Saved text claims no write access until the loader answers, so its tab shows no read-only mark meanwhile.
	const signal: DraftOpen['signal'] = { status: 'ready', artifactId, shown: true, ...(unsaved ? { writable: false } : {}) };
	return { text: draft.editText, unsaved, confirming: !unsaved, signal };
}

export async function loadViewerContent(options: LoadOptions): Promise<void> {
	let snapshotShown = false;
	try {
		await load({ ...options, onSnapshot: (text) => { snapshotShown = true; options.onSnapshot(text); } });
	} catch (error) {
		const refusal = docOpenRefusal(error);
		if (!refusal || !options.isCurrent()) throw error;
		// The viewer puts an existing draft back in the editor on refusal.
		const view: RefusedView = existingDraft(options.target) ? 'draft' : snapshotShown ? 'snapshot' : 'none';
		// Nothing of this document reached the editor: never leave the previous one there.
		if (view === 'none') options.onSnapshot('');
		throw new DocOpenError(refusalForView(refusal, view));
	}
}

async function load(options: LoadOptions): Promise<void> {
	const { target, isCurrent } = options;
	const draft = existingDraft(target);
	if (draft && draft.editText !== draft.savedText) {
		// Strings in a legacy draft carry no Yjs identities. Save before live
		// admission; a document_live refusal leaves this draft available to copy.
		const revision = await fetchRevision(target.path, target.projectId, draft.target.artifactId);
		if (!isCurrent()) return;
		if (!revision.exists && !revision.gone) { options.onUnavailable(); return; }
		if (revision.artifact_id) enrichDraftTarget(target, revision.artifact_id);
		// With no file at the path the save is refused, and that refusal tells the person where it went, beside their text.
		const writable = revision.writable || !revision.exists;
		if (!writable || !await flushDraft(target)) {
			if (isCurrent()) options.onReady({ text: existingDraft(target)?.editText ?? draft.editText,
				artifactId: revision.artifact_id ?? draft.target.artifactId, writable,
				freshness: revision.freshness, revision: null, live: null });
			return;
		}
	}
	if (!isCurrent()) return;
	const effective = withDraftArtifactId(target);
	let response: DocContent;
	try {
		response = await fetchContent(effective.path, {
			projectId: effective.projectId, threadId: effective.threadId, liveOpen: true,
		});
	} catch (error) {
		// A live document open in this tab keeps its text under the file-gone line, which a move by CORSIA never shows.
		const held = get(liveDocumentBindings)[target.instanceId];
		if (!held || !isMissing(error)) throw error;
		if ((await fetchRevision(target.path, target.projectId, held.artifactId)).gone !== 'missing') throw error;
		if (isCurrent()) options.onReady({ text: held.text.toString(), artifactId: held.artifactId, writable: held.writable,
			freshness: null, revision: null, live: held });
		return;
	}
	if (!isCurrent()) return;
	options.onSnapshot(existingDraft(target)?.editText ?? response.text);
	const live = await openLiveDocument(effective, response.artifact?.id, response.writable !== false);
	if (!isCurrent()) return;
	if (live && typeof live !== 'string') {
		options.onReady({ text: live.text.toString(), artifactId: live.artifactId, writable: live.writable,
			freshness: response.freshness, ownership: response.ownership, revision: null, live, history: response.history === true, historyPath: response.history_path ?? null, emailDraft: response.email_draft ?? null });
		// A device copy replayed on reopen changes the document without an edit, so no autosave ever asks for the
		// file write: request it only when that replay left the file behind the live text. A replay that matches the
		// file is already written, so closing the tab owes no flush for it.
		if (live.writable && live.durability.unwritten) {
			if (live.text.toString() !== response.text) void flushDraft(effective);
			else live.durability.matchesFile();
		}
		return;
	}
	// Non-live: the HTTP or the socket answer may say why; either way the legacy route edits it.
	const content = viewerContent(response, effective.artifactId);
	options.onReady({ ...content, liveUnavailable: content.liveUnavailable ?? live });
}

/** Every signal carries the tab instance that started the load, so a result that lands after the user switched tabs updates the tab that asked for it, not whichever tab is active when it settles. */
export function loadSignal(onSignal: ((signal: TabLoadSignal) => void) | undefined, target: DocViewerTarget) {
	return (signal: Omit<TabLoadSignal, 'instanceId'>) => onSignal?.({ ...signal, instanceId: target.instanceId });
}
