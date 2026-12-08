import { describe, expect, it } from 'vitest';
import { afterFirstPage, trackFirstPage } from './chatFirstPage';

const settledWithin = async (p: Promise<void>) => {
	let done = false;
	void p.then(() => (done = true));
	for (let i = 0; i < 5; i++) await Promise.resolve();
	return done;
};

describe('chatFirstPage', () => {
	it('settles at once when no first page is being read', async () => {
		expect(await settledWithin(afterFirstPage('none'))).toBe(true);
	});

	it('waits for the chat first page and then forgets it', async () => {
		let resolve!: () => void;
		trackFirstPage('t1', new Promise<void>((r) => (resolve = r)));
		expect(await settledWithin(afterFirstPage('t1'))).toBe(false);
		resolve();
		expect(await settledWithin(afterFirstPage('t1'))).toBe(true);
	});

	it('never rejects when the first page fails', async () => {
		trackFirstPage('t2', Promise.reject(new Error('500')));
		await expect(afterFirstPage('t2')).resolves.toBeUndefined();
	});

	it('follows the newest read of a chat, not the one it replaced', async () => {
		let resolveOld!: () => void;
		trackFirstPage('t3', new Promise<void>((r) => (resolveOld = r)));
		trackFirstPage('t3', new Promise<void>(() => {}));
		resolveOld();
		expect(await settledWithin(afterFirstPage('t3'))).toBe(false);
	});
});
