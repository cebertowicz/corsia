/** What "Mistakes you corrected" does outside its own markup: its reads, the scroll it waits for, and its place when the person comes back. */
import { tick } from 'svelte';
import { cssVar, ms } from '$lib/popoverMotion';
import type { MeasurementGrain } from '$lib/stores/measurementGrain';
import { get } from 'svelte/store';
import { RequestRefused } from '$lib/api/docs';
import { referenceFrom } from '$lib/api/errorReference';
import { apiFetch } from '$lib/api/request';
import { connectionState } from '$lib/stores/connection';
import { RETRY_DELAYS } from '$lib/reviewBarRetry';
import type { MeasurementScope } from '$lib/stores/measurement';
import { prefersReducedMotion } from '$lib/stores/viewport';
import type { Failed } from './MeasurementReadFailed.svelte';
import type { Overview } from './correctedOverview';
import { keyOf, type Page, type Point } from './correctedPoints';

class ReadFailed extends Error {
	reference: string | undefined;
	constructor(message: string, reference?: string) { super(message); this.reference = reference; }
}
export const referenceOf = (problem: unknown) => problem instanceof ReadFailed || problem instanceof RequestRefused ? problem.reference : undefined;
export const superseded = (problem: unknown) => problem instanceof Object && 'name' in problem && problem.name === 'AbortError';

/**
 * What is being read now, by its address. The server reads to the end whether or not anyone still waits, so whoever asks
 * for the same joins it and never sends a second. A read the connection was lost under may never answer: it is not joined.
 */
const reading = new Map<string, Promise<unknown>>();
connectionState.subscribe((state) => { if (state !== 'connected') reading.clear(); });

async function answerOf(address: string): Promise<unknown> {
	const result = await apiFetch(address);
	if (!result.ok) throw new ReadFailed(`corrected mistakes request failed: ${result.status}`, await referenceFrom(result));
	return result.json();
}

/** `path`: `/overview` for the counts and groups, `/trend` for the periods, `/list` for one list. `signal` ends the wait, not the read. */
export function read<T>(path: '/overview' | '/trend' | '/list', scope: MeasurementScope, signal: AbortSignal, more: Record<string, string> = {}): Promise<T> {
	const address = `/api/measurement/corrected-mistakes${path}?${new URLSearchParams({ project: scope.project, agent: scope.agent ?? 'none', ...more })}`;
	return new Promise<T>((done, fail) => {
		signal.throwIfAborted();
		let answer = reading.get(address);
		if (!answer) {
			answer = answerOf(address);
			reading.set(address, answer);
		}
		const stop = () => fail(signal.reason);
		signal.addEventListener('abort', stop, { once: true });
		const over = () => { signal.removeEventListener('abort', stop); if (reading.get(address) === answer) reading.delete(address); };
		answer.then((found) => { over(); done(found as T); }, (problem) => { over(); fail(problem); });
	});
}

export async function readCounts(scope: MeasurementScope, signal: AbortSignal, grain: MeasurementGrain, timezone: string): Promise<Overview> {
	const counts = await read<Overview>('/overview', scope, signal, { grain, timezone });
	if (typeof counts?.waiting !== 'number' || typeof counts.sorted_points !== 'number' || !counts.groups) throw new Error('corrected mistakes response shape');
	return counts;
}

/** The most rows the server gives in one read (`PAGE_MAX` in its route). */
const PAGE = 200;
/**
 * Reads a list from its start until it holds `size` rows or ends.
 * A row added at the top between two reads moves the rest down, so a page can start with rows the last one ended with.
 */
export async function readRows(query: Record<string, string>, scope: MeasurementScope, size: number, signal: AbortSignal): Promise<Page> {
	const items: Point[] = [];
	const held = new Set<string>();
	let offset: number | null = 0;
	while (offset !== null && items.length < size) {
		const page: Page = await read<Page>('/list', scope, signal, { ...query, limit: String(Math.min(PAGE, size - items.length)), offset: String(offset) });
		signal.throwIfAborted();
		if (!Array.isArray(page?.items)) throw new Error('corrected mistakes list shape');
		for (const item of page.items) if (!held.has(keyOf(item))) { held.add(keyOf(item)); items.push(item); }
		offset = page.items.length ? page.next_offset : null;
	}
	return { items, next_offset: offset };
}

/**
 * Runs `again` until the returned stop is called: when the app gets its connection back, and after each of the review
 * bar's waits, the last one repeating. It does not give up, so a failure that is over never waits for a press. One run
 * ends before the next wait starts, and none starts while the window is hidden.
 */
export function untilRead(again: () => Promise<void>) {
	let timer: ReturnType<typeof setTimeout>;
	let tries = 0;
	let stopped = false;
	const wait = () => {
		timer = setTimeout(async () => {
			if (!document.hidden) await again();
			if (!stopped) wait();
		}, RETRY_DELAYS[Math.min(tries++, RETRY_DELAYS.length - 1)]);
	};
	wait();
	let was = get(connectionState) === 'connected';
	const unsubscribe = connectionState.subscribe((state) => {
		const connected = state === 'connected';
		if (connected && !was) void again();
		was = connected;
	});
	return () => { stopped = true; clearTimeout(timer); unsubscribe(); };
}

/** Eases `node` from the height it had to the one it has now, or to `to` where what is leaving still holds it open. */
export function easeHeight(node: HTMLElement | null | undefined, from: number | undefined, to = node?.offsetHeight) {
	if (!node?.animate || from === undefined || !to || from === to || get(prefersReducedMotion)) return;
	node.animate([{ height: `${from}px`, overflow: 'clip' }, { height: `${to}px`, overflow: 'clip' }], { duration: ms('--dur-tight'), easing: cssVar('--ease-snap') || 'ease-out' });
}

/** Scrolls, then resolves once there, or where the person's own scroll left it. */
export async function glide(box: HTMLElement, top: number) {
	box.scrollTo({ top, behavior: get(prefersReducedMotion) ? 'auto' : 'smooth' });
	let last = Number.NaN;
	for (let still = 0; Math.abs(box.scrollTop - top) > 1 && still < 10;) {
		await new Promise<void>((done) => requestAnimationFrame(() => done()));
		still = box.scrollTop === last ? still + 1 : 0;
		last = box.scrollTop;
	}
}

/** Scrolls to a heading elsewhere on the page and gives it the focus. */
export async function glideTo(selector: string) {
	const target = document.querySelector<HTMLElement>(selector);
	const box = target?.closest<HTMLElement>('.measurement-scroller');
	if (!target) return;
	if (box) await glide(box, box.scrollTop + target.getBoundingClientRect().top - box.getBoundingClientRect().top);
	target.tabIndex = -1;
	target.focus({ preventScroll: true });
}

/** The focus ring's width and its offset, which `.measurement-scroller` would cut off at its edge. */
const RING = 4;
/** Gives `node` the focus after a press, and scrolls only if its top is above the window, so where the focus went is seen. */
export function focusSeen(box: HTMLElement | null, node: HTMLElement | null) {
	node?.focus({ preventScroll: true });
	if (!box || !node) return;
	const over = node.getBoundingClientRect().top - RING - box.getBoundingClientRect().top;
	if (over < 0) void glide(box, box.scrollTop + over);
}

/**
 * Before a list goes back to its first rows: scrolls to its own line while the rows are still there, so the page does not
 * jump when they go. Returns how many of its rows are then not below the window.
 */
export async function backToLine(box: HTMLElement | null, list: HTMLElement | undefined, line = list?.querySelector('.line')) {
	if (box && line) {
		const over = line.getBoundingClientRect().top - box.getBoundingClientRect().top;
		if (over < 0) await glide(box, box.scrollTop + over);
	}
	return [...(list?.querySelectorAll('li.point') ?? [])].filter((row) => row.getBoundingClientRect().top < window.innerHeight).length;
}

/** Whether any part of an element is in `box`'s window. */
export const inView = (box: HTMLElement) => {
	const view = box.getBoundingClientRect();
	return (node: Element) => { const at = node.getBoundingClientRect(); return at.bottom > view.top && at.top < view.bottom; };
};

/**
 * What the person is looking at, which a change to the section must not move: the first row in the window, else the
 * heading, else a count, else what is under the section. After a Retry they are waiting for the section, so its heading
 * is held while any of it is in the window. Null when all of that is below the window.
 */
export function lookedAt(root: HTMLElement, box: HTMLElement, pressed: boolean): Element | null {
	const seen = inView(box);
	const heading = root.querySelector('h3')!;
	const held = pressed ? (seen(root) ? heading : null) : [...root.querySelectorAll('li.point'), heading, ...root.querySelectorAll('.line'), ...root.querySelectorAll('[data-hold]')].find(seen);
	const under = held ?? root.nextElementSibling;
	return under && under.getBoundingClientRect().top < box.getBoundingClientRect().bottom ? under : null;
}

/** What a person does that means they have taken the page over. */
const INPUTS = ['wheel', 'touchstart', 'pointerdown', 'keydown'] as const;

/**
 * Runs `apply` whenever `page` changes, until the person scrolls `box` or presses, or the returned stop is called; then
 * `done`. The first observer answers new content before a frame is drawn with it, the second what only layout changes.
 */
export function holdPlace(page: HTMLElement, box: HTMLElement, apply: () => void, done: () => void) {
	let at = box.scrollTop;
	const hold = () => { apply(); at = box.scrollTop; };
	const drawn = new MutationObserver(hold);
	// A chart that learns its width redraws at another height by this attribute alone.
	drawn.observe(page, { childList: true, subtree: true, characterData: true, attributeFilter: ['viewBox'] });
	const sized = new ResizeObserver(hold);
	sized.observe(page);
	const stop = () => {
		drawn.disconnect(); sized.disconnect();
		for (const input of INPUTS) window.removeEventListener(input, stop);
		box.removeEventListener('scroll', scrolled);
		done();
	};
	// A scroll can come with none of those, as from find in page or a screen reader. One to where `apply` left it is its own.
	const scrolled = () => { if (Math.abs(box.scrollTop - at) >= 1) stop(); };
	for (const input of INPUTS) window.addEventListener(input, stop, { passive: true });
	box.addEventListener('scroll', scrolled, { passive: true });
	return stop;
}

/**
 * Called at a press. `gone` is asked once a read is in, or has failed: whether the person has moved on. They did anything
 * at all on the page since, or it scrolled, or the focus is on something else. A scroll that left `line` where it was is
 * the browser's, holding the place. `ours` makes a change of the section's own, which is no move of theirs. `stop` ends
 * the listening, once every read the press began is in.
 */
export type Watch = ReturnType<typeof movedOn>;
export function movedOn(box: HTMLElement | null, line: Element | null | undefined) {
	const top = () => line?.getBoundingClientRect().top ?? 0;
	const at = () => ({ scroll: box?.scrollTop ?? 0, top: top(), focus: document.activeElement });
	let was = at();
	let acted = false;
	// A key that repeats is one still held down: Enter on Retry, or one already counted.
	const act = (event: Event) => { if (!(event instanceof KeyboardEvent && event.repeat)) acted = true; };
	// The handles that change a selection on a phone send none of the inputs. A press can clear a selection, never make one.
	const select = () => { if (getSelection()?.isCollapsed === false) acted = true; };
	// On the way down, so a control that keeps an input to itself still counts.
	for (const input of INPUTS) window.addEventListener(input, act, { capture: true, passive: true });
	document.addEventListener('selectionchange', select);
	const gone = () => {
		const { scroll, top, focus } = at();
		return acted || Math.abs(scroll - was.scroll) >= 1 && Math.abs(top - was.top) >= 1 || focus !== was.focus && focus !== document.body;
	};
	return {
		gone,
		ours: async (change: () => Promise<void>) => {
			acted = gone();
			await change();
			was = at();
		},
		stop: () => {
			for (const input of INPUTS) window.removeEventListener(input, act, { capture: true });
			document.removeEventListener('selectionchange', select);
		},
	};
}

/** Keeps what the person is looking at where it is, whatever a draw they did not press for does above it, until they move. */
export function holdLookedAt(root: HTMLElement, box: HTMLElement, done: () => void) {
	const held = lookedAt(root, box, false);
	if (!held) return null;
	const from = held.getBoundingClientRect().top;
	return holdPlace(root.parentElement!, box, () => {
		const off = held.isConnected ? held.getBoundingClientRect().top - from : 0;
		if (Math.abs(off) >= 0.5) box.scrollTop += off;
	}, done);
}

/** Makes a change, and gives the focus to `instead` if what had it in `root` left with the change. */
export async function keepFocus(root: HTMLElement | null | undefined, apply: () => void, instead: () => HTMLElement | null | undefined) {
	const focused = !!root?.contains(document.activeElement);
	apply();
	await tick();
	if (focused && document.activeElement === document.body) instead()?.focus({ preventScroll: true });
}
/** The Retry of a read that has just failed, in `place`. */
export const retryIn = (place: HTMLElement | null | undefined) => place?.querySelector<HTMLElement>('.read-failed button');

/** Puts a button where `problem` is said, in `place`. Not under a press that has not ended yet: that press is Retry's. */
export async function offer(problem: Failed, place: Element | null | undefined) {
	const retry = place?.querySelector('.read-failed button');
	if (retry?.matches(':active')) return;
	const focused = !!retry && retry === document.activeElement;
	problem.ready = true;
	await tick();
	if (focused) place!.querySelector<HTMLElement>('.read-failed > button')?.focus({ preventScroll: true });
}

/** Enter held down presses once. Its repeats would press whatever took the focus since, as the button that offers a late read does. */
export function pressOnce(root: HTMLElement) {
	const once = (event: KeyboardEvent) => { if (event.repeat && event.key === 'Enter') event.preventDefault(); };
	root.addEventListener('keydown', once);
	return { destroy: () => root.removeEventListener('keydown', once) };
}

/** By a list's name: one of the three counts, a group or a period. */
export type Flags = Record<string, boolean>;
export type Return = {
	/** What the row's list was read for, which the page can have left since. `grain`: a period's. */
	scope: MeasurementScope; grain?: MeasurementGrain; opener: string; top: number; sectionTop: number; open: Flags; full: Flags; names: Record<string, boolean>;
	breakdown?: 'cause' | 'ended' | 'agent'; periodsOpen?: boolean;
};
/** This section's own entry, apart from the one the Workflows table keeps. */
const RETURN = 'corrected-mistakes-return';
/** `opener`: the row that was pressed. `top`, `sectionTop`: how far down the window it and the section were. `names`: the rows showing all their names. */
export const keepReturn = (left: Return) => sessionStorage.setItem(RETURN, JSON.stringify(left));
export const dropReturn = () => sessionStorage.removeItem(RETURN);
export function takeReturn(): Return | null {
	const raw = sessionStorage.getItem(RETURN);
	if (!raw) return null;
	dropReturn();
	return JSON.parse(raw) as Return;
}
