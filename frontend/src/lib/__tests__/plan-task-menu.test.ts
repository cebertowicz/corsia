import { flushSync, mount, tick, unmount } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import PlanTree from '$lib/components/plans/PlanTree.svelte';
import type { OperatorNode } from '$lib/api/plans';
import { node } from './fixtures/planTreeNode';
import { withFolds } from './fixtures/planFolds';
import { get } from 'svelte/store';
import { toasts } from '$lib/stores/toast';

const { dismissCommentAttention } = vi.hoisted(() => ({ dismissCommentAttention: vi.fn() }));
const { readNodeAsk, moveAsk, restoreAsk } = vi.hoisted(() => ({ readNodeAsk: vi.fn(), moveAsk: vi.fn(), restoreAsk: vi.fn() }));
vi.mock('$lib/api/activityQueue', async (importOriginal) => ({
	...(await importOriginal<typeof import('$lib/api/activityQueue')>()),
	readNodeAsk, moveAsk, restoreAsk,
}));
vi.mock('$lib/api/docs', async (importOriginal) => ({
	...(await importOriginal<typeof import('$lib/api/docs')>()),
	dismissCommentAttention,
}));

let host: HTMLElement;
let component: Record<string, unknown> | null = null;

beforeEach(() => {
	host = document.createElement('div');
	document.body.appendChild(host);
});
afterEach(() => {
	if (component) unmount(component);
	component = null;
	host.remove();
	document.body.querySelectorAll('[role="menu"]').forEach((menu) => menu.remove());
	vi.useRealTimers();
});

async function settle() {
	await tick();
	flushSync();
}

type Handler = (
	target: OperatorNode, action: string, reason?: string,
) => Promise<string | null> | void;

function mountTree(over: Partial<OperatorNode>, onUserAction?: Handler) {
	component = mount(PlanTree, {
		target: host,
		props: withFolds({ nodes: [node({ id: 'task', title: 'Write the report', ...over })], onUserAction }),
	});
	flushSync();
	return host.querySelector('.tree-row') as HTMLElement;
}

const menu = () => document.body.querySelector('[role="menu"]') as HTMLElement | null;
const labels = () =>
	[...(menu()?.querySelectorAll('[role="menuitem"]') ?? [])].map((item) => item.textContent?.trim());

function rightClick(row: HTMLElement) {
	row.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 40, clientY: 30 }));
}

describe('PlanTree task context menu', () => {
	// The sheet keeps plan order for every open row outside Later (the soonest-ending
	// sort of timed waits is gone: shared/structured-plans/2026-11-24-plan-order-holds.md,
	// "Plan order"), so a timed wait moves like any other open row, as the server allows.
	it('offers reorder on a timed wait, which now sits in plan order', async () => {
		const base = node({ id: 'timed' });
		const row = mountTree({
			user_actions: ['reorder', 'pause_node'],
			display: { label_key: 'waiting', tone_key: 'waiting' },
			execution: { ...base.execution, condition: 'waiting', causes: [{ kind: 'waiting', reason_key: 'watch', reason: 'Waiting', owner_kind: 'thread', owner_id: 'agent', ends_at: '2030-01-01T00:00:00Z' }] },
		}, vi.fn());
		expect(row.classList.contains('can-drag')).toBe(true);
	});
	it('opens on right-click and lists what the row state allows', async () => {
		const row = mountTree({ user_actions: ['pause_node', 'close_node'] }, vi.fn());
		expect(row.querySelector('.row-body')!.getAttribute('aria-haspopup')).toBe('menu');

		rightClick(row);
		await settle();

		expect(labels()).toEqual(['Pause', 'Won’t do']);
	});

	it('focuses the first item without scrolling an ancestor pane out from under the row', async () => {
		// The menu is `position: fixed` but still a DOM descendant of the
		// scrollable pane. Focusing it without `preventScroll` makes the
		// browser scroll that ancestor to "reveal" an already-visible fixed
		// element, sliding the whole tree out from behind the menu.
		const row = mountTree({ user_actions: ['pause_node', 'close_node'] }, vi.fn());
		const focusSpy = vi.spyOn(HTMLElement.prototype, 'focus');

		rightClick(row);
		await settle();

		const first = menu()!.querySelector('[role="menuitem"]') as HTMLButtonElement;
		expect(document.activeElement).toBe(first);
		expect(focusSpy).toHaveBeenCalledWith({ preventScroll: true });
		expect(host.querySelectorAll(`[id="${row.id}"]`)).toHaveLength(1);
		expect(host.contains(row)).toBe(true);
	});

	it('renders the menu as a direct child of document.body, not inside the pane', async () => {
		// `aside.pane` uses `backdrop-filter`, which establishes a CSS
		// containing block for `position: fixed` descendants — a `fixed`
		// menu inside it resolves its coordinates against the pane's box,
		// not the viewport, and can render off-screen. Portaling to
		// `document.body` sidesteps that ancestor entirely.
		const row = mountTree({ user_actions: ['pause_node', 'close_node'] }, vi.fn());

		rightClick(row);
		await settle();

		const menuRoot = menu()!;
		expect(menuRoot.parentElement).toBe(document.body);
		expect(host.contains(menuRoot)).toBe(false);

		menuRoot.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
		await settle();
		expect(document.body.querySelector('[role="menu"]')).toBeNull();
	});

	it('offers one-tap Done and Won’t do on a user step’s plan row', async () => {
		const row = mountTree({ assignee: 'user', user_actions: ['mark_done', 'resume_node', 'close_node'] }, vi.fn());

		rightClick(row);
		await settle();

		expect(labels()).toEqual(['Resume', 'Done', 'Won’t do']);
	});

	it('does not open, and leaves the browser menu, where nothing applies', async () => {
		const row = mountTree({ user_actions: [] }, vi.fn());
		const event = new MouseEvent('contextmenu', { bubbles: true, cancelable: true });

		row.dispatchEvent(event);
		await settle();

		expect(menu()).toBeNull();
		expect(event.defaultPrevented).toBe(false);
		expect(row.querySelector('.row-body')!.getAttribute('aria-haspopup')).toBeNull();
	});

	it('does not open where the plan cannot be changed', async () => {
		const row = mountTree({ user_actions: ['pause_node', 'close_node'] });

		rightClick(row);
		await settle();

		expect(menu()).toBeNull();
	});

	it('opens from the keyboard with Shift+F10 and the context-menu key, and Escape closes it', async () => {
		const row = mountTree({ user_actions: ['pause_node', 'close_node'] }, vi.fn());
		const toggle = row.querySelector('.row-body') as HTMLButtonElement;
		toggle.focus();

		toggle.dispatchEvent(new KeyboardEvent('keydown', { key: 'F10', shiftKey: true, bubbles: true }));
		await settle();
		expect(labels()).toEqual(['Pause', 'Won’t do']);

		menu()!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
		await settle();
		expect(menu()).toBeNull();
		expect(document.activeElement).toBe(toggle);

		toggle.dispatchEvent(new KeyboardEvent('keydown', { key: 'ContextMenu', bubbles: true }));
		await settle();
		expect(menu()).not.toBeNull();
	});

	it('reports the picked action and closes once it succeeds', async () => {
		const calls: string[] = [];
		const row = mountTree({ user_actions: ['pause_node', 'close_node'] }, async (target, action) => {
			calls.push(`${target.id}:${action}`);
			return null;
		});

		rightClick(row);
		await settle();
		(menu()!.querySelector('[role="menuitem"]') as HTMLButtonElement).click();
		await settle();

		expect(calls).toEqual(['task:pause_node']);
		expect(menu()).toBeNull();
	});

	it('shows the server’s own refusal in the menu and stays open', async () => {
		const row = mountTree({ user_actions: ['pause_node', 'close_node'] }, async () =>
			'The agent set this task aside, and only it resumes it.');

		rightClick(row);
		await settle();
		(menu()!.querySelector('[role="menuitem"]') as HTMLButtonElement).click();
		await settle();

		expect(menu()!.querySelector('[role="alert"]')!.textContent).toContain('only it resumes it');
	});

	it('keeps a Done refusal’s own words on a row that also carries comments', async () => {
		const row = mountTree({
			user_actions: ['mark_done'],
			comment_attention: { artifact_id: 'doc', comments: 2, suggestions: 0, system_task: false },
		}, async () => 'The agent set this task aside, and only it resumes it.');

		rightClick(row);
		await settle();
		expect(labels()).toEqual(['Dismiss all', 'Done']);
		(menu()!.querySelector('[data-menu-id="mark_done"]') as HTMLButtonElement).click();
		await settle();

		expect(menu()!.querySelector('[role="alert"]')!.textContent).toBe('The agent set this task aside, and only it resumes it.');
	});

	it('says a failed Dismiss all failed to dismiss', async () => {
		dismissCommentAttention.mockRejectedValueOnce(new Error('offline'));
		const onAction = vi.fn();
		const row = mountTree({
			user_actions: ['mark_done'],
			comment_attention: { artifact_id: 'doc', comments: 2, suggestions: 0, system_task: true },
		}, onAction);

		rightClick(row);
		await settle();
		expect(labels()).toEqual(['Dismiss all']);
		(menu()!.querySelector('[role="menuitem"]') as HTMLButtonElement).click();
		await settle();
		await settle();

		expect(dismissCommentAttention).toHaveBeenCalledWith('doc');
		expect(onAction).not.toHaveBeenCalled();
		expect(menu()!.querySelector('[role="alert"]')!.textContent).toBe('Couldn’t dismiss comments. Try again.');
	});

	it('stops a long-press from also selecting text on touch screens', () => {
		const row = mountTree({ user_actions: ['pause_node', 'close_node'] }, vi.fn());

		expect(row.classList.contains('has-menu')).toBe(true);
	});

	it('acts on Won’t do in one tap, with no reason prompt in front of it', async () => {
		const calls: string[] = [];
		const row = mountTree({ user_actions: ['pause_node', 'close_node'] }, async (_target, action) => {
			calls.push(action);
			return null;
		});

		rightClick(row);
		await settle();
		expect(menu()!.querySelector('input')).toBeNull();
		([...menu()!.querySelectorAll('[role="menuitem"]')][1] as HTMLButtonElement).click();
		await settle();

		expect(calls).toEqual(['close_node']);
		expect(menu()).toBeNull();
	});

	it('says settling stops the worker too when the row has a live worker', async () => {
		const row = mountTree({
			user_actions: ['pause_node', 'close_node'],
			child: { available: true, plan_id: 'p', thread_id: 't', progress: { done: 0, total: 1 } } as never,
		}, vi.fn());

		rightClick(row);
		await settle();

		expect(menu()!.textContent).toContain('Marking this done or Won’t do also stops the agent working on it.');
	});

	it('opens on a 500 ms touch long-press and swallows the tap that follows', async () => {
		vi.useFakeTimers();
		const row = mountTree({ user_actions: ['pause_node', 'close_node'] }, vi.fn());
		const body = row.querySelector('.row-body') as HTMLElement;
		const toggled = vi.fn();
		body.addEventListener('click', toggled);

		row.dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', bubbles: true, clientX: 10, clientY: 10 }));
		vi.advanceTimersByTime(499);
		expect(menu()).toBeNull();
		vi.advanceTimersByTime(2);
		flushSync();
		expect(labels()).toEqual(['Pause', 'Won’t do']);

		row.dispatchEvent(new PointerEvent('pointerup', { pointerType: 'touch', bubbles: true }));
		body.click();
		expect(toggled).not.toHaveBeenCalled();
	});

	it('swallows the long-press tap that lands on the item opened under the finger, then takes the next tap', async () => {
		vi.useFakeTimers();
		const onAction = vi.fn().mockResolvedValue(null);
		const row = mountTree({ user_actions: ['pause_node', 'close_node'] }, onAction);

		row.dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', bubbles: true, clientX: 10, clientY: 10 }));
		vi.advanceTimersByTime(501);
		flushSync();
		const first = () => menu()!.querySelector('[role="menuitem"]') as HTMLButtonElement;
		row.dispatchEvent(new PointerEvent('pointerup', { pointerType: 'touch', bubbles: true }));
		first().click();
		expect(onAction).not.toHaveBeenCalled();
		expect(menu()).not.toBeNull();

		first().dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', bubbles: true }));
		first().click();
		expect(onAction).toHaveBeenCalledWith(expect.objectContaining({ id: expect.any(String) }), 'pause_node');
	});

	it('keeps focus in the menu when the held finger lifts beside it, so Escape closes it', async () => {
		vi.useFakeTimers();
		const row = mountTree({ user_actions: ['pause_node', 'close_node'] }, vi.fn());
		row.dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', bubbles: true, clientX: 10, clientY: 10 }));
		vi.advanceTimersByTime(501);
		flushSync();
		const backdrop = document.body.querySelector('.menu-backdrop') as HTMLElement;
		const press = () => new MouseEvent('mousedown', { bubbles: true, cancelable: true });

		// The browser moves focus to what a mousedown lands on unless the event is cancelled.
		row.dispatchEvent(new PointerEvent('pointerup', { pointerType: 'touch', bubbles: true }));
		const lift = press();
		backdrop.dispatchEvent(lift);
		expect(lift.defaultPrevented).toBe(true);
		backdrop.click();
		expect(menu()!.contains(document.activeElement)).toBe(true);

		const next = press();
		backdrop.dispatchEvent(next);
		expect(next.defaultPrevented).toBe(false);

		document.activeElement!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
		await vi.advanceTimersByTimeAsync(1000);
		expect(menu()).toBeNull();
	});

	it('cancels the long-press when the finger lifts early or moves', async () => {
		vi.useFakeTimers();
		const row = mountTree({ user_actions: ['pause_node', 'close_node'] }, vi.fn());

		row.dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', bubbles: true, clientX: 10, clientY: 10 }));
		vi.advanceTimersByTime(200);
		row.dispatchEvent(new PointerEvent('pointerup', { pointerType: 'touch', bubbles: true }));
		vi.advanceTimersByTime(600);
		expect(menu()).toBeNull();

		row.dispatchEvent(new PointerEvent('pointerdown', { pointerType: 'touch', bubbles: true, clientX: 10, clientY: 10 }));
		row.dispatchEvent(new PointerEvent('pointermove', { pointerType: 'touch', bubbles: true, clientX: 40, clientY: 10 }));
		vi.advanceTimersByTime(600);
		expect(menu()).toBeNull();
	});
});

describe('A plan row that waits on the person', () => {
	const SERVER_NOW = '2026-12-17T20:00:00+00:00';
	const found = (place: 'today' | 'later') => ({ ask: { key: 'task:task', place }, nodeRevision: 3, serverNow: SERVER_NOW, timeZone: 'UTC' });
	const own = (over: Partial<OperatorNode> = {}): Partial<OperatorNode> =>
		({ assignee: 'user', requires_user_action: true, ask_open: true, user_actions: ['reorder', 'mark_done', 'close_node'], ...over });
	const ids = () => [...menu()!.querySelectorAll<HTMLElement>('[role="menuitem"]')].map((item) => item.dataset.menuId);
	/** The menu's groups, each as its items' ids, split where a line is drawn. */
	const groups = () => [...menu()!.querySelectorAll<HTMLElement>('[role="menuitem"], [role="separator"]')]
		.reduce<string[][]>((all, el) => {
			if (el.getAttribute('role') === 'separator') all.push([]);
			else all.at(-1)!.push(el.dataset.menuId!);
			return all;
		}, [[]]);
	const pick = async (id: string) => {
		menu()!.querySelector<HTMLButtonElement>(`[data-menu-id="${id}"]`)!.click();
		await drain();
	};
	async function drain() {
		for (let i = 0; i < 8; i += 1) { await Promise.resolve(); await tick(); }
		flushSync();
	}
	beforeEach(() => { readNodeAsk.mockReset(); moveAsk.mockReset(); restoreAsk.mockReset(); moveAsk.mockResolvedValue({ was: 'here' }); });

	it('offers set aside, then the plan’s own actions, then Done and Won’t do, a line between each', async () => {
		readNodeAsk.mockResolvedValue(found('today'));
		rightClick(mountTree(own(), vi.fn()));
		await drain();

		expect(readNodeAsk).toHaveBeenCalledWith('task', 1);
		expect(groups()).toEqual([
			['later', 'tomorrow', 'next-week', 'pick'], ['move_up', 'move_down', 'move_top'], ['mark_done', 'close_node'],
		]);
		expect(menu()!.querySelector('[data-menu-id="tomorrow"]')!.textContent).toMatch(/Tomorrow.*18/);
	});

	it('offers Back to Today first on a task that is set aside', async () => {
		readNodeAsk.mockResolvedValue(found('later'));
		rightClick(mountTree(own(), vi.fn()));
		await drain();

		expect(ids()[0]).toBe('today');
		await pick('today');
		expect(moveAsk).toHaveBeenCalledWith('task:task', 'today', undefined);
	});

	it('offers Back to Today, and no Pause, on a task its agent put in Later', async () => {
		readNodeAsk.mockResolvedValue(found('later'));
		mountTree(own({ later: true, requires_user_action: false }), vi.fn());
		host.querySelector<HTMLButtonElement>('[aria-label="Show 1 later tasks"]')!.click();
		await drain();
		rightClick([...host.querySelectorAll<HTMLElement>('.tree-row')].find((row) => row.textContent!.includes('Write the report'))!);
		await drain();

		expect(groups()[0]).toEqual(['today', 'later', 'tomorrow', 'next-week', 'pick']);
		expect(ids()).not.toContain('pause_node');
		await pick('today');
		expect(moveAsk).toHaveBeenCalledWith('task:task', 'today', undefined);
	});

	it('offers no set aside on a paused task, and reads nothing', async () => {
		rightClick(mountTree(own({
			requires_user_action: false, ask_open: false, user_actions: ['reorder', 'mark_done', 'resume_node', 'close_node'],
		}), vi.fn()));
		await drain();

		expect(groups()).toEqual([['move_up', 'move_down', 'move_top', 'resume_node'], ['mark_done', 'close_node']]);
		expect(readNodeAsk).not.toHaveBeenCalled();
	});

	it('moves the ask Activity lists, says where it went, and Undo puts it back', async () => {
		readNodeAsk.mockResolvedValue(found('today'));
		const onAction = vi.fn();
		rightClick(mountTree(own(), onAction));
		await drain();
		await pick('tomorrow');

		expect(menu()).toBeNull();
		expect(moveAsk).toHaveBeenCalledWith('task:task', 'later', '2026-12-18');
		expect(onAction).not.toHaveBeenCalled();
		get(toasts).at(-1)!.action!.run();
		await drain();
		expect(restoreAsk).toHaveBeenCalledWith('task:task', { was: 'here' });
	});

	it('sets a picked day from the day picker', async () => {
		readNodeAsk.mockResolvedValue(found('today'));
		rightClick(mountTree(own(), vi.fn()));
		await drain();
		await pick('pick');

		const input = document.body.querySelector<HTMLInputElement>('#set-aside-day')!;
		input.value = '2026-12-24';
		input.dispatchEvent(new Event('input', { bubbles: true }));
		await drain();
		input.form!.requestSubmit();
		await drain();
		expect(moveAsk).toHaveBeenCalledWith('task:task', 'later', '2026-12-24');
		expect(document.body.querySelector('#set-aside-day')).toBeNull();
	});

	it('opens without waiting on a slow read, never adds an item afterwards, and a choice waits for the read', async () => {
		vi.useFakeTimers();
		let answer!: (value: unknown) => void;
		readNodeAsk.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
		rightClick(mountTree(own(), vi.fn()));
		await drain();
		expect(menu()).toBeNull();

		await vi.advanceTimersByTimeAsync(400);
		await drain();
		const before = ids();
		expect(before.slice(0, 4)).toEqual(['later', 'tomorrow', 'next-week', 'pick']);
		await pick('later');
		expect(moveAsk).not.toHaveBeenCalled();
		answer(found('later'));
		await drain();
		expect(moveAsk).toHaveBeenCalledWith('task:task', 'later', undefined);
	});

	it('keeps an open menu still when the slow read lands', async () => {
		vi.useFakeTimers();
		let answer!: (value: unknown) => void;
		readNodeAsk.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
		rightClick(mountTree(own(), vi.fn()));
		await vi.advanceTimersByTimeAsync(400);
		await drain();
		const before = ids();
		answer(found('later'));
		await drain();
		expect(ids()).toEqual(before);
	});

	it('acts on the second row when its menu is asked for while the first row’s read is still out', async () => {
		const answers = new Map<string, (value: unknown) => void>();
		readNodeAsk.mockImplementation((id: string) => new Promise((resolve) => { answers.set(id, resolve); }));
		component = mount(PlanTree, {
			target: host,
			props: withFolds({ nodes: [node({ id: 'first', title: 'First', ...own() }), node({ id: 'second', title: 'Second', ...own() })], onUserAction: vi.fn() }),
		});
		flushSync();
		const [first, second] = host.querySelectorAll<HTMLElement>('.tree-row');
		rightClick(first);
		await drain();
		rightClick(second);
		await drain();
		expect(menu()).toBeNull();

		answers.get('first')!({ ...found('later'), ask: { key: 'task:first', place: 'later' } });
		await drain();
		expect(menu()).toBeNull();
		answers.get('second')!({ ...found('today'), ask: { key: 'task:second', place: 'today' } });
		await drain();
		expect(menu()!.getAttribute('aria-label')).toBe('Actions for Second');
		expect(ids().slice(0, 4)).toEqual(['later', 'tomorrow', 'next-week', 'pick']);
		await pick('later');
		expect(moveAsk).toHaveBeenCalledTimes(1);
		expect(moveAsk).toHaveBeenCalledWith('task:second', 'later', undefined);
	});

	it('still offers set aside when the read fails, and reads again on the choice', async () => {
		readNodeAsk.mockRejectedValueOnce(new Error('offline'));
		rightClick(mountTree(own(), vi.fn()));
		await drain();
		expect(groups()[0]).toEqual(['later', 'tomorrow', 'next-week', 'pick']);
		readNodeAsk.mockResolvedValueOnce(found('today'));
		await pick('later');
		expect(moveAsk).toHaveBeenCalledWith('task:task', 'later', undefined);
	});

	it('says set aside failed when the second read fails too, and sends nothing', async () => {
		readNodeAsk.mockRejectedValue(new Error('offline'));
		rightClick(mountTree(own(), vi.fn()));
		await drain();
		await pick('later');
		expect(moveAsk).not.toHaveBeenCalled();
		expect(get(toasts).at(-1)!.message).toBe('Couldn’t set this aside. Try again.');
	});

	it('offers no set aside when the row is no ask of the person’s', async () => {
		readNodeAsk.mockResolvedValue({ ask: null, nodeRevision: null, serverNow: null, timeZone: null });
		rightClick(mountTree(own(), vi.fn()));
		await drain();
		expect(groups()).toEqual([['move_up', 'move_down', 'move_top'], ['mark_done', 'close_node']]);
	});

	it('offers only Move, Done and Won’t do when Activity has no row for its open ask', async () => {
		readNodeAsk.mockResolvedValue({ ask: null, nodeRevision: null, serverNow: null, timeZone: null });
		rightClick(mountTree(own({ requires_user_action: false }), vi.fn()));
		await drain();

		expect(readNodeAsk).toHaveBeenCalledTimes(1);
		expect(groups()).toEqual([['move_up', 'move_down', 'move_top'], ['mark_done', 'close_node']]);
	});

	it('moves nothing, and says why, when a slow read finds no row in Activity after set aside was picked', async () => {
		vi.useFakeTimers();
		let answer!: (value: unknown) => void;
		readNodeAsk.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
		rightClick(mountTree(own({ requires_user_action: false }), vi.fn()));
		await vi.advanceTimersByTimeAsync(400);
		await drain();
		expect(groups()[0]).toEqual(['later', 'tomorrow', 'next-week', 'pick']);
		await pick('later');
		answer({ ask: null, nodeRevision: null, serverNow: null, timeZone: null });
		await drain();
		expect(moveAsk).not.toHaveBeenCalled();
		expect(get(toasts).at(-1)!.message).toBe('This isn’t waiting on you anymore.');
	});

	it('marks the row from the press, before the read answers, until the menu closes', async () => {
		readNodeAsk.mockReturnValue(new Promise(() => {}));
		vi.useFakeTimers();
		const row = mountTree(own(), vi.fn());
		rightClick(row);
		expect(menu()).toBeNull();
		expect(row.closest('.tree-row')!.hasAttribute('data-menu-open')).toBe(true);
		await vi.advanceTimersByTimeAsync(400);
		await drain();
		menu()!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
		expect(document.querySelector('[data-menu-open]')).toBeNull();
	});

	it('hands focus back to the row’s own control after a right-click on its words', async () => {
		readNodeAsk.mockResolvedValue(found('today'));
		const row = mountTree(own(), vi.fn()).closest('.tree-row')!;
		row.querySelector('.row-body span')!.dispatchEvent(new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 5, clientY: 5 }));
		await drain();
		menu()!.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
		expect(document.activeElement).toBe(row.querySelector('.row-body'));
	});

	it('reads nothing for an agent’s task', async () => {
		rightClick(mountTree({ user_actions: ['reorder', 'mark_done', 'pause_node', 'close_node'] }, vi.fn()));
		await drain();
		expect(groups()).toEqual([['move_up', 'move_down', 'move_top', 'pause_node'], ['mark_done', 'close_node']]);
		expect(readNodeAsk).not.toHaveBeenCalled();
	});

	it('offers a comment task Move, then Dismiss all, never Done', async () => {
		rightClick(mountTree(own({ comment_attention: { artifact_id: 'doc', comments: 2, suggestions: 0, system_task: true } }), vi.fn()));
		await drain();
		expect(groups()).toEqual([['move_up', 'move_down', 'move_top'], ['dismiss_comments']]);
		expect(readNodeAsk).not.toHaveBeenCalled();
	});
});
