import { afterEach, describe, expect, it, vi } from 'vitest';
import { saveOffer } from './savedLoginOffer';

const answer = (status: number, body: unknown) => vi.stubGlobal('fetch', vi.fn(async () => ({ ok: status >= 200 && status < 300, status, json: async () => body })));

afterEach(() => {
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

describe('saveOffer: whose words the person reads', () => {
	it('reports a save', async () => {
		const place = { everyone: false, projects: [], outside: true, agents: [] };
		answer(200, { saved: true, place });
		expect(await saveOffer('thread', place)).toEqual({ saved: true, place });
	});

	it('sends only the selection and thread for a new login, and only the thread for an update', async () => {
		const place = { everyone: false, projects: [], outside: true, agents: [] };
		answer(200, { saved: true, place });
		await saveOffer('thread', place);
		await saveOffer('thread');
		const calls = vi.mocked(fetch).mock.calls;
		expect(JSON.parse(calls[0][1]!.body as string)).toEqual({ thread_id: 'thread', selection: place });
		expect(JSON.parse(calls[1][1]!.body as string)).toEqual({ thread_id: 'thread' });
	});

	it.each([404, 409])('passes the server’s sentence through for a %i', async (status) => {
		vi.spyOn(console, 'error').mockImplementation(() => {});
		answer(status, { detail: 'Saving isn\u2019t available for this sign-in. Unless the login is already saved, it\u2019s offered again the next time you sign in.' });
		expect(await saveOffer('thread')).toEqual({ saved: false, message: 'Saving isn\u2019t available for this sign-in. Unless the login is already saved, it\u2019s offered again the next time you sign in.' });
	});

	it.each([400, 401, 403, 422, 500, 503])('gives no message for a %i, whatever its body says, so the pane says its own line', async (status) => {
		vi.spyOn(console, 'error').mockImplementation(() => {});
		answer(status, { detail: 'Text written for an agent or the session.' });
		expect(await saveOffer('thread')).toEqual({ saved: false, message: null });
	});

	it('gives no message for a 404 or 409 whose body has no usable text', async () => {
		vi.spyOn(console, 'error').mockImplementation(() => {});
		for (const body of ['gone', {}, { detail: '  ' }, { detail: [{ msg: 'x' }] }]) {
			answer(409, body);
			expect(await saveOffer('thread')).toEqual({ saved: false, message: null });
		}
	});

	it('gives no message when the request throws', async () => {
		vi.spyOn(console, 'error').mockImplementation(() => {});
		vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('offline'); }));
		expect(await saveOffer('thread')).toEqual({ saved: false, message: null });
	});
});
