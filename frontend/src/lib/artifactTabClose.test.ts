import { beforeEach, describe, expect, it, vi } from 'vitest';

const mocks = vi.hoisted(() => ({
	sendDocFeedback: vi.fn(),
	closeArtifactTab: vi.fn(),
	setActiveSurface: vi.fn(),
	closeTabWithSaveGate: vi.fn(),
	flushDraft: vi.fn(),
	returnToPlanNode: vi.fn(),
	show: vi.fn(),
}));

vi.mock('$lib/api/docFeedback', () => ({
	DocFeedbackError: class extends Error {
		constructor(readonly status: number) { super(`HTTP ${status}`); }
	},
	sendDocFeedback: mocks.sendDocFeedback,
}));
vi.mock('$lib/stores/artifactWorkspace', () => ({
	closeArtifactTab: mocks.closeArtifactTab,
	setActiveSurface: mocks.setActiveSurface,
}));
vi.mock('$lib/stores/docSaveQueue', () => ({ closeTabWithSaveGate: mocks.closeTabWithSaveGate, flushDraft: mocks.flushDraft }));
vi.mock('$lib/planLeafReturn', () => ({ returnToPlanNode: mocks.returnToPlanNode }));
vi.mock('$lib/stores/toast', () => ({ toasts: { show: mocks.show } }));

import { DocFeedbackError } from '$lib/api/docFeedback';
import { requestArtifactTabClose, sendCommentsOnLeaving } from './artifactTabClose';
import { openTabDocumentImage, tabViewState } from '$lib/stores/tabViewState';
import type { ArtifactTab } from '$lib/artifactTabTypes';

const doc = { kind: 'document', instanceId: 'tab-1', artifactId: 'art-1', path: '/a.md', title: 'a.md' } as unknown as ArtifactTab;

beforeEach(() => {
	for (const mock of Object.values(mocks)) mock.mockReset();
	mocks.closeTabWithSaveGate.mockImplementation(async (_target, { onClose }) => { onClose(); return { closed: true }; });
	mocks.flushDraft.mockResolvedValue(true);
	mocks.sendDocFeedback.mockResolvedValue({ woken: [], undelivered_batches: [], open_count: 0, document_held_count: 0, image_held_count: 0 });
});

describe('sendCommentsOnLeaving', () => {
	it('saves first, then sends, and keeps the tab', async () => {
		const order: string[] = [];
		mocks.flushDraft.mockImplementation(async () => { order.push('saved'); return true; });
		mocks.sendDocFeedback.mockImplementation(async () => { order.push('sent'); });
		await sendCommentsOnLeaving(doc);
		expect(order).toEqual(['saved', 'sent']);
		expect(mocks.flushDraft).toHaveBeenCalledWith({ instanceId: 'tab-1' }, false);
		expect(mocks.sendDocFeedback).toHaveBeenCalledWith('art-1');
		expect(mocks.closeArtifactTab).not.toHaveBeenCalled();
	});

	it('sends nothing when the save fails, for a file with no id, or for another kind of tab', async () => {
		mocks.flushDraft.mockResolvedValue(false);
		await sendCommentsOnLeaving(doc);
		mocks.flushDraft.mockResolvedValue(true);
		await sendCommentsOnLeaving({ ...doc, artifactId: null } as ArtifactTab);
		await sendCommentsOnLeaving({ ...doc, kind: 'browser' } as ArtifactTab);
		expect(mocks.sendDocFeedback).not.toHaveBeenCalled();
	});

	it('says how to send them when the send fails, and nothing when the file is gone', async () => {
		mocks.sendDocFeedback.mockRejectedValueOnce(new DocFeedbackError(404));
		await sendCommentsOnLeaving(doc);
		expect(mocks.show).not.toHaveBeenCalled();
		mocks.sendDocFeedback.mockRejectedValueOnce(new DocFeedbackError(500));
		await sendCommentsOnLeaving(doc);
		expect(mocks.show).toHaveBeenCalledWith("Couldn’t send your comments. Reopen the document to send them.", 'error');
	});
});

describe('requestArtifactTabClose', () => {
	it('closes the tab after a clean save without waiting for the open batch to send', async () => {
		mocks.sendDocFeedback.mockReturnValue(new Promise(() => {}));
		void requestArtifactTabClose('t1', doc, vi.fn());
		await vi.waitFor(() => expect(mocks.closeArtifactTab).toHaveBeenCalledWith('t1', 'tab-1'));
		expect(mocks.closeTabWithSaveGate).toHaveBeenCalledWith({ instanceId: 'tab-1' }, expect.any(Object));
		expect(mocks.sendDocFeedback).toHaveBeenCalledWith('art-1');
	});

	it('tells the save gate whether the person pressed close', async () => {
		await requestArtifactTabClose('t1', doc, vi.fn(), true);
		await requestArtifactTabClose('t1', doc, vi.fn());
		expect(mocks.closeTabWithSaveGate.mock.calls.map(([, callbacks]) => callbacks.pressed)).toEqual([true, false]);
	});

	it('closes an image open over the document when a pressed close is held, and leaves it for a close nobody pressed', async () => {
		mocks.closeTabWithSaveGate.mockImplementation(async (_target, callbacks) => { callbacks.onBringIntoView(); return { closed: false }; });
		const image = { src: '/a.png', alt: '', from: 0, to: 1, scrollTop: 0, top: 0 };
		openTabDocumentImage('t1', 'tab-1', image);
		const bringIntoView = vi.fn();
		await requestArtifactTabClose('t1', doc, bringIntoView);
		expect(tabViewState('t1', 'tab-1')?.documentImage).toBeDefined();
		await requestArtifactTabClose('t1', doc, bringIntoView, true);
		expect(tabViewState('t1', 'tab-1')?.documentImage).toBeUndefined();
		expect(bringIntoView).toHaveBeenCalledTimes(2);
	});


	it('neither sends nor closes when the pending save fails', async () => {
		mocks.closeTabWithSaveGate.mockImplementation(async () => ({ closed: false }));
		await requestArtifactTabClose('t1', doc, vi.fn());
		expect(mocks.sendDocFeedback).not.toHaveBeenCalled();
		expect(mocks.closeArtifactTab).not.toHaveBeenCalled();
	});

	it('closes and says how to recover when the send fails', async () => {
		mocks.sendDocFeedback.mockRejectedValue(new TypeError('Failed to fetch'));
		await requestArtifactTabClose('t1', doc, vi.fn());
		expect(mocks.closeArtifactTab).toHaveBeenCalledWith('t1', 'tab-1');
		expect(mocks.show).toHaveBeenCalledWith("Couldn’t send your comments. Reopen the document to send them.", 'error');
	});

	it('closes silently when the artifact is gone', async () => {
		mocks.sendDocFeedback.mockRejectedValue(new DocFeedbackError(404));
		await requestArtifactTabClose('t1', doc, vi.fn());
		expect(mocks.closeArtifactTab).toHaveBeenCalledWith('t1', 'tab-1');
		expect(mocks.show).not.toHaveBeenCalled();
	});

	it('closes a subagent tab without a save gate or send and returns to its plan node', async () => {
		const subagent = { kind: 'subagent', instanceId: 'tab-2', threadId: 'child' } as unknown as ArtifactTab;
		await requestArtifactTabClose('t1', subagent, vi.fn());
		expect(mocks.closeTabWithSaveGate).not.toHaveBeenCalled();
		expect(mocks.sendDocFeedback).not.toHaveBeenCalled();
		expect(mocks.closeArtifactTab).toHaveBeenCalledWith('t1', 'tab-2');
		expect(mocks.setActiveSurface).toHaveBeenCalledWith('t1', 'chat');
		expect(mocks.returnToPlanNode).toHaveBeenCalledWith(subagent);
	});
});
