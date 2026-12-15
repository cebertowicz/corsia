import { afterEach, describe, expect, it, vi } from 'vitest';
import { fetchSaveOffer, saveOffer } from './savedLoginOffer';

const answer = (status: number, body: unknown) => vi.stubGlobal('fetch', vi.fn(async () => ({ ok: status >= 200 && status < 300, status, json: async () => body })));

afterEach(() => {
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

describe('saveOffer: whose words the person reads', () => {
	it('reports a save', async () => {
		const place = { everyone: false, projects: [], outside: true, agents: [] };
		answer(200, { saved: true, place });
		expect(await saveOffer('thread', 'offer-1', place)).toEqual({ saved: true, place });
	});

	it('posts the shown offer id and selection for a new login, and the id for an update', async () => {
		const place = { everyone: false, projects: [], outside: true, agents: [] };
		answer(200, { saved: true, place });
		await saveOffer('thread', 'offer-1', place);
		await saveOffer('thread', 'offer-1');
		const calls = vi.mocked(fetch).mock.calls;
		expect(JSON.parse(calls[0][1]!.body as string)).toEqual({ thread_id: 'thread', offer_id: 'offer-1', selection: place });
		expect(JSON.parse(calls[1][1]!.body as string)).toEqual({ thread_id: 'thread', offer_id: 'offer-1' });
	});

	it.each([404, 409])('passes the server’s sentence through for a %i', async (status) => {
		vi.spyOn(console, 'error').mockImplementation(() => {});
		answer(status, { detail: 'Saving isn’t available for this sign-in. Unless the login is already saved, it’s offered again the next time you sign in.' });
		expect(await saveOffer('thread', 'offer-1')).toEqual({ saved: false, message: 'Saving isn’t available for this sign-in. Unless the login is already saved, it’s offered again the next time you sign in.', status });
	});

	it.each([400, 401, 403, 422, 500, 503])('gives no message for a %i, whatever its body says, so the pane says its own line', async (status) => {
		vi.spyOn(console, 'error').mockImplementation(() => {});
		answer(status, { detail: 'Text written for an agent or the session.' });
		expect(await saveOffer('thread', 'offer-1')).toEqual({ saved: false, message: null, status });
	});

	it('gives no message for a 404 or 409 whose body has no usable text', async () => {
		vi.spyOn(console, 'error').mockImplementation(() => {});
		for (const body of ['gone', {}, { detail: '  ' }, { detail: [{ msg: 'x' }] }]) {
			answer(409, body);
			expect(await saveOffer('thread', 'offer-1')).toEqual({ saved: false, message: null, status: 409 });
		}
	});

	it('gives no message when the request throws', async () => {
		vi.spyOn(console, 'error').mockImplementation(() => {});
		vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('offline'); }));
		expect(await saveOffer('thread', 'offer-1')).toEqual({ saved: false, message: null, status: 0 });
	});
});

describe('fetchSaveOffer: what counts as an offer', () => {
	it('reads no offer when the answer carries no id, as for a missing username', async () => {
		vi.spyOn(console, 'error').mockImplementation(() => {});
		vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ offer: { site: 'https://example.com', domain: 'example.com', username: 'sam@example.com', update: false } }) })));
		expect(await fetchSaveOffer('thread')).toBeNull();
	});

	it('reads the offer with its id', async () => {
		vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ offer: { site: 'https://example.com', domain: 'example.com', username: 'sam@example.com', update: false, offer_id: 'offer-1' } }) })));
		expect(await fetchSaveOffer('thread')).toEqual({ site: 'https://example.com', domain: 'example.com', username: 'sam@example.com', update: false, offer_id: 'offer-1' });
	});
});