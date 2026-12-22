import { describe, expect, it } from 'vitest';
import * as Y from 'yjs';
import { LiveDocumentSession } from './liveDocumentSession';

function session() {
	const sent: Record<string, any>[] = [];
	const live = new LiveDocumentSession({
		artifactId: 'artifact', storeId: 'store', doc: new Y.Doc(), writable: false,
		send: (frame) => { sent.push(frame); return true; },
	});
	const server = new Y.Doc();
	const open = () => live.opened(Y.encodeStateAsUpdate(server), Y.encodeStateVector(server));
	const focus = () => sent.filter(frame => frame.type === 'doc_focus').map(frame => frame.focused);
	return { live, open, focus, sent };
}

describe('live session focus', () => {
	it('tells the server when the document comes into and out of view, once per change', () => {
		const { live, open, focus, sent } = session();
		open();
		live.focus(true);
		live.focus(true);
		live.focus(false);
		expect(focus()).toEqual([true, false]);
		expect(sent.find(frame => frame.type === 'doc_focus')).toMatchObject({ artifact_id: 'artifact', store_id: 'store' });
	});

	it('says a document is looked at once its open lands, and again after a reconnect', () => {
		const { live, open, focus } = session();
		live.focus(true);
		expect(focus()).toEqual([]);
		open();
		expect(focus()).toEqual([true]);
		live.disconnected();
		open();
		expect(focus()).toEqual([true, true]);
	});

	it('sends nothing on reopen for a document out of view', () => {
		const { live, open, focus } = session();
		open();
		live.disconnected();
		open();
		expect(focus()).toEqual([]);
	});
});
