import { get } from 'svelte/store';
import { focusedDocComment } from '$lib/stores/docCommentFocus';
import { existingDraft, withDraftArtifactId } from '$lib/stores/docSaveQueue';
import { sendsUnderWay, whenSendEnds } from '$lib/stores/emailDraftHeaders';
import { openLiveDocument } from '$lib/stores/liveDocuments';
import { handleViewerFailure, isMissing } from '$lib/docViewerFailure';
import { loadSignal, loadViewerContent, openFromDraft, type ViewerContent } from '$lib/docViewerLoading';
import type { DocViewerTarget } from '$lib/docViewerTarget';
import type { DocViewerProps } from '$lib/docViewerProps';
import type { DocOpenRefusal } from '$lib/docOpenRefusal';

/**
 * Starts the existing viewer load, keeping tab drafts authoritative over an older server snapshot. What it returns is called
 * when the viewer leaves this load, for another one or for good.
 */
export function loadCurrentViewer(context: {
	target: DocViewerTarget;
	isCurrent: () => boolean;
	onSignal: DocViewerProps['onSignal'];
	begin: (artifactId: string | null, opened: ReturnType<typeof openFromDraft>) => void;
	ready: (content: ViewerContent) => void;
	snapshot: (text: string) => void;
	failure: (failure: { refusal: DocOpenRefusal | null; state: 'ready' | 'error'; text: string | null; readonly: boolean }) => void;
	reloadAttention: () => void;
}): () => void {
	const { target } = context;
	const signal = loadSignal(context.onSignal, target);
	focusedDocComment.set(null);
	const artifactId = withDraftArtifactId(target).artifactId;
	const opened = openFromDraft(existingDraft(target), artifactId);
	context.begin(artifactId, opened);
	signal(opened.signal);
	const read = (from: ReturnType<typeof openFromDraft>, onReady: (content: ViewerContent) => void, live = false) => void loadViewerContent({ target,
		isCurrent: context.isCurrent, onReady, onSnapshot: context.snapshot, onUnavailable: () => signal({ status: 'unavailable' }) })
		.catch((error) => {
			if (!context.isCurrent()) return;
			if (live && !isMissing(error)) return reopenShown(error);
			handleViewerFailure(error, from, { signal, reloadAttention: context.reloadAttention, fail: context.failure });
		});
	/** The document on screen is live and still holds its text, so a failed read leaves it there. Its own reopen answers instead, and says on it why it can't be edited. */
	const reopenShown = async (failed: unknown) => {
		console.error('reading the draft after its send failed', failed);
		const live = await openLiveDocument(target, undefined, true).catch(() => null);
		if (live && typeof live !== 'string' && context.isCurrent()) signal({ status: 'ready', artifactId: live.artifactId, writable: live.writable, shown: true });
	};
	// An email draft reads as sending, and read-only, only while its send runs. So what was read during one is not used if the
	// send has ended since, and the draft is read once more when it ends. The document is in use by then: nothing on it closes.
	const sending = get(sendsUnderWay);
	let left = false;
	read(opened, (content) => {
		const id = content.artifactId;
		if (!id || !sending.has(id)) { context.ready(content); return; }
		const shown = get(sendsUnderWay).has(id);
		if (shown) context.ready(content);
		whenSendEnds(id, () => { if (!left && context.isCurrent()) read(openFromDraft(existingDraft(target), id), context.ready, shown && !!content.live); });
	});
	return () => { left = true; };
}
