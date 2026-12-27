import { failureReference } from '$lib/api/errorBody';
import { apiFetch } from '$lib/api/request';
import { ActivityQueueError, isRow, type ActivityQueueItem } from '$lib/api/activityQueue';

/**
 * Reads one task or decision by its Activity key, open or closed, with nothing to act on it with; null when it is gone or
 * not the person's. Throws on any other failure.
 */
export async function fetchActivityItem(key: string): Promise<ActivityQueueItem | null> {
	const res = await apiFetch(`/api/attention/items/${encodeURIComponent(key)}`);
	if (res.status === 404) return null;
	if (!res.ok) throw new ActivityQueueError(res.status, await failureReference(res));
	const data: unknown = await res.json().catch(() => null);
	if (!isRow(data)) throw new ActivityQueueError(res.status);
	return data as ActivityQueueItem;
}

export type DocumentRead = { artifact_id: string; through_reply_id: string };
export type ItemRead = { item: string; thread_id: string; through_answer_id: string };

/**
 * Marks documents, and closed items, read up to the reply the person was shown: Done, a dismissed row, and Mark all read
 * all use this one call. It throws on any failure, and the caller shows its own line.
 */
export async function markDocumentsRead(documents: DocumentRead[], items: ItemRead[] = []): Promise<void> {
	const res = await apiFetch('/api/attention/notifications/read', {
		method: 'POST',
		headers: { 'Content-Type': 'application/json' },
		body: JSON.stringify({ documents, ...(items.length ? { items } : {}) }),
	});
	if (!res.ok) throw new ActivityQueueError(res.status);
}
