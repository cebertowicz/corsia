import { derived } from 'svelte/store';
import { frontInChat } from '$lib/artifactVisitTabs';
import { showArtifactThreadRequest } from '$lib/openArtifactInThread';
import { mutateWorkspace, threadWorkspaces } from './artifactWorkspace';
import { comesOnScreen, documentsOnScreen } from './docSaveBars';
import { docSaveDrafts } from './docSaveDrafts';

/** An open document whose last save failed, once it has been off screen for a moment. */
export interface UnsavedDocument {
	/** The tab's instance, which is its draft's key. */
	key: string;
	name: string;
	/** The chat its tab is in. */
	threadId: string;
}

let waiting: UnsavedDocument[] = [];

/**
 * The documents the status strip names, the longest-waiting first. Each is there until its text is saved or changed, its tab
 * closes, or it comes on screen, where its own save bar says why. Leaving it unsaved puts it last.
 */
export const unsavedDocuments = derived([docSaveDrafts, documentsOnScreen, threadWorkspaces], ([drafts, onScreen, workspaces]) => {
	const now = Object.entries(workspaces).flatMap(([threadId, { tabs }]) => tabs.flatMap(({ instanceId: key }) => {
		const draft = drafts[key];
		if (!draft?.failure || draft.editText === draft.savedText || onScreen.has(key)) return [];
		return [{ key, name: draft.target.name, threadId }];
	}));
	const find = (list: UnsavedDocument[], { key }: UnsavedDocument) => list.find((entry) => entry.key === key);
	waiting = [...waiting.flatMap((entry) => find(now, entry) ?? []), ...now.filter((entry) => !find(waiting, entry))];
	return waiting;
});

/** Shows the document in its chat, from wherever the person is. */
export function openUnsaved({ key, threadId }: UnsavedDocument): void {
	mutateWorkspace(threadId, (ws) => frontInChat(ws, key));
	comesOnScreen(key);
	showArtifactThreadRequest.set({ threadId });
}
