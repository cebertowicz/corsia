/**
 * Activity's read of the one attention queue (`view=activity`). The server owns membership and order; this holds
 * the last read and re-reads whenever something that settles an item changes. It never removes an item locally:
 * an item leaves the list only because a re-read no longer returns it.
 *
 * At most one read is open at a time. A browser holds few connections to one server (six over HTTP/1.1,
 * which remote access uses), so a read left open while another starts takes a connection a comment post
 * needs: a new scope or a stop cancels the read in flight, and changes during a read coalesce into one more.
 */
import { oneAtATime } from '$lib/oneAtATime';
import { on } from '$lib/ws/events';
import {
	fetchActivityQueue,
	ActivityQueueError,
	type ActivityQueue,
} from '$lib/api/activityQueue';

export type ActivityQueueStatus = 'loading' | 'ready' | 'error';

/** The events after which an item may have settled, moved or arrived. */
const RELOAD_EVENTS = [
	'plans_changed',
	'held_reply_changed',
	'artifacts_changed',
	'doc_comment_changed',
	// A comment on an item, or an agent's answer to one, open or closed.
	'chat_comments_changed',
	// A fill approval is raised, answered or ended (the nudge the chat's approval chip also reads).
	'host_access_changed',
	// The person moved an ask, on this device or another.
	'activity_places_changed',
	'connected',
] as const;

export function createActivityQueue(projectId: () => string | null) {
	let status = $state<ActivityQueueStatus>('loading');
	let queue = $state<ActivityQueue | null>(null);
	/** HTTP status of the last failed read; 0 when the request never reached the server. */
	let failure = $state<number | null>(null);

	/** Re-reads the queue; reads asked for while one is running coalesce into one more, and one for an old scope never lands. */
	const reads = oneAtATime(async (signal) => {
		try {
			const next = await fetchActivityQueue(projectId(), signal);
			if (signal.aborted) return;
			queue = next;
			failure = null;
			status = 'ready';
		} catch (error) {
			if (signal.aborted) return;
			failure = error instanceof ActivityQueueError ? error.status : 0;
			// A failed re-read keeps the list the person was working; only a first read shows the failure.
			if (!queue) status = 'error';
		}
	});
	const reload = reads.run;

	/** Starts a fresh read for the current scope and keeps re-reading on change; returns the stop. */
	function start(): () => void {
		reads.cancel();
		queue = null;
		status = 'loading';
		failure = null;
		void reload();
		const offs = RELOAD_EVENTS.map((event) => on(event, () => void reload()));
		return () => {
			reads.cancel();
			for (const off of offs) off();
		};
	}

	return {
		get status() {
			return status;
		},
		get queue() {
			return queue;
		},
		get failure() {
			return failure;
		},
		reload,
		start,
	};
}

export type ActivityQueueStore = ReturnType<typeof createActivityQueue>;
