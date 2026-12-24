import { flushSync, mount, tick, unmount } from 'svelte';
import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ActivityQueueItem } from '$lib/api/activityQueue';
import { activityFrameItems, activityQueueBody } from '$lib/__tests__/fixtures/attentionQueue';

const { listeners } = vi.hoisted(() => ({ listeners: new Map<string, () => void>() }));
vi.mock('$lib/ws/events', () => ({ on: (event: string, handler: () => void) => { listeners.set(event, handler); return () => listeners.delete(event); } }));
vi.mock('$lib/ws', () => ({ on: () => () => {} }));
vi.mock('$lib/product_events', () => ({ emitProductEvent: vi.fn() }));

import ActivityView from './ActivityView.svelte';
import { toasts } from '$lib/stores/toast';
import { connectionState } from '$lib/stores/connection';

/** The server's clock in every read: Thursday Dec 17, 2026, 8 PM UTC, in the person's stored zone, UTC. */
const SERVER_NOW = '2026-12-17T20:00:00+00:00';

let host: HTMLElement;
let component: Record<string, unknown> | null = null;
let served: ActivityQueueItem[] = [];
let extra: Record<string, unknown> = {};
let queueReads = 0;
let writes: { url: string; method: string; body: unknown }[] = [];
let moveAnswer: () => Response;

function respond(status: number, body: unknown): Response {
	return { ok: status < 400, status, json: async () => body } as Response;
}

async function settle() {
	for (let i = 0; i < 8; i += 1) {
		await Promise.resolve();
		await tick();
	}
	flushSync();
}

const later = (item: ActivityQueueItem, place_reason: ActivityQueueItem['place_reason'], overdue_days: number | null = null) =>
	({ ...item, place: 'later' as const, place_reason, overdue_days });
const today = (item: ActivityQueueItem, overdue_days: number | null = null, place_reason: ActivityQueueItem['place_reason'] = null) =>
	({ ...item, place: 'today' as const, place_reason, overdue_days });

/** Four in Today (the third two days overdue), three in Later, as piece A's read returns them. */
function placedItems(): ActivityQueueItem[] {
	const [a, b, c, d, e, f, g] = activityFrameItems();
	return [
		today(a), today(b), today(c, 2, { by: 'asker', reason: 'overdue', date: '2026-12-15' }), today(d),
		later(e, { by: 'asker', reason: 'due', date: '2026-12-21' }),
		later(f, { by: 'person', reason: 'until', date: '2026-12-28' }),
		later(g, { by: 'person', reason: 'set_aside' }),
	];
}

function body() {
	const base = activityQueueBody(served);
	const laterCount = served.filter((item) => item.place === 'later').length;
	return {
		...base, today_count: served.length - laterCount, later_count: laterCount,
		next_change_at: null, server_now: SERVER_NOW, time_zone: 'UTC', ...extra,
	};
}

const rows = () => [...host.querySelectorAll<HTMLButtonElement>('[data-activity-row]')];
const openRow = () => host.querySelector<HTMLButtonElement>('[data-activity-row][aria-current="true"]');
const tasksTab = () => host.querySelector<HTMLButtonElement>('[role="tab"][data-tab="tasks"]')!;
const laterToggle = () => host.querySelector<HTMLButtonElement>('.later-group button');
const menuItem = (id: string) => document.body.querySelector<HTMLButtonElement>(`[role="menuitem"][data-menu-id="${id}"]`);
const asideOf = (title: string) => host.querySelector<HTMLButtonElement>(`button[aria-label="Set aside ${title}"]`)!;
const lastToast = () => get(toasts).at(-1);

function render() {
	component = mount(ActivityView, { target: host, props: { projectId: 'project-1', onSelectThread: vi.fn() } });
}

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
	served = placedItems();
	extra = {};
	queueReads = 0;
	writes = [];
	moveAnswer = () => respond(200, { key: 'x', replaced: { person_place: null, person_until: null, person_set_at: null } });
	connectionState.set('connected');
	for (const toast of get(toasts)) toasts.dismiss(toast.id);
	vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
		const url = String(input);
		const method = init?.method ?? 'GET';
		if (url.includes('/api/attention/queue')) {
			queueReads += 1;
			return respond(200, body());
		}
		if (method !== 'GET') writes.push({ url, method, body: init?.body ? JSON.parse(String(init.body)) : null });
		if (url.endsWith('/api/attention/places')) return moveAnswer();
		if (url.endsWith('/api/attention/places/restore')) return respond(200, { key: 'x' });
		if (url.endsWith('/api/me/time-zone')) return respond(200, {});
		return respond(404, {});
	}));
});

afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
	document.body.querySelectorAll('[role="menu"], .menu-backdrop').forEach((node) => node.remove());
	vi.unstubAllGlobals();
	vi.useRealTimers();
});

describe('Today and Later', () => {
	it('shows Today with its count and Later folded under it with its count', async () => {
		render();
		await settle();
		expect(tasksTab().getAttribute('aria-label')).toBe('Your tasks, 4');
		expect(rows()).toHaveLength(4);
		expect(laterToggle()?.getAttribute('aria-expanded')).toBe('false');
		expect(laterToggle()?.getAttribute('aria-label')).toBe('Show 3 later items');
		// The first Today item opens, never a Later one.
		expect(openRow()?.textContent).toContain(served[0].title);
	});

	it('opens Later in place, dated rows first as the server orders them, each with its reason', async () => {
		render();
		await settle();
		laterToggle()!.click();
		await settle();
		const all = rows();
		expect(all).toHaveLength(7);
		const reasons = [...host.querySelectorAll('.why.two')].map((node) => node.textContent);
		expect(reasons).toEqual(['Due Monday', 'Set aside by you until Dec 28', 'Set aside by you']);
		// Later rows carry no rank number; Today keeps the ranker's order and marks the overdue item where it sits.
		expect(all[2].textContent).toContain('Overdue 2 days');
		expect(all[4].querySelector('.rank')?.textContent).toBe('');
	});

	it('starts closed every time Activity opens', async () => {
		render();
		await settle();
		laterToggle()!.click();
		await settle();
		unmount(component!);
		render();
		await settle();
		expect(laterToggle()?.getAttribute('aria-expanded')).toBe('false');
	});

	it('shows no Later section when nothing is in Later, and Today’s empty line when only Later holds items', async () => {
		served = placedItems().filter((item) => item.place === 'today');
		render();
		await settle();
		expect(laterToggle()).toBeNull();

		unmount(component!);
		served = placedItems().filter((item) => item.place === 'later');
		render();
		await settle();
		expect(host.textContent).toContain('Nothing needs you today.');
		expect(tasksTab().getAttribute('aria-label')).toBe('Your tasks');
		expect(openRow()).toBeNull();
	});
});

describe('Set aside', () => {
	it('sends the menu’s choice to the move route, reads again, and Undo sends back what it replaced', async () => {
		render();
		await settle();
		const second = served[1];
		asideOf(second.title).click();
		await settle();
		expect(menuItem('tomorrow')?.textContent).toMatch(/Tomorrow.*Fri.*Dec.*18/);
		expect(menuItem('today')).toBeNull(); // Back to Today is only for a Later row
		const reads = queueReads;
		menuItem('tomorrow')!.click();
		await settle();
		expect(writes).toEqual([{ url: '/api/attention/places', method: 'POST', body: { key: second.key, place: 'later', until: '2026-12-18' } }]);
		expect(queueReads).toBeGreaterThan(reads);
		expect(lastToast()?.message).toBe('Set aside until tomorrow');
		expect(lastToast()?.action?.label).toBe('Undo');

		await toasts.runAction(lastToast()!.id);
		await settle();
		expect(writes[1]).toEqual({
			url: '/api/attention/places/restore', method: 'POST',
			body: { key: second.key, side: { person_place: null, person_until: null, person_set_at: null } },
		});
	});

	it('offers Back to Today on a Later row and sends today', async () => {
		render();
		await settle();
		laterToggle()!.click();
		await settle();
		const set = served[6];
		asideOf(set.title).click();
		await settle();
		menuItem('today')!.click();
		await settle();
		expect(writes[0].body).toEqual({ key: set.key, place: 'today' });
		expect(lastToast()?.message).toBe('Back to Today');
	});

	it('moves on to the next Today item when the open one is set aside', async () => {
		render();
		await settle();
		const first = served[0];
		expect(openRow()?.textContent).toContain(first.title);
		asideOf(first.title).click();
		await settle();
		menuItem('later')!.click();
		served = [served[1], served[2], served[3], later(first, { by: 'person', reason: 'set_aside' }), ...served.slice(4)];
		await settle();
		expect(writes[0].body).toEqual({ key: first.key, place: 'later' });
		expect(openRow()?.textContent).toContain(served[0].title);
		expect(lastToast()?.message).toBe('Set aside');
	});

	it('keeps a past day’s item in Today, open, and says so', async () => {
		render();
		await settle();
		const first = served[0];
		asideOf(first.title).click();
		await settle();
		menuItem('pick')!.click();
		await settle();
		const input = document.body.querySelector<HTMLInputElement>('#set-aside-day')!;
		expect(input.hasAttribute('min')).toBe(false);
		input.value = '2025-12-20';
		input.dispatchEvent(new Event('input', { bubbles: true }));
		await settle();
		input.form!.requestSubmit();
		await settle();
		expect(writes[0].body).toEqual({ key: first.key, place: 'later', until: '2025-12-20' });
		expect(lastToast()?.message).toBe('That day has passed, so it stays in Today');
		expect(openRow()?.textContent).toContain(first.title);
	});

	it('shows a refused move’s own message and leaves the row where it was', async () => {
		moveAnswer = () => respond(409, { detail: { code: 'ask_closed', message: 'This is no longer waiting on you.' } });
		render();
		await settle();
		const second = served[1];
		asideOf(second.title).click();
		await settle();
		menuItem('later')!.click();
		await settle();
		expect(lastToast()).toMatchObject({ message: 'This is no longer waiting on you.', type: 'error' });
		expect(rows()[1].textContent).toContain(second.title);
	});
});

describe('Reading again and the time zone', () => {
	it('reads again when the person moves an item on another device', async () => {
		render();
		await settle();
		const reads = queueReads;
		listeners.get('activity_places_changed')!();
		await settle();
		expect(queueReads).toBe(reads + 1);
	});

	it('reads again once when the next dated item comes back, and never on its own otherwise', async () => {
		vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
		extra = { next_change_at: '2026-12-17T20:00:05+00:00' };
		render();
		await settle();
		const reads = queueReads;
		vi.advanceTimersByTime(5_500);
		await settle();
		expect(queueReads).toBe(reads);
		vi.advanceTimersByTime(1_000);
		await settle();
		expect(queueReads).toBe(reads + 1);
		// The same time answered again is not read for again.
		vi.advanceTimersByTime(60_000);
		await settle();
		expect(queueReads).toBe(reads + 1);
	});

	it('never writes the zone on a load, a pushed reload, or a script’s event', async () => {
		extra = { time_zone: Intl.DateTimeFormat().resolvedOptions().timeZone === 'Asia/Tokyo' ? 'Europe/Paris' : 'Asia/Tokyo' };
		render();
		await settle();
		listeners.get('activity_places_changed')!();
		listeners.get('plans_changed')!();
		await settle();
		window.dispatchEvent(new PointerEvent('pointerdown'));
		window.dispatchEvent(new KeyboardEvent('keydown', { key: 'a' }));
		await settle();
		expect(writes.filter((write) => write.url.endsWith('/api/me/time-zone'))).toEqual([]);
	});
});
