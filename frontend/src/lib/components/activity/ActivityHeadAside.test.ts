import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ActivityQueueItem } from '$lib/api/activityQueue';
import { activityFillApproval, activityFrameItems, activityItem, activityQueueBody } from '$lib/__tests__/fixtures/attentionQueue';

const { listeners, mobile, mutate } = vi.hoisted(() => ({
	listeners: new Map<string, () => void>(),
	mobile: { store: null as null | import('svelte/store').Writable<boolean> },
	mutate: vi.fn(),
}));
vi.mock('$lib/stores/viewport', async (original) => {
	const { writable } = await import('svelte/store');
	mobile.store = writable(false);
	return { ...(await original<typeof import('$lib/stores/viewport')>()), isMobile: mobile.store };
});
vi.mock('$lib/ws/events', () => ({ on: (event: string, handler: () => void) => { listeners.set(event, handler); return () => listeners.delete(event); } }));
vi.mock('$lib/ws', () => ({ on: () => () => {} }));
vi.mock('$lib/api/plans', async (original) => ({ ...(await original<typeof import('$lib/api/plans')>()), mutateUserTask: mutate }));
vi.mock('$lib/product_events', () => ({ emitProductEvent: vi.fn() }));

import ActivityHeaderHost from './ActivityHeaderHost.test.svelte';
import { connectionState } from '$lib/stores/connection';

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let served: ActivityQueueItem[] = [];

/** Every kind that shows the control: the drawn to-dos, a draft and a waiting approval. */
const everyKind = () => [
	...activityFrameItems(),
	activityItem({ key: 'draft:missing', kind: 'draft', title: 'Email draft', detail: { artifact_id: 'art-draft', missing: true } }),
	activityFillApproval(),
];

async function settle() {
	for (let i = 0; i < 8; i += 1) {
		await Promise.resolve();
		await tick();
	}
	flushSync();
}

const rows = () => [...host.querySelectorAll<HTMLButtonElement>('[data-activity-row]')];
const done = () => [...host.querySelectorAll('button')].find((button) => button.textContent?.trim() === 'Done');
const headControl = () => host.querySelector('[data-test-header] button')?.getAttribute('aria-label') ?? null;

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	served = everyKind();
	mobile.store!.set(false);
	connectionState.set('connected');
	vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
		const queue = String(input).includes('/api/attention/queue');
		return { ok: queue, status: queue ? 200 : 404, json: async () => (queue ? activityQueueBody(served) : {}) } as Response;
	}));
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
	vi.unstubAllGlobals();
});

describe('the open item’s set-aside control in the header', () => {
	it.each(everyKind().map((item, index) => [index, item.kind, item.title] as const))(
		'goes when open item %i (%s) leaves the list, and comes back for the next one opened', async (index, _kind, title) => {
			component = mount(ActivityHeaderHost, { target: host });
			await settle();
			rows()[index].click();
			await settle();
			expect(headControl()).toBe(`Set aside ${title}`);

			served = served.filter((_, at) => at !== index);
			listeners.get('plans_changed')!();
			await settle();
			expect(headControl()).toBeNull();

			const next = served[0];
			rows().find((row) => row.textContent?.includes(next.title))!.click();
			await settle();
			expect(headControl()).toBe(`Set aside ${next.title}`);
		},
	);

	it.each([['a wide window', false], ['a phone', true]])('follows Done through the list to its last task on %s', async (_width, phone) => {
		mobile.store!.set(phone);
		const task = everyKind().find((item) => item.kind === 'task')!;
		served = ['one', 'two', 'three'].map((id) => ({
			...task, key: `task:${id}`, external_id: id, title: `Task ${id}`, detail: { plan_id: 'plan', node_id: id, revision: 1, description: 'Do it.' },
		}));
		mutate.mockImplementation(async (_plan: string, _action: string, node: string) => {
			served = served.filter((item) => item.external_id !== node);
			return { status: 'success' };
		});
		component = mount(ActivityHeaderHost, { target: host });
		await settle();
		rows()[0].click();
		await settle();
		for (const [left, next] of [[2, 'Set aside Task two'], [1, 'Set aside Task three'], [0, null]] as const) {
			done()!.click();
			await settle();
			expect(rows()).toHaveLength(left);
			expect(headControl()).toBe(next);
		}
	});

	it.each([['a wide window', false], ['a phone', true]])('opens nothing from Later after the last Done in Today on %s', async (_width, phone) => {
		mobile.store!.set(phone);
		const task = everyKind().find((item) => item.kind === 'task')!;
		served = (['today', 'today', 'later'] as const).map((place, at) => ({
			...task, key: `task:${at}`, external_id: `${at}`, title: `Task ${at}`, place, detail: { plan_id: 'plan', node_id: `${at}`, revision: 1, description: 'Do it.' },
		}));
		mutate.mockImplementation(async (_plan: string, _action: string, node: string) => {
			served = served.filter((item) => item.external_id !== node);
			return { status: 'success' };
		});
		component = mount(ActivityHeaderHost, { target: host });
		await settle();
		rows()[0].click();
		await settle();
		done()!.click();
		await settle();
		expect(headControl()).toBe('Set aside Task 1');
		done()!.click();
		await settle();
		expect(served.map((item) => item.title)).toEqual(['Task 2']);
		expect(headControl()).toBeNull();
		expect(done()).toBeUndefined();
		expect(host.textContent).toContain('Nothing needs you today.');
	});
});
