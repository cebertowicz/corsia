import { DocFeedbackError, sendDocFeedback } from '$lib/api/docFeedback';
import { returnToPlanNode } from '$lib/planLeafReturn';
import { closeArtifactTab, setActiveSurface } from '$lib/stores/artifactWorkspace';
import { closeTabWithSaveGate, flushDraft } from '$lib/stores/docSaveQueue';
import { toasts } from '$lib/stores/toast';
import { clearTabDocumentImage } from '$lib/stores/tabViewState';
import type { ArtifactTab } from '$lib/artifactTabTypes';

/** Send what waits on a document the person is leaving. A failed send traps nothing: the comments stay in the open batch
 * and the Send control returns when the document is reopened. A 404 means the artifact is gone, so nothing is left to send. */
async function sendWaitingComments(artifactId: string): Promise<void> {
	try {
		await sendDocFeedback(artifactId);
	} catch (error) {
		if (!(error instanceof DocFeedbackError && error.status === 404)) {
			toasts.show("Couldn’t send your comments. Reopen the document to send them.", 'error');
		}
	}
}

/** The person is done with a tab that stays open: its pending edit saves, then its waiting comments go, as when it closes. False when the edit couldn't be saved. */
export async function sendCommentsOnLeaving(tab: ArtifactTab, quiet = false): Promise<boolean> {
	if (tab.kind !== 'document') return true;
	if (!await flushDraft({ instanceId: tab.instanceId }, quiet)) return false;
	if (tab.artifactId) await sendWaitingComments(tab.artifactId);
	return true;
}

/**
 * The one explicit-close path for an artifact tab, shared by the tab strip and
 * the compact tab sheet. A document tab first flushes its pending save (a
 * failed save brings the tab into view instead of closing it), then closes the
 * tab and sends the user's open comment batch at once (DCOL-FR4.2) without
 * holding the tab open for the answer. `pressed` says the person pressed close;
 * a caller closing tabs on its own leaves it out. A pressed close that is held
 * also closes an image open over the document, which would hide the reason.
 */
export async function requestArtifactTabClose(
	threadId: string,
	tab: ArtifactTab,
	onBringIntoView: () => void,
	pressed = false,
	stillCloses?: () => boolean,
): Promise<void> {
	if (tab.kind !== 'document') {
		closeArtifactTab(threadId, tab.instanceId);
		if (tab.kind === 'subagent') {
			setActiveSurface(threadId, 'chat');
			void returnToPlanNode(tab);
		}
		return;
	}
	const result = await closeTabWithSaveGate({ instanceId: tab.instanceId }, {
		onClose: () => closeArtifactTab(threadId, tab.instanceId),
		onBringIntoView: () => {
			if (pressed) clearTabDocumentImage(threadId, tab.instanceId);
			onBringIntoView();
		},
		pressed,
		stillCloses,
	});
	if (!result.closed) return;
	if (tab.artifactId) await sendWaitingComments(tab.artifactId);
}
