import { beforeEach, describe, expect, it } from 'vitest';
import { get } from 'svelte/store';
import { emailDraftHeaders, noteActionState, noteDocumentLoad, noteLiveHeader } from './emailDraftHeaders';

const draft = (text: string) => ({ id: 'draft-1', header: { text, recipients: [] } });

beforeEach(() => emailDraftHeaders.set({}));

describe('the email-draft readings', () => {
	it('takes a load that found the draft record, and a later live frame’s reading of the same document', () => {
		noteDocumentLoad('a1', { ...draft('To: dana@example.com'), state: 'sent' });
		noteLiveHeader('a1', draft('To: dana@example.com, sam@example.com'));
		expect(get(emailDraftHeaders).a1.header.text).toBe('To: dana@example.com, sam@example.com');
		expect(get(emailDraftHeaders).a1.state).toBe('sent');
	});

	it('forgets a document whose load found no draft record, and leaves the others', () => {
		noteDocumentLoad('a1', draft('To: dana@example.com'));
		noteDocumentLoad('a2', draft('To: sam@example.com'));
		noteDocumentLoad('a1', null);
		expect(Object.keys(get(emailDraftHeaders))).toEqual(['a2']);
	});

	it('keeps how a draft ended when an older load arrives, and takes the reading of a different draft in its file', () => {
		noteDocumentLoad('a1', { ...draft('To: dana@example.com'), state: 'open' });
		noteActionState('a1', 'draft-1', 'sent', ['lee@example.com']);
		noteDocumentLoad('a1', { ...draft('To: dana@example.com'), state: 'sending' });
		expect(get(emailDraftHeaders).a1).toMatchObject({ state: 'sent', notDeliveredTo: ['lee@example.com'] });
		noteDocumentLoad('a1', { ...draft('To: dana@example.com'), id: 'draft-2', state: 'open' });
		expect(get(emailDraftHeaders).a1.state).toBe('open');
		expect(get(emailDraftHeaders).a1.notDeliveredTo).toBeUndefined();
	});

	it('ignores a frame with no reading or no document, so an ordinary document never becomes an email', () => {
		noteLiveHeader('a1', undefined);
		noteLiveHeader(undefined, draft('To: x'));
		noteDocumentLoad(null, draft('To: x'));
		expect(get(emailDraftHeaders)).toEqual({});
	});
});
