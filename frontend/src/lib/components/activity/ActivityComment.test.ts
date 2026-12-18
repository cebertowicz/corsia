import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ActivityQueueItem } from '$lib/api/activityQueue';
import { activityItem, activityQueueBody, decisionDetail } from '$lib/__tests__/fixtures/attentionQueue';

vi.mock('$lib/stores/viewport', async (original) => {
	const { writable } = await import('svelte/store');
	return { ...(await original<typeof import('$lib/stores/viewport')>()), isMobile: writable(false) };
});
vi.mock('$lib/ws/events', () => ({ on: () => () => {} }));
vi.mock('$lib/ws', () => ({ on: () => () => {} }));
vi.mock('$lib/product_events', () => ({ emitProductEvent: vi.fn() }));
/** What the person's words travel on, and what a settle goes through: stubbed so a test can read the call. */
type Send = (threadId: string, content: string) => string | null;
type SettleTask = (
	planId: string, operation: string, nodeId: string, revision: number, mutationId: string, reason?: string,
) => Promise<{ status: string }>;
const send = vi.hoisted(() => vi.fn<Send>());
const settleTask = vi.hoisted(() => vi.fn<SettleTask>());
vi.mock('$lib/ws/send', () => ({ sendMessage: send, hasActiveTurn: () => false }));
vi.mock('$lib/api/plans', () => ({ mutateUserTask: settleTask, newPlanMutationId: () => 'mutation-1' }));

import ActivityView from './ActivityView.svelte';
import { connectionState } from '$lib/stores/connection';

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let served: ActivityQueueItem[] = [];

const respond = (status: number, body: unknown) => ({ ok: status < 400, status, json: async () => body }) as Response;
async function settle() {
	for (let i = 0; i < 6; i += 1) { await Promise.resolve(); await tick(); }
	flushSync();
}
const rows = () => [...host.querySelectorAll<HTMLElement>('[data-activity-row]')];
const pane = () => host.querySelector<HTMLElement>('.pane-col')!;
const buttons = () => [...host.querySelectorAll<HTMLButtonElement>('.rb-actions button')];
const buttonNamed = (name: string, root: ParentNode = host) =>
	[...root.querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent?.trim() === name);
const field = () => host.querySelector<HTMLTextAreaElement>('.cmt-field')!;

function taskItem(over: Partial<ActivityQueueItem> = {}): ActivityQueueItem {
	return activityItem({
		key: 'task:parking', kind: 'task', title: 'Renew the parking permit',
		detail: { plan_id: 'plan-1', node_id: 'node-1', revision: 3 }, ...over,
	});
}

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	connectionState.set('connected');
	send.mockClear();
	send.mockImplementation(() => 'input-1');
	settleTask.mockClear();
	settleTask.mockImplementation(async () => ({ status: 'success' as const }));
	served = [taskItem()];
	vi.stubGlobal('fetch', vi.fn(async () => respond(200, activityQueueBody(served))));
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
	vi.unstubAllGlobals();
});

/** Open one item's pane, so its band is on the page. */
async function open(title: string) {
	component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
	await settle();
	rows().find((row) => row.textContent?.includes(title))!.click();
	await settle();
}

describe('commenting on an Activity item', () => {
	it('puts Comment beside the item’s own controls, and opens a field when it is pressed', async () => {
		await open('Renew the parking permit');
		expect(buttons().map((b) => b.textContent?.trim())).toEqual(['Comment', 'Won’t do', 'Done']);
		expect(host.querySelector('.cmt-field')).toBeNull();

		buttonNamed('Comment', pane())!.click();
		await settle();
		expect(field()).toBeTruthy();
		expect(document.activeElement).toBe(field());
	});

	it('sends what was typed to the agent that raised the item, as the person’s own typing in that chat', async () => {
		await open('Renew the parking permit');
		buttonNamed('Comment', pane())!.click();
		await settle();
		field().value = 'The permit office moved online.';
		field().dispatchEvent(new Event('input', { bubbles: true }));
		await settle();

		buttonNamed('Send', pane())!.click();
		await settle();
		expect(send).toHaveBeenCalledTimes(1);
		expect(send.mock.calls[0][0]).toBe('thread-governance');
		expect(send.mock.calls[0][1]).toBe('Comment on task "Renew the parking permit": The permit office moved online.');
		// The default delivery intent: no extra message arguments, so it lands as any message from them would.
		expect(send.mock.calls[0]).toHaveLength(2);
		expect(host.querySelector('.cmt-field')).toBeNull();
	});

	it('says the words went in the band’s own line, puts Open chat where Comment was, and settles nothing', async () => {
		await open('Renew the parking permit');
		const line = () => pane().querySelector('.rb-ask-full, .rb-dock-q')?.textContent ?? '';
		expect(line()).toContain('A step only you can do');
		buttonNamed('Comment', pane())!.click();
		await settle();
		field().value = 'Not this week.';
		field().dispatchEvent(new Event('input', { bubbles: true }));
		await settle();
		buttonNamed('Send', pane())!.click();
		await settle();

		expect(line()).toContain('Comment sent');
		// The same three controls in the same row: no receipt row is added.
		expect(buttons().map((b) => b.textContent?.trim())).toEqual(['Open chat', 'Won’t do', 'Done']);
		expect(document.activeElement).toBe(buttonNamed('Open chat', pane()));
		expect(settleTask).not.toHaveBeenCalled();
		expect(rows().some((row) => row.textContent?.includes('Renew the parking permit'))).toBe(true);
	});

	it('keeps the words when the socket could not take them, and says so', async () => {
		send.mockImplementation(() => null);
		await open('Renew the parking permit');
		buttonNamed('Comment', pane())!.click();
		await settle();
		field().value = 'Try this again.';
		field().dispatchEvent(new Event('input', { bubbles: true }));
		await settle();
		buttonNamed('Send', pane())!.click();
		await settle();

		expect(pane().querySelector('[role="alert"]')!.textContent).toContain('Connection lost before CORSIA could accept this.');
		expect(field().value).toBe('Try this again.');
		expect(buttonNamed('Open chat', pane())).toBeUndefined();
	});

	it('makes Send the band’s one filled button while the field is up', async () => {
		await open('Renew the parking permit');
		expect(buttonNamed('Done', pane())!.classList.contains('primary')).toBe(true);
		buttonNamed('Comment', pane())!.click();
		await settle();
		const filled = buttons().filter((b) => b.classList.contains('primary')).map((b) => b.textContent?.trim());
		expect(filled).toEqual(['Send']);
		buttonNamed('Cancel', pane())!.click();
		await settle();
		expect(buttonNamed('Done', pane())!.classList.contains('primary')).toBe(true);
	});

	it('closes the field on Escape and sends nothing', async () => {
		await open('Renew the parking permit');
		buttonNamed('Comment', pane())!.click();
		await settle();
		field().value = 'Changed my mind.';
		field().dispatchEvent(new Event('input', { bubbles: true }));
		await settle();
		field().dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
		await settle();

		expect(host.querySelector('.cmt-field')).toBeNull();
		expect(send).not.toHaveBeenCalled();
		expect(buttonNamed('Comment', pane())).toBeTruthy();
		expect(document.activeElement).toBe(buttonNamed('Comment', pane()));
	});

	it('gives an item with no source thread nothing to comment to', async () => {
		served = [taskItem({
			source: { ...activityItem({ key: 'task:parking', kind: 'task' }).source, thread_id: null },
		})];
		await open('Renew the parking permit');
		expect(buttonNamed('Comment', pane())).toBeUndefined();
		expect(buttonNamed('Done', pane())).toBeTruthy();
	});
});

describe('settling a task the person was asked to do', () => {
	it('drops the task as Won’t do, sending what was typed to the agent and keeping it as the reason', async () => {
		await open('Renew the parking permit');
		buttonNamed('Comment', pane())!.click();
		await settle();
		field().value = 'The car is sold.';
		field().dispatchEvent(new Event('input', { bubbles: true }));
		await settle();

		buttonNamed('Won’t do', pane())!.click();
		await vi.waitFor(() => expect(settleTask).toHaveBeenCalledTimes(1));
		// One field, one meaning: the words reach the agent exactly as they do with Done, and stay the reason.
		expect(send).toHaveBeenCalledTimes(1);
		expect(send.mock.calls[0][1]).toBe('Comment on task "Renew the parking permit": The car is sold.');
		expect(settleTask.mock.calls[0][1]).toBe('close_node');
		expect(settleTask.mock.calls[0][2]).toBe('node-1');
		expect(settleTask.mock.calls[0][3]).toBe(3);
		expect(settleTask.mock.calls[0][5]).toBe('The car is sold.');
	});

	it('leaves the task open when a Won’t do’s comment could not be sent', async () => {
		send.mockImplementation(() => null);
		await open('Renew the parking permit');
		buttonNamed('Comment', pane())!.click();
		await settle();
		field().value = 'The car is sold.';
		field().dispatchEvent(new Event('input', { bubbles: true }));
		await settle();

		buttonNamed('Won’t do', pane())!.click();
		await settle();
		expect(settleTask).not.toHaveBeenCalled();
		expect(pane().querySelector('[role="alert"]')!.textContent).toContain('Couldn’t send.');
		expect(field().value).toBe('The car is sold.');
	});

	it('drops the task with nothing typed, and lets the server record its own reason', async () => {
		await open('Renew the parking permit');
		buttonNamed('Won’t do', pane())!.click();
		await vi.waitFor(() => expect(settleTask).toHaveBeenCalledTimes(1));
		expect(settleTask.mock.calls[0][1]).toBe('close_node');
		expect(settleTask.mock.calls[0][5]).toBeUndefined();
	});

	it('sends a comment typed with Done first, and only then settles the task', async () => {
		await open('Renew the parking permit');
		buttonNamed('Comment', pane())!.click();
		await settle();
		field().value = 'Finished at the kiosk.';
		field().dispatchEvent(new Event('input', { bubbles: true }));
		await settle();

		buttonNamed('Done', pane())!.click();
		await vi.waitFor(() => expect(settleTask).toHaveBeenCalledTimes(1));
		expect(send.mock.calls[0][1]).toBe('Comment on task "Renew the parking permit": Finished at the kiosk.');
		expect(settleTask.mock.calls[0][1]).toBe('mark_done');
		// The field went with the send, so pressing Done again cannot send the words twice.
		expect(pane().querySelector('.cmt-field')).toBeNull();
	});

	it('leaves the task open when its comment could not be sent, and says so', async () => {
		send.mockImplementation(() => null);
		await open('Renew the parking permit');
		buttonNamed('Comment', pane())!.click();
		await settle();
		field().value = 'Finished at the kiosk.';
		field().dispatchEvent(new Event('input', { bubbles: true }));
		await settle();

		buttonNamed('Done', pane())!.click();
		await settle();
		expect(settleTask).not.toHaveBeenCalled();
		expect(pane().querySelector('[role="alert"]')!.textContent).toContain('Couldn’t send.');
		expect(field().value).toBe('Finished at the kiosk.');
	});

	it('settles with no comment at all, sending nothing', async () => {
		await open('Renew the parking permit');
		buttonNamed('Done', pane())!.click();
		await vi.waitFor(() => expect(settleTask).toHaveBeenCalledTimes(1));
		expect(settleTask.mock.calls[0][1]).toBe('mark_done');
		expect(send).not.toHaveBeenCalled();
	});
});

describe('a decision the person was asked to answer', () => {
	beforeEach(async () => {
		served = [activityItem({
			key: 'decision:1', kind: 'decision', external_id: 'decision-1', title: 'Where should decision state live?',
			detail: decisionDetail({ other_enabled: false }),
		})];
	});

	it('offers Comment beside Answer, and commenting never answers it', async () => {
		await open('Where should decision state live?');
		expect(buttons().map((b) => b.textContent?.trim())).toEqual(['Comment', 'Answer']);

		buttonNamed('Comment', pane())!.click();
		await settle();
		expect(field().placeholder).toContain('This doesn’t answer the decision.');
		field().value = 'Ask me again after the roadmap lands.';
		field().dispatchEvent(new Event('input', { bubbles: true }));
		await settle();
		buttonNamed('Send', pane())!.click();
		await settle();

		expect(send.mock.calls[0][1]).toBe('Comment on decision "Where should decision state live?": Ask me again after the roadmap lands.');
		expect(pane().querySelector('.rb-ask-full, .rb-dock-q')!.textContent).toContain('Comment sent');
		expect(buttonNamed('Open chat', pane())).toBeTruthy();
		// Answer is still there, untouched by the comment.
		expect(buttonNamed('Answer', pane())).toBeTruthy();
	});
});