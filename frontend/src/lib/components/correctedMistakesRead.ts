/** What "Mistakes you corrected" does outside its own markup: its reads, the scroll it waits for, and its place when the person comes back. */
import { get } from 'svelte/store';
import { RequestRefused } from '$lib/api/docs';
import { referenceFrom } from '$lib/api/errorReference';
import { apiFetch } from '$lib/api/request';
import { connectionState } from '$lib/stores/connection';
import type { MeasurementScope } from '$lib/stores/measurement';
import { prefersReducedMotion } from '$lib/stores/viewport';
import type { ListId } from './correctedPoints';

class ReadFailed extends Error {
	reference: string | undefined;
	constructor(message: string, reference?: string) { super(message); this.reference = reference; }
}
export const referenceOf = (problem: unknown) => problem instanceof ReadFailed || problem instanceof RequestRefused ? problem.reference : undefined;
export const superseded = (problem: unknown) => problem instanceof DOMException && problem.name === 'AbortError';

/** `path`: empty for the counts, `/list` for one list. */
export async function read<T>(path: '' | '/list', scope: MeasurementScope, signal: AbortSignal, more: Record<string, string> = {}): Promise<T> {
	const params = new URLSearchParams({ project: scope.project, agent: scope.agent ?? 'none', ...more });
	const result = await apiFetch(`/api/measurement/corrected-mistakes${path}?${params}`, { signal });
	if (!result.ok) throw new ReadFailed(`corrected mistakes request failed: ${result.status}`, await referenceFrom(result));
	return await result.json() as T;
}

/** Runs `again` each time the app gets its connection back. Returns what stops it. */
export function onReconnect(again: () => void) {
	let was = get(connectionState) === 'connected';
	return connectionState.subscribe((state) => {
		const connected = state === 'connected';
		if (connected && !was) again();
		was = connected;
	});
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

/**
 * What the person is looking at, which a change to the section must not move: the first row in the window, else the
 * heading, else a count, else what is under the section. After a Retry they are waiting for the section, so its heading
 * is held while any of it is in the window. Null when all of that is below the window.
 */
export function lookedAt(root: HTMLElement, box: HTMLElement, pressed: boolean): Element | null {
	const view = box.getBoundingClientRect();
	const seen = (node: Element) => { const at = node.getBoundingClientRect(); return at.bottom > view.top && at.top < view.bottom; };
	const heading = root.querySelector('h3')!;
	const held = pressed ? (seen(root) ? heading : null) : [...root.querySelectorAll('li.point'), heading, ...root.querySelectorAll('.line')].find(seen);
	const under = held ?? root.nextElementSibling;
	return under && under.getBoundingClientRect().top < view.bottom ? under : null;
}

/**
 * Runs `apply` whenever `page` changes, until the person scrolls or presses, or the returned stop is called; then `done`.
 * The first observer answers new content before a frame is drawn with it, the second what only layout changes.
 */
export function holdPlace(page: HTMLElement, apply: () => void, done: () => void) {
	const drawn = new MutationObserver(apply);
	drawn.observe(page, { childList: true, subtree: true, characterData: true });
	const sized = new ResizeObserver(apply);
	sized.observe(page);
	const inputs = ['wheel', 'touchstart', 'pointerdown', 'keydown'] as const;
	const stop = () => { drawn.disconnect(); sized.disconnect(); for (const input of inputs) window.removeEventListener(input, stop); done(); };
	for (const input of inputs) window.addEventListener(input, stop, { passive: true });
	return stop;
}

export type Flags = Record<ListId, boolean>;
type Return = { scope: MeasurementScope; opener: string; top: number; sectionTop: number; open: Flags; full: Flags; names: Record<string, boolean> };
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
