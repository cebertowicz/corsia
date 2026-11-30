import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ActivityQueueItem } from '$lib/api/activityQueue';
import { activityFillApproval, activityItem, activityQueueBody } from '$lib/__tests__/fixtures/attentionQueue';

const { listeners } = vi.hoisted(() => ({ listeners: new Map<string, () => void>() }));
vi.mock('$lib/ws/events', () => ({ on: (event: string, handler: () => void) => { listeners.set(event, handler); return () => listeners.delete(event); } }));
vi.mock('$lib/ws', () => ({ on: () => () => {} }));
vi.mock('$lib/product_events', () => ({ emitProductEvent: vi.fn() }));

import ActivityView from './ActivityView.svelte';
import { connectionState } from '$lib/stores/connection';

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let served: ActivityQueueItem[] = [];
let queueHeaders: Record<string, string>[] = [];
let posts: { url: string; headers: Record<string, string>; body: Record<string, unknown> }[] = [];

const respond = (status: number, body: unknown) => ({ ok: status < 400, status, json: async () => body }) as Response;
async function settle() {
	for (let i = 0; i < 6; i += 1) { await Promise.resolve(); await tick(); }
	flushSync();
}
const rows = () => [...host.querySelectorAll<HTMLElement>('[data-activity-row]')];
const pane = () => host.querySelector<HTMLElement>('.pane-col')!;
const buttonNamed = (name: string) => [...host.querySelectorAll<HTMLButtonElement>('button')].find((b) => b.textContent?.trim() === name);

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	connectionState.set('connected');
	queueHeaders = [];
	posts = [];
	served = [
		activityItem({ key: 'task:plain', kind: 'task', title: 'A plain task', detail: { plan_id: 'p', node_id: 'n', revision: 1 } }),
		activityFillApproval(),
	];
	vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
		const url = String(input);
		const headers = (init?.headers ?? {}) as Record<string, string>;
		if (url.includes('/api/attention/queue')) {
			queueHeaders.push(headers);
			return respond(200, activityQueueBody(served));
		}
		if (url.includes('/api/host-access/leases/fills/')) {
			posts.push({ url, headers, body: JSON.parse(String(init?.body)) });
			served = served.filter((item) => item.kind !== 'approval');
			return respond(200, {});
		}
		return respond(404, {});
	}));
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
	vi.unstubAllGlobals();
});

describe('a fill approval in Activity', () => {
	it('is listed as an Approval row among the other rows, and the queue read is the person’s own app', async () => {
		component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
		await settle();
		const row = rows().find((r) => r.textContent?.includes('On example.com, sign in as me@example.com'))!;
		expect(row.textContent).toContain('Approval');
		expect(rows()).toHaveLength(2);
		expect(queueHeaders[0]['X-CORSIA-Interactive-UI']).toBe('1');
	});

	it('opens the chat’s approval panel, whose Approve calls the host-access endpoint and then leaves the list', async () => {
		component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
		await settle();
		rows().find((r) => r.textContent?.includes('sign in as'))!.click();
		await settle();
		expect(pane().textContent).toContain('Sign in with a saved login');
		expect(pane().textContent).toContain('CORSIA fills in the password on this site for the agent. The agent never sees it.');
		expect(pane().textContent).toContain('me@example.com');
		buttonNamed('Approve')!.click();
		await vi.waitFor(() => expect(posts).toHaveLength(1));
		expect(posts[0].url).toContain('/api/host-access/leases/fills/fill-1/approve');
		expect(posts[0].headers['X-CORSIA-User-Decision']).toBe('cap-1');
		expect(posts[0].body).toMatchObject({ revision: 1, application_hash: 'hash-1', duration_seconds: 900 });
		await vi.waitFor(() => expect(rows().some((r) => r.textContent?.includes('sign in as'))).toBe(false));
	});

	it('Reject uses the reject endpoint, and a saved item shows its label', async () => {
		served = [activityFillApproval({ id: 'fill-2', fill_kind: 'item', item_label: 'Member number', username: '' })];
		component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
		await settle();
		rows()[0].click();
		await settle();
		expect(rows()[0].textContent).toContain('On example.com, fill in Member number');
		expect(pane().textContent).toContain('Use a saved item');
		expect(pane().textContent).toContain('Member number');
		buttonNamed('Reject')!.click();
		await vi.waitFor(() => expect(posts).toHaveLength(1));
		expect(posts[0].url).toContain('/fills/fill-2/reject');
		await vi.waitFor(() => expect(rows()).toHaveLength(0));
	});

	it('re-reads when the host-access nudge arrives', async () => {
		served = [];
		component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
		await settle();
		expect(rows()).toHaveLength(0);
		served = [activityFillApproval()];
		listeners.get('host_access_changed')!();
		await vi.waitFor(() => expect(rows()).toHaveLength(1));
	});
});
