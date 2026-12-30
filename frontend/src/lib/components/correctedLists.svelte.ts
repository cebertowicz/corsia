/**
 * The lists a count opens in place: the three counts', each group's and each period's. One name per list (`sorted`,
 * `cause/rule_gap`, `week/2026-12-14`), so they open, fail, come back and lose rows the same way.
 */
import { tick } from 'svelte';
import { get } from 'svelte/store';
import { clipFade } from '$lib/actions/clipFade';
import { emitProductEvent } from '$lib/product_events';
import { measurementScope } from '$lib/stores/measurement';
import { toasts } from '$lib/stores/toast';
import { FAILED, find, isGone, LEFT, openFound, type Failure, type Gone } from './correctedPointOpen';
import { keyOf, type ListId, type Opens, type Page, type Point } from './correctedPoints';
import { keepRows, keyFor, rowsKept, type Shown } from './correctedMistakesKept';
import { backToLine, dropReturn, easeHeight, keepFocus, keepReturn, offer, readRows, referenceOf, retryIn, superseded, type Flags, type Return } from './correctedMistakesRead';
import type { Failed } from './MeasurementReadFailed.svelte';
import { rowMotion } from './correctedRowMotion';
import { CAUSES, ENDINGS, isPeriod, LOCAL_CHATS, OTHER, queryFor } from './correctedOverview';

export const FIRST = 5;
/** One more than is shown first: "Show all" is offered only when it would add two rows or more. */
export const OPENING = FIRST + 1;

export type Problem = Failed & { all: boolean };
/** Open lists read again and not drawn yet, by name: each one's rows, or why it has none. */
export type Renewed = Record<string, Page | { problem: Failed }>;
export type ListsHost = {
	/** The read a list's count was drawn from, which its rows are read for too: the chart's for a period, the counts' for the rest. */
	from: (id: string) => Pick<Shown, 'scope' | 'key' | 'grain'> | null;
	root: () => HTMLElement | undefined;
	scroller: () => HTMLElement | null;
	/** Puts a change on the page without moving what the person is looking at. */
	change: (apply: () => void, pressed?: boolean, instead?: () => HTMLElement | null | undefined) => Promise<void>;
	/** Reads the counts again. */
	reload: () => Promise<void>;
	/** Whether the list still has its count on the page's data. */
	exists: (id: string) => boolean;
	/** What takes the focus when a list's own count is gone. */
	fallback: (id: string) => HTMLElement | null | undefined;
	/** The place kept besides what is open here. */
	place: () => Pick<Return, 'breakdown' | 'periodsOpen'>;
};

export class CorrectedLists {
	rows = $state.raw<Record<string, Page | undefined>>({});
	open = $state<Flags>({});
	full = $state<Flags>({});
	/** The rows showing all their names, kept here so a return draws them as they were left. */
	names = $state<Record<string, boolean>>({});
	busy = $state<Record<string, 'opening' | 'all' | undefined>>({});
	failed = $state<Record<string, Problem | undefined>>({});
	opening = $state<string | null>(null);
	failure = $state<{ row: string; why: Failure; reference?: string } | null>(null);
	/** Set while change() measures: it holds the page by what it finds then, so nothing may still be growing or shrinking. */
	still = false;
	cut = $state.raw<{ id: string; openers: Set<string> } | null>(null);
	#motion = rowMotion(() => [...this.#host.root()?.querySelectorAll('li.point') ?? []]);
	#reads = new Map<string, AbortController>();
	/** The selection a return goes to, once a row has been opened. */
	#returnsTo: string | null = null;
	#host: ListsHost;

	constructor(host: ListsHost, saved: Return | null, key: string) {
		this.#host = host;
		if (!saved) return;
		this.rows = rowsKept(key);
		this.open = { ...saved.open };
		this.full = { ...saved.full };
		this.names = { ...saved.names };
	}

	unfold = (node: HTMLElement) => this.still ? { duration: 0 } : clipFade(node);
	goes = this.#motion.goes;
	comes = this.#motion.comes;
	/** Multiple disappearing lists give up their height before the scroll anchor is measured. */
	closes = (node: HTMLElement) => {
		const leaving = [...this.#host.root()?.querySelectorAll<HTMLElement>('[data-list]') ?? []]
			.filter((list) => !this.#host.exists(list.dataset.list!));
		return leaving.length === 1 && this.opening?.startsWith(`${leaving[0].dataset.list}:`) ? this.goes(node) : { duration: 0 };
	};

	stop() {
		for (const reading of this.#reads.values()) reading.abort();
		this.#reads.clear();
	}
	/** The person left: what is open is kept for their return, where it was read for the selection they return to. */
	leave() {
		const key = this.#returnsTo ?? keyFor(get(measurementScope));
		keepRows(key, Object.fromEntries(Object.entries(this.rows).filter(([id]) => this.open[id] && this.#host.from(id)?.key === key)));
		this.stop();
	}
	/** Closes these lists and forgets what they held. */
	close(includes: (id: string) => boolean) {
		const held = (row: string) => includes(row.split(':')[0]);
		for (const id of new Set([this.open, this.full, this.failed, this.busy].flatMap((of) => Object.keys(of)))) if (includes(id)) this.#close(id);
		this.rows = Object.fromEntries(Object.entries(this.rows).filter(([id]) => !includes(id)));
		this.names = Object.fromEntries(Object.entries(this.names).filter(([row]) => !held(row)));
		if (this.failure && held(this.failure.row)) this.failure = null;
	}
	#close(id: string) {
		this.#reads.get(id)?.abort(); this.#reads.delete(id);
		this.open[id] = false; this.full[id] = false; delete this.busy[id]; delete this.failed[id];
	}
	#stillOpen = (id: string) => this.open[id] && !this.busy[id];
	/** A list the figures no longer have has nothing left to try again. */
	#forgetGone(includes: (id: string) => boolean) {
		for (const id of Object.keys(this.failed)) if (includes(id) && !this.#host.exists(id)) delete this.failed[id];
	}
	/** Open lists are refreshed by the read that owns their counts. */
	stale(includes: (id: string) => boolean) {
		this.#forgetGone(includes);
		return Object.keys(this.open).filter((id) => includes(id) && this.#stillOpen(id) && this.#host.exists(id));
	}

	get unread() { return Object.values(this.failed).some((problem) => problem && !problem.ready); }

	/** A background probe offers the action in place without displaying new rows. */
	async tryFailed(signal: AbortSignal) {
		await Promise.allSettled(Object.entries(this.failed).map(async ([id, problem]) => {
			const from = this.#host.from(id);
			if (!from || !problem || problem.ready || this.busy[id]) return;
			await readRows(queryFor(id), from.scope, 1, signal);
			if (!signal.aborted && this.failed[id] === problem && !this.busy[id]) await offer(problem, this.listOf(id)?.querySelector('.problem'));
		}));
	}

	#size = (id: string) => this.full[id] ? Infinity : OPENING;
	#unread(problem: unknown) {
		console.warn('[corrected-mistakes] list refresh failed', problem);
		return { problem: { reference: referenceOf(problem) } };
	}
	/** Reads the open lists that figures just read still have, and draws none, so all of it can be drawn or offered at one moment. */
	async readWith(has: (id: string) => boolean, scope: Shown['scope'], signal: AbortSignal): Promise<Renewed> {
		const ids = Object.keys(this.open).filter((id) => this.#stillOpen(id) && has(id));
		return Object.fromEntries(await Promise.all(ids.map(async (id) =>
			[id, await readRows(queryFor(id), scope, this.#size(id), signal).catch((problem) => { signal.throwIfAborted(); return this.#unread(problem); })] as const)));
	}
	/** What they say of the lists still open: `failed`, one could not be read; `changed`, one would show something else. Rows folded away are not compared. */
	against(read: Renewed): 'same' | 'changed' | 'failed' {
		const found = Object.entries(read).filter(([id]) => this.#stillOpen(id));
		if (found.some(([, page]) => 'problem' in page)) return 'failed';
		return found.every(([id, page]) => {
			const drawn = this.rows[id];
			if (!drawn || 'problem' in page) return false;
			const more = drawn.items.length > page.items.length || drawn.next_offset !== null;
			return more === (page.next_offset !== null) && JSON.stringify(drawn.items.slice(0, page.items.length)) === JSON.stringify(page.items);
		}) ? 'same' : 'changed';
	}
	/** Draws them, inside a change of the host's, once it has the figures they were read with. One that could not be read keeps its rows and is returned, or closes with its own line where it had none. */
	put(read: Renewed): Failed | null {
		let failure: Failed | null = null;
		this.#forgetGone(() => true);
		for (const [id, page] of Object.entries(read)) {
			delete this.busy[id];
			if (!('problem' in page)) this.rows = { ...this.rows, [id]: page };
			else if (this.rows[id]) failure ??= page.problem;
			else { this.open[id] = this.full[id] = false; this.failed[id] = { ...page.problem, all: false }; }
		}
		return failure;
	}

	/** Null when something newer took over. */
	async #readList(id: string, size: number): Promise<Page | null> {
		const from = this.#host.from(id);
		if (!from) return null;
		this.#reads.get(id)?.abort();
		const next = new AbortController(); this.#reads.set(id, next);
		try {
			const page = await readRows(queryFor(id), from.scope, size, next.signal);
			return this.#reads.get(id) === next ? page : null;
		} catch (problem) {
			if (this.#reads.get(id) !== next) return null;
			throw problem;
		}
	}

	/** Reads the open lists again and draws each as it comes. Returns why the first that kept its rows could not be read. */
	async renewAll(includes: (id: string) => boolean): Promise<Failed | null> {
		return (await Promise.all(this.stale(includes).map((id) => this.#renew(id)))).find(Boolean) ?? null;
	}
	/** Keep open rows in place on failure and let the section own the refresh message. */
	async #renew(id: string): Promise<Failed | null> {
		if (!this.rows[id]) this.busy[id] = 'opening';
		const page = await this.#readList(id, this.#size(id)).catch((problem) => superseded(problem) ? null : this.#unread(problem));
		let failure: Failed | null = null;
		if (page) await this.#host.change(() => { failure = this.put({ [id]: page }); }, false, () => this.standIn(id));
		return failure;
	}

	async reveal(id: string, all: boolean) {
		const grows = all && !this.full[id];
		this.busy[id] = all ? 'all' : 'opening';
		// A list that failed keeps its line and its Retry while it is read again, so the focus keeps its place.
		const pressedRetry = !!this.failed[id];
		try {
			const page = await this.#readList(id, all ? Infinity : OPENING);
			if (!page) return;
			const height = grows ? this.listOf(id)?.offsetHeight : undefined;
			this.rows = { ...this.rows, [id]: page };
			if (all) this.full[id] = true;
			this.open[id] = true;
			delete this.busy[id]; delete this.failed[id];
			if (!page.items.length) await this.#host.reload();
			await tick();
			easeHeight(this.listOf(id), height);
			if (grows) (this.firstNew(id) ?? this.standIn(id))?.focus({ preventScroll: true });
			else if (pressedRetry) this.standIn(id)?.focus({ preventScroll: true });
		} catch (problem) {
			if (superseded(problem)) return;
			console.warn('[corrected-mistakes] list failed', problem);
			await keepFocus(this.#host.root(), () => {
				delete this.busy[id]; this.failed[id] = { reference: referenceOf(problem), all };
			}, () => retryIn(this.listOf(id)));
		}
	}

	toggle(id: string) {
		this.failure = null;
		if (this.open[id] || this.busy[id] || (this.failed[id] && !this.failed[id].ready)) { this.#close(id); return; }
		void this.reveal(id, false);
		const { list, breakdown, group } = queryFor(id);
		if (!id.includes('/')) emitProductEvent('measurement', 'corrected_list_opened', { list });
		else if (breakdown) {
			const local = group === (breakdown === 'agent' ? LOCAL_CHATS : 'local');
			const known = breakdown === 'cause' ? CAUSES : ENDINGS;
			const reportable = group === OTHER || group === 'none' || known.some(([key]) => key === group);
			emitProductEvent('measurement', 'corrected_group_opened', local ? { group: 'local_only' }
				: breakdown === 'agent' || !reportable ? { breakdown } : { breakdown, group });
		}
	}

	#find = (selector: string) => this.#host.root()?.querySelector<HTMLElement>(selector) ?? undefined;
	listOf = (id: string) => this.#find(`[data-list="${id}"]`);
	/** The first row "Show all" adds. */
	firstNew = (id: string) => this.listOf(id)?.querySelectorAll<HTMLElement>('li.point')[FIRST];
	countOf = (id: string) => this.#find(`[data-opener="${id}"]`);
	rowOf = (opener: string) => this.#find(`[data-opener="${CSS.escape(opener)}"]`);
	/** What takes the focus of a row that left. A list that emptied can still be on the page, closing up, and can't take it. */
	standIn = (id: string) => (this.#host.exists(id) && this.countOf(id)) || this.#host.fallback(id);

	async showFewer(id: string) {
		const line = this.#find(`[data-line="${id}"]`);
		// Remove rows below the window before animating the ones still in view.
		const list = this.listOf(id);
		const inView = await backToLine(this.#host.scroller(), list, line);
		const openers = [...list?.querySelectorAll<HTMLElement>('li.point') ?? []].slice(0, inView)
			.map((row) => row.querySelector<HTMLElement>('[data-opener]')!.dataset.opener!);
		this.cut = { id, openers: new Set(openers) };
		await tick();
		await this.#motion.removing(() => { this.full[id] = false; this.cut = null; });
		this.countOf(id)?.focus({ preventScroll: true });
	}

	/** Reads the counts and lists again, so a row whose chat or document is gone leaves with its count. */
	async #letGo(id: string, item: Point, why: Gone): Promise<boolean> {
		await this.#motion.removing(() => this.#host.reload());
		if (this.#host.exists(id) && this.rows[id]?.items.some((other) => keyOf(other) === keyOf(item))) return false;
		toasts.show(LEFT[why]);
		this.standIn(id)?.focus({ preventScroll: true });
		return true;
	}

	failedRow() {
		return this.failure && { at: this.failure.row, why: FAILED[this.failure.why], reference: this.failure.reference };
	}

	/** `kind`: which of the three counts the row is listed as, the only thing about its list an event carries. */
	async openPoint(event: MouseEvent, id: string, kind: ListId, item: Point, opens?: Opens) {
		if (this.opening) return;
		const pressed = event.currentTarget as HTMLElement;
		const row = pressed.dataset.opener!;
		const tell = (outcome: 'succeeded' | 'failed', why?: Failure) => emitProductEvent('measurement', 'corrected_point_opened', { list: kind, opened: opens?.kind ?? 'correction', outcome, why });
		const stay = async (why: Failure, reference?: string) => {
			dropReturn(); this.#returnsTo = null;
			this.opening = null; this.failure = { row, why, reference };
			await tick();
			pressed.focus({ preventScroll: true });
		};
		this.opening = row; this.failure = null;
		const found = await find(item, opens);
		const why = found.why;
		// The person closed the list, or left, while this was asking.
		if (!pressed.isConnected) { this.opening = null; return; }
		if (why) tell('failed', why);
		if (why && isGone(why) && await this.#letGo(id, item, why)) { this.opening = null; return; }
		if (why) return stay(why, found.reference);
		const box = this.#host.scroller();
		const top = (of: Element | undefined) => box ? (of?.getBoundingClientRect().top ?? 0) - box.getBoundingClientRect().top : 0;
		const { scope, key, grain } = this.#host.from(id)!;
		this.#returnsTo = key;
		keepReturn({ scope, grain: isPeriod(id) ? grain : undefined, opener: row, top: top(pressed), sectionTop: top(this.#host.root()), open: this.open, full: this.full, names: this.names, ...this.#host.place() });
		try {
			await openFound(item, opens, found.document);
			tell('succeeded');
		} catch (problem) {
			console.warn('[corrected-mistakes] open failed', problem);
			tell('failed', 'unreachable');
			await stay('unreachable', referenceOf(problem));
		}
	}
}
