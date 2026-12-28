import { afterEach, describe, expect, it, vi } from 'vitest';
import { openBrowserUrl } from './browser';

function refuse(status: number, body: string) {
	vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(body, { status })));
}

afterEach(() => vi.unstubAllGlobals());

describe('openBrowserUrl', () => {
	it.each([422, 409])('reports only the server’s sentence for a refused address (%i)', async (status) => {
		refuse(status, JSON.stringify({ detail: 'Browser URL must be http or https' }));
		await expect(openBrowserUrl('thread', 'ftp://example.test')).rejects.toMatchObject({
			status, message: 'Browser URL must be http or https',
		});
	});

	it.each([
		['is not JSON', '<html>Bad gateway</html>'],
		['is empty', ''],
		['has no detail', '{}'],
		['has a detail that is not a sentence', JSON.stringify({ detail: [{ msg: 'Field required' }] })],
		['has an empty detail', JSON.stringify({ detail: '' })],
	])('falls back to plain words when the answer %s', async (_case, body) => {
		refuse(502, body);
		await expect(openBrowserUrl('thread', 'https://example.test')).rejects.toMatchObject({
			status: 502, message: 'request failed',
		});
	});
});
