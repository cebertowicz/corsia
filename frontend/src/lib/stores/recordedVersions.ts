import { get, writable } from 'svelte/store';
import { fetchHistory } from '$lib/docHistory';
import type { DocViewerTarget } from '$lib/docViewerTarget';

/**
 * The files this page knows have a recorded version, by path: whatever wrote one says so, and the version list can.
 *
 * A path never loses its versions, so nothing is taken out, whichever tab, document or live session is shown. A moved
 * file's new path starts unknown: the version list doesn't follow a move.
 */
const paths = writable<ReadonlySet<string>>(new Set());
export const recordedVersions = { subscribe: paths.subscribe };

/** The paths whose version list was asked for. */
const asked = new Set<string>();

/** A write recorded a version of the file at `path`. */
export function versionRecorded(path: string): void {
	paths.update((known) => (known.has(path) ? known : new Set(known).add(path)));
}

/**
 * Asks the version list about a recorded file the latest version lacks: one deleted and put back outside CORSIA has
 * earlier ones. Once for a path, failed or not: the list reads the whole history, so one that ran out of time would run
 * out again on every reload. A version recorded later is in the latest version, which every open looks up.
 */
export async function lookForVersions(document: DocViewerTarget): Promise<void> {
	const { path } = document;
	if (asked.has(path) || get(paths).has(path)) return;
	asked.add(path);
	try {
		if ((await fetchHistory(document)).versions.length) versionRecorded(path);
	} catch (error) {
		console.warn('[history] could not check for versions', error);
	}
}
