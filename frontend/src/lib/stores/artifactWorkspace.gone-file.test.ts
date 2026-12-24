import { beforeEach, describe, expect, it } from 'vitest';
import { get } from 'svelte/store';
import * as Y from 'yjs';
import { applyTabRevisionCheck, openArtifactTab, threadWorkspaces } from './artifactWorkspace';
import { docSaveDrafts, patchDraft } from './docSaveDrafts';
import { seedDraft, setDraftText } from './docSaveQueue';
import { liveDocumentBindings } from './liveDocuments';
import { LiveDocumentSession } from './liveDocumentSession';

const gone = { exists: false, path: null, revision: null, writable: false, artifactId: null };

function openTab() {
	openArtifactTab('thread-1', { artifactId: 'art-1', path: '/docs/a.md', title: 'a' });
	const [tab] = get(threadWorkspaces)['thread-1'].tabs;
	seedDraft({ instanceId: tab.instanceId, path: tab.path, name: tab.title, projectId: null, threadId: 'thread-1', artifactId: 'art-1' }, 'saved');
	return tab.instanceId;
}
const status = () => get(threadWorkspaces)['thread-1'].tabs[0].status;

describe('a check that finds an open document gone', () => {
	beforeEach(() => {
		threadWorkspaces.set({});
		docSaveDrafts.set({});
		liveDocumentBindings.set({});
	});

	it('leaves a tab with unsaved text on screen', () => {
		const instanceId = openTab();
		setDraftText({ instanceId }, 'typed');
		applyTabRevisionCheck('thread-1', instanceId, gone);
		expect(status()).not.toBe('unavailable');
	});

	it('leaves a tab whose save was refused on screen', () => {
		const instanceId = openTab();
		patchDraft(instanceId, { editText: 'typed', status: 'error', error: 'refused' });
		applyTabRevisionCheck('thread-1', instanceId, gone);
		expect(status()).not.toBe('unavailable');
	});

	it('leaves an open live document on screen with nothing unsaved', () => {
		const instanceId = openTab();
		const session = new LiveDocumentSession({ artifactId: 'art-1', storeId: 'store', doc: new Y.Doc(), writable: true, send: () => true });
		liveDocumentBindings.set({ [instanceId]: session });
		applyTabRevisionCheck('thread-1', instanceId, gone);
		expect(status()).not.toBe('unavailable');
	});

	it('still marks a tab with nothing of the person’s in it unavailable', () => {
		const instanceId = openTab();
		applyTabRevisionCheck('thread-1', instanceId, gone);
		expect(status()).toBe('unavailable');
	});
});
