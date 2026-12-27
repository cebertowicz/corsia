import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import PlanTree from '$lib/components/plans/PlanTree.svelte';
import { node } from './fixtures/planTreeNode';
import { withFolds } from './fixtures/planFolds';

const { apiFetch } = vi.hoisted(() => ({ apiFetch: vi.fn() }));
vi.mock('$lib/api/request', async (importOriginal) => ({
	...(await importOriginal<typeof import('$lib/api/request')>()),
	apiFetch,
}));
import { moveAsk, readNodeAsk, restoreAsk } from '$lib/api/activityQueue';

/** Every request the page sent, each answered by the test. */
interface Sent { url: string; answer: (body: unknown, status?: number) => void }
let sent: Sent[] = [];
const reads = () => sent.filter(({ url }) => url.startsWith('/api/attention/places/nodes/'));
const ask = (place: 'today' | 'later') => ({
	ask: { key: 'task:task', place }, node_revision: 3, server_now: '2026-12-17T20:00:00+00:00', time_zone: 'UTC',
});

const settle = () => new Promise((resolve) => setTimeout(resolve));

beforeEach(() => {
	sent = [];
	apiFetch.mockReset();
	apiFetch.mockImplementation((url: string) => new Promise<Response>((resolve) => {
		sent.push({ url, answer: (body, status = 200) => resolve(new Response(JSON.stringify(body), { status })) });
	}));
});

// A read left running would be joined by the next test.
afterEach(async () => {
	for (let answered = 0; answered < sent.length; await settle()) {
		while (answered < sent.length) sent[answered++].answer(ask('today'));
	}
});

describe('reading a plan row’s ask', () => {
	it('joins a read of the same row that is still running, and reads again once it has answered', async () => {
		const first = readNodeAsk('task');
		const second = readNodeAsk('task');
		expect(reads()).toHaveLength(1);
		reads()[0].answer(ask('later'));
		expect((await first).ask?.place).toBe('later');
		expect(await second).toEqual(await first);

		void readNodeAsk('task');
		expect(reads()).toHaveLength(2);
	});

	it('gives another row its own read', () => {
		void readNodeAsk('first');
		void readNodeAsk('second');
		expect(reads().map(({ url }) => url.split('/').at(-1))).toEqual(['first', 'second']);
	});

	it('fails everyone who joined a read that fails, and reads again after it', async () => {
		const joined = [readNodeAsk('task'), readNodeAsk('task')];
		reads()[0].answer({}, 503);
		expect((await Promise.allSettled(joined)).map(({ status }) => status)).toEqual(['rejected', 'rejected']);
		void readNodeAsk('task');
		expect(reads()).toHaveLength(2);
	});

	for (const [name, change] of [
		['a move', () => moveAsk('task:task', 'later')],
		['an Undo', () => restoreAsk('task:task', {})],
	] as const) {
		it(`never joins a read that began before ${name} was saved: one read follows it`, async () => {
			const before = readNodeAsk('task');
			const saving = change();
			sent.find(({ url }) => !url.includes('/nodes/'))!.answer({ replaced: {} });
			await saving;

			const after = readNodeAsk('task');
			const joined = readNodeAsk('task');
			expect(reads()).toHaveLength(1);
			reads()[0].answer(ask('today'));
			expect((await before).ask?.place).toBe('today');
			await settle();
			expect(reads()).toHaveLength(2);
			reads()[1].answer(ask('later'));
			expect([(await after).ask?.place, (await joined).ask?.place]).toEqual(['later', 'later']);
		});
	}

	it('never joins a read that began while a move was being saved, saved or refused', async () => {
		const saving = moveAsk('task:task', 'later');
		void readNodeAsk('task');
		sent[0].answer({ detail: 'No.' }, 409);
		await expect(saving).rejects.toThrow('No.');
		void readNodeAsk('task');
		expect(reads()).toHaveLength(1);
		reads()[0].answer(ask('today'));
		await settle();
		expect(reads()).toHaveLength(2);
	});

	it('reads a row that changed once more, after the read of the row as it was', async () => {
		const old = readNodeAsk('task', 3);
		const changed = readNodeAsk('task', 4);
		const joined = readNodeAsk('task', 4);
		expect(reads()).toHaveLength(1);
		reads()[0].answer({ ...ask('today'), ask: null });
		expect((await old).ask).toBeNull();
		await settle();
		expect(reads()).toHaveLength(2);
		reads()[1].answer(ask('later'));
		expect([(await changed).ask?.place, (await joined).ask?.place]).toEqual(['later', 'later']);
	});

	it('sends the read that waits its turn when the one before it fails', async () => {
		const old = readNodeAsk('task', 3);
		const changed = readNodeAsk('task', 4);
		reads()[0].answer({}, 503);
		await expect(old).rejects.toThrow();
		await settle();
		expect(reads()).toHaveLength(2);
		reads()[1].answer(ask('later'));
		expect((await changed).ask?.place).toBe('later');
	});
});

describe('the plan’s menu on a slow read', () => {
	let host: HTMLElement;
	let component: Record<string, unknown> | null = null;
	const menu = () => document.body.querySelector<HTMLElement>('[role="menu"]');
	const press = (x: number) => host.querySelector('.tree-row')!
		.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: x, clientY: 30 }));
	async function drain() {
		for (let i = 0; i < 12; i += 1) { await Promise.resolve(); await tick(); }
		flushSync();
	}

	beforeEach(() => {
		vi.useFakeTimers();
		host = document.createElement('div');
		document.body.appendChild(host);
		component = mount(PlanTree, {
			target: host,
			props: withFolds({
				nodes: [node({ id: 'task', title: 'Write the report', assignee: 'user', requires_user_action: true, ask_open: true, user_actions: ['mark_done', 'close_node'] })],
				onUserAction: vi.fn(),
			}),
		});
		flushSync();
	});
	afterEach(() => {
		if (component) unmount(component);
		component = null;
		host.remove();
		vi.useRealTimers();
	});

	it('sends one read when the same row is pressed twice before it answers', async () => {
		press(40);
		await drain();
		press(60);
		await drain();
		expect(reads()).toHaveLength(1);
		expect(menu()).toBeNull();

		reads()[0].answer(ask('later'));
		await vi.advanceTimersByTimeAsync(0);
		await drain();
		expect(document.body.querySelectorAll('[role="menu"]')).toHaveLength(1);
		expect(menu()!.querySelector('[role="menuitem"]')!.textContent).toContain('Back to Today');
	});

	it('joins the read still running when a menu that opened without it is closed and opened again', async () => {
		press(40);
		await vi.advanceTimersByTimeAsync(400);
		await drain();
		menu()!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
		await drain();
		expect(menu()).toBeNull();
		press(40);
		await drain();
		expect(reads()).toHaveLength(1);
	});
});
