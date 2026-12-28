import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ActivityQueueItem } from '$lib/api/activityQueue';
import { activityFillApproval, activityItem, activityQueueBody, decisionDetail } from '$lib/__tests__/fixtures/attentionQueue';

const { listeners, mobile } = vi.hoisted(() => ({ listeners: new Map<string, () => void>(), mobile: { store: null as null | import('svelte/store').Writable<boolean> } }));
vi.mock('$lib/stores/viewport', async (original) => {
	const { writable } = await import('svelte/store');
	mobile.store = writable(false);
	return { ...(await original<typeof import('$lib/stores/viewport')>()), isMobile: mobile.store };
});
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
/** The status the next decisions on a fill are refused with; null lets them through. */
let refuseFill: number | null = null;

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
	refuseFill = null;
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
			if (refuseFill) return respond(refuseFill, { detail: 'A current interactive user decision is required' });
			served = served.filter((item) => !url.includes(`/fills/${item.external_id}/`));
			return respond(200, {});
		}
		if (url.includes('/api/plans/decisions/') && url.endsWith('/answer')) {
			served = served.filter((item) => item.kind !== 'decision');
			return respond(200, { status: 'success' });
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

	it('wraps an approval row’s title whole while closed, and cuts a decision row’s to one line', async () => {
		served = [
			activityItem({ key: 'task:plain', kind: 'task', title: 'A plain task', detail: { plan_id: 'p', node_id: 'n', revision: 1 } }),
			activityItem({ key: 'decision:d1', kind: 'decision', external_id: 'decision-1', title: 'Where should decision state live?', detail: decisionDetail({ other_enabled: false }) }),
			activityFillApproval(),
		];
		component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
		await settle();
		rows().find((r) => r.textContent?.includes('A plain task'))!.click();
		await settle();
		const closed = rows().filter((r) => r.getAttribute('aria-current') !== 'true');
		const titleOf = (text: string) => closed.find((r) => r.textContent?.includes(text))!.querySelector('strong')!;
		expect(titleOf('sign in as me@example.com').classList.contains('one')).toBe(false);
		expect(titleOf('Where should decision state live?').classList.contains('one')).toBe(true);
	});

	it('lets a run over 26 characters in an approval title break only before a dot or after an at-sign, and leaves other titles whole', async () => {
		const long = activityFillApproval({ id: 'fill-long', domain: 'international-trade-association-example.org', username: 'accounts.payable.regional.office@international-trade-association-example.org' });
		served = [
			activityItem({ key: 'decision:d1', kind: 'decision', external_id: 'decision-1', title: 'Ship the saved-login change this week?', detail: decisionDetail({ other_enabled: false }) }),
			long,
			activityFillApproval({ id: 'fill-short' }),
		];
		component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
		await settle();
		const titleOf = (text: string) => rows().find((r) => r.textContent?.includes(text))!.querySelector('strong')!;
		const approval = titleOf('accounts.payable');
		expect(approval.textContent).toBe(long.title);
		// Six break points: one in the site and five in the address, each before a dot or after an at-sign, none at a hyphen.
		const nodes = [...approval.childNodes];
		let before = '';
		let breaks = 0;
		nodes.forEach((node, at) => {
			if (node.nodeName !== 'WBR') { before += node.textContent ?? ''; return; }
			breaks += 1;
			const after = nodes.slice(at + 1).map((n) => n.textContent ?? '').join('');
			expect(before.endsWith('@') || after.startsWith('.')).toBe(true);
		});
		expect(breaks).toBe(6);
		// A short address is one run: no break point, so it wraps whole at the spaces.
		const short = titleOf('On example.com, sign in as me@example.com');
		expect(short.textContent).toBe('On example.com, sign in as me@example.com');
		expect(short.querySelector('wbr')).toBeNull();
		expect(titleOf('Ship the saved-login').querySelector('wbr')).toBeNull();
		expect(titleOf('Ship the saved-login').textContent).toBe('Ship the saved-login change this week?');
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

	it('draws the pane’s own head for the approval: its kind, the agent and the status, with nothing to dismiss it', async () => {
		component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
		await settle();
		rows().find((r) => r.textContent?.includes('sign in as'))!.click();
		await settle();
		const head = pane().querySelector('.decision-head')!;
		expect(head.querySelector('.head-label')?.textContent).toBe('Sign in with a saved login');
		expect(head.querySelector('h2')?.textContent).toBe('Bookkeeper');
		expect(head.querySelector('.status')?.textContent).toBe('Needs approval');
		// The pane closes by its own list, so the sheet draws no Done.
		expect(head.querySelector('button')).toBeNull();
		expect(pane().querySelector('.head-done')).toBeNull();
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

	it.each([
		['Approve', 'Couldn’t approve the request. Try again.'],
		['Reject', 'Couldn’t reject the request. Try again.'],
	])('keeps Try again after %s is refused with 403, and says new details without it after a 409', async (button, line) => {
		component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
		await settle();
		rows().find((r) => r.textContent?.includes('sign in as'))!.click();
		await settle();
		const reads = queueHeaders.length;
		refuseFill = 403;
		buttonNamed(button)!.click();
		await vi.waitFor(() => expect(pane().querySelector('.decision-notice')?.textContent).toBe(line));
		await settle();
		expect(buttonNamed(button)!.disabled).toBe(false);
		// A press that failed leaves the list as it is; one refused for new details reads it again.
		expect(queueHeaders).toHaveLength(reads);

		refuseFill = 409;
		buttonNamed(button)!.click();
		await vi.waitFor(() => expect(pane().querySelector('.decision-notice')?.textContent)
			.toBe('This request has new details. Review them, then approve or reject it.'));
		await vi.waitFor(() => expect(queueHeaders.length).toBeGreaterThan(reads));
	});

	it.each(['Approve', 'Reject'])('sends the details the person saw when they change during a press on %s', async (button) => {
		component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
		await settle();
		rows().find((r) => r.textContent?.includes('sign in as'))!.click();
		await settle();
		const begins = () => buttonNamed(button)!.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true }));
		begins();
		served = [activityFillApproval({ revision: 2, username: 'other@example.com', decision_capability: 'cap-2' })];
		listeners.get('host_access_changed')!();
		await vi.waitFor(() => expect(pane().textContent).toContain('other@example.com'));

		refuseFill = 409;
		buttonNamed(button)!.click();
		await vi.waitFor(() => expect(pane().querySelector('.decision-notice')?.textContent)
			.toBe('This request has new details. Review them, then approve or reject it.'));
		expect(posts.map((post) => post.body.revision)).toEqual([1]);

		refuseFill = null;
		await vi.waitFor(() => expect(buttonNamed(button)!.disabled).toBe(false));
		begins();
		buttonNamed(button)!.click();
		await vi.waitFor(() => expect(posts.map((post) => post.body.revision)).toEqual([1, 2]));
	});

	it('names Approve and Reject in the paused line while offline, and disables both, as the Decision pane names Answer', async () => {
		component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
		await settle();
		rows().find((r) => r.textContent?.includes('sign in as'))!.click();
		await settle();
		expect(buttonNamed('Approve')!.disabled).toBe(false);
		connectionState.set('disconnected');
		await settle();
		expect(pane().textContent).toContain('Approving and rejecting are paused until this reconnects.');
		expect(pane().textContent).not.toContain('Answering is paused');
		expect(buttonNamed('Approve')!.disabled).toBe(true);
		expect(buttonNamed('Reject')!.disabled).toBe(true);
		connectionState.set('connected');
		await settle();
		expect(pane().textContent).not.toContain('paused until this reconnects');
		expect(buttonNamed('Approve')!.disabled).toBe(false);
	});

	it('breaks a long site, username or saved item in the panel only before a dot or after an at-sign, and leaves ordinary values whole', async () => {
		const username = 'accounts.payable.regional.office@international-trade-association-example.org';
		const label = 'Regional.office.payables.portal.membership.number.for.the.trade.association';
		const longSite = 'https://international-trade-association-example.org';
		served = [
			activityFillApproval({ id: 'fill-long', site: longSite, username }),
			activityFillApproval({ id: 'fill-item', fill_kind: 'item', item_label: label, username: '', site: 'https://example.net', domain: 'example.net' }),
		];
		component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
		await settle();
		const values = () => [...pane().querySelectorAll<HTMLElement>('p.value')];
		const check = (value: HTMLElement, whole: string) => {
			expect(value.textContent).toBe(whole);
			const nodes = [...value.childNodes];
			let before = '';
			nodes.forEach((node, at) => {
				if (node.nodeName !== 'WBR') { before += node.textContent ?? ''; return; }
				const after = nodes.slice(at + 1).map((n) => n.textContent ?? '').join('');
				expect(before.endsWith('@') || after.startsWith('.')).toBe(true);
			});
			return nodes.filter((node) => node.nodeName === 'WBR').length;
		};
		rows().find((r) => r.textContent?.includes('accounts.payable'))!.click();
		await settle();
		const [site, user] = values();
		expect(check(site, longSite)).toBe(1);
		expect(check(user, username)).toBe(5);
		rows().find((r) => r.textContent?.includes('Regional.office'))!.click();
		await settle();
		const [itemSite, item] = values();
		expect(check(itemSite, 'https://example.net')).toBe(0);
		expect(check(item, label)).toBeGreaterThan(5);
	});

	describe('after an answer', () => {
		const second = () => activityFillApproval({ id: 'fill-3', domain: 'example.org', site: 'https://example.org', username: 'you@example.org' });
		const openRow = () => host.querySelector('[data-activity-row][aria-current="true"]');
		async function answerFirst(button: 'Approve' | 'Reject') {
			served = [activityFillApproval(), second()];
			component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
			await settle();
			rows().find((r) => r.textContent?.includes('sign in as me@example.com'))!.click();
			await settle();
			buttonNamed(button)!.click();
			await vi.waitFor(() => expect(posts).toHaveLength(1));
			await vi.waitFor(() => expect(rows()).toHaveLength(1));
			await settle();
		}
		const nothingOpen = () => {
			expect(openRow()).toBeNull();
			expect(pane().textContent).not.toContain('Sign in with a saved login');
			expect(buttonNamed('Approve')).toBeUndefined();
			expect(pane().querySelector('.nothing')?.textContent).toBe('Select a task to open it.');
		};

		it('opens nothing after Approve, even with another approval below it, through the reload and later updates', async () => {
			await answerFirst('Approve');
			expect(posts[0].url).toContain('/fills/fill-1/approve');
			nothingOpen();
			listeners.get('host_access_changed')!();
			await settle();
			nothingOpen();
			expect(rows()[0].textContent).toContain('sign in as you@example.org');
		});

		it('opens nothing after Reject, with the other approval still listed', async () => {
			await answerFirst('Reject');
			expect(posts[0].url).toContain('/fills/fill-1/reject');
			nothingOpen();
			listeners.get('host_access_changed')!();
			await settle();
			nothingOpen();
		});

		it('returns to the list on a phone after Approve, with no approval open', async () => {
			mobile.store!.set(true);
			try {
				await answerFirst('Approve');
				expect(host.querySelector('.activity.phone-item')).toBeNull();
				nothingOpen();
			} finally { mobile.store!.set(false); }
		});

		it('names a long ask whole in the ended pane’s heading, breaking only before a dot or after an at-sign', async () => {
			const username = `accounts.payable.regional.office.${'x'.repeat(180)}.united@international-trade-association-example.org`;
			const long = activityFillApproval({ id: 'fill-xlong', username });
			served = [long, second()];
			component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
			await settle();
			expect(long.title.length).toBeGreaterThan(200);
			served = [second()];
			listeners.get('host_access_changed')!();
			await vi.waitFor(() => expect(pane().textContent).toContain('No longer waiting on you.'));
			const heading = pane().querySelector('h1')!;
			expect(heading.textContent).toBe(long.title);
			expect(heading.querySelectorAll('wbr').length).toBeGreaterThan(3);
			expect(heading.textContent).not.toContain('…');
		});

		it('opens the approval the person then picks', async () => {
			await answerFirst('Approve');
			rows()[0].click();
			await settle();
			expect(pane().textContent).toContain('you@example.org');
		});

		it('keeps an approval that ends on its own open as the notice and the ask’s title and agent, with nothing to press, until another row is picked', async () => {
			served = [activityFillApproval(), second()];
			component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
			await settle();
			expect(pane().textContent).toContain('me@example.com');
			served = [second()];
			listeners.get('host_access_changed')!();
			await vi.waitFor(() => expect(pane().textContent).toContain('No longer waiting on you.'));
			expect(openRow()?.textContent).toContain('sign in as me@example.com');
			expect(pane().textContent).not.toContain('Needs approval');
			expect(pane().textContent).not.toContain('Sign in with a saved login');
			expect(buttonNamed('Approve')).toBeUndefined();
			expect(buttonNamed('Reject')).toBeUndefined();
			// It still says which ask ended: the ask's title as the heading and the agent's name, read-only.
			expect(pane().querySelector('h1')?.textContent).toBe('On example.com, sign in as me@example.com');
			expect(pane().textContent).toContain('Bookkeeper');
			expect(pane().querySelectorAll('button, select, input')).toHaveLength(0);
			expect(pane().textContent).not.toContain('Duration');
		});

		it('says an empty list is empty, not that a row is to be picked', async () => {
			served = [];
			component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
			await settle();
			expect(pane().querySelector('.nothing')?.textContent).toBe('Nothing needs you.');
		});

		it('still advances to the next row after a decision is answered', async () => {
			const decision = activityItem({
				key: 'decision:d1', kind: 'decision', external_id: 'decision-1', title: 'Where should decision state live?',
				detail: decisionDetail({ other_enabled: false }),
			});
			served = [decision, activityFillApproval()];
			component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
			await settle();
			pane().querySelector<HTMLInputElement>('input[value="B"]')!.click();
			await settle();
			buttonNamed('Answer')!.click();
			await vi.waitFor(() => expect(rows()).toHaveLength(1));
			await settle();
			expect(openRow()?.textContent).toContain('sign in as me@example.com');
			expect(pane().textContent).toContain('Sign in with a saved login');
		});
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
