/** The reads behind "Mistakes you corrected", and the scroll it waits for. */
import { get } from 'svelte/store';
import { apiFetch } from '$lib/api/request';
import type { MeasurementScope } from '$lib/stores/measurement';
import { prefersReducedMotion } from '$lib/stores/viewport';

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
