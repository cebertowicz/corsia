/** What "Mistakes you corrected" does outside its own markup: its reads, the scroll it waits for, and its place when the person comes back. */
import { get } from 'svelte/store';
import { apiFetch } from '$lib/api/request';
import type { MeasurementScope } from '$lib/stores/measurement';
import { prefersReducedMotion } from '$lib/stores/viewport';
import type { ListId } from './correctedPoints';

class ReadFailed extends Error {
	reference: string | undefined;
	constructor(message: string, reference?: string) { super(message); this.reference = reference; }
}
export const referenceOf = (problem: unknown) => problem instanceof ReadFailed ? problem.reference : undefined;
export const superseded = (problem: unknown) => problem instanceof DOMException && problem.name === 'AbortError';

/** `path`: empty for the counts, `/list` for one list. */
export async function read<T>(path: '' | '/list', scope: MeasurementScope, signal: AbortSignal, more: Record<string, string> = {}): Promise<T> {
	const params = new URLSearchParams({ project: scope.project, agent: scope.agent ?? 'none', ...more });
	const result = await apiFetch(`/api/measurement/corrected-mistakes${path}?${params}`, { signal });
	if (!result.ok) {
		const told = await result.json().catch(() => null) as { reference?: unknown } | null;
		throw new ReadFailed(`corrected mistakes request failed: ${result.status}`, typeof told?.reference === 'string' ? told.reference : undefined);
	}
	return await result.json() as T;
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
