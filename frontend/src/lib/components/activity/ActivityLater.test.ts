import { flushSync, mount, tick, unmount } from 'svelte';
import { fromStore, get, writable } from 'svelte/store';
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
let settleAnswer: () => Response;
let nodeRevision: number | null = null;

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
	settleAnswer = () => respond(200, {});
	nodeRevision = 7;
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
		if (url.includes('/api/attention/places/nodes/')) return respond(200, { ask: null, node_revision: nodeRevision, server_now: SERVER_NOW, time_zone: 'UTC' });
		if (url.includes('/mutations')) return settleAnswer();
		if (url.endsWith('/api/attention/places')) return moveAnswer();
		if (url.endsWith('/api/attention/places/restore')) return respond(200, { key: 'x' });
		if (url.endsWith('/api/me/time-zone') || url.endsWith('/comments/dismiss-all')) return respond(200, {});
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

describe('A row’s own menu', () => {
	const openMenu = async (title: string) => {
		const row = rows().find((r) => r.textContent!.includes(title))!;
		row.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 40, clientY: 30 }));
		await settle();
		return row;
	};
	const groups = () => [...document.body.querySelectorAll<HTMLElement>('[role="menu"] :is([role="menuitem"], [role="separator"])')]
		.reduce<string[][]>((all, el) => {
			if (el.getAttribute('role') === 'separator') all.push([]);
			else all.at(-1)!.push(el.dataset.menuId!);
			return all;
		}, [[]]);
	const ASIDE = ['later', 'tomorrow', 'next-week', 'pick'];
	const ofKind = (kind: string) => served.find((item) => item.kind === kind && item.place !== 'later')!;
	const settled = () => writes.filter((write) => write.url.includes('/mutations'));

	it('offers a task set aside, then Done and Won’t do; a question only Won’t do; the rest set aside only', async () => {
		const expected: Record<string, string[][]> = {
			task: [ASIDE, ['mark_done', 'close_node']], decision: [ASIDE, ['close_node']],
			review: [ASIDE], draft: [ASIDE], message: [ASIDE], approval: [ASIDE],
		};
		served = activityFrameItems().map((item) => today(item));
		render();
		await settle();
		const kinds = new Set(served.map((item) => item.kind));
		expect(kinds.has('task') && kinds.has('decision')).toBe(true);
		for (const kind of kinds) {
			await openMenu(ofKind(kind).title);
			expect(groups(), kind).toEqual(expected[kind]);
			document.body.querySelector('[role="menu"]')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
			await settle();
		}
	});

	const choose = async (id: string) => { menuItem(id)!.click(); await settle(); };
	/** The server lets the item go as it answers. */
	const leaves = (item: ActivityQueueItem) => { settleAnswer = () => { served = served.filter((row) => row !== item); return respond(200, {}); }; };

	it.each([['mark_done'], ['close_node']])('sends %s for a task as its own row on the plan does, and moves focus on', async (action) => {
		served = activityFrameItems().map((item) => today(item));
		const task = ofKind('task');
		served = [ofKind('decision'), task, ...served.filter((item) => item.kind === 'review')];
		const detail = task.detail as { plan_id: string; node_id: string; revision: number };
		render();
		await settle();
		leaves(task);
		await openMenu(task.title);
		await choose(action);

		expect(settled()).toHaveLength(1);
		expect(settled()[0].url).toContain(`/api/plans/${detail.plan_id}/mutations`);
		expect(settled()[0].body).toMatchObject({ operation: action, params: { node_id: detail.node_id, expected_revision: detail.revision } });
		expect(rows().some((row) => row.textContent!.includes(task.title))).toBe(false);
		expect(document.activeElement?.hasAttribute('data-activity-row')).toBe(true);
	});

	it.each([
		['the open one', true],
		['one that isn’t open', false],
	])('keeps focus in the list when the last row finished is %s', async (_which, opened) => {
		served = activityFrameItems().map((item) => today(item));
		const task = ofKind('task');
		const last: ActivityQueueItem = opened ? task : { ...task, place: 'later' };
		served = [last];
		render();
		await settle();
		expect(Boolean(openRow())).toBe(opened);
		if (!opened) {
			host.querySelector<HTMLButtonElement>('.later-group button')!.click();
			await settle();
		}
		leaves(last);
		await openMenu(task.title);
		await choose('mark_done');
		expect(rows()).toHaveLength(0);
		expect(document.activeElement?.id).toBe('activity-panel');
	});

	it('closes a question at its plan row’s revision, not the question’s own', async () => {
		served = activityFrameItems().map((item) => today(item));
		const question = ofKind('decision');
		const detail = question.detail as { node_id: string };
		render();
		await settle();
		leaves(question);
		await openMenu(question.title);
		await choose('close_node');
		expect(settled()[0].body).toMatchObject({ operation: 'close_node', params: { node_id: detail.node_id, expected_revision: 7 } });
	});

	it('opens the next item when the open one is finished from its row', async () => {
		served = activityFrameItems().map((item) => today(item));
		const task = ofKind('task');
		const other = served.find((item) => item.kind === 'review')!;
		served = [task, other];
		render();
		await settle();
		expect(openRow()!.textContent).toContain(task.title);
		leaves(task);
		await openMenu(task.title);
		await choose('mark_done');
		expect(openRow()!.textContent).toContain(other.title);
	});

	it('says why a refused Won’t do was refused, and leaves the row with focus', async () => {
		served = activityFrameItems().map((item) => today(item));
		const task = ofKind('task');
		render();
		await settle();
		settleAnswer = () => respond(422, { detail: 'Another task still needs this one.' });
		await openMenu(task.title);
		await choose('close_node');
		expect(lastToast()!.message).toBe('Another task still needs this one.');
		expect(document.activeElement?.textContent).toContain(task.title);
	});

	it('names Won’t do when it could not be sent, and sends nothing for a question no longer waiting', async () => {
		served = activityFrameItems().map((item) => today(item));
		render();
		await settle();
		settleAnswer = () => { throw new TypeError('offline'); };
		await openMenu(ofKind('task').title);
		await choose('close_node');
		expect(lastToast()!.message).toBe('Couldn’t close this task. Try again.');
		await openMenu(ofKind('decision').title);
		await choose('close_node');
		expect(lastToast()!.message).toBe('Couldn’t close this decision. Try again.');

		writes = [];
		nodeRevision = null;
		await openMenu(ofKind('decision').title);
		await choose('close_node');
		expect(settled()).toHaveLength(0);
		expect(lastToast()!.message).toBe('This decision isn’t waiting on you anymore.');
	});

	it('offers a document’s waiting comments Dismiss all, as their plan row does, never Done or Won’t do', async () => {
		served = activityFrameItems().map((item) => today(item));
		const task = ofKind('task');
		(task.detail as { comment_artifact_id?: string }).comment_artifact_id = 'doc-7';
		render();
		await settle();
		await openMenu(task.title);
		expect(groups()).toEqual([ASIDE, ['dismiss_comments']]);
		const reads = queueReads;
		await choose('dismiss_comments');
		expect(settled()).toHaveLength(0);
		expect(writes.map((write) => write.url)).toEqual([expect.stringContaining('/api/artifacts/doc-7/comments/dismiss-all')]);
		expect(queueReads).toBeGreaterThan(reads);
	});

	it('marks the row its menu was opened from until the menu closes', async () => {
		served = activityFrameItems().map((item) => today(item));
		render();
		await settle();
		await openMenu(ofKind('task').title);
		expect(document.querySelector('[data-menu-open]')?.textContent).toContain(ofKind('task').title);
		document.body.querySelector('[role="menu"]')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
		await settle();
		expect(document.querySelector('[data-menu-open]')).toBeNull();
	});

	it('hands focus back to the row when Pick a day, opened from its menu, is dismissed', async () => {
		served = activityFrameItems().map((item) => today(item));
		render();
		await settle();
		const { title } = ofKind('task');
		await openMenu(title);
		await choose('pick');
		const input = document.body.querySelector('#set-aside-day')!;
		input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
		await settle();
		expect(document.activeElement?.matches('[data-activity-row]')).toBe(true);
		expect(document.activeElement?.textContent).toContain(title);
		expect(document.querySelector('[data-menu-open]')).toBeNull();
	});

	it('offers the clock button’s menu no way to finish', async () => {
		render();
		await settle();
		asideOf(served[0].title).click();
		await settle();
		expect(groups()).toEqual([ASIDE]);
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

describe('The person’s place while the lead moves rows', () => {
	const ROW = 64, VIEW = 256;
	const keyed = (key: string) => [...host.querySelectorAll<HTMLElement>('li[data-key]')].find((el) => el.dataset.key === key);
	const topOf = (key: string) => keyed(key)!.getBoundingClientRect().top;
	/** How much of the view's top the tabs cover; the rows start below them. */
	let tabs = 0;
	/** Whether focus shows, as after a key; a click's doesn't. jsdom can't tell them apart. */
	let focusShows = true;
	/** Whether Later's own line takes a row's height, for the cases about it. */
	let lineRows = false;
	/** Rows that have arrived and not grown yet, so they take no height. */
	let growing = new Set<string>();
	/** The keys of the rows that played a motion since the last look. */
	let moved: string[] = [];
	const many = () => Array.from({ length: 14 }, (_, n) => today({ ...activityFrameItems()[0], key: `task:n${n}`, title: `Ask ${n}` }));
	const toLater = (...keys: string[]) => {
		const gone = served.filter((item) => keys.includes(item.key)).map((item) => later(item, { by: 'person', reason: 'set_aside' }));
		served = [...served.filter((item) => !keys.includes(item.key)), ...gone];
	};
	/** The place is held frame by frame while rows leave, so a push is over a few frames after the read. */
	const push = async () => {
		listeners.get('activity_places_changed')!();
		await settle();
		for (let n = 0; n < 6; n += 1) await new Promise((done) => requestAnimationFrame(done));
		await settle();
	};

	/** jsdom lays nothing out: every row is 64 px tall, in a view that shows four. */
	beforeEach(() => {
		served = many();
		moved = [];
		tabs = 0;
		focusShows = true;
		lineRows = false;
		growing = new Set();
		const matches = Element.prototype.matches;
		vi.spyOn(Element.prototype, 'matches').mockImplementation(function (this: Element, query: string) {
			return query === ':focus-visible' ? focusShows && this === document.activeElement : matches.call(this, query);
		});
		const box = (top: number, height: number) => ({ top, bottom: top + height, height, left: 0, right: 300, width: 300, x: 0, y: top, toJSON: () => ({}) }) as DOMRect;
		vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
			if (this.classList.contains('list-scroll')) return box(0, VIEW);
			if (this.matches('[role="tablist"]')) return box(0, tabs);
			const lines = lineRows ? 'li[data-key], li.later-group' : 'li[data-key]';
			const row = this.closest<HTMLElement>(lines);
			const at = [...host.querySelectorAll<HTMLElement>(lines)].filter((el) => el === row || !growing.has(el.dataset.key ?? '')).indexOf(row!);
			return row ? box(tabs + at * ROW - host.querySelector('.list-scroll')!.scrollTop, ROW) : box(0, 0);
		});
		vi.spyOn(Element.prototype, 'scrollHeight', 'get').mockReturnValue(ROW);
		vi.spyOn(HTMLElement.prototype, 'getClientRects').mockReturnValue([{}] as unknown as DOMRectList);
		document.documentElement.style.setProperty('--dur-tight', '1ms');
		document.documentElement.style.setProperty('--dur-standard', '1ms');
		HTMLElement.prototype.animate = function (this: HTMLElement, frames) {
			// Svelte times a leaving row with empty animations of its own; only one with frames is motion.
			if (this.dataset.key && (frames as Keyframe[]).length) moved.push(this.dataset.key);
			const done = { cancel() {}, finished: Promise.resolve(), currentTime: 1, onfinish: null as null | (() => void) };
			queueMicrotask(() => done.onfinish?.());
			return done as unknown as Animation;
		};
	});
	afterEach(() => {
		vi.restoreAllMocks();
		delete (HTMLElement.prototype as Partial<HTMLElement>).animate;
		delete (HTMLElement.prototype as Partial<HTMLElement>).inert;
		document.documentElement.removeAttribute('style');
	});

	/** Opening and folding Later is what turns motion on. */
	async function useTheList() {
		toLater('task:n13');
		await push();
		laterToggle()!.click();
		await settle();
		laterToggle()!.click();
		await settle();
		moved = [];
	}

	it('holds the first row in view that stays when nothing in view is open', async () => {
		render();
		await settle();
		const list = host.querySelector<HTMLElement>('.list-scroll')!;
		list.scrollTop = 6 * ROW;
		toLater('task:n0', 'task:n2', 'task:n6');
		await push();
		expect(list.scrollTop).toBe(3 * ROW);
		expect(topOf('task:n7')).toBe(ROW);
	});

	it('holds the open row while it is in view, and never follows it into Later', async () => {
		render();
		await settle();
		rows()[8].click();
		await settle();
		const list = host.querySelector<HTMLElement>('.list-scroll')!;
		list.scrollTop = 6 * ROW;
		toLater('task:n1', 'task:n7');
		await push();
		expect(topOf('task:n8')).toBe(2 * ROW);
		expect(topOf('task:n5')).toBe(0);
		toLater('task:n8', 'task:n2');
		await push();
		expect(host.querySelector('.pane-col')?.getAttribute('aria-label')).toBe('Ask 8');
		// The first row in view stays; the row after the one that left closes the gap.
		expect(topOf('task:n5')).toBe(0);
		expect(topOf('task:n9')).toBe(2 * ROW);
	});

	it('moves every row in sight with motion, the ones above the open row too, before the person has done anything', async () => {
		render();
		await settle();
		rows()[8].click();
		await settle();
		const list = host.querySelector<HTMLElement>('.list-scroll')!;
		list.scrollTop = 6 * ROW;
		moved = [];
		toLater('task:n1', 'task:n7');
		await push();
		expect([...new Set(moved)]).toEqual(['task:n7']);
		await settle();
		expect(topOf('task:n8')).toBe(2 * ROW);
	});

	it('keeps focus in the list when the focused row is set aside, on the row that takes its place', async () => {
		render();
		await settle();
		rows()[2].click();
		rows()[2].focus();
		await settle();
		toLater('task:n2');
		await push();
		await settle();
		expect(document.activeElement?.closest('li')?.dataset.key).toBe('task:n3');
	});

	it.each([
		{ where: 'in view, focus goes with it', of: 4, on: 'task:n2' },
		{ where: 'out of view, the row that takes its place has focus', of: 14, on: 'task:n3' },
	])('when Later is open and draws the focused row $where', async ({ of, on }) => {
		served = many().slice(0, of);
		toLater('task:n0');
		render();
		await settle();
		laterToggle()!.click();
		await settle();
		keyed('task:n2')!.querySelector<HTMLElement>('[data-activity-row]')!.focus();
		toLater('task:n2');
		await push();
		await settle();
		expect(document.activeElement?.closest('li')?.dataset.key).toBe(on);
		expect(topOf(on)).toBeLessThan(VIEW);
	});

	it('moves a Later row in view with motion however far down the pile it is, both ways', async () => {
		toLater(...many().slice(1).map((item) => item.key));
		render();
		await settle();
		laterToggle()!.click();
		await settle();
		expect(rows()).toHaveLength(14);
		host.querySelector<HTMLElement>('.list-scroll')!.scrollTop = 10 * ROW;
		moved = [];
		// The last Later row, in view, goes to Today, out of sight above; then it comes back.
		served = served.map((item) => (item.key === 'task:n13' ? many()[13] : item));
		await push();
		expect(moved).toEqual(['task:n13']);
		host.querySelector<HTMLElement>('.list-scroll')!.scrollTop = 11 * ROW;
		moved = [];
		toLater('task:n13');
		await push();
		expect(moved).toEqual(['task:n13']);
		expect(topOf('task:n13')).toBeLessThan(VIEW);
	});

	it('draws another scope’s list, and a tab come back to, with no motion', async () => {
		const scope = writable('project-1');
		const at = fromStore(scope);
		component = mount(ActivityView, { target: host, props: { get projectId() { return at.current; }, onSelectThread: vi.fn() } });
		await settle();
		await useTheList();
		scope.set('project-2');
		await settle();
		expect(rows().length).toBeGreaterThan(10);
		expect(moved).toEqual([]);
		laterToggle()!.click();
		await settle();
		moved = [];
		host.querySelector<HTMLButtonElement>('[role="tab"][data-tab="notifications"]')!.click();
		await settle();
		tasksTab().click();
		await settle();
		expect(rows().length).toBeGreaterThan(10);
		expect(moved).toEqual([]);
	});

	it('keeps focus in the list when the row whose menu is open is set aside', async () => {
		render();
		await settle();
		asideOf('Ask 2').click();
		await settle();
		expect(menuItem('tomorrow')).not.toBeNull();
		menuItem('tomorrow')!.focus();
		toLater('task:n2');
		await push();
		expect(menuItem('tomorrow')).toBeNull();
		expect(document.activeElement?.closest('li')?.dataset.key).toBe('task:n3');
	});

	it('keeps focus on the open item after Back to Today', async () => {
		toLater('task:n2');
		render();
		await settle();
		laterToggle()!.click();
		await settle();
		keyed('task:n2')!.querySelector<HTMLElement>('[data-activity-row]')!.click();
		await settle();
		asideOf('Ask 2').click();
		await settle();
		moveAnswer = () => { served = many(); return respond(200, { key: 'task:n2', replaced: { person_place: 'later', person_until: null, person_set_at: SERVER_NOW } }); };
		menuItem('today')!.click();
		await push();
		expect(openRow()?.closest('li')?.dataset.key).toBe('task:n2');
		expect(document.activeElement).toBe(openRow());
	});

	/**
	 * Every way a row is held against every change around it. Rows 0 to 6 are in Today and 7 to 13 in Later, which is open;
	 * the view shows three rows below the tabs, the held one last, so any drift down takes it out of view.
	 */
	describe.each([
		{ group: 'Today', first: 0, on: 4 },
		{ group: 'Later', first: 7, on: 11 },
	])('in $group', ({ first, on }) => {
		const isIn = (item: ActivityQueueItem) => (item.place === 'later') === (first > 0);
		const moveTo = (item: ActivityQueueItem, there: boolean) => (there === first > 0 ? later({ ...item }, { by: 'person', reason: 'set_aside' }) : today({ ...item }));
		/** Rows join this group before its row at this place, or leave it for the other. */
		const join = (at: number, count: number) => {
			const mine = served.filter(isIn), others = served.filter((item) => !isIn(item));
			const come = others.slice(0, count).map((item) => moveTo(item, true));
			served = [...others.slice(count), ...mine.slice(0, at), ...come, ...mine.slice(at)];
		};
		const leave = (...numbers: number[]) => {
			served = served.map((item) => (numbers.some((n) => item.key === `task:n${n}`) ? moveTo(item, false) : item));
		};
		const changes = [
			{ change: 'two rows join above, out of sight', act: (_: number) => join(0, 2) },
			{ change: 'two rows join just above it', act: (key: number) => join(key - first, 2) },
			{ change: 'one joins just below it', act: (key: number) => join(key - first + 1, 1) },
			{ change: 'one leaves above, out of sight', act: (_: number) => leave(first) },
			{ change: 'the one just above leaves', act: (key: number) => leave(key - 1) },
			{ change: 'the one just below leaves', act: (key: number) => leave(key + 1) },
		];
		const holders = [
			{ held: 'the keyboard’s row, with another open', key: on, hold: () => { rows()[on - 2].click(); }, then: () => rows()[on].focus() },
			{ held: 'the row whose menu is open', key: on, hold: () => { rows()[on - 2].click(); }, then: () => asideOf(`Ask ${on}`).click() },
			{ held: 'the open row', key: on, hold: () => { rows()[on].click(); }, then: () => {} },
			{ held: 'the top row below the tabs, with none open in view', key: on - 2, hold: () => { rows()[first === 0 ? 13 : 0].click(); }, then: () => {} },
		];
		it.each(holders.flatMap((holder) => changes.map((change) => ({ ...holder, ...change }))))('holds $held when $change', async ({ key, hold, then, act }) => {
			tabs = ROW;
			toLater(...Array.from({ length: 7 }, (_, n) => `task:n${n + 7}`));
			render();
			await settle();
			laterToggle()!.click();
			await settle();
			hold();
			await settle();
			host.querySelector<HTMLElement>('.list-scroll')!.scrollTop = (on - 2) * ROW;
			then();
			await settle();
			const before = topOf(`task:n${key}`);
			expect(before).toBe((key - on + 3) * ROW);
			act(key);
			await push();
			expect(topOf(`task:n${key}`)).toBe(before);
		});
	});

	it('holds Later’s Show button while the keyboard is on it, with a row open above', async () => {
		lineRows = true;
		toLater('task:n0', 'task:n1', 'task:n2');
		render();
		await settle();
		const line = () => laterToggle()!.closest('li')!.getBoundingClientRect().top;
		rows()[8].click();
		await settle();
		// Rows 8 to 10 of Today, then Later's line, the last thing in view.
		host.querySelector<HTMLElement>('.list-scroll')!.scrollTop = 8 * ROW;
		laterToggle()!.focus();
		expect(line()).toBe(3 * ROW);
		served = [...served.slice(0, 10), today({ ...many()[0] }), today({ ...many()[1] }), ...served.slice(10).filter((item) => item.key === 'task:n2')];
		await push();
		expect(line()).toBe(3 * ROW);
		expect(document.activeElement).toBe(laterToggle());
	});

	it('gives focus to a row in view when Later’s Show button goes with its last row', async () => {
		toLater('task:n0');
		render();
		await settle();
		laterToggle()!.focus();
		served = many();
		await push();
		await settle();
		expect(laterToggle()).toBeNull();
		expect(document.activeElement?.closest('li')?.dataset.key).toBeDefined();
	});

	it('keeps the row that focus moves to in view when others arrive in the same read', async () => {
		// Browsers show `inert` as an attribute; jsdom doesn't have it.
		Object.defineProperty(HTMLElement.prototype, 'inert', { configurable: true, get(this: HTMLElement) { return this.hasAttribute('inert'); }, set(this: HTMLElement, on: boolean) { this.toggleAttribute('inert', on); } });
		toLater('task:n0', 'task:n1');
		render();
		await settle();
		rows()[0].click();
		await settle();
		// Asks 2 to 5 are in view; the keyboard is on 4, and the row that takes focus from it is below the two that then grow.
		host.addEventListener('focusin', () => queueMicrotask(() => growing.clear()));
		keyed('task:n4')!.querySelector<HTMLElement>('[data-activity-row]')!.focus();
		await settle();
		growing = new Set(['task:n0', 'task:n1']);
		served = [many()[2], many()[0], many()[1], many()[3], ...many().slice(5), later(many()[4], { by: 'person', reason: 'set_aside' })];
		await push();
		await settle();
		const on = document.activeElement!.closest('li')!.dataset.key!;
		expect(on).not.toBe('task:n4');
		expect(topOf(on)).toBeGreaterThanOrEqual(0);
		expect(topOf(on) + ROW).toBeLessThanOrEqual(VIEW);
	});

	it('holds the open row, not the one a click left focus on', async () => {
		render();
		await settle();
		rows()[1].click();
		rows()[3].focus();
		focusShows = false;
		toLater('task:n2');
		await push();
		expect(topOf('task:n1')).toBe(ROW);
		expect(topOf('task:n3')).toBe(2 * ROW);
	});

	it('stops holding the place once the person scrolls', async () => {
		render();
		await settle();
		const list = host.querySelector<HTMLElement>('.list-scroll')!;
		list.scrollTop = 6 * ROW;
		toLater('task:n7');
		listeners.get('activity_places_changed')!();
		await settle();
		list.dispatchEvent(new Event('wheel'));
		list.scrollTop = 2 * ROW;
		for (let n = 0; n < 6; n += 1) await new Promise((done) => requestAnimationFrame(done));
		expect(list.scrollTop).toBe(2 * ROW);
	});

	it('leaves focus alone when it is elsewhere', async () => {
		render();
		await settle();
		const tab = host.querySelector<HTMLElement>('[role="tab"]')!;
		tab.focus();
		toLater('task:n0');
		await push();
		await settle();
		expect(document.activeElement).toBe(tab);
	});

	it('moves rows below the held one with motion, and rows out of sight above it without', async () => {
		render();
		await settle();
		await useTheList();
		host.querySelector<HTMLElement>('.list-scroll')!.scrollTop = 6 * ROW;
		toLater('task:n1', 'task:n8');
		await push();
		expect([...new Set(moved)]).toEqual(['task:n8']);
		// Both have left: a still row and a moving one that go together never strand each other in the list.
		await settle();
		expect(keyed('task:n1')).toBeUndefined();
		expect(keyed('task:n8')).toBeUndefined();
	});

	it('plays the person’s own move in full, wherever the row is', async () => {
		render();
		await settle();
		await useTheList();
		host.querySelector<HTMLElement>('.list-scroll')!.scrollTop = 6 * ROW;
		asideOf('Ask 6').click();
		await settle();
		moveAnswer = () => { toLater('task:n6'); return respond(200, { key: 'task:n6', replaced: { person_place: null, person_until: null, person_set_at: null } }); };
		menuItem('tomorrow')!.click();
		await settle();
		expect(moved).toContain('task:n6');
	});
});
