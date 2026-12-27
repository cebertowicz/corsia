import { emitProductEvent } from '$lib/product_events';
import type { ActivityQueueItem } from '$lib/api/activityQueue';
import { markDocumentsRead } from '$lib/api/activityRead';
import { readThrough } from './activityItems';

/**
 * Notifications' own acts: a row's × (or swipe), and Mark all read. Each row whose dismiss failed keeps its line until
 * it leaves the list; Mark all read keeps one line for its own failure.
 */
export function createNoteActions(options: {
	notifications: () => readonly ActivityQueueItem[];
	openKey: () => string | null;
	/** The open document was dismissed: act on it as its Done does. */
	actOnOpen: () => Promise<void>;
	reload: () => Promise<void>;
}) {
	let dismissFailed = $state<Record<string, string>>({});
	let markAllFailed = $state(false);
	let markingAll = $state(false);

	/** × or a swipe: the same call as Done, without opening the row. The open one is acted on as Done is. */
	async function dismiss(key: string) {
		markAllFailed = false;
		const item = options.notifications().find((row) => row.key === key);
		if (!item) return;
		const { documents, items } = readThrough([item]);
		if (!documents.length && !items.length) return;
		const { [key]: _, ...rest } = dismissFailed;
		dismissFailed = rest;
		try {
			await markDocumentsRead(documents, items);
		} catch {
			dismissFailed = { ...dismissFailed, [key]: 'Couldn’t mark these replies read. Try again.' };
			return;
		}
		emitProductEvent('activity', 'dismissed');
		if (key === options.openKey()) await options.actOnOpen();
		else await options.reload();
	}

	/** Every listed row in one call; the open one stays open, reading "All replies read." */
	async function markAllRead() {
		if (markingAll) return;
		const { documents, items } = readThrough(options.notifications());
		if (!documents.length && !items.length) return;
		markingAll = true;
		markAllFailed = false;
		try {
			await markDocumentsRead(documents, items);
			emitProductEvent('activity', 'marked_all_read', { count: documents.length + items.length });
			await options.reload();
		} catch {
			markAllFailed = true;
		} finally {
			markingAll = false;
		}
	}

	return {
		get dismissFailed() { return dismissFailed; },
		get markAllFailed() { return markAllFailed; },
		get markingAll() { return markingAll; },
		/** A new scope: no failure lines carry over. */
		reset() { dismissFailed = {}; markAllFailed = false; },
		clearMarkAllFailed() { markAllFailed = false; },
		/** Drops the lines of rows that are no longer listed. */
		keepListed(listed: ReadonlySet<string>) {
			if (Object.keys(dismissFailed).some((key) => !listed.has(key))) {
				dismissFailed = Object.fromEntries(Object.entries(dismissFailed).filter(([key]) => listed.has(key)));
			}
		},
		dismiss,
		markAllRead,
	};
}
